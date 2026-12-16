"""Core bug fixes: cancel wording, running window, empty replies, cost time, windows, privacy."""

import asyncio
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from openhood.cli.attachments import store
from openhood.cli.history import PromptHistory
from openhood.core import capacity as gate
from openhood.core import private_files, session_log
from openhood.core.advisor import AdvisorInputs, advise
from openhood.core.agent import Agent
from openhood.core.events import (
    HarnessIntervened,
    ModelReplied,
    PermissionRequested,
    TaskFinished,
)
from openhood.core.history import (
    CANCELLED_RESULT,
    INTERRUPTED_RESULT,
    close_open_calls,
)
from openhood.core.permissions import PermissionManager
from openhood.core.session_log import SessionLogger
from openhood.llm.base import ReplyCutOff, is_context_overflow
from openhood.llm.limits import LimitWindow
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    TokenUsage,
    ToolCall,
    ToolResult,
    UserMessage,
)
from openhood.tools.base import Tool, ToolRegistry
from openhood.tools.write_file import WriteFile

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class Nothing(BaseModel):
    pass


class Marker(Tool[Nothing]):
    """Starts, then waits: a tool the user stops while it is working."""

    name = "marker"
    description = "waits"
    params_model = Nothing
    category = "read"

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def run(self, params: Nothing) -> str:
        self.started.set()
        await asyncio.Event().wait()
        return ""


def plain_agent(model: ScriptedLLM, tools: ToolRegistry, root: Path) -> Agent:
    return Agent(model, tools, "talimat", permissions=PermissionManager(root, tools), root=root)


async def test_a_stopped_running_tool_is_reported_as_possibly_run(tmp_path: Path) -> None:
    marker = Marker()
    tools = ToolRegistry([marker])
    call = ToolCall(id="c1", name="marker", arguments="{}")
    agent = plain_agent(ScriptedLLM([AssistantMessage(tool_calls=(call,))]), tools, tmp_path)

    async def turn() -> None:
        async for _ in agent.run("go"):
            pass

    task = asyncio.ensure_future(turn())
    await marker.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    results = [m for m in agent.history if isinstance(m, ToolResult)]
    assert [r.content for r in results] == [INTERRUPTED_RESULT]


async def test_a_call_that_never_started_is_reported_as_not_run(tmp_path: Path) -> None:
    tools = ToolRegistry([WriteFile(root=tmp_path)])
    write = ToolCall(id="w", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    model = ScriptedLLM([AssistantMessage(tool_calls=(write,)), AssistantMessage(text="ok")])
    agent = plain_agent(model, tools, tmp_path)

    stream = agent.run("write")
    async for event in stream:
        if isinstance(event, PermissionRequested):
            break  # the question is open: the call has not started
    await stream.aclose()
    async for _ in agent.run("next"):  # the next turn closes the open call
        pass
    seen = model.received[-1]
    assert [m.content for m in seen if isinstance(m, ToolResult)] == [CANCELLED_RESULT]


def test_close_open_calls_treats_unknown_calls_as_possibly_run() -> None:
    call = ToolCall(id="c", name="x", arguments="{}")
    fixed = close_open_calls([UserMessage(text="a"), AssistantMessage(tool_calls=(call,))])
    assert isinstance(fixed[-1], ToolResult) and fixed[-1].content == INTERRUPTED_RESULT
    fixed = close_open_calls([AssistantMessage(tool_calls=(call,))], started=set())
    assert isinstance(fixed[-1], ToolResult) and fixed[-1].content == CANCELLED_RESULT


async def test_the_agent_is_running_from_the_first_event_of_a_turn(tmp_path: Path) -> None:
    agent = plain_agent(ScriptedLLM([AssistantMessage(text="ok")]), ToolRegistry([]), tmp_path)
    stream = agent.run("hi")
    await stream.__anext__()
    assert agent.running
    with pytest.raises(RuntimeError):
        await agent.compact()
    await stream.aclose()
    assert not agent.running


async def test_a_twice_empty_reply_does_not_count_as_a_good_task(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text=""), AssistantMessage(text="")])
    agent = plain_agent(model, ToolRegistry([]), tmp_path)
    events = [e async for e in agent.run("hi")]
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"
    assert agent._task_ok is False  # pyright: ignore[reportPrivateUsage]


