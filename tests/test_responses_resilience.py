"""Responses stream: transient failure classification, reasoning replay, refusals."""

import json
from typing import Any

import httpx
import pytest

from openhood.llm.base import LLMError, is_context_overflow
from openhood.llm.responses import ResponsesError, ResponsesLLM, build_request, parse_output
from openhood.messages import (
    AssistantMessage,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)

pytestmark = pytest.mark.anyio

BASE = "https://api.example.com/v1"


class Token:
    async def access_token(self) -> str:
        return "t"


def sse(*events: dict[str, Any]) -> str:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def llm_for(
    body: str = "", status: int = 200, headers: dict[str, str] | None = None
) -> ResponsesLLM:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body, headers=headers or {})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ResponsesLLM(Token(), "gpt-x", http, base_url=BASE, namespace=None)


async def failure_of(llm: ResponsesLLM) -> LLMError:
    with pytest.raises(LLMError) as caught:
        await llm.complete([UserMessage(text="x")])
    return caught.value


def failed(code: str, message: str) -> dict[str, Any]:
    return {"type": "response.failed", "response": {"error": {"code": code, "message": message}}}


COMPLETED: dict[str, Any] = {
    "type": "response.completed",
    "response": {"output": [], "usage": {"input_tokens": 1, "output_tokens": 1}},
}


# --- transient classification ---------------------------------------------------------------


async def test_failed_with_server_error_is_retryable() -> None:
    error = await failure_of(llm_for(sse(failed("server_error", "You can retry"))))
    assert error.retryable


async def test_failed_with_rate_limit_carries_the_wait_from_the_message() -> None:
    error = await failure_of(
        llm_for(sse(failed("rate_limit_exceeded", "Rate limit reached. Please try again in 1.2s")))
    )
    assert error.retryable and error.status == 429 and error.retry_after == pytest.approx(1.2)


async def test_failed_with_a_request_fault_is_not_retried_and_overflow_is_recognised() -> None:
    error = await failure_of(
        llm_for(sse(failed("context_length_exceeded", "Your input exceeds the context window")))
    )
    assert not error.retryable and is_context_overflow(error)


async def test_the_error_event_follows_the_same_rule() -> None:
    event = {"type": "error", "code": "server_error", "message": "boom"}
    assert (await failure_of(llm_for(sse(event)))).retryable
    event = {"type": "error", "code": "invalid_prompt", "message": "no"}
    assert not (await failure_of(llm_for(sse(event)))).retryable


async def test_a_stream_that_ends_before_completed_is_retryable() -> None:
    assert (await failure_of(llm_for(""))).retryable


async def test_incomplete_for_max_output_tokens_is_an_error_but_not_retryable() -> None:
    event = {
        "type": "response.incomplete",
        "response": {"incomplete_details": {"reason": "max_output_tokens"}},
    }
    assert not (await failure_of(llm_for(sse(event)))).retryable


async def test_a_malformed_event_is_retryable() -> None:
    assert (await failure_of(llm_for("data: {oops\n\n"))).retryable


async def test_a_transport_error_becomes_a_retryable_responses_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    error = await failure_of(ResponsesLLM(Token(), "gpt-x", http, base_url=BASE))
    assert isinstance(error, ResponsesError) and error.retryable


async def test_http_429_reads_retry_after_ms() -> None:
    error = await failure_of(llm_for("{}", 429, {"retry-after-ms": "500"}))
    assert error.retry_after == 0.5


# --- reasoning replay -----------------------------------------------------------------------

REASONING = {
    "type": "reasoning",
    "id": "rs_1",
    "summary": [{"type": "summary_text", "text": "thinking"}],
    "encrypted_content": "ENC",
    "status": "completed",
}
MESSAGE = {"type": "message", "content": [{"type": "output_text", "text": "hello"}]}
FUNCTION = {"type": "function_call", "call_id": "c1", "name": "read", "arguments": "{}"}
KEY = f"{BASE}|gpt-x"


def test_the_request_asks_for_encrypted_reasoning() -> None:
    assert build_request("m", [UserMessage(text="x")])["include"] == ["reasoning.encrypted_content"]


def test_reasoning_items_are_kept_in_provider_data() -> None:
    reply = parse_output([REASONING, MESSAGE, FUNCTION], replay_key=KEY)
    assert reply.reasoning == "thinking" and reply.text == "hello"
    assert reply.provider_data == {
        "replay_key": KEY,
        "items": [
            {
                "type": "reasoning",
                "summary": REASONING["summary"],
                "encrypted_content": "ENC",
            },
            {"type": "message"},
            {"type": "function_call", "call_id": "c1"},
        ],
    }


def test_reasoning_without_encrypted_content_stores_nothing() -> None:
    plain = {**REASONING}
    del plain["encrypted_content"]
    assert parse_output([plain, MESSAGE], replay_key=KEY).provider_data is None


def test_reasoning_is_written_back_in_the_same_order() -> None:
    reply = parse_output([REASONING, MESSAGE, FUNCTION], replay_key=KEY)
    history = [UserMessage(text="x"), reply, ToolResult(tool_call_id="c1", content="r")]
    items = build_request("gpt-x", history, replay_key=KEY, namespace=None)["input"]
    assert [item.get("type") or item.get("role") for item in items] == [
        "user",
        "reasoning",
        "assistant",
        "function_call",
        "function_call_output",
    ]
    assert items[1]["encrypted_content"] == "ENC" and "id" not in items[1]


def test_reasoning_from_another_model_or_endpoint_is_not_replayed() -> None:
    reply = parse_output([REASONING, FUNCTION], replay_key=KEY)
    history = [UserMessage(text="x"), reply, ToolResult(tool_call_id="c1", content="r")]
    other = build_request("other-model", history, replay_key=f"{BASE}|other-model")["input"]
    assert all(item.get("type") != "reasoning" for item in other)
    unkeyed = build_request("gpt-x", history)["input"]
    assert all(item.get("type") != "reasoning" for item in unkeyed)
    assert any(item.get("type") == "function_call" for item in unkeyed)  # calls still go back


def test_messages_without_a_record_are_converted_as_before() -> None:
    history = [
        AssistantMessage(text="t", tool_calls=(ToolCall(id="c", name="read", arguments="{}"),))
    ]
    items = build_request("m", history, replay_key=KEY, namespace=None)["input"]
    assert [item.get("type") or item.get("role") for item in items] == [
        "assistant",
        "function_call",
    ]


# --- refusal --------------------------------------------------------------------------------


async def test_a_refusal_comes_back_as_the_reply_text_not_an_empty_turn() -> None:
    done = {
        "type": "response.output_item.done",
        "item": {"type": "message", "content": [{"type": "refusal", "refusal": "I can't"}]},
    }
    deltas = {"type": "response.refusal.delta", "delta": "I can't"}
    parts = [p async for p in llm_for(sse(deltas, done, COMPLETED)).stream([UserMessage(text="x")])]
    assert parts[0] == TextDelta(text="I can't")
    final = parts[-1]
    assert isinstance(final, AssistantMessage) and final.text == "I can't"


def test_function_tools_are_not_strict() -> None:
    spec = ToolSpec(name="read", description="d", parameters={"type": "object"})
    body = build_request("m", [UserMessage(text="x")], [spec], namespace=None)
    assert body["tools"][0]["strict"] is False
