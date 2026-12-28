"""The crew over time: follow-ups, open and late parts, costs, changes under a task, stopping.

Children are the stand-in script of test_crew.py; no real model and no network."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from test_crew import (
    TOKEN,
    agent_call,
    child,  # noqa: F401  (fixture)
    collect,
    crew_session,
    part,
    parts,
    router,
    script_of,
    until,
)

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core.crew import crew_view
from openhood.core.crew_proposal import Pick, Proposal
from openhood.core.events import (
    ContextAssembled,
    Event,
    HarnessIntervened,
    TaskFinished,
    TaskStarted,
    ToolFinished,
)
from openhood.core.roles import Target
from openhood.core.session_log import read_session
from openhood.messages import AssistantMessage, ToolCall, UserMessage
from openhood.tools import subagent_harnesses
from openhood.tools.subagent_harnesses import SubagentResult

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]

CREW_ON = "files+loop_guard+subagents+model_roles"
END = AssistantMessage(text="bitti")


def call(name: str, tag: str = "", **arguments: object) -> ToolCall:
    return ToolCall(id=f"c-{name}{tag}", name=name, arguments=json.dumps(arguments))


def step(*calls: ToolCall) -> AssistantMessage:
    return AssistantMessage(tool_calls=calls)


@pytest.fixture
def make(child: Path, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    made: list[ChatSession] = []

    def build(script: list[AssistantMessage], anatomy: str = CREW_ON, **more: Any) -> ChatSession:
        root = child / f"proje{len(made)}"
        root.mkdir()
        made.append(crew_session(root, script, [], anatomy, **more))
        return made[-1]

    yield build
    (child / "gate").write_text("go", encoding="utf-8")
    for session in made:
        session.close(own_only=True)


def argvs(folder: Path) -> list[list[str]]:
    lines = (folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["argv"] for line in lines]


def finished(events: list[Event]) -> list[str]:
    return [e.result.content for e in events if isinstance(e, ToolFinished)]


def crew_codes(events: list[Event]) -> list[str]:
    found = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "subagents"]
    return [str((e.data or {})["code"]) for e in found]


# ---------------------------------------------------------------- follow-ups and models


async def test_a_follow_up_keeps_role_model_and_effort(child: Path, make: Any) -> None:  # noqa: F811
    script = [
        step(agent_call("a", role="researcher")),
        step(agent_call("b", session_id="s1")),
        step(agent_call("c", session_id="s1", role="worker")),
        END,
    ]
    events = await collect(make(script).agent)
    first, second = argvs(child)  # the third never started
    assert "--agent-role=researcher" in first
    assert second[-6:] == [
        "-m", "openai/gpt-6-luna", "--effort", "low", "--agent-role=researcher", "--agent-writes="
    ]  # fmt: skip
    assert "is a researcher" in finished(events)[2]
    assert [p.role for p in parts(events, "started")] == ["researcher", "researcher"]


def test_an_explicit_effort_on_the_main_model_counts() -> None:
    rig = router({"worker": "openai/gpt-5.5#high"}, main=Target("openai", "gpt-5.5", "low"))
    launch = rig.subagent_launch("openhood", "worker")
    assert launch.flags == ["-m", "openai/gpt-5.5", "--effort", "high"]
    same = router({"worker": "openai/gpt-5.5"}, main=Target("openai", "gpt-5.5", "low"))
    assert same.subagent_launch("openhood", "worker").flags[-1] == "low"


def test_one_odd_child_does_not_take_the_model_from_every_role() -> None:
    rig = router()
    token = rig.subagent_launch("openhood", "worker").token
    odd = SubagentResult("openhood", "error", True, "", "output could not be parsed")
    fine = SubagentResult("openhood", "success", False, "ok")
    rig.child_done(odd, token)
    rig.child_done(fine, token)
    rig.child_done(odd, token)
    assert rig.resolve("worker").target == token.target
    rig.child_done(odd, token)
    assert rig.resolve("worker").target is None  # twice in a row
    other = router()
    token = other.subagent_launch("openhood", "worker").token
    other.child_done(
        SubagentResult("openhood", "error", True, "", "429", error_kind="provider"), token
    )
    assert other.resolve("worker").target is None


async def test_a_child_off_its_roles_model_is_recorded(
    child: Path,  # noqa: F811
    make: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pinned = make(script_of(agent_call("a")), subagent_args={"openhood": ["-m", "openai/x"]})
    events = await collect(pinned.agent)
    (note,) = crew_view(events)["notes"]
    assert (note["code"], note["role"]) == ("model_pinned", "worker")

    class Claude(subagent_harnesses.OpenhoodHarness):
        name = "claude"

    monkeypatch.setitem(subagent_harnesses.HARNESSES, "claude", Claude())
    events = await collect(make(script_of(agent_call("b", harness="claude"))).agent)
    (note,) = crew_view(events)["notes"]
    assert (note["code"], note["role"]) == ("outside_harness", "claude")


# ---------------------------------------------------------------- open and late parts


async def test_the_leader_is_told_once_about_open_parts_and_gets_late_results(
    child: Path,  # noqa: F811
    make: Any,
) -> None:
    session = make([step(agent_call("wait", background=True)), END, END, END])
    events = await collect(session.agent)
    assert crew_codes(events) == ["parts_open"]
    last = [e for e in events if isinstance(e, ContextAssembled)][-1].messages[-1]
    assert isinstance(last, UserMessage) and "Still running: a1" in last.text
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"

    (child / "gate").write_text("go", encoding="utf-8")
    await until(lambda: not session.children_running)
    events = await collect(session.agent, "sonra")
    assert crew_codes(events) == ["late_results"]
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert "done: wait" in started.task and started.request == "sonra"
    assert crew_codes(await collect(make([END]).agent)) == []  # nothing to say without parts


async def test_a_result_read_with_agent_output_is_not_told_again(make: Any) -> None:
    script = [
        step(agent_call("a", background=True)),
        step(call("agent_output", agent_id="a1")),  # waits by default
        END,
    ]
    events = await collect(make(script).agent)
    assert "done: a" in finished(events)[1] and crew_codes(events) == []


async def test_waiting_for_a_running_child_is_not_a_loop(make: Any) -> None:
    polls = [step(call("agent_output", str(n), agent_id="a1", wait_seconds=0)) for n in range(7)]
    events = await collect(
        make([step(agent_call("wait", background=True)), *polls, END, END]).agent
    )
    assert not [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "loop_guard"]
    assert all("running" in text for text in finished(events)[1:])


# ---------------------------------------------------------------- parts at the same time


def order(events: list[Event]) -> list[str]:
    return [e.call.id for e in events if isinstance(e, ToolFinished)]


def most_at_once(events: list[Event]) -> int:
    running, most = set[str](), 0
    for event in parts(events):
        (running.add if event.phase in ("started", "progress") else running.discard)(event.part_id)
        most = max(most, len(running))
    return most


async def test_foreground_parts_of_one_reply_run_together(child: Path, make: Any) -> None:  # noqa: F811
    calls = [agent_call(f"wait {n}", title=str(n)) for n in range(5)]
    agent = make(script_of(*calls)).agent
    seen: list[Event] = []

    async def run() -> None:
        async for event in agent.run("iş"):
            seen.append(event)

    task = asyncio.ensure_future(run())
    await until(lambda: len(parts(seen, "started")) == 3)
    await asyncio.sleep(0.4)
    states = [p["state"] for p in crew_view(seen)["parts"]]
    assert states == ["running"] * 3 + ["waiting"] * 2  # the rest queue, none fails
    (child / "gate").write_text("go", encoding="utf-8")
    await asyncio.wait_for(task, 30)
    assert order(seen) == [c.id for c in calls]
    assert all(f"done: wait {n}" in text for n, text in enumerate(finished(seen)))
    assert most_at_once(seen) == 3
    assert [p.title for p in parts(seen, "started")] == list("01234")


async def test_stopping_a_task_stops_every_part_and_starts_no_waiting_one(
    child: Path,  # noqa: F811
    make: Any,
) -> None:
    session = make(script_of(*[agent_call(f"wait {n}") for n in range(5)]))
    seen: list[Event] = []

    async def run() -> None:
        async for event in session.agent.run("iş"):
            seen.append(event)

    task = asyncio.ensure_future(run())
    await until(lambda: len(parts(seen, "started")) == 3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not session.children_running
    assert len(parts(seen, "stopped")) == 3
    await asyncio.sleep(0.3)
    assert len(argvs(child)) <= 3
    assert {p["state"] for p in crew_view(seen)["parts"]} == {"stopped"}


async def test_a_change_of_kind_settles_what_came_before(make: Any) -> None:
    calls = (
        call("list_dir", "1"),
        call("list_dir", "2", path="."),
        agent_call("a"),
        agent_call("b"),
        call("write_file", path="x.txt", content="x"),
        agent_call("c"),
        agent_call("d", background=True),
        call("agent_output", agent_id="a4"),
    )
    events = await collect(make(script_of(*calls)).agent)
    assert order(events) == [c.id for c in calls]
    ends = [e.call.id for e in events if isinstance(e, ToolFinished)]
    starts = [e.call_id for e in parts(events, "started")]
    assert starts == ["c-a", "c-b", "c-c", "c-d"] and ends[-1] == "c-agent_output"
    kinds = [(e.kind, getattr(e, "call_id", "") or e.call.id) for e in events
             if e.kind in ("tool_finished", "subagent_part")]  # type: ignore[union-attr]  # fmt: skip
    write = kinds.index(("tool_finished", "c-write_file"))
    assert kinds.index(("tool_finished", "c-b")) < write < kinds.index(("subagent_part", "c-c"))


async def test_two_messages_to_one_part_do_not_overlap(make: Any) -> None:
    script = [
        step(agent_call("a")),
        step(agent_call("b", session_id="s1"), agent_call("c", session_id="s1")),
        END,
    ]
    events = await collect(make(script).agent)
    assert most_at_once(events) == 1 and len(parts(events, "done")) == 3


# ---------------------------------------------------------------- cost


async def test_every_child_is_booked_once_however_it_ends(child: Path, make: Any) -> None:  # noqa: F811
    session = make([step(agent_call("crash")), END])
    await collect(session.agent)
    assert session.roles.session_cost == pytest.approx(0.25)
    assert session.roles.spent["worker"].cost_usd == pytest.approx(0.25)

    stopped = make([step(agent_call("wait", background=True)), END, END])
    events = await collect(stopped.agent)
    await until(lambda: any(p.cost_usd for p in [*parts(events), *stopped.flush_parts()]))
    assert await stopped.stop_children() == 1
    await until(lambda: stopped.roles.session_cost > 0)
    assert stopped.roles.session_cost == pytest.approx(0.25)

    unread = make([step(agent_call("a", background=True)), END, END, END])
    await collect(unread.agent)
    await until(lambda: unread.roles.session_cost > 0 and not unread.children_running)
    await collect(unread.agent, "sonra")  # reading it late does not book it again
    assert unread.roles.session_cost == pytest.approx(0.75)


async def test_the_cost_of_summaries_stays_in_the_part(make: Any) -> None:
    session = make(script_of(agent_call("compact")))
    events = await collect(session.agent)
    assert parts(events, "done")[0].cost_usd == pytest.approx(1.75)
    assert session.roles.session_cost == pytest.approx(1.75)


# ---------------------------------------------------------------- a stopped task


def test_a_late_end_is_no_part_of_the_next_task() -> None:
    events: list[Event] = [
        TaskStarted(task="bir"),
        part("started"),
        TaskFinished(reason="cancelled", steps=1),
        TaskStarted(task="iki"),
        part("stopped"),
        TaskFinished(reason="done", steps=1),
    ]
    view = crew_view(events)
    assert view["parts"] == [] and view["not_split"] is True


async def test_a_cancelled_task_records_how_its_parts_ended(make: Any) -> None:
    agent = make(script_of(agent_call("wait"))).agent
    seen: list[Event] = []

    async def run() -> None:
        async for event in agent.run("iş"):
            seen.append(event)

    task = asyncio.ensure_future(run())
    await until(lambda: parts(seen, "progress"))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert parts(seen, "stopped") and isinstance(seen[-1], TaskFinished)
    assert agent._drain_parts(0) == []  # pyright: ignore[reportPrivateUsage]


# ---------------------------------------------------------------- changes under a running part


async def test_a_running_part_keeps_layers_and_files_still(make: Any) -> None:
    session = make([step(agent_call("wait", background=True)), END, END])
    await collect(session.agent)
    tools = session.tools
    assert (await session.run("/anatomy -loop_guard")).failed
    assert (await session.run("/memory")).failed
    assert session.assign_role("worker", "openai/gpt-6-luna").failed
    assert session.apply_layers(frozenset()).failed
    assert session.tools is tools
    assert (await session.run("/undo")).text == copy.UNDO_PARTS_RUNNING

    await session.run("/new")  # nobody is left to work for
    await until(lambda: not session.children_running)
    assert session.flush_parts() == []
    assert not (await session.run("/anatomy -loop_guard")).failed


# ---------------------------------------------------------------- desktop


class Window:
    def __init__(self, service: DesktopService, client: Any) -> None:
        self.service, self.client = service, client

    async def call(self, method: str, url: str, body: Any = None, **params: str) -> Any:
        return await self.client.request(method, url, params={"token": TOKEN, **params}, json=body)


@pytest.fixture
async def window(child: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Window]:  # noqa: F811
    import httpx

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    root = child / "proje"
    root.mkdir()
    script = [step(agent_call("wait", background=True)), END, END]

    def build() -> ChatSession:
        return crew_session(root, script, [], "files")

    service = DesktopService(build(), build)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        yield Window(service, client)
    (child / "gate").write_text("go", encoding="utf-8")
    await service.aclose()


def open_blank(window: Window) -> Any:
    return window.service._new_tab()  # pyright: ignore[reportPrivateUsage]


async def test_a_crew_change_reaches_every_blank_tab_and_the_next_one(window: Window) -> None:
    first, second = open_blank(window), open_blank(window)
    window.service.home()  # a session is kept ready for the next tab
    body = {"role": "worker", "value": "openai/gpt-6-luna"}
    reply = await window.call("POST", "/api/crew/role", body, session=second.id)
    assert reply.json()["ok"] is True
    for entry in (first, second, open_blank(window)):
        assert entry.tab.session.anatomy.subagents and entry.tab.session.anatomy.model_roles
        assert window.service.snapshot(entry)["crewOn"] is True
        assert entry.tab.session.roles.resolve("worker").target == Target("openai", "gpt-6-luna")
    started = (await window.call("POST", "/api/sessions", {"text": "iş"})).json()["id"]
    assert started == first.id
    view = (await window.call("GET", f"/api/sessions/{started}/crew")).json()
    assert view["layers_on"] is True


async def test_the_page_shows_the_session_the_next_task_runs_in(window: Window) -> None:
    blank = open_blank(window)
    await blank.tab.session.run("/anatomy +subagents+model_roles")
    assert (await window.call("GET", "/api/crew")).json()["layers_on"] is True


@pytest.mark.parametrize("url", ["/api/crew/role", "/api/crew/apply"])
async def test_a_closed_session_is_not_found(window: Window, url: str) -> None:
    body = {"role": "worker", "value": "openai/gpt-6-luna", "main": False}
    assert (await window.call("POST", url, body, session="yok")).status_code == 404


@pytest.mark.parametrize("change", ["apply", "leader"])
async def test_a_task_sent_during_a_change_starts_with_the_new_crew(
    window: Window, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    entry = open_blank(window)
    session, gate = entry.tab.session, asyncio.Event()
    if change == "apply":
        picks = {
            "main": Pick(Target("openai", "gpt-6.2-sol"), "lider"),
            "worker": Pick(Target("openai", "gpt-6-luna"), "işçi"),
        }
        session.crew_setup.proposal = Proposal(picks, Target("openai", "gpt-6.2-sol"))
    slow = "_models_of"
    original = getattr(session, slow)

    async def held(*args: Any) -> Any:
        await gate.wait()
        return await original(*args)

    monkeypatch.setattr(session, slow, held)
    if change == "apply":
        work = window.service.apply_crew(entry.id)
    else:
        work = window.service.set_role(entry.id, "main", "openai/gpt-6.2-sol")
    changing = asyncio.ensure_future(work)
    await asyncio.sleep(0.05)
    assert window.service.send(entry.id, "iş")
    await asyncio.sleep(0.05)
    assert entry.tab.running and not session.agent.running
    gate.set()
    assert (await changing)["ok"] is True
    agent = session.agent
    await until(lambda: not entry.tab.running)
    assert session.agent is agent and any(isinstance(m, UserMessage) for m in agent.history)
    started = next(e for e in read_session(entry.tab.log_path) if isinstance(e, TaskStarted))
    if change == "apply":
        assert started.anatomy is not None and started.anatomy.subagents
    else:
        assert started.model == "gpt-6.2-sol"


async def test_stop_reaches_a_part_that_outlives_its_task(window: Window) -> None:
    entry = open_blank(window)
    await entry.tab.session.run("/anatomy +subagents+model_roles")
    window.service.send(entry.id, "iş")
    await until(lambda: not entry.tab.running)
    assert window.service.snapshot(entry)["working"] is True
    assert (await window.call("GET", f"/api/sessions/{entry.id}/review")).json()["busy"] is True
    body = {"role": "worker", "value": "openai/gpt-6-luna"}
    refused = await window.call("POST", "/api/crew/role", body, session=entry.id)
    assert refused.json() == {"ok": False, "text": copy.CREW_BUSY}
    notes = (await window.call("GET", f"/api/sessions/{entry.id}/crew")).json()["notes"]
    assert [n["text"] for n in notes] == [copy.CREW_NOTES["parts_open"]]
    await window.call("POST", f"/api/sessions/{entry.id}/stop")
    await until(lambda: not entry.tab.working)
    await until(lambda: entry.tab.view.crew.view()["parts"][0]["state"] == "stopped")


# ---------------------------------------------------------------- terminal


async def test_the_report_of_a_crew_session_can_be_written(make: Any) -> None:
    from openhood.cli.inspector import write_report

    session = make(script_of(agent_call("a", title="Başlık")))
    for event in await collect(session.agent):
        session.log.write(event)
    page = write_report(session.log.path).read_text(encoding="utf-8")
    assert "İşçi bitti · Başlık" in page and "gpt-6-luna" in page


async def test_the_plain_chat_prints_parts_that_ended_between_turns(
    child: Path,  # noqa: F811
    make: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = make([step(agent_call("wait", background=True, title="Arka")), END, END])
    await collect(session.agent)
    (child / "gate").write_text("go", encoding="utf-8")
    await until(lambda: not session.children_running)
    cli.show_parts(session)
    assert "İşçi bitti · Arka · Sonuç" in capsys.readouterr().out
    assert parts(read_session(session.log.path), "done")


async def test_the_screen_shows_and_stops_parts_between_turns(child: Path, make: Any) -> None:  # noqa: F811
    from openhood.cli.tui import ComposeInput, HarnessApp
    from openhood.cli.tui.widgets import TurnNote

    background = step(agent_call("wait", background=True, title="Arka"))
    session = make([background, END, END, step(agent_call("wait2", background=True)), END, END])
    app = HarnessApp(session)
    async with app.run_test(size=(140, 40)) as pilot:

        async def wait_for(condition: Any) -> None:
            for _ in range(1000):
                if condition():
                    return
                await pilot.pause(0.02)
            raise AssertionError("condition not reached")

        def notes() -> str:
            return " ".join(str(note.render()) for note in app.query(TurnNote))

        app.query_one(ComposeInput).focus()
        await pilot.press("x", "enter")
        await wait_for(lambda: session.children_running and not app.busy)
        (child / "gate").write_text("go", encoding="utf-8")
        await wait_for(lambda: "İşçi bitti" in notes())
        (child / "gate").unlink()
        await pilot.press("y", "enter")
        await wait_for(lambda: session.children_running and not app.busy)
        await pilot.press("escape")
        await wait_for(lambda: not session.children_running)
        await wait_for(lambda: "İşçi durdu" in notes())
