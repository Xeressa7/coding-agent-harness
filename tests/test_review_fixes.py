"""Regression tests of the 2026-12-07 review (package B): compaction, fallback ids, prepare retry,
parallel readers, live retry events, environment carry-over, loop guard, empty replies."""

import asyncio
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from openhood.cli import app as cli_app
from openhood.cli import copy
from openhood.core import agent as agent_module
from openhood.core import environment as environment_module
from openhood.core.agent import Agent
from openhood.core.anatomy import DEFAULT_PRESET, get_preset, is_product_default
from openhood.core.compaction import (
    CONTINUE_NOTE,
    ContextBudget,
    rebuild,
    recent_user_messages,
    trigger_tokens,
)
from openhood.core.config import (
    Settings,
    SettingsWarning,
    load_settings,
    save_settings,
)
from openhood.core.environment import environment_text, with_model
from openhood.core.events import (
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReplied,
    TaskFinished,
    ToolFinished,
)
from openhood.core.guards import GuardVerdict, RepeatGuard
from openhood.core.history import EMPTY_REPLY_NOTE, STEP_LIMIT_NOTE
from openhood.core.instructions import load_system_prompt
from openhood.core.permissions import PermissionManager, PermissionMode
from openhood.core.session_log import SessionLogger, history_from_events, read_session
from openhood.core.tool_call_fallback import recover_tool_calls
from openhood.llm import anthropic_messages
from openhood.llm.base import LLMError
from openhood.llm.retry import ConnectionFailed, RetryingLLM, RetryPolicy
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
from openhood.tools import skill as skill_module
from openhood.tools.ask_user import NEEDS_DECISION_LINE, NO_ANSWER
from openhood.tools.base import Tool, ToolOutput, ToolRegistry
from openhood.tools.jobs import JobOutput
from openhood.tools.read_file import ReadFile

pytestmark = pytest.mark.anyio


def make_agent(
    model: Any,
    root: Path,
    anatomy: str = "files",
    *,
    mode: PermissionMode = PermissionMode.DEFAULT,
    history: Sequence[Message] = (),
    **kwargs: Any,
) -> Agent:
    shape = get_preset(anatomy)
    tools = shape.tool_registry(root)
    return Agent(
        model,
        tools,
        "system",
        permissions=PermissionManager(root, tools, mode),
        anatomy=shape,
        root=root,
        history=history,
        **kwargs,
    )


def call(call_id: str, name: str = "read_file", args: str = '{"path": "a.txt"}') -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=args)


def tool_reply(call_id: str, name: str = "read_file", args: str = '{"path": "a.txt"}', **kw: Any):
    return AssistantMessage(tool_calls=(call(call_id, name, args),), **kw)


# --- 1. the /undo note must not take the real request with it ----------------------------------


def test_compaction_keeps_a_request_that_has_the_undo_note_in_front() -> None:
    note = copy.undo_note("fix parser", "`a.py`")
    task = f"{note}\n\nnow rename foo to bar everywhere"
    history: list[Message] = [
        SystemMessage(text="sys"),
        UserMessage(text="earlier question"),
        UserMessage(text=task),
    ]

    kept = recent_user_messages(history, 20_000)
    rebuilt = rebuild(history, "SUMMARY", 20_000)

    assert [m.text for m in kept] == ["earlier question", task]
    assert any("rename foo to bar" in m.text for m in rebuilt if isinstance(m, UserMessage))


def test_a_message_made_only_of_notes_is_still_dropped() -> None:
    only_notes = f"{copy.undo_note('x', '`a`')}\n\n[harness] Check before finishing:\n- x"
    history: list[Message] = [
        SystemMessage(text="sys"),
        UserMessage(text="real request"),
        UserMessage(text=only_notes),
        UserMessage(text=CONTINUE_NOTE),
    ]

    assert [m.text for m in recent_user_messages(history, 20_000)] == ["real request"]


# --- 2. text-recovered calls: unique ids, no provider blocks ------------------------------------