def test_a_reply_cut_off_by_the_full_window_counts_as_overflow() -> None:
    assert is_context_overflow(ReplyCutOff("context_window", "stop_reason x"))
    assert not is_context_overflow(ReplyCutOff("output_limit", "max_tokens"))
    assert not is_context_overflow(ReplyCutOff("content_filter", "refusal"))


async def test_reply_cost_carries_the_time_so_the_peak_hours_factor_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    from openhood.llm import pricing

    real = pricing.cost_usd

    def spy(provider: Any, model: Any, usage: Any, at: Any = None) -> Any:
        seen.append(at)
        return real(provider, model, usage, at)

    monkeypatch.setattr(pricing, "cost_usd", spy)
    usage = TokenUsage(input_tokens=10, output_tokens=5)
    agent = plain_agent(
        ScriptedLLM([AssistantMessage(text="ok", usage=usage)]), ToolRegistry([]), tmp_path
    )
    events = [e async for e in agent.run("hi")]
    assert any(isinstance(e, ModelReplied) for e in events)
    assert seen and all(at is not None for at in seen)


def test_the_pre_turn_checkpoint_is_not_a_harness_intervention() -> None:
    def event(layer: str) -> HarnessIntervened:
        return HarnessIntervened(step=0, layer=layer, action="save", summary="", timestamp=NOON)

    assert not event("checkpoint").is_intervention
    assert event("loop_guard").is_intervention


def test_gate_survives_a_window_label_it_does_not_know() -> None:
    verdict = gate.judge(
        "chatgpt",
        "gpt-6.2-sol",
        {"gün": 10.0},
        gate_pct=20,
        min_tasks=30,
        learned={"gün": 50.0},
    )
    assert verdict.capacity is not None and verdict.capacity.base == "gün"


def test_advisor_ignores_a_window_that_has_already_reset() -> None:
    def inputs(window: LimitWindow | None) -> AdvisorInputs:
        windows = {"chatgpt": (window,)} if window else {}
        return AdvisorInputs(("chatgpt",), windows=windows, now=NOON)

    stale = LimitWindow("5 saat", 97, resets_at=NOON - timedelta(hours=1))
    reset, none = advise(inputs(stale)), advise(inputs(None))
    assert reset.leader is not None and none.leader is not None
    assert reset.leader.label == none.leader.label
    assert {v.label for v in reset.excluded} == {v.label for v in none.excluded}


# --- privacy -------------------------------------------------------------------------------------

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@posix_only
def test_session_logs_prompt_history_and_attachments_are_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_log, "OPENHOOD_HOME", tmp_path / "home")
    old = os.umask(0o002)
    try:
        log = SessionLogger(tmp_path / "home" / "sessions" / "p" / "s.jsonl")
        log.write(HarnessIntervened(step=0, layer="x", action="y", summary="", timestamp=NOON))
        history = PromptHistory(tmp_path / "home" / "history" / "h.jsonl")
        history.add("secret prompt")
        store(b"\x89PNG\r\n\x1a\n" + b"0" * 16, "a.png", tmp_path / "home" / "attachments")
    finally:
        os.umask(old)
    for folder in ("sessions", "sessions/p", "history", "attachments"):
        assert mode(tmp_path / "home" / folder) == 0o700, folder
    files = [p for p in (tmp_path / "home").rglob("*") if p.is_file()]
    assert len(files) == 3 and all(mode(p) == 0o600 for p in files)


@posix_only
def test_eval_output_folders_keep_the_users_modes_but_files_stay_private(tmp_path: Path) -> None:
    folder = tmp_path / "results" / "runs"
    folder.parent.mkdir()
    old = os.umask(0o022)
    try:
        log = SessionLogger(folder / "r.jsonl")
        log.write(HarnessIntervened(step=0, layer="x", action="y", summary="", timestamp=NOON))
    finally:
        os.umask(old)
    assert mode(folder) == 0o755
    assert mode(folder / "r.jsonl") == 0o600


def test_write_flags_keep_windows_from_translating_newlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    assert private_files.write_flags() & 0x8000
    assert private_files.write_flags(append=True) & os.O_APPEND


def test_a_read_only_home_does_not_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    from openhood.cli import app as cli_app

    def deny(path: Path) -> None:
        raise PermissionError("read-only")

    ran: list[bool] = []
    monkeypatch.setattr(cli_app, "private_dir", deny)
    monkeypatch.setattr(cli_app, "migrate_home", lambda: None)
    monkeypatch.setattr(cli_app, "app", lambda: ran.append(True))
    cli_app.main()
    assert ran == [True]
