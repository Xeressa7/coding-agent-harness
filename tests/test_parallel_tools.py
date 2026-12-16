"""Read-only calls of one step run together; writes and permission asks are barriers."""

import asyncio
from pathlib import Path
from time import perf_counter
from typing import Literal

import pytest
from pydantic import BaseModel

from openhood.core.agent import Agent
from openhood.core.anatomy import Anatomy
from openhood.core.events import (
    Event,
    PermissionRequested,
    TaskFinished,
    ToolFinished,
    ToolStarted,
)
from openhood.core.history import INTERRUPTED_RESULT
from openhood.core.permissions import PermissionManager, PermissionMode
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall, ToolResult
from openhood.tools.base import Tool, ToolError, ToolRegistry

pytestmark = pytest.mark.anyio

DELAY = 0.2


class Args(BaseModel):
    label: str = ""


class Slow(Tool[Args]):
    """Fake tool that sleeps and logs when each call starts and ends."""

    def __init__(
        self,
        name: str,
        category: Literal["read", "search", "write", "plan"],
        log: list[str],
        *,
        delay: float = DELAY,
        fail: bool = False,
        boom: bool = False,
    ) -> None:
        self.name = name
        self.description = name
        self.params_model = Args
        self.category = category
        self._log = log
        self._delay = delay
        self._fail = fail
        self._boom = boom
        self.cancelled = 0

    async def run(self, params: Args) -> str:
        self._log.append(f"start {self.name}:{params.label}")
        try:
            await asyncio.sleep(self._delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if self._fail:
            raise ToolError("expected failure")
        if self._boom:
            raise RuntimeError("unexpected failure")
        self._log.append(f"end {self.name}:{params.label}")
        return f"{self.name}:{params.label}"


def call(call_id: str, name: str, label: str = "") -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=f'{{"label": "{label or call_id}"}}')


def agent_for(
    root: Path,
    tools: list[Slow],
    replies: list[AssistantMessage],
    mode: PermissionMode | None = None,
) -> Agent:
    registry = ToolRegistry([*tools])
    permissions = PermissionManager(root, registry, mode or PermissionMode.DEFAULT)
    return Agent(
        ScriptedLLM(replies),
        registry,
        "system",
        permissions=permissions,
        anatomy=Anatomy(name="test", output_limit=False),
    )


async def drive(agent: Agent, answer: bool = True) -> list[Event]:
    events: list[Event] = []
    stream = agent.run("go")
    send: bool | None = None
    try:
        while True:
            event = await stream.asend(send)
            events.append(event)
            send = answer if isinstance(event, PermissionRequested) else None
    except StopAsyncIteration:
        pass
    return events


def trace(events: list[Event]) -> list[str]:
    names: list[str] = []
    for event in events:
        if isinstance(event, ToolStarted):
            names.append(f"started {event.call.id}")
        elif isinstance(event, ToolFinished):
            names.append(f"finished {event.call.id}")
        elif isinstance(event, PermissionRequested):
            names.append(f"ask {event.call.id}")
    return names


async def test_read_only_calls_overlap_and_keep_call_order(tmp_path: Path) -> None:
    log: list[str] = []
    reads = [Slow("one", "read", log), Slow("two", "search", log), Slow("three", "plan", log)]
    calls = (call("a", "one"), call("b", "two"), call("c", "three"))
    agent = agent_for(
        tmp_path, reads, [AssistantMessage(tool_calls=calls), AssistantMessage(text="ok")]
    )

    started = perf_counter()
    events = await drive(agent)
    elapsed = perf_counter() - started

    assert elapsed < 2.5 * DELAY  # sequential would take 3 * DELAY
    assert log[:3] == ["start one:a", "start two:b", "start three:c"]  # all began before any ended
    assert trace(events) == [
        "started a",
        "started b",
        "started c",
        "finished a",
        "finished b",
        "finished c",
    ]
    results = [m for m in agent.history if isinstance(m, ToolResult)]
    assert [(r.tool_call_id, r.content) for r in results] == [
        ("a", "one:a"),
        ("b", "two:b"),
        ("c", "three:c"),
    ]
    assert all(
        e.duration_seconds and e.duration_seconds >= DELAY * 0.9
        for e in events
        if isinstance(e, ToolFinished)
    )
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_order_is_call_order_even_when_a_later_call_finishes_first(tmp_path: Path) -> None:
    log: list[str] = []
    slow, quick = Slow("slow", "read", log, delay=0.2), Slow("quick", "read", log, delay=0.01)
    agent = agent_for(
        tmp_path,
        [slow, quick],
        [
            AssistantMessage(tool_calls=(call("a", "slow"), call("b", "quick"))),
            AssistantMessage(text="ok"),
        ],
    )

    events = await drive(agent)

    assert log.index("end quick:b") < log.index("end slow:a")  # really finished out of order
    assert trace(events) == ["started a", "started b", "finished a", "finished b"]