async def test_recovered_calls_get_unique_ids_and_drop_provider_data(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    text_call = json.dumps({"name": "read_file", "arguments": {"path": "a.txt"}})
    reply = AssistantMessage(
        text=text_call,
        provider_data={"source": "anthropic", "content": [{"type": "text", "text": text_call}]},
    )
    model = ScriptedLLM([reply, reply, AssistantMessage(text="done")])
    agent = make_agent(model, tmp_path, "bash+tool_call_fallback", mode=PermissionMode.BYPASS)

    events = [e async for e in agent.run("go")]

    ids = [e.call.id for e in events if isinstance(e, ToolFinished)]
    assert len(ids) == 2 and len(set(ids)) == 2 and all(i.startswith("recovered_") for i in ids)
    replied = [e for e in events if isinstance(e, ModelReplied)]
    assert [len(e.tool_calls) for e in replied] == [1, 1, 0]  # the log names the calls too
    assistants = [m for m in agent.history if isinstance(m, AssistantMessage) and m.tool_calls]
    assert all(m.provider_data is None for m in assistants)
    # An Anthropic request built from this history has a tool_use for every tool_result.
    request = anthropic_messages.build_request("m", agent.history, ())
    blocks: list[dict[str, Any]] = [
        b
        for m in request["messages"]
        if isinstance(m["content"], list)
        for b in m["content"]  # type: ignore[reportUnknownVariableType]
    ]
    used = [str(b["id"]) for b in blocks if b.get("type") == "tool_use"]
    answered = [str(b["tool_use_id"]) for b in blocks if b.get("type") == "tool_result"]
    assert used == answered and len(used) == 2


def test_recovery_ids_follow_the_given_prefix(tmp_path: Path) -> None:
    tools = get_preset("files").tool_registry(tmp_path)
    text = '{"name": "read_file", "arguments": {"path": "a"}}'
    (found,) = recover_tool_calls(text, tools, "recovered_ab12")
    assert found.id == "recovered_ab12_0"


# --- 3. a failed preparation is retried by the next turn ----------------------------------------


async def test_failed_preparation_does_not_stick_for_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "AGENTS.md").write_text("Always use tabs.\n", encoding="utf-8")
    real = agent_module.load_instructions
    attempts: list[int] = []

    def flaky(root: Path) -> Any:
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionError("denied")
        return real(root)

    monkeypatch.setattr(agent_module, "load_instructions", flaky)
    agent = make_agent(
        ScriptedLLM([AssistantMessage(text="ok")]), tmp_path, "files+agents_md+environment"
    )

    with pytest.raises(PermissionError):
        async for _ in agent.run("first"):
            pass
    assert not agent.prepared

    async for _ in agent.run("second"):
        pass

    assert agent.prepared
    system = agent.history[0]
    assert isinstance(system, SystemMessage) and "Always use tabs" in system.text
    assert "# Environment" in system.text


# --- 4. a reader that moves a cursor never runs in parallel -------------------------------------


class _SlowParams(BaseModel):
    n: int = 0


class _Counting(Tool[_SlowParams]):
    """Read-only tool that records how many instances run at the same moment."""

    params_model = _SlowParams
    category = "read"
    running = 0
    peak = 0

    def __init__(self, name: str, parallel_safe: bool) -> None:
        self.name = name
        self.description = name
        self.parallel_safe = parallel_safe

    async def run(self, params: _SlowParams) -> ToolOutput:
        type(self).running += 1
        type(self).peak = max(type(self).peak, type(self).running)
        await asyncio.sleep(0.02)
        type(self).running -= 1
        return ToolOutput("done")


