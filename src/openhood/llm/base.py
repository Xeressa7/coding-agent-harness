"""LLMClient arayüzü.

Bütün adaptörlerin uyduğu sözleşme: mesaj geçmişini alır, modelin yanıtını
(metin ve/veya araç çağrıları) messages.py tipleriyle döner. Çekirdek yalnız
bu arayüzü tanır; karşısında sahte model mi, gerçek bir sağlayıcı mı olduğunu
bilmez.
"""

import math
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, cast, runtime_checkable

from pydantic import BaseModel

from openhood.messages import AssistantMessage, Message, ReasoningDelta, TextDelta, ToolSpec


class LLMError(Exception):
    """Model isteği başarısız; mesaj kullanıcıya gösterilebilir. Her adaptörün hatası bundandır.

    `status`, hata bir HTTP cevabından geliyorsa durum kodudur (401/403 = anahtar reddedildi).
    `transient`: bağlantı kopması gibi geçici bir hata (durum kodu yoktur, yeniden denenebilir).
    `retry_after`: sunucunun "şu kadar saniye sonra dene" dediği süre (Retry-After başlığı).
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        transient: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.transient = transient
        # A hint that is not a finite number would break the wait arithmetic: drop it.
        self.retry_after = (
            max(retry_after, 0.0)
            if retry_after is not None and math.isfinite(retry_after)
            else None
        )

    @property
    def rejects_key(self) -> bool:
        return self.status in (401, 403)

    @property
    def retryable(self) -> bool:
        """Beklenip yeniden denenmeye değer mi: hız sınırı, sunucu hatası ya da bağlantı kopması."""
        return self.transient or self.status in RETRYABLE_STATUS


# 520-524: Cloudflare's "origin unreachable / timed out" family, common in front of proxies.
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})

# Set by the agent around the closing call at the step limit: tool specs are still sent
# (history holds tool calls; Anthropic wants `tools` defined, and it keeps the prompt cache
# prefix intact) but the adapter adds `tool_choice: none`.
NO_TOOL_CALLS: ContextVar[bool] = ContextVar("no_tool_calls", default=False)

# Provider wording for "the prompt does not fit the model's window" (HTTP 400/413).
_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
    "exceeds the context window",
    "request_too_large",
    "input is too long",
    "reduce the length of the messages",
    "prompt exceeds max length",
    "exceeds the maximum number of tokens",
    "exceeded model token limit",
    "exceed context limit",  # Anthropic: "input length and `max_tokens` exceed context limit"
    "exceed the configured limit",
    "range of input length should be",
    "exceeds the available context size",
)
_OVERFLOW_PATTERNS = (re.compile(r"input length.{0,60}exceeds? .{0,20}context window"),)


def is_context_overflow(error: BaseException) -> bool:
    """Hata, isteğin modelin bağlam penceresine sığmadığını mı söylüyor."""
    if isinstance(error, ReplyCutOff):  # the window filled up mid-reply: same remedy as overflow
        return error.reason == "context_window"
    if not isinstance(error, LLMError) or error.status not in (None, 400, 413):
        return False
    text = str(error).lower()
    return any(marker in text for marker in _OVERFLOW_MARKERS) or any(
        pattern.search(text) for pattern in _OVERFLOW_PATTERNS
    )


class ContextOverflowError(LLMError):
    """Bağlam pencereye sığmadı; mesaj kullanıcıya ne yapacağını söyler."""

    def __init__(self, cause: BaseException) -> None:
        detail = " ".join(str(cause).split())[:200]
        super().__init__(
            "Bağlam modelin penceresine sığmadı. `/compact` ile konuşmayı özetle "
            f"ya da `/new` ile yeni oturum aç. ({detail})",
            status=cause.status if isinstance(cause, LLMError) else None,
        )


class ReplyCutOff(LLMError):
    """The reply ended before it was complete (output limit, full window, content filter).

    Never returned as a reply: its tool arguments may be half written. `reason` is one of
    `CUT_OFF_REASONS`; the front end words it for the user (cli/copy.py)."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{CUT_OFF_PREFIX} ({reason}): {detail}")
        self.reason = reason


