"""Çekirdek dayanıklılığı: iptal sonrası geçmiş, bağlam taşması, adım sınırı çağrısı."""

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import (
    ContextAssembled,
    Event,
    HarnessIntervened,
    PermissionRequested,
    TaskFinished,
    ToolFinished,
)
from openhood.core.history import INTERRUPTED_RESULT, close_open_calls, open_calls
from openhood.core.permissions import PermissionManager
from openhood.core.pruning import STUB_PREFIX
from openhood.llm import anthropic_messages, chat_completions, responses
from openhood.llm.base import (
    NO_TOOL_CALLS,
    ContextOverflowError,
    LLMError,
    is_context_overflow,
)
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from openhood.tools.base import Tool, ToolRegistry
from openhood.tools.write_file import WriteFile

pytestmark = pytest.mark.anyio

SPEC = ToolSpec(name="read_file", description="okur", parameters={"type": "object"})


class Nothing(BaseModel):
    pass


class Hang(Tool[Nothing]):
    """Bitmeyen bir okuma aracı: iptal bunun ortasında gelir."""

    name = "hang"
    description = "bekler"
    params_model = Nothing
    category = "read"

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def run(self, params: Nothing) -> str:
        self.started.set()
        await asyncio.Event().wait()
        return ""


def hang_call(call_id: str) -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall(id=call_id, name="hang", arguments="{}"),))


# --- (c) iptal -----------------------------------------------------------------------------------


def test_open_calls_are_found_and_closed_in_place() -> None:
    a, b = ToolCall(id="a", name="x", arguments="{}"), ToolCall(id="b", name="x", arguments="{}")
    history: list[Message] = [
        UserMessage(text="g"),
        AssistantMessage(tool_calls=(a, b)),
        ToolResult(tool_call_id="a", content="tamam"),
    ]

    assert open_calls(history) == [b]
    fixed = close_open_calls(history)
    assert [m.tool_call_id for m in fixed if isinstance(m, ToolResult)] == ["a", "b"]
    assert open_calls(fixed) == [] and close_open_calls(fixed) == fixed


async def test_cancel_during_a_tool_closes_the_call_and_the_next_turn_continues(
    tmp_path: Path,
) -> None:
    hang = Hang()
    tools = ToolRegistry([hang])
    model = ScriptedLLM([hang_call("c1"), AssistantMessage(text="devam ettik")])
    agent = Agent(model, tools, "talimat", permissions=PermissionManager(tmp_path, tools))
    events: list[Event] = []

    async def first_turn() -> None:
        async for event in agent.run("bekle"):
            events.append(event)

    task = asyncio.ensure_future(first_turn())
    await hang.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert [(e.call.id, e.result.content, e.result.is_error) for e in finished] == [
        ("c1", INTERRUPTED_RESULT, True)
    ]
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "cancelled"
    assert open_calls(agent.history) == []

    second = [e async for e in agent.run("kaldığımız yerden")]

    assert isinstance(second[-1], TaskFinished) and second[-1].reason == "done"
    seen = model.received[-1]  # sağlayıcının gördüğü: istek, sonuç, yeni mesaj
    assert isinstance(seen[-3], AssistantMessage) and seen[-3].tool_calls[0].id == "c1"
    assert isinstance(seen[-2], ToolResult) and seen[-2].content == INTERRUPTED_RESULT
    assert isinstance(seen[-1], UserMessage) and seen[-1].text == "kaldığımız yerden"