@pytest.mark.parametrize(("safe", "peak"), [(True, 2), (False, 1)])
async def test_stateful_readers_leave_the_parallel_batch(
    tmp_path: Path, safe: bool, peak: int
) -> None:
    _Counting.running = _Counting.peak = 0
    tools = ToolRegistry([_Counting("a", safe), _Counting("b", safe)])
    replies = [
        AssistantMessage(tool_calls=(call("1", "a", "{}"), call("2", "b", "{}"))),
        AssistantMessage(text="done"),
    ]
    agent = Agent(ScriptedLLM(replies), tools, "s", permissions=PermissionManager(tmp_path, tools))

    events = [e async for e in agent.run("go")]

    assert _Counting.peak == peak
    assert [e.call.id for e in events if isinstance(e, ToolFinished)] == ["1", "2"]  # call order


def test_job_output_is_marked_stateful_and_file_reads_are_not() -> None:
    assert JobOutput.parallel_safe is False
    assert ReadFile.parallel_safe is True


# --- 5. retry waits are reported when they start ------------------------------------------------


class Flaky:
    def __init__(self, items: list[BaseException | AssistantMessage]) -> None:
        self.items = items

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def rate_limited() -> LLMError:
    return LLMError("HTTP 429 rate limited", status=429, retry_after=1.0)


def retry_notes(events: Sequence[Event]) -> list[HarnessIntervened]:
    return [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "retry"]


async def test_retry_event_comes_while_the_wait_is_still_running(tmp_path: Path) -> None:
    gate = asyncio.Event()

    async def sleep(_: float) -> None:
        await gate.wait()

    llm = RetryingLLM(Flaky([rate_limited(), AssistantMessage(text="ok")]), RetryPolicy(), sleep)
    agent = make_agent(llm, tmp_path)
    seen: list[Event] = []

    async for event in agent.run("go"):
        seen.append(event)
        if isinstance(event, HarnessIntervened) and event.layer == "retry":
            assert not gate.is_set()  # the backoff has not ended: the event is not after it
            gate.set()

    assert len(retry_notes(seen)) == 1 and isinstance(seen[-1], TaskFinished)


async def test_waits_are_reported_when_the_turn_is_cancelled_during_backoff(
    tmp_path: Path,
) -> None:
    async def sleep(_: float) -> None:
        await asyncio.Event().wait()

    llm = RetryingLLM(Flaky([rate_limited(), AssistantMessage(text="ok")]), RetryPolicy(), sleep)
    agent = make_agent(llm, tmp_path)
    seen: list[Event] = []

    async def turn() -> None:
        async for event in agent.run("go"):
            seen.append(event)

    task = asyncio.ensure_future(turn())
    while not retry_notes(seen):
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(retry_notes(seen)) == 1
    assert isinstance(seen[-1], TaskFinished) and seen[-1].reason == "cancelled"


async def test_waits_are_reported_when_the_retries_run_out(tmp_path: Path) -> None:
    async def sleep(_: float) -> None:
        return None

    errors: list[BaseException | AssistantMessage] = [httpx.ConnectError("down")] * 3
    llm = RetryingLLM(Flaky(errors), RetryPolicy(max_attempts=3), sleep)
    agent = make_agent(llm, tmp_path)
    seen: list[Event] = []

    with pytest.raises(ConnectionFailed) as caught:
        async for event in agent.run("go"):
            seen.append(event)

    assert isinstance(caught.value.__cause__, httpx.ConnectError)
    assert len(retry_notes(seen)) == 2
    assert isinstance(seen[-1], TaskFinished) and seen[-1].reason == "error"
    assert "ConnectError" in (seen[-1].error or "")


