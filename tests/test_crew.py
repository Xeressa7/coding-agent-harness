"""Crew: roles, delegation by role, live progress of a child, the crew snapshot and its API.

The child is a stand-in script that prints stream-json lines; no real model and no network.
"""

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop import crew as crew_page
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core.advisor import AdvisorInputs, advise, candidate_rows
from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.crew import MAX_ACTIONS, CrewState, crew_view
from openhood.core.events import (
    Event,
    ModelReplied,
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.instructions import build_instructions
from openhood.core.permissions import PermissionManager, PermissionMode
from openhood.core.roles import CREW_ROLES, ROLES, RoleRouter, Target, parse_config
from openhood.core.session_log import SessionLogger, read_session
from openhood.llm import pricing
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools import subagent_harnesses
from openhood.tools.subagent import AGENT_DEPTH_ENV, AGENT_ROLE_ENV
from openhood.tools.subagent_progress import PartFeed, PartUpdate

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]


# ---------------------------------------------------------------- roles


def router(roles: Any = None, budgets: Any = None, main: Target | None = None) -> RoleRouter:
    chosen = main or Target("openai", "gpt-5.5")
    return RoleRouter(
        parse_config(roles, budgets),
        main=lambda: chosen,
        client=lambda t: ScriptedLLM([]),
        ready=lambda name: (True, ""),
    )


def takes(monkeypatch: pytest.MonkeyPatch, table: dict[str, tuple[str, ...]]) -> None:
    """Input types per model id; a model not named is unknown."""

    def found(provider: str | None, model: str | None) -> tuple[str, ...] | None:
        return table.get(model or "")

    monkeypatch.setattr(pricing, "input_types", found)


def test_the_role_ids_are_the_crew_and_the_side_jobs() -> None:
    assert ROLES == ("compact", "refine", "worker", "researcher", "designer", "reviewer")
    assert CREW_ROLES == ("worker", "researcher", "designer", "reviewer")


def test_crew_defaults_go_through_the_tiers() -> None:
    routes = {r: router().resolve(r) for r in CREW_ROLES}
    assert routes["worker"].target == Target("openai", "gpt-6.2-sol")
    assert routes["researcher"].target == Target("openai", "gpt-6-luna")
    assert routes["designer"].target == Target("openai", "gpt-6.2-sol")


def test_the_saved_subagent_setting_is_the_fallback_of_every_crew_role() -> None:
    rig = router({"subagent": "openai/gpt-6-luna", "reviewer": "openai/gpt-6.3-astra"})
    for role in ("worker", "researcher", "designer"):
        assert rig.resolve(role).target == Target("openai", "gpt-6-luna")
    assert rig.resolve("reviewer").target == Target("openai", "gpt-6.3-astra")


def test_the_subagent_budget_caps_the_crew_together() -> None:
    rig = router(budgets={"subagent": {"max_cost_usd": 1.0}})
    token = rig.subagent_launch("openhood", "worker").token
    child = subagent_harnesses.SubagentResult(
        "openhood", "success", False, "ok", total_cost_usd=2.0
    )
    rig.child_done(child, token)
    assert rig.spent["worker"].cost_usd == 2.0
    assert rig.resolve("researcher").target is None


def test_the_reviewer_does_not_take_the_workers_model_when_another_fits() -> None:
    rig = router()
    worker, reviewer = rig.resolve("worker"), rig.resolve("reviewer")
    assert reviewer.model.model != worker.model.model
    assert reviewer.action == "inherit"  # the main model is the other one here
    # main is the worker's model: another tier reviews
    same = router(main=Target("openai", "gpt-6.2-sol"))
    assert same.resolve("worker").model.model == "gpt-6.2-sol"
    assert same.resolve("reviewer").model.model != "gpt-6.2-sol"


def test_the_designer_gets_a_model_that_takes_images(monkeypatch: pytest.MonkeyPatch) -> None:
    takes(monkeypatch, {"gpt-6.2-sol": ("text",), "gpt-6-luna": ("text", "image")})
    route = router().resolve("designer")
    assert route.target == Target("openai", "gpt-6-luna")


