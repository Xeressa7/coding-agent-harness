"""LLMClient arayüzü.

Bütün adaptörlerin uyduğu sözleşme: mesaj geçmişini alır, modelin yanıtını
(metin ve/veya araç çağrıları) messages.py tipleriyle döner. Çekirdek yalnız
bu arayüzü tanır; karşısında sahte model mi, gerçek bir sağlayıcı mı olduğunu
bilmez.
"""

from collections.abc import AsyncGenerator, Sequence
from contextvars import ContextVar
from typing import Protocol, cast, runtime_checkable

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
        self.retry_after = retry_after

    @property
    def rejects_key(self) -> bool:
        return self.status in (401, 403)

    @property
    def retryable(self) -> bool:
        """Beklenip yeniden denenmeye değer mi: hız sınırı, sunucu hatası ya da bağlantı kopması."""
        return self.transient or self.status in RETRYABLE_STATUS


RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})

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
)


def is_context_overflow(error: BaseException) -> bool:
    """Hata, isteğin modelin bağlam penceresine sığmadığını mı söylüyor."""
    if not isinstance(error, LLMError) or error.status not in (None, 400, 413):
        return False
    text = str(error).lower()
    return any(marker in text for marker in _OVERFLOW_MARKERS)


class ContextOverflowError(LLMError):
    """Bağlam pencereye sığmadı; mesaj kullanıcıya ne yapacağını söyler."""

    def __init__(self, cause: BaseException) -> None:
        detail = " ".join(str(cause).split())[:200]
        super().__init__(
            "Bağlam modelin penceresine sığmadı. `/compact` ile eski araç sonuçlarını topla "
            f"ya da `/new` ile yeni oturum aç. ({detail})",
            status=cause.status if isinstance(cause, LLMError) else None,
        )


def retry_after_seconds(value: str | None) -> float | None:
    """Retry-After başlığı saniye olarak (yalnız sayı biçimi; tarih biçimi yok sayılır)."""
    try:
        return max(float(value), 0.0) if value else None
    except ValueError:
        return None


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


def default_effort(model: str, levels: Sequence[str], declared: str | None = None) -> str | None:
    """Thinking level used when the user picked none.

    Flash-class models think at `high`, not at their highest level: on a flash model at `max`
    reasoning was 54% of the output tokens and about a fifth of the wall-clock time. Any other
    model keeps what the provider declares (or None: the provider decides). An explicit
    user choice never goes through here."""
    if "flash" in model.lower() and "high" in levels:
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