async def test_waits_of_the_compaction_call_are_reported(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    items: list[BaseException | AssistantMessage] = [
        tool_reply("c1", usage=TokenUsage(input_tokens=90_000)),
        rate_limited(),  # the summary call fails once
        AssistantMessage(text="the summary"),
        AssistantMessage(text="done"),
    ]

    async def sleep(_: float) -> None:
        return None

    llm = RetryingLLM(Flaky(items), RetryPolicy(), sleep)
    agent = make_agent(llm, tmp_path, "files+compaction", context_window=100_000)

    events = [e async for e in agent.run("read a.txt")]

    (note,) = retry_notes(events)
    compacted = next(e for e in events if isinstance(e, ContextCompacted))
    assert note.step == 2 and events.index(note) < events.index(compacted)


async def test_waits_of_the_step_limit_call_are_reported(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    items: list[BaseException | AssistantMessage] = [
        tool_reply("c1"),
        rate_limited(),  # the closing call fails once
        AssistantMessage(text="report"),
    ]

    async def sleep(_: float) -> None:
        return None

    llm = RetryingLLM(Flaky(items), RetryPolicy(), sleep)
    agent = make_agent(llm, tmp_path, max_steps=1)

    events = [e async for e in agent.run("read a.txt")]

    assert len(retry_notes(events)) == 1
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"


# --- 6. the environment section is carried over a rebuild ---------------------------------------


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


async def test_rebuilt_agent_keeps_the_session_start_environment(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "i")
    first = make_agent(
        ScriptedLLM([AssistantMessage(text="ok")]), tmp_path, "files", model_label="m1"
    )
    async for _ in first.run("go"):
        pass
    (tmp_path / "new.py").write_text("1", encoding="utf-8")  # the agent changed files since

    rebuilt = make_agent(
        ScriptedLLM([AssistantMessage(text="ok")]),
        tmp_path,
        "files",
        history=first.history[1:],
        model_label="m2",
        environment=first.environment,
    )
    async for _ in rebuilt.run("next"):
        pass

    before, after = first.history[0], rebuilt.history[0]
    assert isinstance(before, SystemMessage) and isinstance(after, SystemMessage)
    assert "clean (at session start)" in after.text and "- Model: m2" in after.text
    assert after.text.replace("m2", "m1") == before.text  # only the model line differs


def test_with_model_replaces_only_the_model_line() -> None:
    import datetime

    text = environment_text(
        Path("/p"), model="a", today=datetime.date(2026, 12, 7), git=None, has_shell=True
    )

    assert with_model(text, "b") == text.replace("Model: a", "Model: b")
    assert with_model(text, None) == "\n".join(
        line for line in text.splitlines() if not line.startswith("- Model")
    )
    bare = with_model(with_model(text, None), "c")
    assert bare.splitlines().index("- Model: c") < bare.splitlines().index("- Git repository: no")


# --- 7. compaction trigger and the closing note -------------------------------------------------


def test_trigger_leaves_room_for_the_reply() -> None:
    assert trigger_tokens(200_000, 64_000) == 136_000  # Anthropic: input + max_tokens <= window
    assert trigger_tokens(200_000, None) == 170_000
    assert trigger_tokens(1_000_000, 128_000) == 850_000  # the share is lower: it wins
    assert trigger_tokens(100_000, 90_000) == 50_000  # reserve capped at half the window


async def test_auto_compaction_starts_before_the_reply_reserve_is_in_danger(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")

    def replies() -> list[AssistantMessage]:
        return [
            tool_reply("c1", usage=TokenUsage(input_tokens=140_000)),  # 70% of the window
            AssistantMessage(text="the summary"),
            AssistantMessage(text="done"),
        ]

    reserved = make_agent(
        ScriptedLLM(replies()),
        tmp_path,
        "files+compaction",
        context_window=200_000,
        max_output=64_000,
    )
    plain = make_agent(
        ScriptedLLM(replies()[:1] + replies()[2:]),
        tmp_path,
        "files+compaction",
        context_window=200_000,
    )

    with_reserve = [e async for e in reserved.run("read a.txt")]
    without = [e async for e in plain.run("read a.txt")]

    assert any(isinstance(e, ContextCompacted) for e in with_reserve)
    assert not any(isinstance(e, ContextCompacted) for e in without)


async def test_loader_may_return_window_and_output_limit(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")

    async def loader() -> ContextBudget:
        return ContextBudget(200_000, 64_000)

    model = ScriptedLLM(
        [
            tool_reply("c1", usage=TokenUsage(input_tokens=140_000)),
            AssistantMessage(text="the summary"),
            AssistantMessage(text="done"),
        ]
    )
    big = [UserMessage(text="x" * 100_000), AssistantMessage(text="ok")]  # the loader is asked
    agent = make_agent(model, tmp_path, "files+compaction", window_loader=loader, history=big)
    events = [e async for e in agent.run("read a.txt")]
    assert any(isinstance(e, ContextCompacted) for e in events)


async def test_the_last_thing_the_model_reads_after_a_compaction_is_the_continue_note(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    model = ScriptedLLM(
        [
            tool_reply("c1", usage=TokenUsage(input_tokens=90_000)),
            AssistantMessage(text="the summary"),
            AssistantMessage(text="done"),
        ]
    )
    agent = make_agent(model, tmp_path, "files+compaction", context_window=100_000)

    async for _ in agent.run("read a.txt"):
        pass

    final = model.received[-1]
    assert isinstance(final[-1], UserMessage) and final[-1].text == CONTINUE_NOTE
    assert final[-2] == UserMessage(text="read a.txt")  # the carried request comes before it


async def test_closing_call_overflow_compacts_and_keeps_the_report_request(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    overflow = LLMError("HTTP 400: prompt is too long", status=400)
    items: list[BaseException | AssistantMessage] = [
        tool_reply("c1"),
        overflow,  # the closing call does not fit
        AssistantMessage(text="the summary"),
        AssistantMessage(text="report"),
    ]
    agent = make_agent(Flaky(items), tmp_path, "files+compaction", max_steps=1)

    events = [e async for e in agent.run("read a.txt")]

    assert any(isinstance(e, ContextCompacted) for e in events)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"
    assert agent.history[-2] == UserMessage(text=STEP_LIMIT_NOTE)
    assert isinstance(agent.history[-1], AssistantMessage) and agent.history[-1].text == "report"


async def test_closing_call_drops_provider_blocks_with_the_zeroed_tool_calls(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    stubborn = AssistantMessage(
        text="report",
        tool_calls=(call("late"),),
        provider_data={"source": "anthropic", "content": [{"type": "tool_use", "id": "late"}]},
    )
    agent = make_agent(ScriptedLLM([tool_reply("c1"), stubborn]), tmp_path, max_steps=1)

    async for _ in agent.run("read a.txt"):
        pass

    last = agent.history[-1]
    assert isinstance(last, AssistantMessage) and not last.tool_calls and last.provider_data is None


async def test_finish_check_note_then_step_limit_note_are_two_user_messages_in_a_row(
    tmp_path: Path,
) -> None:
    """Harmless: providers merge or accept consecutive user messages (Anthropic merges them)."""
    replies = [
        tool_reply("w1", "write_file", '{"path": "x.txt", "content": "z"}'),
        AssistantMessage(text="done"),
        AssistantMessage(text="report"),
    ]
    agent = make_agent(
        ScriptedLLM(replies),
        tmp_path,
        "bash+finish_check",
        mode=PermissionMode.BYPASS,
        max_steps=2,
    )

    async for _ in agent.run("go"):
        pass

    kinds = [type(m).__name__[:4] for m in agent.history]
    assert kinds[-3:] == ["User", "User", "Assi"]
    roles = [
        m["role"] for m in anthropic_messages.build_request("m", agent.history, ())["messages"]
    ]
    assert all(a != "assistant" or b != "assistant" for a, b in zip(roles, roles[1:], strict=False))


# --- 8. loop guard and empty replies ------------------------------------------------------------


def test_loop_guard_is_part_of_the_product_default() -> None:
    assert get_preset(DEFAULT_PRESET).loop_guard
    assert is_product_default(get_preset(DEFAULT_PRESET))
    assert not get_preset("bash").loop_guard  # the experiment presets stay as they were


def test_same_error_message_with_other_arguments_is_counted() -> None:
    guard = RepeatGuard(warn_after=3, block_after=5)
    error = "No tool named 'run_tests'. Available: read_file, bash"
    verdicts: list[GuardVerdict | None] = []
    for i in range(4):
        invented = ToolCall(id=str(i), name="run_tests", arguments=f'{{"n": {i}}}')
        assert guard.check(invented) is None
        verdicts.append(
            guard.observe(invented, ToolResult(tool_call_id=str(i), content=error, is_error=True))
        )

    assert verdicts[:2] == [None, None]
    assert verdicts[2] is not None and verdicts[2].error and verdicts[2].repeats == 3
    assert "same error 3 times" in verdicts[2].message("run_tests")
    ok = ToolCall(id="ok", name="read_file", arguments="{}")
    guard.check(ok)
    assert guard.observe(ok, ToolResult(tool_call_id="ok", content="fine")) is None  # reset


def test_an_identical_call_with_a_changing_result_is_warned_not_blocked() -> None:
    guard = RepeatGuard(warn_after=3, block_after=5)
    poll = ToolCall(id="p", name="job_output", arguments='{"job_id": "j1"}')
    last = None
    for i in range(6):
        last = guard.check(poll)
        guard.observe(poll, ToolResult(tool_call_id="p", content=f"line {i}"))

    assert last is not None and last.action == "warn" and last.repeats == 6


def test_an_identical_call_with_an_unchanged_result_is_blocked_at_five() -> None:
    guard = RepeatGuard(warn_after=3, block_after=5)
    same = ToolCall(id="s", name="read_file", arguments='{"path": "a"}')
    last = None
    for _ in range(5):
        last = guard.check(same)
        guard.observe(same, ToolResult(tool_call_id="s", content="same"))

    assert last is not None and last.action == "block"


async def test_default_anatomy_warns_about_an_invented_tool_repeated(tmp_path: Path) -> None:
    replies = [tool_reply(f"x{i}", "run_tests", f'{{"n": {i}}}') for i in range(5)]
    model = ScriptedLLM([*replies, AssistantMessage(text="done")])
    agent = make_agent(model, tmp_path, DEFAULT_PRESET)

    events = [e async for e in agent.run("go")]

    guards = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "loop_guard"]
    assert guards and guards[0].summary.startswith("run_tests aynı hatayı art arda 3")
    results = [e.result.content for e in events if isinstance(e, ToolFinished)]
    assert "same error 3 times" in results[2] and "same error" not in results[1]


async def test_an_empty_reply_is_nudged_once_then_the_turn_stops(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text=""), AssistantMessage(text="", reasoning="hm")])
    agent = make_agent(model, tmp_path)

    events = [e async for e in agent.run("do it")]

    (note,) = [e for e in events if isinstance(e, HarnessIntervened)]
    assert note.layer == "empty_reply" and note.summary == EMPTY_REPLY_NOTE
    assert EMPTY_REPLY_NOTE.startswith("[harness] continue")
    finished = events[-1]
    assert isinstance(finished, TaskFinished) and finished.reason == "error"
    assert finished.error and "boş yanıt" in finished.error
    assert UserMessage(text=EMPTY_REPLY_NOTE) in agent.history


async def test_one_empty_reply_then_an_answer_finishes_normally(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text=""), AssistantMessage(text="here you go")])
    agent = make_agent(model, tmp_path)

    events = [e async for e in agent.run("do it")]

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    assert model.received[-1][-1] == UserMessage(text=EMPTY_REPLY_NOTE)


async def test_resume_rebuilds_the_empty_reply_note(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text=""), AssistantMessage(text="here you go")])
    agent = make_agent(model, tmp_path)
    log = SessionLogger(tmp_path / "log.jsonl")
    async for event in agent.run("do it"):
        log.write(event)

    assert history_from_events(read_session(log.path)) == list(agent.history[1:])


