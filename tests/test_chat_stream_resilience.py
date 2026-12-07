"""Chat Completions stream: finish signal, in-stream errors, parallel tool calls, empty replies."""

import json
from typing import Any

import httpx
import pytest

from openhood.llm.base import ReplyCutOff
from openhood.llm.chat_completions import (
    ChatCompletionsError,
    StreamingChatCompletionsLLM,
    build_request,
)
from openhood.messages import AssistantMessage, ToolCall, ToolResult, UserMessage

pytestmark = pytest.mark.anyio

URL = "https://api.example.com/v1"


def sse(*chunks: dict[str, Any] | str, done: bool = True) -> str:
    body = "".join(f"data: {c if isinstance(c, str) else json.dumps(c)}\n\n" for c in chunks)
    return body + ("data: [DONE]\n\n" if done else "")


def delta(**fields: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": fields}]}


def finish(reason: str) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}


def call(index: int | None, call_id: str | None, name: str | None, args: str) -> dict[str, Any]:
    raw: dict[str, Any] = {"function": {"arguments": args}}
    if name is not None:
        raw["function"]["name"] = name
    if index is not None:
        raw["index"] = index
    if call_id is not None:
        raw["id"] = call_id
    return delta(tool_calls=[raw])


async def reply_of(body: str) -> AssistantMessage:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        return await StreamingChatCompletionsLLM(URL, "m", http).complete([UserMessage(text="x")])


# --- finish signal --------------------------------------------------------------------------


async def test_a_stream_that_closes_without_finish_reason_is_transient() -> None:
    body = sse(call(0, "a", "write", '{"path":"a","content":"hel'), done=False)
    with pytest.raises(ChatCompletionsError, match="finish_reason") as caught:
        await reply_of(body)
    assert caught.value.retryable


@pytest.mark.parametrize("reason", ["length", "content_filter"])
async def test_a_cut_reply_is_an_error_and_partial_tool_arguments_never_come_back(
    reason: str,
) -> None:
    body = sse(call(0, "a", "write", '{"path":"a","content":"hel'), finish(reason))
    with pytest.raises(ReplyCutOff, match=reason) as caught:
        await reply_of(body)
    assert not caught.value.retryable


async def test_provider_side_resource_exhaustion_is_transient() -> None:
    with pytest.raises(ChatCompletionsError) as caught:
        await reply_of(sse(delta(content="x"), finish("insufficient_system_resource")))
    assert caught.value.retryable


@pytest.mark.parametrize("reason", ["stop", "tool_calls"])
async def test_a_clean_finish_returns_the_reply(reason: str) -> None:
    reply = await reply_of(sse(delta(content="tamam"), finish(reason)))
    assert reply.text == "tamam"


async def test_a_malformed_chunk_is_a_transient_error() -> None:
    with pytest.raises(ChatCompletionsError, match="malformed") as caught:
        await reply_of(sse(delta(content="x"), "{not json"))
    assert caught.value.retryable


async def test_a_stream_with_only_done_is_transient() -> None:
    with pytest.raises(ChatCompletionsError, match="cevap gelmeden") as caught:
        await reply_of("data: [DONE]\n\n")
    assert caught.value.retryable


# --- error chunks ---------------------------------------------------------------------------


async def test_an_overloaded_error_chunk_is_transient() -> None:
    chunk = {"error": {"message": "Overloaded", "type": "overloaded_error", "code": 529}}
    with pytest.raises(ChatCompletionsError) as caught:
        await reply_of(sse(chunk))
    assert caught.value.retryable and caught.value.status == 529


async def test_an_error_chunk_with_a_wait_hint_carries_it() -> None:
    chunk = {"error": {"message": "Rate limit. Please try again in 1.5s", "type": "rate_limit"}}
    with pytest.raises(ChatCompletionsError) as caught:
        await reply_of(sse(chunk))
    assert caught.value.retryable and caught.value.retry_after == 1.5


async def test_an_invalid_request_error_chunk_is_permanent() -> None:
    chunk = {"error": {"message": "bad", "type": "invalid_request_error"}}
    with pytest.raises(ChatCompletionsError) as caught:
        await reply_of(sse(chunk))
    assert not caught.value.retryable


# --- parallel tool calls --------------------------------------------------------------------


async def test_one_index_reused_for_two_calls_with_different_ids_makes_two_calls() -> None:
    body = sse(
        call(0, "a", "read", '{"p":1}'),
        call(0, "b", "read", '{"p":2}'),
        finish("tool_calls"),
    )
    reply = await reply_of(body)
    assert reply.tool_calls == (
        ToolCall(id="a", name="read", arguments='{"p":1}'),
        ToolCall(id="b", name="read", arguments='{"p":2}'),
    )


async def test_a_name_resent_in_every_piece_is_not_doubled() -> None:
    body = sse(
        call(0, "a", "read", '{"p"'),
        call(0, None, "read", ":1}"),
        finish("tool_calls"),
    )
    (only,) = (await reply_of(body)).tool_calls
    assert (only.name, only.arguments) == ("read", '{"p":1}')


async def test_a_name_split_over_pieces_is_still_joined() -> None:
    body = sse(
        call(0, "a", "read_", ""),
        call(0, None, "file", '{"p":1}'),
        finish("tool_calls"),
    )
    (only,) = (await reply_of(body)).tool_calls
    assert only.name == "read_file"


async def test_pieces_without_index_are_tied_by_id_or_continue_the_last_call() -> None:
    body = sse(
        call(None, "a", "read", '{"p"'),
        call(None, "b", "grep", '{"q"'),
        call(None, "a", None, ":1}"),
        call(None, None, None, ":2}"),
        finish("tool_calls"),
    )
    reply = await reply_of(body)
    assert [(c.id, c.name, c.arguments) for c in reply.tool_calls] == [
        ("a", "read", '{"p":1}'),
        ("b", "grep", '{"q":2}'),
    ]


# --- empty assistant message ----------------------------------------------------------------


def test_an_assistant_turn_with_no_text_and_no_calls_is_not_sent() -> None:
    history = [UserMessage(text="a"), AssistantMessage(), UserMessage(text="b")]
    messages = build_request("m", history)["messages"]
    assert [m["role"] for m in messages] == ["user", "user"]


def test_an_assistant_turn_with_only_tool_calls_is_still_sent() -> None:
    history = [
        UserMessage(text="a"),
        AssistantMessage(tool_calls=(ToolCall(id="c", name="read", arguments="{}"),)),
        ToolResult(tool_call_id="c", content="r"),
    ]
    messages = build_request("m", history)["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool"]


# --- thinking-unsupported memory ------------------------------------------------------------


async def test_thinking_unsupported_is_remembered_across_requests() -> None:
    error = json.dumps({"error": {"message": "model does not support thinking"}})
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, text=error)
        return httpx.Response(200, text=sse(delta(content="ok"), finish("stop")))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        llm = StreamingChatCompletionsLLM(URL, "m", http, effort="high")
        await llm.complete([UserMessage(text="1")])
        await llm.complete([UserMessage(text="2")])
    assert [("reasoning_effort" in body) for body in seen] == [True, False, False]


async def test_deepseek_reasoning_content_400_is_not_mistaken_for_no_thinking() -> None:
    error = json.dumps(
        {"error": {"message": "The `reasoning_content` in the thinking mode must be passed back"}}
    )
    seen: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(400, text=error)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        llm = StreamingChatCompletionsLLM(URL, "m", http, effort="high")
        with pytest.raises(ChatCompletionsError, match="passed back"):
            await llm.complete([UserMessage(text="x")])
    assert len(seen) == 1  # no silent second request without effort
