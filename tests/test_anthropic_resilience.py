"""Anthropic adapter: prompt caching, transient failure classification, mandatory finish signal."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from anthropic import AsyncAnthropic

from openhood.llm.anthropic_messages import AnthropicError, AnthropicLLM, build_request
from openhood.llm.base import ReplyCutOff
from openhood.llm.retry import RetryPolicy, with_retry
from openhood.messages import (
    AssistantMessage,
    SystemMessage,
    ToolCall,
    ToolResult,
    UserMessage,
)

pytestmark = pytest.mark.anyio


def sse(*events: dict[str, Any]) -> str:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


START: dict[str, Any] = {
    "type": "message_start",
    "message": {
        "id": "m",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 1},
    },
}


def text_block(text: str) -> list[dict[str, Any]]:
    return [
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 0},
    ]


def end(reason: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]


def llm_for(handler: Callable[[httpx2.Request], httpx2.Response]) -> AnthropicLLM:
    client = AsyncAnthropic(
        api_key="k",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicLLM(client, "claude-opus-5-5")


def stream_response(
    *events: dict[str, Any], headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(
        200,
        text=sse(*events),
        headers={"content-type": "text/event-stream", **(headers or {})},
    )


async def ask(llm: AnthropicLLM) -> AssistantMessage:
    return await llm.complete([UserMessage(text="hi")])


# --- prompt caching -------------------------------------------------------------------------


def test_direct_api_requests_use_automatic_caching() -> None:
    request = build_request("claude-opus-5-5", [SystemMessage(text="s"), UserMessage(text="u")])
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["system"] == "s"  # the system block itself stays plain


def test_proxied_requests_get_explicit_breakpoints_instead() -> None:
    history = [
        SystemMessage(text="sys"),
        UserMessage(text="hi"),
        AssistantMessage(tool_calls=(ToolCall(id="c1", name="read", arguments="{}"),)),
        ToolResult(tool_call_id="c1", content="a"),
        ToolResult(tool_call_id="c1", content="b"),
    ]
    request = build_request("claude-sonnet-5-5", history, fallbacks=False)
    assert "cache_control" not in request
    assert request["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}
    ]
    last = request["messages"][-1]["content"]
    assert "cache_control" not in last[0] and last[-1]["cache_control"] == {"type": "ephemeral"}


def test_explicit_breakpoint_on_a_plain_text_user_message() -> None:
    request = build_request("claude-sonnet-5-5", [UserMessage(text="hi")], fallbacks=False)
    assert request["messages"][-1]["content"] == [
        {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}
    ]
    assert "system" not in request


async def test_the_request_on_the_wire_carries_cache_control() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return stream_response(START, *text_block("ok"), *end("end_turn"))

    assert (await ask(llm_for(handler))).text == "ok"
    assert seen[0]["cache_control"] == {"type": "ephemeral"}


# --- transient classification ---------------------------------------------------------------


async def test_a_connection_failure_is_a_transient_anthropic_error() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(refuse))
    assert caught.value.transient and caught.value.retryable


async def test_a_transport_error_in_the_middle_of_the_stream_is_transient() -> None:
    class Dies(httpx2.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            yield sse(START).encode()
            raise httpx2.RemoteProtocolError("peer closed")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Dies())

    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(handler))
    assert caught.value.transient


async def test_an_empty_200_body_is_transient() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="", headers={"content-type": "text/event-stream"})

    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(handler))
    assert caught.value.transient


async def test_overloaded_error_event_inside_a_200_stream_is_retryable_with_its_hint() -> None:
    error = {
        "type": "error",
        "error": {"type": "overloaded_error", "message": "Overloaded, try again in 2s"},
    }
    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(lambda r: stream_response(START, error)))
    assert caught.value.retryable and caught.value.status == 529
    assert caught.value.retry_after == 2.0


async def test_an_invalid_request_event_inside_a_stream_is_not_retried() -> None:
    error = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}
    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(lambda r: stream_response(START, error)))
    assert not caught.value.retryable


async def test_http_529_reads_retry_after_ms_and_server_errors_are_transient() -> None:
    def overloaded(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            529,
            json={"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
            headers={"retry-after-ms": "1500"},
        )

    with pytest.raises(AnthropicError) as caught:
        await ask(llm_for(overloaded))
    assert caught.value.retryable and caught.value.retry_after == 1.5

    def bad(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
        )

    with pytest.raises(AnthropicError) as rejected:
        await ask(llm_for(bad))
    assert not rejected.value.retryable and rejected.value.status == 400


async def test_the_retry_layer_recovers_from_an_overloaded_stream_without_sdk_retries() -> None:
    calls = [0]

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls[0] += 1
        if calls[0] == 1:
            return httpx2.Response(529, json={"type": "error", "error": {"message": "Overloaded"}})
        return stream_response(START, *text_block("ok"), *end("end_turn"))

    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    llm = with_retry(llm_for(handler), RetryPolicy(jitter=0))
    llm.sleep = sleep
    assert (await llm.complete([UserMessage(text="hi")])).text == "ok"
    assert calls[0] == 2 and waits == [2.0]  # one request per attempt: the SDK does not retry


# --- finish signal --------------------------------------------------------------------------


async def test_a_stream_without_message_stop_is_a_transient_error() -> None:
    cut = [START, *text_block("half")]
    with pytest.raises(AnthropicError, match="message_stop") as caught:
        await ask(llm_for(lambda r: stream_response(*cut)))
    assert caught.value.transient


async def test_max_tokens_is_an_error_even_without_tool_calls() -> None:
    with pytest.raises(ReplyCutOff, match="max_tokens") as caught:
        await ask(
            llm_for(lambda r: stream_response(START, *text_block("half"), *end("max_tokens")))
        )
    assert not caught.value.retryable


async def test_context_window_stop_is_an_error() -> None:
    reply = stream_response(START, *text_block("half"), *end("model_context_window_exceeded"))
    with pytest.raises(ReplyCutOff, match="context_window") as caught:
        await ask(llm_for(lambda r: reply))
    assert not caught.value.retryable


async def test_a_clean_end_turn_still_returns_the_reply() -> None:
    reply = await ask(
        llm_for(lambda r: stream_response(START, *text_block("ok"), *end("end_turn")))
    )
    assert reply.text == "ok"


# --- client ownership -----------------------------------------------------------------------


async def test_aclose_closes_the_sdk_client() -> None:
    llm = llm_for(lambda r: stream_response(START, *end("end_turn")))
    await llm.aclose()
    assert llm.client.is_closed()
