"""Geçici hatalarda bekleyip yeniden deneme: hız sınırı (429), sunucu hatası (5xx), kopma.

Her ticari harness'ta olan bu katman olmadan ajan ilk 429'da görevi bırakır (2026-11-23 pilotu:
üç ajan aynı anda GLM-5.3'e yüklenince harness 47. saniyede düştü, OpenCode ve ZCode bekleyip
sürdü). Kurallar:

- Yalnız `retryable` hatalar (LLMError.retryable) ve httpx bağlantı hataları yeniden denenir;
  anahtar reddi (401/403) ya da geçersiz istek (400) hemen yükselir.
- Akışta ilk metin parçası çıktıktan sonra yeniden denenmez: model metni ekrana yazılmaya
  başlamıştır, ikinci deneme cevabı ikiler. Düşünce parçaları bunu başlatmaz: düşünce
  sırasında kopan akış yeniden denenir (ekranda düşünce baştan yazılabilir).
- Bekleme üstel artar (2, 4, 8 ... en çok 60 sn) ve biraz jitter alır; sunucu Retry-After
  verdiyse ona uyulur (en çok 120 sn). Sunucu bundan uzun bir bekleme isterse (kota bitti)
  beklenmez, hata hemen yükselir. Toplam bekleme ~5 dakikayı aşınca son hata yükselir.
- Kota ya da bakiye bitti (`UsageLimitError`: 402, `usage_limit_reached`...) yeniden denenmez:
  bekleme işe yaramaz. Hata sağlayıcı adıyla işaretlenip `observer`a bildirilir; sağlayıcıdan
  başarılı cevap gelince `observer` bunu da duyar.
- Tükenen bağlantı hatası ham `httpx.TransportError` olarak değil `ConnectionFailed`
  (LLMError) olarak yükselir; çekirdek tek bir hata sınıfı yakalar.

Her bekleme `waits` listesine yazılır; ajan (core/agent.py) listeyi her model çağrısından sonra
okuyup oturum kaydına `retry` müdahalesi olarak yazar ve beklemeyi model süresinden düşer.
`OPENHOOD_RETRY_LOG` (eski: `HARNESS_RETRY_LOG`) yol verirse her bekleme oraya da bir JSON
satırı olarak eklenir (deney koşucusu 429 süresini böyle ölçer; G03 / 5. tur ön kaydı: bekleme
ajan süresinin %20'sini aşan koşu geçersiz). Değişken yoksa hiçbir şey yazılmaz.
"""

import asyncio
import json
import os
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from typing import Protocol

import httpx
import httpx2

from openhood.llm.base import (
    LLMClient,
    LLMError,
    StreamingLLMClient,
    UsageLimitError,
    limit_from_error,
)
from openhood.messages import AssistantMessage, Message, ReasoningDelta, TextDelta, ToolSpec

Sleep = Callable[[float], Awaitable[None]]

# httpx2 is the Anthropic SDK's HTTP library; its transport errors are a separate hierarchy.
TRANSPORT_ERRORS = (httpx.TransportError, httpx2.TransportError)


class ConnectionFailed(LLMError):
    """Connection kept failing until the retries ran out; `__cause__` is the transport error."""


class LimitObserver(Protocol):
    """Told when a provider's allowance runs out and when it answers again."""

    def limit_hit(self, provider: str, error: UsageLimitError) -> None: ...

    def reply_ok(self, provider: str) -> None: ...


@dataclass
class RetryPolicy:
    max_attempts: int = 8
    base_delay: float = 2.0
    max_delay: float = 60.0
    max_retry_after: float = 120.0
    max_total_wait: float = 300.0
    jitter: float = 0.25  # up to this fraction is added on top of every wait
    rand: Callable[[], float] = field(default=random.random, repr=False)

    def hint(self, error: BaseException) -> float | None:
        """The server's own wait request, if the error carries one."""
        return error.retry_after if isinstance(error, LLMError) else None

    def delay(self, attempt: int, error: BaseException) -> float:
        """Wait after the `attempt`th failed attempt (starts at 1)."""
        hinted = self.hint(error)
        base = hinted if hinted is not None else self.base_delay * 2 ** (attempt - 1)
        cap = self.max_retry_after if hinted is not None else self.max_delay
        return min(base * (1 + self.jitter * self.rand()), cap)


def is_retryable(error: BaseException) -> bool:
    if isinstance(error, LLMError):
        return error.retryable
    return isinstance(error, TRANSPORT_ERRORS)


@dataclass
class Waited:
    attempt: int
    seconds: float
    reason: str
    status: int | None = None  # HTTP status of the failed attempt; None for connection errors