# --- 9. settings file ---------------------------------------------------------------------------


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    save_settings(Settings(model="m1"), path)
    save_settings(Settings(model="m2"), path)

    assert load_settings(path).model == "m2"
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_a_failed_write_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    save_settings(Settings(model="old"), path)

    def broken(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("openhood.core.config.os.replace", broken)
    with pytest.raises(OSError):
        save_settings(Settings(model="new"), path)

    monkeypatch.undo()
    assert load_settings(path).model == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_a_torn_file_gives_defaults_a_warning_and_is_kept_aside(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"provider": "chatgpt", "model": "m", "anat', encoding="utf-8")

    with pytest.warns(SettingsWarning, match="unreadable"):
        settings = load_settings(path)

    assert settings == Settings()
    assert (tmp_path / "settings.json.corrupt").read_text(encoding="utf-8").startswith('{"provider')
    assert not path.exists()  # the next save starts clean


def test_an_anatomy_from_a_flag_is_not_saved_by_an_unrelated_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[Settings] = []
    monkeypatch.setattr(cli_app, "load_settings", lambda: Settings(anatomy="files"))
    monkeypatch.setattr(cli_app, "save_settings", saved.append)
    session = SimpleNamespace(
        provider=SimpleNamespace(name="chatgpt"),
        model="m",
        effort=None,
        anatomy=get_preset("full"),  # came from `--anatomy full` for this run only
        anatomy_chosen=False,
        model_chosen=False,
        effort_chosen=False,
        theme="x",
        panel=None,
        thinking=None,
        style="default",
    )

    cli_app.remember(session)  # type: ignore[arg-type]
    assert saved[-1].anatomy == "files" and saved[-1].theme == "x"

    session.anatomy_chosen = True  # `/anatomy` was used in the chat
    cli_app.remember(session)  # type: ignore[arg-type]
    assert saved[-1].anatomy == "full"


def test_model_and_effort_flags_are_saved_only_when_chosen_in_the_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[Settings] = []
    monkeypatch.setattr(
        cli_app,
        "load_settings",
        lambda: Settings(provider="chatgpt", model="saved-model", effort="low"),
    )
    monkeypatch.setattr(cli_app, "save_settings", saved.append)
    session = SimpleNamespace(
        provider=SimpleNamespace(name="deepseek"),  # `-m deepseek/flag-model --effort high`
        model="flag-model",
        effort="high",
        anatomy=get_preset("files"),
        anatomy_chosen=False,
        model_chosen=False,
        effort_chosen=False,
        theme="x",
        panel=None,
        thinking=None,
        style="default",
    )

    cli_app.remember(session)  # type: ignore[arg-type]  # an unrelated `/theme`
    assert (saved[-1].provider, saved[-1].model, saved[-1].effort) == (
        "chatgpt",
        "saved-model",
        "low",
    )

    session.effort_chosen = True  # `/effort` on a model that is not the saved one
    cli_app.remember(session)  # type: ignore[arg-type]
    assert (saved[-1].model, saved[-1].effort) == ("saved-model", "low")

    session.provider, session.model = SimpleNamespace(name="chatgpt"), "saved-model"
    cli_app.remember(session)  # type: ignore[arg-type]  # `/effort` on the saved model
    assert saved[-1].effort == "high"

    session.provider, session.model = SimpleNamespace(name="deepseek"), "flag-model"
    session.model_chosen = True  # `/model` in the chat
    cli_app.remember(session)  # type: ignore[arg-type]
    assert (saved[-1].provider, saved[-1].model, saved[-1].effort) == (
        "deepseek",
        "flag-model",
        "high",
    )


# --- 10-12. prompt rules and the unanswered question -------------------------------------------


def test_no_answer_text_forbids_assuming_for_irreversible_steps() -> None:
    for word in ("cannot be undone", "stash", "reset", "clean", "checkout", NEEDS_DECISION_LINE):
        assert word in NO_ANSWER


def test_base_prompt_rules_from_the_live_runs() -> None:
    text = " ".join(load_system_prompt(get_preset("bash")).split())

    assert "first sentence of your reply states your assumption" in text  # 11
    assert "nothing to hold on to" in text
    assert "nothing to fix" in text  # 11, Verify
    assert "replace only the part that changes with the edit tool" in text  # 12
    assert "write tool for a new file" in text
    assert '"Needs decision: ..."' in text and "`git stash`" in text  # 10
    assert not {"edit_file", "write_file"} & set(text.split())  # tool names stay generic


async def test_needs_decision_line_satisfies_the_unanswered_question_check(
    tmp_path: Path,
) -> None:
    ask = tool_reply("q1", "ask_user", '{"question": "Stash your changes?"}')
    model = ScriptedLLM([ask, AssistantMessage(text="Done the safe part.\nNeeds decision: stash?")])
    agent = make_agent(model, tmp_path, "bash+finish_check")

    events = [e async for e in agent.run("tidy up")]

    assert not [e for e in events if isinstance(e, HarnessIntervened)]  # no reminder needed


# --- 13. built-in skills stay out of the instruction list ---------------------------------------


async def test_builtin_skills_are_not_listed_but_stay_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builtin = Path(skill_module.__file__).resolve().parent.parent / "skills"
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", builtin)
    own = tmp_path / ".agents" / "skills" / "mine"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("---\nname: mine\ndescription: Does mine.\n---\nBody\n")
    agent = make_agent(ScriptedLLM([AssistantMessage(text="ok")]), tmp_path, "files+skills")

    async for _ in agent.run("go"):
        pass

    system = agent.history[0]
    assert isinstance(system, SystemMessage)
    assert "- mine: Does mine." in system.text and "architecture-docs" not in system.text
    tool = skill_module.SkillTool(skill_module.discover_skills(tmp_path), tmp_path)
    assert tool.skills.get("architecture-docs") is not None  # `/architecture-docs` still works


# --- 14. follow-ups of the 2026-12-09 review ---------------------------------------------------


def test_an_identical_call_that_stops_changing_is_blocked_again() -> None:
    guard = RepeatGuard(warn_after=3, block_after=5)
    poll = ToolCall(id="w", name="job_output", arguments='{"job_id": "j1"}')
    last = None
    # The output changes for a while, then stabilises: blocking must come back.
    for content in ["line 1", "line 2", "line 3", "line 3", "line 4"]:
        last = guard.check(poll)
        guard.observe(poll, ToolResult(tool_call_id="w", content=content))

    assert last is not None and last.action == "block" and last.repeats == 5


def test_the_same_error_sentence_from_two_tools_is_not_one_loop() -> None:
    guard = RepeatGuard(warn_after=3, block_after=5)
    error = "file not found"
    for i in range(2):
        call = ToolCall(id=f"a{i}", name="read_file", arguments=f'{{"path": "x{i}"}}')
        assert guard.check(call) is None
        result = ToolResult(tool_call_id=call.id, content=error, is_error=True)
        assert guard.observe(call, result) is None
    other = ToolCall(id="b", name="list_dir", arguments='{"path": "x"}')
    guard.check(other)
    # A different tool starts a fresh error run; a shared key would make this the third.
    assert guard.observe(other, ToolResult(tool_call_id="b", content=error, is_error=True)) is None


class _StuckGit:
    """A `git` that never answers; `kill` proves the timeout reaps the child."""

    def __init__(self) -> None:
        self.killed = False
        self.waited = False
        self.returncode: int | None = None

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(60)
        return b"", b""

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        self.waited = True
        return -9


async def test_a_stuck_git_process_is_killed_at_the_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = _StuckGit()

    async def fake_exec(*args: object, **kwargs: object) -> _StuckGit:
        return stuck

    monkeypatch.setattr(environment_module.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(environment_module, "GIT_TIMEOUT_SECONDS", 0.05)

    assert await environment_module.git_snapshot(tmp_path) is None
    assert stuck.killed and stuck.waited  # no git process outlives the session start