async def test_a_write_is_a_barrier_and_never_overlaps_reads(tmp_path: Path) -> None:
    log: list[str] = []
    tools = [Slow("look", "read", log), Slow("edit", "write", log)]
    calls = (call("a", "look"), call("b", "look"), call("w", "edit"), call("c", "look"))
    agent = agent_for(
        tmp_path, tools, [AssistantMessage(tool_calls=calls), AssistantMessage(text="ok")]
    )

    events = await drive(agent, answer=True)

    assert trace(events) == [
        "started a",
        "started b",
        "finished a",
        "finished b",
        "ask w",
        "started w",
        "finished w",
        "started c",
        "finished c",
    ]
    assert log == [
        "start look:a",
        "start look:b",
        "end look:a",
        "end look:b",
        "start edit:w",
        "end edit:w",
        "start look:c",
        "end look:c",
    ]


async def test_a_write_in_bypass_mode_is_still_a_barrier(tmp_path: Path) -> None:
    log: list[str] = []
    tools = [Slow("look", "read", log), Slow("edit", "write", log)]
    calls = (call("a", "look"), call("w", "edit"), call("b", "look"))
    agent = agent_for(
        tmp_path,
        tools,
        [AssistantMessage(tool_calls=calls), AssistantMessage(text="ok")],
        PermissionMode.BYPASS,
    )

    await drive(agent)

    assert log == [
        "start look:a",
        "end look:a",
        "start edit:w",
        "end edit:w",
        "start look:b",
        "end look:b",
    ]


async def test_a_denied_write_does_not_stop_the_reads_around_it(tmp_path: Path) -> None:
    log: list[str] = []
    tools = [Slow("look", "read", log), Slow("edit", "write", log)]
    calls = (call("a", "look"), call("w", "edit"), call("b", "look"))
    agent = agent_for(
        tmp_path, tools, [AssistantMessage(tool_calls=calls), AssistantMessage(text="ok")]
    )

    events = await drive(agent, answer=False)

    assert trace(events) == [
        "started a",
        "finished a",
        "ask w",
        "finished w",
        "started b",
        "finished b",
    ]
    denied = next(e for e in events if isinstance(e, ToolFinished) and e.call.id == "w")
    assert denied.result.is_error and denied.outcome == "izin verilmedi"
    assert "start edit:w" not in log


async def test_one_failing_tool_does_not_affect_its_neighbours(tmp_path: Path) -> None:
    log: list[str] = []
    tools = [
        Slow("ok", "read", log),
        Slow("expected", "read", log, fail=True),
        Slow("unexpected", "read", log, boom=True),
    ]
    calls = (call("a", "ok"), call("b", "expected"), call("c", "unexpected"), call("d", "ok"))
    agent = agent_for(
        tmp_path, tools, [AssistantMessage(tool_calls=calls), AssistantMessage(text="ok")]
    )

    events = await drive(agent)

    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert [(e.call.id, e.result.is_error) for e in finished] == [
        ("a", False),
        ("b", True),
        ("c", True),
        ("d", False),
    ]
    assert "expected failure" in finished[1].result.content
    assert "RuntimeError" in finished[2].result.content
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_cancel_cancels_every_running_tool_and_closes_all_calls(tmp_path: Path) -> None:
    log: list[str] = []
    tools = [Slow("look", "read", log, delay=30), Slow("find", "search", log, delay=30)]
    calls = (call("a", "look"), call("b", "find"), call("c", "look"))
    agent = agent_for(
        tmp_path, tools, [AssistantMessage(tool_calls=calls), AssistantMessage(text="later")]
    )
    events: list[Event] = []

    async def turn() -> None:
        async for event in agent.run("go"):
            events.append(event)

    task = asyncio.ensure_future(turn())
    while len(log) < 3:  # all three tools are running
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert [t.cancelled for t in tools] == [2, 1]  # nothing keeps running in the background
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert [(e.call.id, e.result.content) for e in finished] == [
        ("a", INTERRUPTED_RESULT),
        ("b", INTERRUPTED_RESULT),
        ("c", INTERRUPTED_RESULT),
    ]
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "cancelled"
    # the next turn can continue with the same history
    again = [e async for e in agent.run("again")]
    assert isinstance(again[-1], TaskFinished) and again[-1].reason == "done"


async def test_a_single_read_keeps_the_old_event_order(tmp_path: Path) -> None:
    log: list[str] = []
    agent = agent_for(
        tmp_path,
        [Slow("look", "read", log, delay=0)],
        [AssistantMessage(tool_calls=(call("a", "look"),)), AssistantMessage(text="ok")],
    )

    events = await drive(agent)

    assert trace(events) == ["started a", "finished a"]


def test_the_denial_rule_forbids_the_same_goal_with_another_tool() -> None:
    from openhood.core.instructions import load_system_prompt

    prompt = " ".join(load_system_prompt(Anatomy(name="x")).split())
    assert "denies a tool call" in prompt
    assert "another tool, including a different tool made for the same purpose" in prompt
