"""Summarizing compaction: cache-friendly summary call, rebuilt history, triggers, resume."""

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.core.agent import Agent
from openhood.core.anatomy import DEFAULT_PRESET, get_preset
from openhood.core.compaction import (
    CONTINUE_NOTE,
    SUMMARY_HEADER,
    SUMMARY_INSTRUCTION,
    CompactionFailed,
    compact,
    context_tokens,
    rebuild,
    recent_user_messages,
    summary_instruction,
)
from openhood.core.events import (
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    TaskFinished,
    TaskStarted,
)
from openhood.core.history import STEP_LIMIT_NOTE
from openhood.core.permissions import PermissionManager
from openhood.core.pruning import STUB_PREFIX
from openhood.core.session_log import SessionLogger, history_from_events, read_session
from openhood.llm.base import NO_TOOL_CALLS, ContextOverflowError, LLMError
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from openhood.tools.base import ToolRegistry
from openhood.tools.read_file import ReadFile

pytestmark = pytest.mark.anyio

SPEC = ToolSpec(name="read_file", description="reads", parameters={"type": "object"})


def conversation(steps: int = 3, size: int = 200) -> list[Message]:
    history: list[Message] = [SystemMessage(text="system"), UserMessage(text="fix the parser")]
    for i in range(steps):
        call = ToolCall(id=f"c{i}", name="read_file", arguments=f'{{"path": "f{i}.py"}}')
        history += [
            AssistantMessage(
                tool_calls=(call,),
                reasoning="thinking",
                provider_data={"signature": "x"},
                usage=TokenUsage(input_tokens=1000 * (i + 1)),
            ),
            ToolResult(tool_call_id=call.id, content="y" * size),
        ]
    return history


def summary(text: str = "## User goal and open requests\n- fix the parser") -> AssistantMessage:
    return AssistantMessage(text=text)


# --- the summary call ---------------------------------------------------------------------------


async def test_summary_call_is_the_whole_history_plus_one_instruction_and_same_tools() -> None:
    model = ScriptedLLM([summary()])
    history = conversation()

    done = await compact(model, history, (SPEC,))

    (sent,) = model.received
    assert sent[:-1] == tuple(history)  # byte-identical prefix: provider prompt cache stays valid
    last = sent[-1]
    assert isinstance(last, UserMessage) and last.text == SUMMARY_INSTRUCTION
    assert model.offered_tools == [(SPEC,)]  # same schemas, not dropped
    assert done.summary.startswith("## User goal")


async def test_summary_call_asks_adapters_not_to_call_tools() -> None:
    seen: list[bool] = []

    class Spy(ScriptedLLM):
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            seen.append(NO_TOOL_CALLS.get())
            return await super().complete(history, tools)

    await compact(Spy([summary()]), conversation(), (SPEC,))

    assert seen == [True] and NO_TOOL_CALLS.get() is False


async def test_focus_is_appended_to_the_instruction() -> None:
    model = ScriptedLLM([summary()])

    await compact(model, conversation(), (SPEC,), focus="  the failing test in test_parser.py ")

    last = model.received[0][-1]
    assert isinstance(last, UserMessage)
    assert last.text == summary_instruction("the failing test in test_parser.py")
    assert last.text.startswith(SUMMARY_INSTRUCTION)
    assert "Focus for this summary: the failing test in test_parser.py" in last.text


def test_instruction_covers_the_required_sections() -> None:
    for heading in (
        "User goal and open requests",
        "Changes made",
        "Findings and decisions",
        "Errors and fixes",
        "Remaining work and next step",
        "User rules for this session",
    ):
        assert f"## {heading}" in SUMMARY_INSTRUCTION


async def test_tool_calls_in_the_reply_are_ignored_and_an_empty_summary_fails() -> None:
    call = ToolCall(id="z", name="read_file", arguments="{}")
    text_and_call = AssistantMessage(text="the summary", tool_calls=(call,))
    done = await compact(ScriptedLLM([text_and_call]), conversation(), (SPEC,))
    assert done.summary == "the summary"

    with pytest.raises(CompactionFailed):
        await compact(ScriptedLLM([AssistantMessage(tool_calls=(call,))]), conversation(), (SPEC,))


async def test_provider_error_becomes_compaction_failed() -> None:
    class Down:
        async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
            raise LLMError("HTTP 503: overloaded", status=503)

    with pytest.raises(CompactionFailed, match="overloaded"):
        await compact(Down(), conversation(), (SPEC,))  # type: ignore[arg-type]