async def test_abandoned_turn_is_repaired_when_the_next_turn_starts(tmp_path: Path) -> None:
    tools = ToolRegistry([WriteFile(root=tmp_path)])
    write = ToolCall(id="w1", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    model = ScriptedLLM([AssistantMessage(tool_calls=(write,)), AssistantMessage(text="tamam")])
    agent = Agent(model, tools, "talimat", permissions=PermissionManager(tmp_path, tools))

    stream = agent.run("yaz")
    while not isinstance(await stream.asend(None), PermissionRequested):
        pass
    await stream.aclose()  # ön yüz turu bıraktı: sonuç hiç gelmedi
    assert open_calls(agent.history) == [write]

    events = [e async for e in agent.run("devam")]

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    assert open_calls(agent.history) == []


# --- (d) bağlam taşması --------------------------------------------------------------------------


class Overflowing:
    """İlk `failures` çağrıda bağlam taşması bildirir, sonra cevap verir."""

    def __init__(self, failures: int, message: str) -> None:
        self.failures = failures
        self.message = message
        self.received: list[tuple[Message, ...]] = []

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        self.received.append(tuple(history))  # type: ignore[arg-type]
        if len(self.received) <= self.failures:
            raise LLMError(self.message, status=400)
        return AssistantMessage(text="bitti")


OPENAI_MESSAGE = (
    "HTTP 400: This model's maximum context length is 131072 tokens. However, your messages "
    "resulted in 140000 tokens."
)


def test_overflow_is_recognised_across_providers_and_not_confused_with_other_400s() -> None:
    for message in (
        OPENAI_MESSAGE,
        "HTTP 400: prompt is too long: 215000 tokens > 200000 maximum",
        "HTTP 400: context_length_exceeded",
        "HTTP 400: Your input exceeds the context window of this model.",
    ):
        assert is_context_overflow(LLMError(message, status=400)), message
    assert not is_context_overflow(LLMError("HTTP 400: invalid tool schema", status=400))
    assert not is_context_overflow(LLMError("HTTP 429: maximum context length", status=429))
    assert not is_context_overflow(ValueError("prompt is too long"))


def long_history(steps: int) -> list[Message]:
    history: list[Message] = [UserMessage(text="görev")]
    for i in range(steps):
        call = ToolCall(id=f"c{i}", name="read_file", arguments=f'{{"path": "f{i}"}}')
        history += [
            AssistantMessage(tool_calls=(call,)),
            ToolResult(tool_call_id=call.id, content="y" * 2_000),
        ]
    return history


def agent_for(model: object, root: Path, anatomy: str, history: list[Message]) -> Agent:
    shape = get_preset(anatomy)
    tools = shape.tool_registry(root)
    return Agent(
        model,  # type: ignore[arg-type]
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=shape,
        root=root,
        history=history,
    )


async def test_overflow_without_pruning_ends_with_a_clear_turkish_error(tmp_path: Path) -> None:
    model = Overflowing(failures=9, message=OPENAI_MESSAGE)
    agent = agent_for(model, tmp_path, "files", [])
    events: list[Event] = []

    with pytest.raises(ContextOverflowError):
        async for event in agent.run("selam"):
            events.append(event)

    finish = events[-1]
    assert isinstance(finish, TaskFinished) and finish.reason == "error"
    assert finish.error is not None
    assert "/compact" in finish.error and "pencere" in finish.error
    assert len(model.received) == 1  # budama kapalı: yeniden denenmez


async def test_overflow_with_pruning_prunes_and_retries_once(tmp_path: Path) -> None:
    model = Overflowing(failures=1, message="HTTP 400: prompt is too long: 215000 > 200000")
    agent = agent_for(model, tmp_path, "files+context_prune", long_history(8))

    events = [event async for event in agent.run("devam")]

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    notes = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "context_prune"]
    assert [n.action for n in notes] == ["prune"] and "sığmadı" in notes[0].summary
    first, second = model.received

    def stubs(seen: tuple[Message, ...]) -> int:
        return sum(isinstance(m, ToolResult) and m.content.startswith(STUB_PREFIX) for m in seen)

    assert stubs(first) == 0 and stubs(second) == 3
    contexts = [e for e in events if isinstance(e, ContextAssembled)]
    assert [c.messages for c in contexts] == [first, second]  # kayıt gerçekte gideni söyler


async def test_overflow_after_the_one_retry_still_fails_with_the_clear_error(
    tmp_path: Path,
) -> None:
    model = Overflowing(failures=9, message=OPENAI_MESSAGE)
    agent = agent_for(model, tmp_path, "files+context_prune", long_history(8))

    with pytest.raises(ContextOverflowError):
        [event async for event in agent.run("devam")]

    assert len(model.received) == 2


# --- (e) adım sınırı çağrısı ---------------------------------------------------------------------


class Spy(ScriptedLLM):
    def __init__(self, replies: list[AssistantMessage]) -> None:
        super().__init__(replies)
        self.no_tool_calls: list[bool] = []

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        self.no_tool_calls.append(NO_TOOL_CALLS.get())
        return await super().complete(history, tools)  # type: ignore[arg-type]


async def test_step_limit_call_keeps_the_tool_specs_and_asks_for_no_tool_calls(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    model = Spy([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="rapor")])
    agent = agent_for(model, tmp_path, "files", [])
    agent._max_steps = 1  # pyright: ignore[reportPrivateUsage]

    events = [event async for event in agent.run("oku")]

    assert model.no_tool_calls == [False, True]
    assert [s.name for s in model.offered_tools[-1]] == [s.name for s in model.offered_tools[0]]
    assert NO_TOOL_CALLS.get() is False  # çağrıdan sonra sıfırlanır
    last = [e for e in events if isinstance(e, ContextAssembled)][-1]
    assert last.tools == model.offered_tools[-1]  # kayıt gideni söyler


def test_adapters_add_tool_choice_none_only_while_the_flag_is_set() -> None:
    history: list[Message] = [SystemMessage(text="t"), UserMessage(text="g")]
    builders = {
        "chat": lambda: chat_completions.build_request("m", history, [SPEC]),
        "anthropic": lambda: anthropic_messages.build_request("m", history, [SPEC]),
        "responses": lambda: responses.build_request("m", history, [SPEC]),
    }
    expected = {"chat": "none", "anthropic": {"type": "none"}, "responses": "none"}
    for name, build in builders.items():
        assert "tool_choice" not in build(), name
        token = NO_TOOL_CALLS.set(True)
        try:
            assert build()["tool_choice"] == expected[name], name
        finally:
            NO_TOOL_CALLS.reset(token)
