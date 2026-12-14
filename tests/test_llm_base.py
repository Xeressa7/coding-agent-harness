"""Shared model-layer rules: wait hints, retry limits, overflow wording, default effort."""

import math
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime

import httpx
import pytest

from openhood.llm.anthropic_messages import AnthropicLLM
from openhood.llm.base import (
    LLMError,
    default_effort,
    is_context_overflow,
    retry_after_from_headers,
    retry_after_from_text,
    retry_after_seconds,
)
from openhood.llm.opencode import GO_URL, CatalogModel, OpenCodeLLM
from openhood.llm.providers import PROVIDERS, _adapter  # pyright: ignore[reportPrivateUsage]
from openhood.llm.retry import ConnectionFailed, RetryingStreamingLLM, RetryPolicy
from openhood.messages import AssistantMessage, Message, TextDelta, ToolSpec

pytestmark = pytest.mark.anyio


# --- Retry-After ----------------------------------------------------------------------------


def test_retry_after_reads_numbers_and_http_dates() -> None:
    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    assert retry_after_seconds("7") == 7 and retry_after_seconds("1.5") == 1.5
    assert retry_after_seconds("Mon, 07 Dec 2026 12:00:30 GMT", now) == 30
    assert retry_after_seconds("Mon, 07 Dec 2026 11:00:00 GMT", now) == 0  # already past
    assert retry_after_seconds("-5") == 0


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "", "soon", None])
def test_retry_after_rejects_what_cannot_be_waited_on(value: str | None) -> None:
    assert retry_after_seconds(value) is None


def test_millisecond_header_wins_and_bad_values_fall_back() -> None:
    assert retry_after_from_headers({"retry-after-ms": "1500", "retry-after": "9"}) == 1.5
    assert retry_after_from_headers({"retry-after-ms": "nan", "retry-after": "9"}) == 9
    assert retry_after_from_headers({}) is None


def test_wait_hint_inside_an_error_message() -> None:
    assert retry_after_from_text("Please try again in 1.2s.") == pytest.approx(1.2)
    assert retry_after_from_text("try again in 140ms") == pytest.approx(0.14)
    assert retry_after_from_text("try again in 1m30s") == 90
    assert retry_after_from_text("nothing here") is None


def test_a_non_finite_hint_on_the_error_itself_is_dropped() -> None:
    assert LLMError("x", status=429, retry_after=math.nan).retry_after is None
    assert LLMError("x", status=429, retry_after=math.inf).retry_after is None


# --- retry policy ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [520, 521, 522, 523, 524])
def test_cloudflare_origin_errors_are_retryable(status: int) -> None:
    assert LLMError("x", status=status).retryable


def test_jitter_only_adds_to_the_wait_and_stays_under_the_cap() -> None:
    policy = RetryPolicy(jitter=0.5, rand=lambda: 1.0)
    assert policy.delay(1, LLMError("x", status=503)) == 3.0  # 2 s + 50%
    assert policy.delay(10, LLMError("x", status=503)) == 60.0  # capped
    hinted = LLMError("x", status=429, retry_after=10)
    assert policy.delay(1, hinted) == 15.0 and policy.delay(1, hinted) >= 10


class Failing:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        raise self.error

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | AssistantMessage, None]:
        self.calls += 1
        raise self.error
        yield  # pragma: no cover


async def no_sleep(seconds: float) -> None:
    pass


async def test_a_wait_longer_than_the_cap_fails_at_once() -> None:
    quota = LLMError("HTTP 429: quota used up", status=429, retry_after=3600)
    inner = Failing(quota)
    llm = RetryingStreamingLLM(inner, RetryPolicy(), no_sleep)  # type: ignore[arg-type]
    with pytest.raises(LLMError, match="quota"):
        _ = [part async for part in llm.stream([])]
    assert inner.calls == 1 and llm.waits == []


async def test_exhausted_connection_retries_raise_an_llm_error() -> None:
    inner = Failing(httpx.ConnectError("refused"))
    llm = RetryingStreamingLLM(inner, RetryPolicy(max_attempts=3, jitter=0), no_sleep)  # type: ignore[arg-type]
    with pytest.raises(ConnectionFailed) as caught:
        _ = [part async for part in llm.stream([])]
    assert isinstance(caught.value, LLMError) and caught.value.retryable
    assert isinstance(caught.value.__cause__, httpx.ConnectError)
    assert inner.calls == 3


# --- context overflow wording ---------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Prompt exceeds max length",
        "input token count exceeds the maximum number of tokens allowed",
        "Your request exceeded model token limit: 262144",
        "Input length (130000) exceeds context window of 128000",
        "input length and `max_tokens` exceed context limit: 188240 + 64000 > 200000",
        "prompt is too long: 250000 tokens > 200000 maximum",
    ],
)
def test_overflow_wording_of_other_providers_is_recognised(message: str) -> None:
    assert is_context_overflow(LLMError(f"HTTP 400: {message}", status=400))


def test_unrelated_400_is_not_an_overflow() -> None:
    assert not is_context_overflow(LLMError("HTTP 400: tool schema invalid", status=400))
    assert not is_context_overflow(LLMError("The prompt exceeds max length", status=500))


# --- default effort -------------------------------------------------------------------------


def test_flash_default_applies_to_known_provider_pairs_only() -> None:
    levels = ("low", "high", "max")
    assert default_effort("deepseek-flash", levels, provider="deepseek") == "high"
    assert default_effort("deepseek-v4.1-flash", levels, provider="opencode-go") == "high"
    assert default_effort("deepseek-v4.1-flash", levels, provider="opencode") == "high"
    # Other providers keep what the provider declares.
    assert default_effort("google/gemini-2.5-flash", levels, provider="openrouter") is None
    assert default_effort("glm-4.7-flash", levels, "medium", provider="ollama") == "medium"
    assert default_effort("deepseek-flash", levels) is None  # provider unknown
    assert default_effort("deepseek-pro", levels, provider="deepseek") is None


def test_the_provider_table_applies_it_by_provider_name() -> None:
    openrouter = _adapter(
        PROVIDERS["openrouter"],
        "google/gemini-2.5-flash",
        None,
        httpx.AsyncClient(),
        {"OPENROUTER_API_KEY": "k"},
    )
    deepseek = _adapter(
        PROVIDERS["deepseek"],
        "deepseek-flash",
        None,
        httpx.AsyncClient(),
        {"DEEPSEEK_API_KEY": "k"},
    )
    assert openrouter._effort is None  # type: ignore[attr-defined]  # pyright: ignore
    assert deepseek._effort == "high"  # type: ignore[attr-defined]  # pyright: ignore


# --- SDK retries off and client ownership ---------------------------------------------------


def test_the_anthropic_client_does_not_retry_on_its_own() -> None:
    adapter = _adapter(
        PROVIDERS["anthropic"],
        "claude-opus-5-5",
        None,
        httpx.AsyncClient(),
        {"ANTHROPIC_API_KEY": "k"},
    )
    assert isinstance(adapter, AnthropicLLM) and adapter.client.max_retries == 0


async def test_the_opencode_messages_route_has_no_sdk_retries_and_closes_its_client() -> None:
    async def catalog() -> dict[str, CatalogModel]:
        return {"claude-x": CatalogModel(name="x", route="messages")}

    llm = OpenCodeLLM(GO_URL, "claude-x", "key", httpx.AsyncClient(), catalog=catalog)
    adapter = await llm.resolve()
    assert isinstance(adapter, AnthropicLLM) and adapter.client.max_retries == 0
    await llm.aclose()
    assert adapter.client.is_closed()