async def test_overflowing_summary_call_is_retried_once_with_old_results_stubbed() -> None:
    received: list[tuple[Message, ...]] = []

    class Tight:
        async def complete(
            self, history: Sequence[Message], tools: object = ()
        ) -> AssistantMessage:
            received.append(tuple(history))
            if len(received) == 1:
                raise LLMError("HTTP 400: prompt is too long: 215000 > 200000", status=400)
            return summary()

    done = await compact(Tight(), conversation(steps=4, size=2_000), (SPEC,))  # type: ignore[arg-type]

    first, second = received

    def stubs(seen: tuple[Message, ...]) -> int:
        return sum(isinstance(m, ToolResult) and m.content.startswith(STUB_PREFIX) for m in seen)

    assert stubs(first) == 0 and stubs(second) == 3
    assert done.summary


# --- the new history ----------------------------------------------------------------------------


def test_rebuilt_history_is_system_summary_and_recent_user_messages_only() -> None:
    history = conversation()
    history.insert(4, UserMessage(text="also keep the old API"))

    new = rebuild(history, "SUMMARY", keep_tokens=20_000)

    assert new[0] == SystemMessage(text="system")
    assert isinstance(new[1], UserMessage)
    assert new[1].text == f"{SUMMARY_HEADER}\n\nSUMMARY"
    assert [m.text for m in new[2:-1] if isinstance(m, UserMessage)] == [
        "fix the parser",
        "also keep the old API",
    ]
    assert new[-1] == UserMessage(text=CONTINUE_NOTE)  # the last thing the model reads
    assert not any(isinstance(m, (AssistantMessage, ToolResult)) for m in new)  # no half pairs


def test_user_message_budget_keeps_the_newest_and_truncates_a_single_oversized_one() -> None:
    old = UserMessage(text="a" * 400)
    new = UserMessage(text="b" * 300)
    kept = recent_user_messages([old, new], keep_tokens=100)  # ~350 chars
    assert kept == [new]  # the older one does not fit

    huge = UserMessage(text="c" * 5_000)
    (only,) = recent_user_messages([old, huge], keep_tokens=100)
    # Bütçe aşılırsa mesajın SONU tutulur: istek genelde oradadır.
    assert only.text.endswith("c" * 350) and "truncated" in only.text and len(only.text) < 600


def test_earlier_summaries_and_harness_notes_are_not_carried_over() -> None:
    history: list[Message] = [
        SystemMessage(text="system"),
        UserMessage(text=f"{SUMMARY_HEADER}\n\nold summary"),
        UserMessage(text="[harness] Bitirmeden önce kontrol:\n- x"),
        UserMessage(text=STEP_LIMIT_NOTE),
        UserMessage(text="the real request"),
    ]

    kept = recent_user_messages(history, 20_000)

    assert [m.text for m in kept] == ["the real request"]


def test_context_tokens_uses_provider_count_plus_what_came_after() -> None:
    history = conversation(steps=2)
    last = history[-2]
    assert isinstance(last, AssistantMessage) and last.usage is not None
    assert last.usage.input_tokens == 2000

    tokens = context_tokens(history)

    assert 2000 < tokens < 2100  # 2000 counted + the reply and its 200-char result
    assert context_tokens(history[:2]) < 50  # no usage: pure estimate


# --- the agent ----------------------------------------------------------------------------------


def make_agent(
    model: object,
    root: Path,
    *,
    window: int | None = None,
    anatomy: str = "files+compaction",
    history: Sequence[Message] = (),
) -> Agent:
    shape = get_preset(anatomy)
    tools = shape.tool_registry(root)
    return Agent(
        model,  # type: ignore[arg-type]
        tools,
        "system",
        permissions=PermissionManager(root, tools),
        anatomy=shape,
        root=root,
        history=history,
        context_window=window,
    )