def test_the_designer_stays_on_main_when_no_tier_takes_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    takes(monkeypatch, {m: ("text",) for m in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")})
    route = router().resolve("designer")
    assert route.target is None and "needs_image" in route.reason


def test_a_child_is_launched_with_its_roles_model_or_the_main_one() -> None:
    rig = router({"researcher": "openai/gpt-6-luna#low"})
    launch = rig.subagent_launch("openhood", "researcher")
    assert launch.flags == ["-m", "openai/gpt-6-luna", "--effort", "low"]
    assert (launch.provider, launch.model, launch.effort) == ("openai", "gpt-6-luna", "low")
    stays = router(main=Target("openai", "gpt-6.2-sol", "high"))
    stays.config = parse_config({"worker": "openai/gpt-6.2-sol"})
    launch = stays.subagent_launch("openhood", "worker")
    assert launch.flags == ["-m", "openai/gpt-6.2-sol", "--effort", "high"]


# ---------------------------------------------------------------- advisor


def advice_for(monkeypatch: pytest.MonkeyPatch, inputs: dict[str, tuple[str, ...]]) -> Any:
    takes(monkeypatch, inputs)
    return advise(AdvisorInputs(("openai",)))


def test_the_advisor_fills_every_crew_role(monkeypatch: pytest.MonkeyPatch) -> None:
    advice = advice_for(monkeypatch, {"gpt-6.2-sol": ("text", "image")})
    roles = advice.role_map()
    assert set(roles) == set(ROLES)
    assert roles["worker"] == roles["researcher"] == roles["compact"]
    assert roles["designer"] == "openai/gpt-6.2-sol"
    assert roles["reviewer"] != roles["worker"]


def test_no_designer_is_proposed_without_a_model_known_to_take_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "designer" not in advice_for(monkeypatch, {}).role_map()


def test_candidate_rows_list_served_models_and_their_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    takes(monkeypatch, {"gpt-6-luna": ("text", "image")})
    rows = {r.model: r for r in candidate_rows("openai", ("gpt-6-luna", "gpt-6.2-sol"))}
    assert set(rows) == {"gpt-6-luna", "gpt-6.2-sol"}
    assert rows["gpt-6-luna"].inputs == ("text", "image")
    assert rows["gpt-6.2-sol"].inputs is None


def test_input_types_come_from_the_catalog() -> None:
    from openhood.llm import catalog

    snap = catalog.parse_models_dev(
        {
            "openai": {
                "models": {
                    "seer": {
                        "cost": {"input": 1, "output": 2},
                        "modalities": {"input": ["text", "image", "video"], "output": ["text"]},
                    }
                }
            }
        }
    )
    again = catalog._load(catalog._dump(snap))  # pyright: ignore[reportPrivateUsage]
    pricing.use_catalog(again.prices, again.meta, again.context, inputs=again.inputs)
    assert pricing.input_types("openai", "seer") == ("text", "image", "video")
    assert pricing.input_types("chatgpt", "seer") == ("text", "image", "video")
    assert pricing.input_types("openai", "unheard-of") is None


# ---------------------------------------------------------------- the guidance text


def test_the_delegation_guidance_is_only_there_with_the_layer() -> None:
    off = build_instructions(get_preset("bash")).text()
    on = build_instructions(get_preset("bash+subagents")).text()
    assert "`agent`" not in off and "`agent`" in on
    for told in ("never ask the user", "independent changes", "broad search", "reviewer reads"):
        assert told in on
    assert "separate files" in on and "run the tests and checks yourself" in on


def test_a_child_gets_its_role_brief_and_no_delegation_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = build_instructions(get_preset("bash")).text()
    monkeypatch.setenv(AGENT_ROLE_ENV, "reviewer")
    assert build_instructions(get_preset("bash")).text() == plain  # a user session: ignored
    monkeypatch.setenv(AGENT_DEPTH_ENV, "1")
    child = build_instructions(get_preset("bash+subagents"))
    assert "reviewer" in [s.name for s in child.sections]
    assert "`agent`" not in child.text()


# ---------------------------------------------------------------- a stand-in child

CHILD = """\
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "role": os.environ.get("OPENHOOD_AGENT_ROLE")}) + "\\n")

def say(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)

def call(n):
    return {"id": f"t{n}", "name": "read_file", "arguments": "{}"}

prompt = next(a[8:] for a in argv if a.startswith("--print="))
say(kind="task_started", task=prompt, provider="openai", model="gpt-6-luna", effort="low")
say(kind="model_started", step=1)
say(kind="model_replied", step=1, text="", cost_usd=0.25,
    usage={"input_tokens": 100, "output_tokens": 10})
say(kind="tool_started", call=call(1), summary="README.md")
print("this line is not json", flush=True)
print('{"kind": "tool_started", "call": 7}', flush=True)
print("[1, 2]", flush=True)
gate = os.environ.get("FAKE_GATE")
while "wait" in prompt and not Path(gate).exists():
    time.sleep(0.02)
if "many" in prompt:
    for n in range(500):
        say(kind="tool_started", call=call(n), summary=f"file {n}")
if "compact" in prompt:
    say(kind="context_compacted", step=1, cost_usd=1.0)
if "refused" in prompt:
    say(type="result", subtype="error", is_error=True, error="429", error_kind="provider",
        session_id="s1", num_turns=1, total_cost_usd=0.25)
    sys.exit(1)
if "crash" in prompt:
    print("boom", file=sys.stderr)
    sys.exit(3)
say(kind="model_started", step=2)
say(kind="model_replied", step=2, text="x", cost_usd=0.5)
say(type="result", subtype="success", is_error=False, result="## Sonuç\\ndone: " + prompt,
    session_id="s1", num_turns=2, duration_ms=10, total_cost_usd=0.75,
    usage={"input_tokens": 300, "output_tokens": 30},
    permission_denials=[])
"""


@pytest.fixture
def child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", [sys.executable, str(script)])
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("FAKE_GATE", str(tmp_path / "gate"))
    monkeypatch.delenv(AGENT_DEPTH_ENV, raising=False)
    return tmp_path


def agent_call(prompt: str, **more: object) -> ToolCall:
    arguments = {"harness": "openhood", "prompt": prompt, **more}
    return ToolCall(id=f"c-{prompt}", name="agent", arguments=json.dumps(arguments))


def parent(root: Path, script: list[AssistantMessage]) -> Agent:
    anatomy = get_preset("files+subagents")
    tools = anatomy.tool_registry(root)
    return Agent(
        llm=ScriptedLLM(script),
        tools=tools,
        system_prompt="talimat",
        permissions=PermissionManager(root, tools, PermissionMode.BYPASS),
        anatomy=anatomy,
        root=root,
    )


def script_of(*calls: ToolCall) -> list[AssistantMessage]:
    return [AssistantMessage(tool_calls=calls), AssistantMessage(text="bitti")]


async def collect(agent: Agent, task: str = "iş") -> list[Event]:
    return [event async for event in agent.run(task)]


def parts(events: list[Event], phase: str | None = None) -> list[SubagentPart]:
    found = [e for e in events if isinstance(e, SubagentPart)]
    return found if phase is None else [e for e in found if e.phase == phase]


async def test_a_running_child_reports_while_it_runs(child: Path) -> None:
    agent = parent(child, script_of(agent_call("wait", role="researcher", title="Oku")))
    seen: list[Event] = []

    async def run() -> None:
        async for event in agent.run("iş"):
            seen.append(event)
            if isinstance(event, SubagentPart) and event.tool == "read_file":
                (child / "gate").write_text("go", encoding="utf-8")  # only now may it finish

    await asyncio.wait_for(run(), 30)
    started, done = parts(seen, "started")[0], parts(seen, "done")[0]
    assert (started.role, started.title, started.call_id) == ("researcher", "Oku", "c-wait")
    progress = next(p for p in parts(seen, "progress") if p.action)
    assert (progress.action, progress.steps, progress.cost_usd) == ("README.md", 1, 0.25)
    assert (progress.provider, progress.model, progress.effort) == ("openai", "gpt-6-luna", "low")
    assert (done.result, done.steps, done.cost_usd) == ("Sonuç", 2, 0.75)
    finished = next(e for e in seen if isinstance(e, ToolFinished))
    assert seen.index(done) < seen.index(finished)
    assert finished.result.content.endswith("--- result ---\n## Sonuç\ndone: wait")
    record = json.loads((child / "calls.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert record["argv"] == [
        "--print=wait",
        "--output-format",
        "stream-json",
        "--agent-role=researcher",
        "--agent-writes=",
    ]
    assert record["role"] == "researcher"


async def test_a_parts_tokens_follow_its_stream_and_result(child: Path) -> None:
    events = await asyncio.wait_for(collect(parent(child, script_of(agent_call("ok")))), timeout=30)
    assert any(p.tokens == 110 for p in parts(events, "progress"))
    (done,) = parts(events, "done")
    assert done.tokens == 330
    view = crew_view(events)
    assert (view["totals"]["steps"], view["totals"]["tokens"]) == (2, 330)


async def test_a_chatty_child_is_coalesced(child: Path) -> None:
    events = await asyncio.wait_for(
        collect(parent(child, script_of(agent_call("many")))), timeout=30
    )
    assert len(parts(events, "progress")) < 100
    assert parts(events)[-1].phase == "done"
    assert parts(events)[0].role == "worker" and parts(events)[0].title == "many"


async def test_a_crashed_child_is_a_failed_part(child: Path) -> None:
    events = await asyncio.wait_for(collect(parent(child, script_of(agent_call("crash")))), 30)
    (last,) = parts(events, "failed")
    assert "boom" in last.result or "code 3" in last.result
    assert last.cost_usd == 0.25 and last.steps == 1


async def test_a_background_child_is_stopped_as_a_part(child: Path) -> None:
    stop = ToolCall(id="c-stop", name="agent_stop", arguments=json.dumps({"agent_id": "a1"}))
    script = [
        AssistantMessage(tool_calls=(agent_call("wait", background=True),)),
        AssistantMessage(tool_calls=(stop,)),
        AssistantMessage(text="bitti"),
    ]
    events = await asyncio.wait_for(collect(parent(child, script)), 30)
    (last,) = parts(events, "stopped")
    assert last.background


async def test_two_parts_are_waiting_then_done(child: Path, tmp_path: Path) -> None:
    calls = (agent_call("a", title="Bir"), agent_call("b", role="reviewer", title="İki"))
    events = await asyncio.wait_for(collect(parent(child, script_of(*calls))), 30)
    log = SessionLogger(tmp_path / "log" / "s.jsonl")
    for event in events:
        log.write(event)
    assert parts(read_session(log.path)) == parts(events)
    first_reply = next(i for i, e in enumerate(events) if isinstance(e, ModelReplied))
    waiting = crew_view(events[: first_reply + 1])
    assert [p["state"] for p in waiting["parts"]] == ["waiting", "waiting"]
    assert [p["title"] for p in waiting["parts"]] == ["Bir", "İki"]
    view = crew_view(events)
    assert [(p["state"], p["role"]) for p in view["parts"]] == [
        ("done", "worker"),
        ("done", "reviewer"),
    ]
    assert view["totals"]["done"] == 2 and view["totals"]["cost_usd"] == 1.5
    assert view["not_split"] is False and view["leader"]["state"] == "done"


async def test_without_the_layer_there_are_no_parts(tmp_path: Path) -> None:
    anatomy = get_preset("files")
    tools = anatomy.tool_registry(tmp_path)
    assert tools.parts is None


# ---------------------------------------------------------------- the snapshot alone


def at(seconds: int) -> datetime:
    return datetime(2026, 12, 27, tzinfo=UTC) + timedelta(seconds=seconds)


def part(phase: str, **more: Any) -> SubagentPart:
    fields: dict[str, Any] = {
        "step": 1,
        "part_id": "p1",
        "call_id": "c1",
        "role": "worker",
        "title": "Parça",
        "harness": "openhood",
        "timestamp": at(1),
    }
    return SubagentPart(phase=phase, **{**fields, **more})  # type: ignore[arg-type]


def test_a_finished_task_without_a_part_says_it_was_not_split() -> None:
    started = TaskStarted(task="iş", provider="openai", model="gpt-5.5", timestamp=at(0))
    running = crew_view([started], now=at(5))
    assert running["not_split"] is False and running["leader"]["elapsed_s"] == 5
    done = crew_view([started, TaskFinished(reason="done", steps=1, timestamp=at(9))], now=at(90))
    assert done["not_split"] is True and done["leader"]["elapsed_s"] == 9
    assert done["parts"] == []


def test_a_cancelled_task_stops_its_foreground_parts_only() -> None:
    events: list[Event] = [
        TaskStarted(task="iş", timestamp=at(0)),
        part("started"),
        part("started", part_id="p2", call_id="c2", background=True),
        TaskFinished(reason="cancelled", steps=1, timestamp=at(4)),
    ]
    view = crew_view(events, now=at(10))
    assert [p["state"] for p in view["parts"]] == ["stopped", "running"]
    assert [p["elapsed_s"] for p in view["parts"]] == [3, 9]


def test_a_refused_launch_leaves_no_waiting_part() -> None:
    call = agent_call("x")
    events: list[Event] = [
        TaskStarted(task="iş", timestamp=at(0)),
        ModelReplied(step=1, text="", tool_calls=(call,)),
        ToolStarted(call=call, category="exec"),
    ]
    assert len(crew_view(events)["parts"]) == 1
    refused = {
        "kind": "tool_finished",
        "call": call,
        "result": {"tool_call_id": call.id, "content": "no", "is_error": True},
    }
    events.append(ToolFinished.model_validate(refused))
    assert crew_view(events)["parts"] == []


# ---------------------------------------------------------------- desktop

TOKEN = "belirtec"


def crew_session(
    root: Path,
    script: list[AssistantMessage],
    saved: list[Any],
    anatomy: str,
    **more: Any,
) -> ChatSession:
    async def served(provider: object) -> list[ModelInfo]:
        names = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")
        return [ModelInfo(slug=name, display_name=name) for name in names]

    return ChatSession(
        root=root,
        anatomy=get_preset(anatomy),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(script),
        load_models=served,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root.with_name(root.name + "-logs"),
        role_ready=lambda name: (name == "openai", "anahtar yok"),
        save_roles=lambda roles, main, layers, *_: saved.append((roles, main, tuple(layers))),
        permission_mode=PermissionMode.BYPASS,
        **more,
    )


class Desk:
    def __init__(
        self, service: DesktopService, client: httpx.AsyncClient, saved: list[Any]
    ) -> None:
        self.service, self.client, self.saved = service, client, saved

    async def get(self, url: str, **params: str) -> Any:
        reply = await self.client.get(url, params={"token": TOKEN, **params})
        assert reply.status_code == 200, (url, reply.status_code)
        return reply.json()

    async def post(self, url: str, **body: object) -> Any:
        reply = await self.client.post(url, params={"token": TOKEN}, json=body)
        assert reply.status_code == 200, (url, reply.status_code, reply.text)
        return reply.json()


@pytest.fixture
async def desk(child: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Desk]:
    takes(monkeypatch, {"gpt-6.2-sol": ("text", "image"), "gpt-6.3-astra": ("text",)})
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    project = child / "proje"
    project.mkdir()
    saved: list[Any] = []
    script = script_of(agent_call("wait", background=True, title="Arka"))
    session = crew_session(project, script, saved, "files+subagents")
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        yield Desk(service, client, saved)
    (child / "gate").write_text("go", encoding="utf-8")
    await service.aclose()


async def until(check: Any, seconds: float = 20.0) -> None:
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_the_crew_view_is_pushed_and_follows_a_child_after_the_turn(
    desk: Desk, child: Path
) -> None:
    queue = desk.service.subscribe()
    session_id = (await desk.post("/api/sessions", text="iş"))["id"]
    await until(lambda: not desk.service.session(session_id)["running"])  # type: ignore[index]
    view = await desk.get(f"/api/sessions/{session_id}/crew")
    (running,) = view["parts"]
    assert (running["state"], running["title"]) == ("running", "Arka")
    assert running["role_label"] == "İşçi" and running["state_label"] == "Çalışıyor"
    (child / "gate").write_text("go", encoding="utf-8")
    pushed: list[Any] = []

    def done() -> bool:
        while not queue.empty():
            message = queue.get_nowait()
            if message["type"] == "crew":
                pushed.append(message["data"])
        return (
            bool(pushed) and bool(pushed[-1]["parts"]) and pushed[-1]["parts"][0]["state"] == "done"
        )

    await until(done)
    assert pushed[-1]["totals"]["done"] == 1
    log = read_session(Path(desk.service.session(session_id)["logPath"]))  # type: ignore[index]
    assert parts(log)[-1].phase == "done"


async def test_the_crew_is_not_changed_under_a_running_task(desk: Desk, child: Path) -> None:
    session_id = (await desk.post("/api/sessions", text="iş"))["id"]
    tab = desk.service.opened[0].tab
    assert tab.running
    reply = await desk.client.post(
        "/api/crew/apply", params={"token": TOKEN, "session": session_id}, json={"main": False}
    )
    assert reply.json() == {"ok": False, "text": copy.CREW_BUSY}
    assert desk.saved == []
    await until(lambda: not tab.running)


async def test_a_left_conversation_forgets_its_parts(child: Path) -> None:
    feed = PartFeed()
    first = PartUpdate("p1", "c1", "worker", "t", "openhood")
    feed.push(first)
    feed.forget()
    feed.push(replace(first, phase="done"))
    assert feed.drain() == [] and not feed.busy


async def test_saved_roles_with_the_layers_closed_are_not_a_crew(desk: Desk) -> None:
    data = await desk.get("/api/crew")
    assert (data["status"], data["roles"], data["layers_on"]) == ("none", [], False)


async def test_candidates_say_why_one_does_not_fit(desk: Desk) -> None:
    data = await desk.get("/api/crew/candidates", role="designer")
    rows = {row["value"]: row for row in data["candidates"]}
    assert rows["openai/gpt-6.2-sol"]["suitable"] is True
    refused = rows["openai/gpt-6.3-astra"]
    assert refused["suitable"] is False and refused["reason"] == copy.CREW_NEEDS_IMAGE
    assert refused["inputs"] == {"image": False, "video": False, "audio": False}


async def test_setting_one_role_saves_it_and_opens_the_layers(desk: Desk) -> None:
    reply = await desk.post("/api/crew/role", role="worker", value="openai/gpt-6-luna")
    assert reply["ok"] is True
    assert desk.saved == [({"worker": "openai/gpt-6-luna"}, None, ("model_roles", "subagents"))]
    data = await desk.get("/api/crew")
    assert data["layers_on"] is True and data["status"] == "on"
    worker = next(r for r in data["roles"] if r["role"] == "worker")
    assert worker["model"] == "gpt-6-luna"


async def test_an_unusable_choice_is_refused(desk: Desk) -> None:
    for role, value in (
        ("designer", "openai/gpt-6.3-astra"),
        ("worker", "anthropic/claude-haiku-5-5"),
        ("worker", "nonsense"),
        ("boss", "openai/gpt-6-luna"),
    ):
        reply = await desk.post("/api/crew/role", role=role, value=value)
        assert reply["ok"] is False and reply["text"], (role, value)
    assert desk.saved == []


async def test_there_is_nothing_to_accept_before_a_proposal(desk: Desk) -> None:
    reply = await desk.post("/api/crew/apply")
    assert reply == {"ok": False, "text": copy.CREW_NO_PROPOSAL.replace("`", "")}
    assert desk.saved == []


# ---------------------------------------------------------------- terminal


async def test_the_running_tool_row_says_what_the_child_is_doing(child: Path) -> None:
    from openhood.cli.tui import ComposeInput, HarnessApp, ToolRow

    project = child / "tui"
    project.mkdir()
    call = agent_call("wait", role="researcher", title="Oku")
    session = crew_session(project, script_of(call), [], "files+subagents")
    app = HarnessApp(session)

    async with app.run_test(size=(140, 40)) as pilot:

        async def wait_for(condition: Any) -> None:
            for _ in range(1000):
                if condition():
                    return
                await pilot.pause(0.02)
            raise AssertionError("condition not reached")

        def rows() -> list[str]:
            return [row.plain for row in app.query(ToolRow)]

        app.query_one(ComposeInput).focus()
        await pilot.press("x", "enter")
        await wait_for(lambda: any("README.md" in row for row in rows()))
        assert any("Araştırmacı · README.md · 1. adım · $0.2500" in row for row in rows())
        (child / "gate").write_text("go", encoding="utf-8")
        await wait_for(lambda: not app.busy)
        assert not any("README.md" in row for row in rows())  # the finished row replaces it


# ---------------------------------------------------------------- the desktop's words


def test_the_leader_says_what_it_is_doing() -> None:
    assert copy.crew_headline("working", 4, 2, 0) == "İşi 4 parçaya böldü, sırayı veriyor"
    assert copy.crew_headline("working", 0, 0, 0) == "İşi kendisi yapıyor"
    assert copy.crew_headline("done", 0, 0, 0) == copy.DESKTOP_CREW_NOT_SPLIT
    assert "arka planda" in copy.crew_headline("done", 2, 1, 0)
    assert copy.crew_headline("done", 3, 0, 1) == "3 parçadan 1 tanesi takıldı"


def test_the_tally_names_only_the_states_in_use() -> None:
    counts = {"waiting": 1, "running": 2, "done": 1, "failed": 0, "stopped": 0}
    assert copy.crew_tally(counts) == "1 bitti · 2 çalışıyor · 1 bekliyor"


async def test_a_part_leaves_a_line_in_the_conversation(desk: Desk, child: Path) -> None:
    session_id = (await desk.post("/api/sessions", text="iş"))["id"]
    await until(lambda: not desk.service.session(session_id)["running"])  # type: ignore[index]

    def lines() -> list[Any]:
        snapshot = desk.service.session(session_id)
        assert snapshot is not None
        return [m for m in snapshot["messages"] if m["kind"] == "part"]

    assert [(m["role"], m["phase"]) for m in lines()] == [("worker", "started")]
    (child / "gate").write_text("go", encoding="utf-8")
    await until(lambda: len(lines()) == 2)
    assert lines()[-1]["phase"] == "done" and "Arka" in lines()[-1]["text"]
    view = await desk.get(f"/api/sessions/{session_id}/crew")
    assert view["totals"]["tally"] == "1 bitti" and view["leader"]["headline"]


async def test_the_role_rows_name_the_provider_shortly(desk: Desk) -> None:
    await desk.post("/api/crew/role", role="worker", value="openai/gpt-6-luna")
    data = await desk.get("/api/crew")
    worker = next(r for r in data["roles"] if r["role"] == "worker")
    assert worker["provider_label"] == copy.provider_label("openai")
    assert worker["training"] is False


def test_a_model_the_plan_cannot_carry_is_refused_in_a_few_words() -> None:
    assert copy.crew_over_plan(2) == "Plan kaldırmaz: ayda ~2 iş."
    assert copy.crew_over_plan(None) == "Plan kaldırmaz."


# ---------------------------------------------------------------- how the work unfolded


def reply(second: int, *calls: ToolCall, text: str = "") -> ModelReplied:
    return ModelReplied(step=1, text=text, tool_calls=calls, timestamp=at(second))


def hand(call_id: str, role: str, prompt: str) -> ToolCall:
    arguments = json.dumps({"role": role, "title": prompt, "prompt": prompt})
    return ToolCall(id=call_id, name="agent", arguments=arguments)


def told(call: ToolCall, text: str) -> ToolFinished:
    content = f"openhood · success\n--- result ---\n{text}"
    result = {"tool_call_id": call.id, "content": content}
    return ToolFinished.model_validate(
        {"kind": "tool_finished", "call": call, "result": result, "timestamp": at(9)}
    )


def story() -> list[Event]:
    """The leader looks, sends a researcher, then two workers, then the reviewer."""
    looks = ToolCall(id="r1", name="read_file", arguments="{}")
    a = hand("a", "researcher", "Bul")
    b, c = hand("b", "worker", "Düzelt bir"), hand("c", "worker", "Düzelt iki")
    d = hand("d", "reviewer", "Denetle")
    events: list[Event] = [
        TaskStarted(task="iş", provider="openai", model="gpt-6-luna", timestamp=at(0)),
        reply(1, looks),
        ToolStarted(call=looks, category="read"),
        reply(2, a),
    ]
    events += [part("started", part_id="pa", call_id="a", role="researcher")]
    events += [part("done", part_id="pa", call_id="a", role="researcher"), told(a, "3 yer var")]
    events += [reply(3, b, c, text="3 yeri düzelttiriyorum")]
    for call, key in ((b, "pb"), (c, "pc")):
        events += [part("started", part_id=key, call_id=call.id)]
        events += [part("done", part_id=key, call_id=call.id), told(call, "tamam")]
    events += [reply(4, d), part("started", part_id="pd", call_id="d", role="reviewer")]
    events += [part("done", part_id="pd", call_id="d", role="reviewer"), told(d, "sorun yok")]
    events += [reply(5, text="Bitti, testler geçti."), TaskFinished(reason="done", steps=5)]
    return events


def test_the_flow_keeps_the_order_the_work_happened_in() -> None:
    view = crew_view(story())
    assert [e["kind"] for e in view["flow"]] == ["leader", "round"] * 3 + ["leader"]
    first, one, second, two, _, _, last = view["flow"]
    assert (first["text"], first["steps"], one["parts"]) == ("", 1, ["a"])
    assert (second["text"], two["parts"]) == ("3 yeri düzelttiriyorum", ["b", "c"])
    assert last["final"] and last["text"] == "Bitti, testler geçti."
    researcher = view["parts"][0]
    assert (researcher["asked"], researcher["answer"]) == ("Bul", "3 yer var")


def test_every_task_of_a_session_stays_readable() -> None:
    state = CrewState()
    again = [TaskStarted(task="ikinci", timestamp=at(20)), reply(21, text="Tamam.")]
    for event in [*story(), *again, TaskFinished(reason="done", steps=1, timestamp=at(22))]:
        state.apply(event)
    latest = state.view()
    assert (latest["task"], latest["parts"], latest["flow"]) == (1, [], [])
    assert latest["not_split"] and [t["parts"] for t in latest["tasks"]] == [4, 0]
    earlier = state.view(task=0)
    assert earlier["totals"]["done"] == 4 and len(earlier["flow"]) == 7
    assert state.view(task=9)["task"] == 1


def test_a_refused_hand_out_leaves_nothing_in_the_flow() -> None:
    call = hand("x", "worker", "Yaz")
    events: list[Event] = [TaskStarted(task="iş", timestamp=at(0)), reply(1, call)]
    events.append(told(call, "olmadı"))
    assert crew_view(events)["flow"] == []


def test_the_leader_line_is_never_invented() -> None:
    assert copy.crew_looked(6, False) == "Projeye kendisi baktı · 6 adım"
    assert copy.crew_looked(2, True) == "Kendisi çalıştı · 2 adım"
    assert copy.crew_looked(0, False) == "Parçaları dağıttı"


def test_a_saved_log_tells_the_same_story_again(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "s.jsonl")
    for event in story():
        log.write(event)
    state = CrewState()
    for event in read_session(log.path):
        state.apply(event)
    state.settle()
    assert state.view()["flow"] == crew_view(story())["flow"]


# ---------------------------------------------------------------- what a part did


def trail(events: list[Event], *, settled: bool = False) -> Any:
    state = CrewState()
    for event in events:
        state.apply(event)
    if settled:
        state.settle()
    return crew_page.view(state)["parts"][0]["trail"]


def moves(*actions: tuple[str, str]) -> list[Event]:
    """A task whose one worker reported these calls and still runs."""
    call = hand("a", "worker", "Yaz")
    begun = [TaskStarted(task="iş", timestamp=at(0)), reply(1, call)]
    steps = [part("progress", part_id="p", call_id="a", tool=t, action=x) for t, x in actions]
    return [*begun, part("started", part_id="p", call_id="a"), *steps]


def test_the_steps_grow_in_order_while_the_part_runs() -> None:
    reads = [("read_file", "a.py"), ("read_file", "a.py"), ("read_file", "b.py")]
    shown = trail(moves(*reads, ("edit_file", "a.py")))
    assert [(r["verb"], r["label"], r["target"]) for r in shown["rows"]] == [
        ("read", "2 dosya okudu", "a.py, b.py"),
        ("write", "Düzenliyor", "a.py"),
    ]
    assert (shown["cut"], shown["note"]) == ("", "")


def test_only_the_latest_steps_are_kept_and_the_rest_counted() -> None:
    shown = trail(moves(*[("edit_file", f"{i}.py") for i in range(MAX_ACTIONS + 5)]))
    assert len(shown["rows"]) == MAX_ACTIONS and shown["rows"][0]["target"] == "5.py"
    assert shown["cut"] == copy.crew_steps_cut(5)


def test_a_slow_reader_loses_no_action() -> None:
    feed = PartFeed()
    first = PartUpdate("p", "a", "worker", "t", "openhood")
    feed.push(first)
    a, b = ("read_file", "a.py"), ("read_file", "b.py")
    for (tool, action), cost in ((("", ""), 0.1), (a, 0.1), (a, 0.2), (b, 0.2)):
        feed.push(replace(first, phase="progress", tool=tool, action=action, cost_usd=cost))
    assert [(u.action, u.cost_usd) for u in feed.drain()] == [
        ("", None),
        ("a.py", 0.2),
        ("b.py", 0.2),
    ]


@pytest.mark.parametrize("background", [False, True])
def test_a_reopened_session_reads_the_steps_from_the_childs_own_log(
    tmp_path: Path, background: bool
) -> None:
    log = SessionLogger(tmp_path / "child.jsonl")
    calls = [("read_file", "old.py", 0, False), ("read_file", "a.py", 3, False),
             ("search", "“x”", 3, False), ("edit_file", "a.py", 3, True)]  # fmt: skip
    for n, (name, target, second, failed) in enumerate(calls):  # old.py: before a follow-up
        call = ToolCall(id=f"k{n}", name=name, arguments="{}")
        log.write(ToolStarted(call=call, category="read", summary=target, timestamp=at(second)))
        result = {"tool_call_id": call.id, "content": "x", "is_error": failed}
        log.write(ToolFinished.model_validate({"call": call, "result": result}))
    events = moves(("read_file", "a.py"))
    events[2:] = [e.model_copy(update={"timestamp": at(2)}) for e in events[2:]]
    ended = part("done", part_id="p", call_id="a", tool="read_file", action="a.py")
    events.append(ended.model_copy(update={"timestamp": at(8)}))
    named: dict[str, Any] = {"log_path": str(log.path)}
    agent = hand("a", "worker", "Yaz")
    if background:
        events.append(told(agent, "").model_copy(update={"details": {"agent_id": "a1"}}))
        agent, named["agent_id"] = ToolCall(id="o", name="agent_output", arguments="{}"), "a1"
    events.append(told(agent, "tamam").model_copy(update={"details": named}))

    shown = trail(events, settled=True)
    assert [(r["label"], r["target"], r["bad"]) for r in shown["rows"]] == [
        ("Okudu", "a.py", False),
        ("Aradı", "“x”", False),
        ("Düzenleyemedi", "a.py", True),
    ]
    assert shown["note"] == ""

    log.path.unlink()
    left = trail(events, settled=True)
    assert [r["target"] for r in left["rows"]] == ["a.py"]
    assert left["note"] == copy.DESKTOP_CREW_STEPS_PARTIAL