def _log_wait(wait: Waited) -> None:
    path = os.environ.get("OPENHOOD_RETRY_LOG") or os.environ.get("HARNESS_RETRY_LOG")
    if not path:
        return
    line = {
        "time": time.time(),
        "attempt": wait.attempt,
        "seconds": wait.seconds,
        "reason": wait.reason,
    }
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # ölçüm kaydı ajanı düşürmemeli


def _as_llm_error(error: BaseException) -> BaseException:
    """A raw transport error becomes an LLMError, so callers catch one class."""
    if isinstance(error, LLMError) or not isinstance(error, TRANSPORT_ERRORS):
        return error
    wrapped = ConnectionFailed(
        f"Connection failed ({type(error).__name__}: {error}).", transient=True
    )
    wrapped.__cause__ = error
    return wrapped


@dataclass
class RetryingLLM:
    """Yalnız `complete` sunan istemci için yeniden deneme sarmalayıcısı."""

    inner: LLMClient
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    sleep: Sleep = asyncio.sleep
    waits: list[Waited] = field(default_factory=lambda: [])
    provider: str = ""
    observer: LimitObserver | None = None

    async def _notify(self, report: Callable[..., object], *args: object) -> None:
        """Runs a synchronous observer off the event loop; its failure never changes the result."""
        # Lock timeout/IO in an observer must not mask the model answer or the quota error.
        with suppress(Exception):
            await asyncio.to_thread(report, *args)

    async def _classify(self, error: BaseException) -> BaseException:
        """A used-up allowance becomes a `UsageLimitError` of this provider, reported once."""
        limit = limit_from_error(error)
        if limit is None:
            return error
        if not limit.provider and self.provider:
            limit = limit.for_provider(self.provider)
        if self.observer is not None and limit.provider:
            await self._notify(self.observer.limit_hit, limit.provider, limit)
        limit.__cause__ = error if error is not limit else None
        return limit

    async def _answered(self) -> None:
        if self.observer is not None and self.provider:
            await self._notify(self.observer.reply_ok, self.provider)

    async def _backoff(self, attempt: int, waited: float, error: BaseException) -> float:
        """Bekler ve toplam bekleneni döner; bekleme hakkı bittiyse hatayı yükseltir."""
        if not is_retryable(error) or attempt >= self.policy.max_attempts:
            raise _as_llm_error(error)
        hinted = self.policy.hint(error)
        if hinted is not None and hinted > self.policy.max_retry_after:
            raise error  # asked to wait longer than we ever do (quota used up): do not hammer
        seconds = self.policy.delay(attempt, error)
        if waited + seconds > self.policy.max_total_wait:
            raise _as_llm_error(error)
        status = error.status if isinstance(error, LLMError) else None
        wait = Waited(attempt, seconds, str(error)[:200], status)
        self.waits.append(wait)
        _log_wait(wait)
        await self.sleep(seconds)
        return waited + seconds

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        attempt, waited = 1, 0.0
        while True:
            try:
                reply = await self.inner.complete(history, tools)
                await self._answered()
                return reply
            except (LLMError, *TRANSPORT_ERRORS) as error:
                waited = await self._backoff(attempt, waited, await self._classify(error))
                attempt += 1

    async def aclose(self) -> None:
        """Closes the wrapped adapter's own HTTP client, if it holds one."""
        closer = getattr(self.inner, "aclose", None)
        if closer is not None:
            await closer()


@dataclass
class RetryingStreamingLLM(RetryingLLM):
    """Akış sunan istemci: ilk parça çıkana kadar oluşan geçici hatalar yeniden denenir."""

    inner: LLMClient

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        assert isinstance(self.inner, StreamingLLMClient)
        attempt, waited = 1, 0.0
        while True:
            started = False
            try:
                async with aclosing(self.inner.stream(history, tools)) as parts:
                    async for part in parts:
                        if isinstance(part, TextDelta) and part.text:
                            started = True  # düşünce parçaları sayılmaz; metin ve cevap sayılır
                        elif isinstance(part, AssistantMessage):
                            started = True
                        yield part
                await self._answered()
                return
            except (LLMError, *TRANSPORT_ERRORS) as error:
                classified = await self._classify(error)
                if started:
                    wrapped = _as_llm_error(classified)
                    if wrapped is error:
                        raise
                    raise wrapped from error
                waited = await self._backoff(attempt, waited, classified)
                attempt += 1


def with_retry(
    llm: LLMClient,
    policy: RetryPolicy | None = None,
    *,
    provider: str = "",
    observer: LimitObserver | None = None,
) -> RetryingLLM:
    """Akış yeteneği korunarak yeniden deneme eklenir."""
    policy = policy or RetryPolicy()
    if isinstance(llm, StreamingLLMClient):
        return RetryingStreamingLLM(llm, policy, provider=provider, observer=observer)
    return RetryingLLM(llm, policy, provider=provider, observer=observer)