class Blocking:
    """A model that never answers: the turn stays in progress until cancelled."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        self.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@asynccontextmanager
async def turn_in_progress(agent: Agent, model: Blocking) -> AsyncGenerator[None]:
    async def turn() -> None:
        async for _ in agent.run("question"):
            pass

    task = asyncio.ensure_future(turn())
    await model.entered.wait()
    try:
        yield
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def read_reply(call_id: str, input_tokens: int) -> AssistantMessage:
    call = ToolCall(id=call_id, name="read_file", arguments='{"path": "a.txt"}')
    return AssistantMessage(tool_calls=(call,), usage=TokenUsage(input_tokens=input_tokens))


async def test_auto_compaction_runs_over_85_percent_of_the_window(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    model = ScriptedLLM(
        [
            read_reply("c1", input_tokens=90_000),  # 90% of the window
            summary("the summary"),  # asked before the 2nd model call
            AssistantMessage(text="done"),
        ]
    )
    agent = make_agent(model, tmp_path, window=100_000)

    events = [event async for event in agent.run("read a.txt")]

    compacted = [e for e in events if isinstance(e, ContextCompacted)]
    assert len(compacted) == 1 and compacted[0].trigger == "auto" and compacted[0].step == 2
    assert compacted[0].summary == "the summary" and compacted[0].tokens_before > 850
    first, asked, final = model.received
    assert asked[: len(first)] == first  # the summary request extends the previous request
    assert [type(m) for m in asked[len(first) :]] == [AssistantMessage, ToolResult, UserMessage]
    assert asked[-1].text.startswith("[harness · compaction request]")  # type: ignore[union-attr]
    assert [type(m) for m in final] == [SystemMessage, UserMessage, UserMessage, UserMessage]
    assert final[1].text.endswith("\nthe summary")  # type: ignore[union-attr]
    assert final[2].text == "read a.txt"  # type: ignore[union-attr]
    last_context = [e for e in events if isinstance(e, ContextAssembled)][-1]
    assert last_context.messages == final  # the log says what the model really got
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_no_automatic_trigger_below_the_threshold_without_window_or_layer(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")

    def replies() -> list[AssistantMessage]:
        return [read_reply("c1", 900), AssistantMessage(text="done")]

    cases = ((200_000, "files+compaction"), (None, "files+compaction"), (1_000, "files"))
    for window, anatomy in cases:
        model = ScriptedLLM(replies())
        agent = make_agent(model, tmp_path, window=window, anatomy=anatomy)
        events = [event async for event in agent.run("read a.txt")]
        assert not any(isinstance(e, ContextCompacted) for e in events), (window, anatomy)
        assert len(model.received) == 2


async def test_window_comes_from_the_loader_once_and_only_for_a_big_context(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    asked: list[int] = []

    async def loader() -> int | None:
        asked.append(1)
        return 1_000

    shape = get_preset("files+compaction")
    tools = shape.tool_registry(tmp_path)

    def agent_with(model: ScriptedLLM, history: Sequence[Message] = ()) -> Agent:
        return Agent(
            model,
            tools,
            "system",
            permissions=PermissionManager(tmp_path, tools),
            anatomy=shape,
            root=tmp_path,
            window_loader=loader,
            history=history,
        )

    small = agent_with(ScriptedLLM([AssistantMessage(text="hi")]))
    _ = [event async for event in small.run("hello")]
    assert asked == []  # tiny context: the (possibly networked) loader is not asked

    big = [UserMessage(text="x" * 60_000)]
    model = ScriptedLLM([summary("S"), AssistantMessage(text="done")])
    agent = agent_with(model, big)
    events = [event async for event in agent.run("continue")]
    assert asked == [1]
    assert [e.trigger for e in events if isinstance(e, ContextCompacted)] == ["auto"]


async def test_failed_auto_compaction_is_noted_once_and_the_turn_goes_on(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")

    class SummaryFails(ScriptedLLM):
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            if NO_TOOL_CALLS.get():
                raise LLMError("HTTP 503: down", status=503)
            return await super().complete(history, tools)

    replies = [read_reply("c1", 90_000), read_reply("c2", 95_000), AssistantMessage(text="ok")]
    model = SummaryFails(replies)
    agent = make_agent(model, tmp_path, window=100_000)

    events = [event async for event in agent.run("read a.txt")]

    notes = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "compaction"]
    assert [n.action for n in notes] == ["start", "skip"] and "down" in notes[1].summary
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


class Overflowing:
    """Rejects a model call whose tool results are still long (a summary or a prune fixes it)."""

    def __init__(self, summary_text: str | None) -> None:
        self.summary_text = summary_text
        self.received: list[tuple[Message, ...]] = []

    async def complete(self, history: Sequence[Message], tools: object = ()) -> AssistantMessage:
        self.received.append(tuple(history))
        if NO_TOOL_CALLS.get():
            if self.summary_text is None:
                raise LLMError("HTTP 503: down", status=503)
            return AssistantMessage(text=self.summary_text)
        if sum(len(m.content) for m in history if isinstance(m, ToolResult)) > 11_000:
            raise LLMError("HTTP 400: prompt is too long: 215000 > 200000", status=400)
        return AssistantMessage(text="done")


def long_history(steps: int) -> list[Message]:
    return conversation(steps=steps, size=2_000)[1:]  # without the system message


async def test_overflow_compacts_first_and_retries(tmp_path: Path) -> None:
    model = Overflowing("S")
    agent = make_agent(
        model, tmp_path, anatomy="files+compaction+context_prune", history=long_history(8)
    )

    events = [event async for event in agent.run("go on")]

    compacted = [e for e in events if isinstance(e, ContextCompacted)]
    assert [c.trigger for c in compacted] == ["overflow"]
    assert not any(isinstance(e, HarnessIntervened) and e.layer == "context_prune" for e in events)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_overflow_falls_back_to_pruning_when_the_summary_fails(tmp_path: Path) -> None:
    model = Overflowing(None)
    agent = make_agent(
        model, tmp_path, anatomy="files+compaction+context_prune", history=long_history(8)
    )

    events = [event async for event in agent.run("go on")]

    layers = [e.layer for e in events if isinstance(e, HarnessIntervened)]
    assert layers.count("compaction") == 2 and layers.count("context_prune") == 1  # start, skip
    assert not any(isinstance(e, ContextCompacted) for e in events)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_overflow_without_the_layer_keeps_the_old_behaviour(tmp_path: Path) -> None:
    model = Overflowing("S")
    agent = make_agent(model, tmp_path, anatomy="files+context_prune", history=long_history(8))

    events = [event async for event in agent.run("go on")]

    assert not any(isinstance(e, ContextCompacted) for e in events)
    assert any(isinstance(e, HarnessIntervened) and e.layer == "context_prune" for e in events)


async def test_overflow_still_raises_the_clear_error_when_nothing_helps(tmp_path: Path) -> None:
    class Stuck:
        async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
            raise LLMError("HTTP 400: prompt is too long", status=400)

    agent = make_agent(Stuck(), tmp_path, anatomy="files+compaction")

    with pytest.raises(ContextOverflowError):
        _ = [event async for event in agent.run("hi")]


async def test_manual_compact_replaces_the_history_and_refuses_during_a_turn(
    tmp_path: Path,
) -> None:
    model = ScriptedLLM([summary("S")])
    agent = make_agent(model, tmp_path, history=long_history(8))

    outcome = await agent.compact("the parser")

    assert isinstance(outcome, ContextCompacted) and outcome.trigger == "manual"
    assert outcome.focus == "the parser" and outcome.step == 0
    assert outcome.tokens_after < outcome.tokens_before
    assert [type(m) for m in agent.history] == [SystemMessage, UserMessage] + [UserMessage] * 2
    assert agent.history[-1].text == CONTINUE_NOTE  # type: ignore[union-attr]
    assert outcome.messages == tuple(agent.history[1:])


async def test_compact_is_refused_while_a_turn_runs(tmp_path: Path) -> None:
    model = Blocking()
    agent = make_agent(model, tmp_path)

    async with turn_in_progress(agent, model):
        assert agent.running
        with pytest.raises(RuntimeError):
            await agent.compact()
    assert not agent.running


async def test_manual_compact_failure_leaves_the_history_alone(tmp_path: Path) -> None:
    agent = make_agent(Overflowing(None), tmp_path, history=conversation()[1:])
    before = list(agent.history)

    outcome = await agent.compact()

    assert isinstance(outcome, HarnessIntervened) and outcome.action == "skip"
    assert agent.history == before


# --- log and resume -----------------------------------------------------------------------------


async def test_resume_continues_from_the_summary_after_a_manual_compact(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    model = ScriptedLLM([read_reply("c1", 100), AssistantMessage(text="read it"), summary("S1")])
    agent = make_agent(model, tmp_path)
    log = SessionLogger(tmp_path / "session.jsonl")
    async for event in agent.run("read a.txt"):
        log.write(event)
    outcome = await agent.compact()
    log.write(outcome)

    history = history_from_events(read_session(log.path))

    assert [type(m) for m in history] == [UserMessage] * 3  # summary, request, continue note
    assert history == list(agent.history[1:])
    assert isinstance(history[0], UserMessage) and history[0].text.startswith(SUMMARY_HEADER)


async def test_resume_after_an_auto_compaction_uses_the_context_that_followed_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    model = ScriptedLLM([read_reply("c1", 90_000), summary("S"), AssistantMessage(text="done")])
    agent = make_agent(model, tmp_path, window=100_000)
    log = SessionLogger(tmp_path / "session.jsonl")
    events: list[Event] = []
    async for event in agent.run("read a.txt"):
        log.write(event)
        events.append(event)

    history = history_from_events(read_session(log.path))

    assert [type(m) for m in history] == [UserMessage] * 3 + [AssistantMessage]
    assert history[0].text.startswith(SUMMARY_HEADER)  # type: ignore[union-attr]
    assert history[-1].text == "done"  # type: ignore[union-attr]


def test_compacted_event_round_trips_through_the_log(tmp_path: Path) -> None:
    event = ContextCompacted(
        step=3,
        trigger="overflow",
        tokens_before=190_000,
        tokens_after=9_000,
        summary="S",
        messages=(UserMessage(text=f"{SUMMARY_HEADER}\n\nS"),),
        usage=TokenUsage(input_tokens=190_000, output_tokens=800),
    )
    log = SessionLogger(tmp_path / "s.jsonl")
    log.write(event)

    (read,) = read_session(log.path)

    assert read == event


def test_the_product_default_enables_the_layer_and_the_experiment_baselines_do_not() -> None:
    assert get_preset(DEFAULT_PRESET).compaction
    assert not any(get_preset(name).compaction for name in ("raw", "files", "bash", "full"))


def test_read_file_tool_is_still_read_only_for_the_batch_rule(tmp_path: Path) -> None:
    tools = ToolRegistry([ReadFile(root=tmp_path)])
    assert PermissionManager(tmp_path, tools).read_only("read_file")


# --- `/compact` and display ---------------------------------------------------------------------


def chat_session(tmp_path: Path, model: ScriptedLLM, anatomy: str = "files+compaction"):
    from openhood.cli.commands import ChatSession
    from openhood.llm.base import ModelInfo
    from openhood.llm.providers import Provider, get_provider

    async def no_models(provider: Provider) -> list[ModelInfo]:
        return []

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, name, effort: model,
        load_models=no_models,
        load_prompt=lambda shape: "system",
        sessions_dir=tmp_path.parent / f"{tmp_path.name}-sessions",
        checkpoints=False,
    )


async def test_compact_command_summarizes_logs_and_reports_progress(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="answer"), summary("S")])
    session = chat_session(tmp_path, model)
    assert copy.COMPACT_NO_CHAT in (await session.run("/compact")).text
    async for event in session.agent.run("question"):
        session.log.write(event)
    progress: list[str] = []

    reply = await session.run("/compact the parser", on_progress=progress.append)

    assert reply.text.startswith("Bağlam özetlendi") and progress == ["Bağlam özetleniyor"]
    asked = model.received[-1][-1]
    assert isinstance(asked, UserMessage) and "Focus for this summary: the parser" in asked.text
    assert [type(m) for m in session.agent.history] == [SystemMessage] + [UserMessage] * 3
    logged = [e for e in read_session(session.log.path) if isinstance(e, ContextCompacted)]
    assert [(e.trigger, e.focus) for e in logged] == [("manual", "the parser")]
    assert history_from_events(read_session(session.log.path)) == list(session.agent.history[1:])


async def test_compact_command_is_refused_while_a_turn_runs(tmp_path: Path) -> None:
    model = Blocking()
    session = chat_session(tmp_path, model)  # type: ignore[arg-type]

    async with turn_in_progress(session.agent, model):
        reply = await session.run("/compact")

    assert reply.text == copy.COMPACT_BUSY


async def test_compact_command_falls_back_to_pruning_when_the_layer_is_off(tmp_path: Path) -> None:
    session = chat_session(tmp_path, ScriptedLLM([]), anatomy="files")

    reply = await session.run("/compact")

    assert "Toplanacak eski araç sonucu yok" in reply.text


def test_compaction_line_is_shown_by_the_inspector_and_the_plain_view() -> None:
    from io import StringIO

    from rich.console import Console

    from openhood.cli.inspector import compaction_summary, render_report
    from openhood.cli.render import render

    event = ContextCompacted(
        step=2,
        trigger="auto",
        tokens_before=96_000,
        tokens_after=9_000,
        summary="## User goal and open requests\n- fix <the> parser",
        messages=(UserMessage(text=f"{SUMMARY_HEADER}\n\nS"), UserMessage(text="fix it")),
    )
    line = compaction_summary(event)
    assert line == "Bağlam özetlendi · ~96k → ~9k token · otomatik"

    html = render_report([TaskStarted(task="fix it"), event], "kayıt.jsonl")
    assert line in html and "fix &lt;the&gt; parser" in html

    out = StringIO()
    render(Console(file=out, width=100), event)
    assert line in out.getvalue()