CUT_OFF_PREFIX = "Reply cut off"
CUT_OFF_REASONS = ("output_limit", "context_window", "content_filter")


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After header as seconds: a number or an HTTP-date; anything else is None.

    Negative values clamp to 0; nan/inf are rejected (a hint that cannot be waited on)."""
    if not value or not value.strip():
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return max(seconds, 0.0) if math.isfinite(seconds) else None


def retry_after_from_headers(headers: Mapping[str, str]) -> float | None:
    """`retry-after-ms` (more precise) wins over `retry-after`."""
    raw_ms = headers.get("retry-after-ms")
    if raw_ms:
        try:
            ms = float(raw_ms)
        except ValueError:
            ms = math.nan
        if math.isfinite(ms):
            return max(ms, 0.0) / 1000
    return retry_after_seconds(headers.get("retry-after"))


_TRY_AGAIN = re.compile(r"try again in ((?:\d+(?:\.\d+)?\s*(?:ms|s|m|h)\s*)+)", re.IGNORECASE)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h)", re.IGNORECASE)
_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def retry_after_from_text(text: str) -> float | None:
    """Wait hint inside an error message: "Please try again in 1.2s" / "in 140ms" / "in 1m30s"."""
    found = _TRY_AGAIN.search(text)
    if found is None:
        return None
    return sum(
        float(number) * _UNIT_SECONDS[unit.lower()]
        for number, unit in _DURATION_PART.findall(found.group(1))
    )


# Error names a provider reports inside a 200 stream, mapped to the HTTP status they stand for.
_STREAM_ERROR_STATUS = (
    ("overloaded", 529),
    ("rate_limit", 429),
    ("too_many_requests", 429),
    ("server_error", 500),
    ("api_error", 500),
    ("internal", 500),
    ("unavailable", 503),
    ("timeout", 504),
    ("invalid_request", 400),
    ("authentication", 401),
    ("permission", 403),
    ("request_too_large", 413),
)


def stream_error_fields(code: object, kind: object, message: str) -> dict[str, Any]:
    """LLMError keyword arguments for an error reported inside an HTTP 200 stream.

    The failure is transient (worth a retry) when it names overload, a rate limit or a server
    fault; a request fault (invalid_request, authentication...) and an unknown name are
    permanent (retrying an unknown failure could repeat it forever). `retry_after`
    comes from "try again in 1.2s" wording in the message."""
    status = code if isinstance(code, int) else int(str(code)) if str(code).isdigit() else None
    names = f"{code} {kind}".lower()
    if status is None or not 100 <= status <= 599:
        status = next((mapped for token, mapped in _STREAM_ERROR_STATUS if token in names), None)
    return {
        "status": status,
        "transient": status in RETRYABLE_STATUS,
        "retry_after": retry_after_from_text(message),
    }


def error_message(body: object) -> str | None:
    """Sağlayıcının hata gövdesindeki okunur mesaj.

    Biçimler: `{"error": {"message": ...}}` (OpenAI, Anthropic, OpenCode) ya da
    `{"error": "..."}`. Bulunamazsa None; çağıran ham gövdeyi gösterir.
    """
    if not isinstance(body, dict):
        return None
    error = cast(dict[str, object], body).get("error")
    message = cast(dict[str, object], error).get("message") if isinstance(error, dict) else error
    return str(message) if message else None


class Effort(BaseModel):
    """Modelin ne kadar düşüneceği: seviye adı ve sağlayıcının açıklaması."""

    name: str
    description: str = ""


class ModelInfo(BaseModel):
    """Sağlayıcıda kullanılabilen bir model ve desteklediği effort seviyeleri."""

    slug: str
    display_name: str
    description: str = ""
    default_effort: str | None = None
    efforts: list[Effort] = []
    images: bool | None = None  # görsel girdi kabul eder mi; None: sağlayıcı bildirmiyor
    # Bağlam penceresi (token): modele bir istekte gidebilecek en çok girdi; None: bilinmiyor.
    # Kaynak sağlayıcıya göre değişir (models.dev `limit`, OpenRouter `context_length`, …).
    context_window: int | None = None
    max_output: int | None = None  # bir cevabın en çok çıktı token'ı; None: bilinmiyor


# Providers whose flash-class models are known to overthink at their top effort level.
_FLASH_HIGH_PROVIDERS = frozenset({"opencode", "opencode-go", "deepseek"})


def default_effort(
    model: str,
    levels: Sequence[str],
    declared: str | None = None,
    *,
    provider: str | None = None,
) -> str | None:
    """Thinking level used when the user picked none.

    Flash-class models of DeepSeek / OpenCode think at `high`, not at their highest level: on
    a flash model at `max` reasoning was 54% of the output tokens and about a fifth of the
    wall-clock time. The rule covers only these known provider/model pairs; any other model
    (OpenRouter gemini-flash, Ollama glm-flash) keeps what the provider declares (or None:
    the provider decides). An explicit user choice never goes through here."""
    if provider in _FLASH_HIGH_PROVIDERS and "flash" in model.lower() and "high" in levels:
        return "high"
    return declared


class LLMClient(Protocol):
    """Bir dil modeliyle konuşan her adaptörün uyması gereken sözleşme."""

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        """Mesaj geçmişini ve kullanabileceği araçları modele gönderir, cevabını döner."""
        ...


@runtime_checkable
class StreamingLLMClient(Protocol):
    """Opsiyonel yetenek: sıralı metin parçaları, ardından tek tamamlanmış mesaj.

    Düşünce parçaları (ReasoningDelta) metin parçalarının arasına karışabilir.

    Tamamlanma olmadan akış biterse çağrı başarısızdır. Tüketici erken çıkışta
    generator'ı kapatır; HTTP bağlantısı da kapanmalıdır.
    """

    def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]: ...


ANTHROPIC_EFFORTS = ("low", "medium", "high", "xhigh", "max")
