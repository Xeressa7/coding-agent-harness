"""The crew a model proposes: the list code prepares, the checks on the answer, the states of
the window and the terminal command. Fake model clients, no network."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_crew import TOKEN, Desk, router, takes, until

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.commands import ADVISE_LAYERS, ChatSession
from openhood.cli.desktop import crew as drawer
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core import capacity as gate
from openhood.core import crew_proposal
from openhood.core.advisor import candidate_rows
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.permissions import PermissionMode
from openhood.core.roles import Target, activate_plan_table, parse_config
from openhood.llm import live_plans, plan_table
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import get_provider
from openhood.messages import AssistantMessage, Message, TokenUsage, ToolSpec

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]

GO = "opencode-go"
SERVED = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")
CLAUDE = ("claude-opus-5-5", "claude-sonnet-5-5")
ROLE_NAMES = crew_proposal.PROPOSAL_ROLES


def answer(**changes: Any) -> str:
    picks: dict[str, Any] = {
        "main": {"model": "openai/gpt-6.3-astra", "effort": "high", "reason": "en güçlüsü"},
        "worker": {"model": "openai/gpt-6.2-sol", "effort": None, "reason": "kodu iyi yazar"},
        "researcher": {"model": "openai/gpt-6-luna", "effort": None, "reason": "ucuz okur"},
        "designer": {"model": "openai/gpt-6.2-sol", "effort": None, "reason": "görsel alır"},
        "reviewer": {"model": "openai/gpt-6-luna", "effort": None, "reason": "işçiden farklı"},
    }
    picks.update(changes)
    return json.dumps(picks, ensure_ascii=False)


class Model:
    """Answers the proposal prompt from a shared list; `gate` holds the answer back."""

    def __init__(self, replies: list[str]) -> None:
        self.replies, self.asked = replies, []  # type: ignore[var-annotated]
        self.gate = asyncio.Event()
        self.gate.set()
        self.built: list[tuple[str, str, str | None]] = []

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.asked.append(tuple(history))
        await self.gate.wait()
        usage = TokenUsage(input_tokens=1000, output_tokens=200)
        return AssistantMessage(text=self.replies.pop(0), usage=usage)


def session_for(
    root: Path,
    model: Model,
    saved: list[Any],
    closed: list[Any],
    ready: tuple[str, ...] = ("openai",),
) -> ChatSession:
    async def served(provider: object) -> list[ModelInfo]:
        efforts = [{"name": "low"}, {"name": "high"}]
        name = getattr(provider, "name", "")
        names = CLAUDE if name == "anthropic" else SERVED
        if name.startswith("opencode"):
            names = ("glm-5.3", "deepseek-v4.1-flash")
        return [ModelInfo(slug=n, display_name=n, efforts=efforts) for n in names]

    def make_llm(provider: Any, name: str, effort: str | None) -> Model:
        model.built.append((provider.name, name, effort))
        return model

    root.mkdir(exist_ok=True)
    return ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=make_llm,
        load_models=served,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root.with_name(root.name + "-logs"),
        role_ready=lambda name: (name in ready, "anahtar yok"),
        save_roles=lambda roles, main, layers, spares: saved.append(
            (roles, main, tuple(layers), spares)
        ),
        close_layers=lambda layers: closed.append(tuple(layers)),
        permission_mode=PermissionMode.BYPASS,
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> None:
    takes(monkeypatch, {"gpt-6.2-sol": ("text", "image"), "gpt-6.3-astra": ("text",),
                        "gpt-6-luna": ("text",)})  # fmt: skip
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")


class Window(Desk):
    model: Model
    closed: list[Any]


@pytest.fixture
async def window(tmp_path: Path, world: None) -> AsyncIterator[Window]:
    model, saved, closed = Model([answer()]), [], []  # type: ignore[var-annotated]
    session = session_for(tmp_path / "proje", model, saved, closed)
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        desk = Window(service, client, saved)
        desk.model, desk.closed = model, closed
        yield desk
    model.gate.set()
    await service.aclose()


async def settled(window: Window) -> dict[str, Any]:
    await until(lambda: not window.service._crew_setup.thinking)  # pyright: ignore
    return await window.get("/api/crew")


# ---------------------------------------------------------------- the list and the checks


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def go_listing(month_used: float = 36.0) -> list[crew_proposal.Listed]:
    data = Path(__file__).parent / "data" / "go_models.json"
    entries = json.loads(data.read_text(encoding="utf-8"))
    live_plans.use(GO, entries)
    activate_plan_table(plan_table.active())
    return crew_proposal.listing(
        {GO: candidate_rows(GO, tuple(e["id"] for e in entries))},
        {},
        capacity_of,
        {GO: (LimitWindow("ay", month_used, NOW + timedelta(days=2)),)},
        Target(GO, "glm-5.3"),
    )


def test_the_list_carries_price_allowance_tasks_and_window() -> None:
    listed = {m.model: m for m in go_listing()}
    line = listed["glm-5.3"].line
    assert "- opencode-go/glm-5.3 |" in line and "per 1M" in line
    assert "a month" in line and "tasks a month" in line
    assert "inputs: " in line and "released " in line
    assert listed["glm-5.3"].efforts


def capacity_of(target: Target, leader: bool) -> gate.Verdict:
    return gate.judge(target.provider, target.model, {}, gate_pct=20, min_tasks=30, leader=leader)


def test_the_capacity_gate_informs_but_does_not_refuse() -> None:
    # The fixed rule would keep GLM-5.3 out as leader (under 30 tasks left this month).
    leader = next(m for m in go_listing(64.0) if m.model == "glm-5.3")
    assert "main" not in leader.refused and "month 29" in leader.line
    empty = next(m for m in go_listing(96.0) if m.model == "glm-5.3")
    assert set(empty.refused) == set(ROLE_NAMES) and "under 5 tasks left" in empty.line


def test_the_prompt_says_when_each_window_resets() -> None:
    windows = {GO: (LimitWindow("ay", 64.0, NOW + timedelta(days=2)),
                    LimitWindow("5 saat", 3.0, NOW + timedelta(hours=4)))}  # fmt: skip
    listed = two_providers()
    text = crew_proposal.prompt(listed, {"chatgpt": "plus"}, windows, NOW)
    assert "month 64% used, resets in 2 days" in text
    assert "5-hour window 3% used, resets in 4 hours" in text
    assert "- chatgpt: plan plus; quota cannot be read" in text


def test_a_training_model_is_never_eligible() -> None:
    listed = go_listing()
    training = next(m for m in listed if m.model == "beam-contributor")
    assert set(training.refused) == set(ROLE_NAMES) and "NOT FOR any role" in training.line
    given = {r: {"model": training.id, "effort": None, "reason": "ucuz"} for r in ROLE_NAMES}
    picks, problems = crew_proposal.check(given, listed)
    assert picks == {} and len(problems) == len(ROLE_NAMES)


def test_chatgpt_quota_is_said_to_be_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    takes(monkeypatch, {})
    (found,) = crew_proposal.listing(
        {"chatgpt": candidate_rows("chatgpt", ("gpt-6.2-sol",))[:1]},
        {},
        lambda target, leader: gate.Verdict(target.provider, target.model, None),
        {},
        Target("chatgpt", "gpt-6.2-sol"),
    ) or [None]
    assert found is None or "quota not readable" in found.line


def plain_listing() -> list[crew_proposal.Listed]:
    return [
        crew_proposal.Listed("openai", "a", "a", ("low",), {"designer": "needs_image"}),
        crew_proposal.Listed("openai", "b", "b", (), {}),
        crew_proposal.Listed("openai", "c", "c", (), {"main": "exhausted"}),
    ]


@pytest.mark.parametrize(
    ("role", "entry", "word"),
    [
        ("worker", {"model": "openai/zzz", "reason": "x"}, "not an id"),
        ("worker", {"model": "openai/a", "effort": "max", "reason": "x"}, "effort"),
        ("designer", {"model": "openai/a", "reason": "x"}, "no image input"),
        ("main", {"model": "openai/c", "reason": "x"}, "quota"),
        ("reviewer", {"model": "openai/a", "reason": "x"}, "family"),
        ("researcher", {"model": "openai/b"}, "reason"),
        ("researcher", None, "missing"),
    ],
)
def test_each_broken_rule_is_named(role: str, entry: Any, word: str) -> None:
    good = {
        "main": {"model": "openai/b", "reason": "x"},
        "worker": {"model": "openai/a", "effort": "low", "reason": "x"},
        "researcher": {"model": "openai/b", "reason": "x"},
        "designer": {"model": "openai/b", "reason": "x"},
        "reviewer": {"model": "openai/b", "reason": "x"},
    }
    assert crew_proposal.check(good, plain_listing())[1] == []
    good[role] = entry
    (problem,) = crew_proposal.check(good, plain_listing())[1]
    assert problem.startswith(f"{role}:") and word in problem


async def test_a_broken_answer_is_asked_again_once_naming_the_problem() -> None:
    good = {r: {"model": "openai/b", "reason": "x"} for r in ROLE_NAMES}
    good["reviewer"] = {"model": "openai/a", "reason": "x"}
    model = Model(["kadro yok", json.dumps(good)])
    picks, usages = await crew_proposal.ask(model, plain_listing())
    assert set(picks) == set(ROLE_NAMES) and len(usages) == 2
    assert "not a JSON object" in model.asked[1][-1].text  # type: ignore[union-attr]

    model = Model(["yok", "yine yok"])
    with pytest.raises(crew_proposal.ProposalFailed) as failed:
        await crew_proposal.ask(model, plain_listing())
    assert failed.value.code == "invalid" and len(model.asked) == 2


async def test_a_silent_model_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crew_proposal, "TIME_LIMIT_SECONDS", 0.01)
    model = Model([])
    model.gate.clear()
    with pytest.raises(crew_proposal.ProposalFailed) as failed:
        await crew_proposal.ask(model, plain_listing())
    assert failed.value.code == "timeout"


# ---------------------------------------------------------------- the window


async def test_no_crew_until_asked(window: Window) -> None:
    data = await window.get("/api/crew")
    assert (data["status"], data["roles"], data["proposed_by"]) == ("none", [], None)
    assert data["proposal"] == {} and "error" not in data
    assert window.model.asked == []


async def test_propose_edit_accept_and_turn_off(window: Window) -> None:
    queue = window.service.subscribe()
    window.model.gate.clear()
    assert (await window.post("/api/crew/propose"))["ok"] is True
    data = await window.get("/api/crew")
    assert (data["status"], data["roles"]) == ("thinking", [])
    again = await window.post("/api/crew/propose")
    assert again == {"ok": False, "text": copy.CREW_ALREADY_THINKING}
    window.model.gate.set()
    data = await settled(window)
    assert data["status"] == "proposed" and data["layers_on"] is False
    assert data["proposed_by"]["provider"] == "openai" and "Maliyet" in data["cost_text"]
    rows = {row["role"]: row for row in data["roles"]}
    assert list(rows) == list(ROLE_NAMES)
    assert rows["worker"]["reason"] == "kodu iyi yazar" and rows["main"]["effort"] == "high"
    assert window.saved == []
    assert window.model.built[-1][:2] == ("openai", "gpt-5.5")  # the main model proposes
    assert rows["main"]["fallback"] is None and data["plans"] == []
    pushed = [queue.get_nowait()["type"] for _ in range(queue.qsize())]
    assert pushed.count("crew_setup") >= 2  # thinking, then proposed

    reply = await window.post("/api/crew/role", role="researcher", value="openai/gpt-6.2-sol")
    assert reply["ok"] is True and window.saved == []
    rows = {r["role"]: r for r in (await window.get("/api/crew"))["roles"]}
    assert rows["researcher"]["model"] == "gpt-6.2-sol"
    assert rows["researcher"]["reason"] == copy.CREW_PICKED

    assert (await window.post("/api/crew/apply"))["ok"] is True
    ((roles, main, layers, spares),) = window.saved
    assert spares == {}  # one provider: nobody to stand in from elsewhere
    assert main == "openai/gpt-6.3-astra#high" and layers == ADVISE_LAYERS
    assert roles == {
        "worker": "openai/gpt-6.2-sol",
        "researcher": "openai/gpt-6.2-sol",
        "designer": "openai/gpt-6.2-sol",
        "reviewer": "openai/gpt-6-luna",
    }
    data = await window.get("/api/crew")
    assert data["status"] == "on" and data["layers_on"] is True
    rows = {row["role"]: row for row in data["roles"]}
    assert rows["main"]["model"] == "gpt-6.3-astra" and rows["main"]["reason"] == "en güçlüsü"
    assert rows["reviewer"]["reason"] == "işçiden farklı"
    assert rows["researcher"]["reason"] == copy.CREW_PICKED
    assert data["proposed_by"] is not None

    assert (await window.post("/api/crew/off"))["ok"] is True
    data = await window.get("/api/crew")
    assert (data["status"], data["layers_on"], data["roles"]) == ("none", False, [])
    assert window.closed == [ADVISE_LAYERS]
    assert window.service._spare.anatomy.name == "files"  # pyright: ignore


async def test_a_dismissed_proposal_writes_nothing(window: Window) -> None:
    await window.post("/api/crew/propose")
    await settled(window)
    assert (await window.post("/api/crew/dismiss"))["ok"] is True
    data = await window.get("/api/crew")
    assert (data["status"], data["roles"]) == ("none", [])
    reply = await window.post("/api/crew/apply")
    assert reply["ok"] is False and window.saved == []


async def test_an_answer_that_arrives_after_a_dismiss_is_dropped(window: Window) -> None:
    window.model.gate.clear()
    await window.post("/api/crew/propose")
    await until(lambda: bool(window.model.asked))
    await window.post("/api/crew/dismiss")
    window.model.gate.set()
    await asyncio.sleep(0.05)
    assert (await window.get("/api/crew"))["status"] == "none"


async def test_a_failure_is_said_and_no_crew_replaces_it(window: Window) -> None:
    window.model.replies[:] = ["yok", "yok"]
    await window.post("/api/crew/propose")
    data = await settled(window)
    assert (data["status"], data["roles"]) == ("none", [])
    assert data["error"] == copy.crew_proposal_failed("invalid")
    assert window.saved == []


# ---------------------------------------------------------------- the terminal and settings


async def test_the_terminal_shows_the_proposal_and_accepts_it(tmp_path: Path, world: None) -> None:
    saved: list[Any] = []
    session = session_for(tmp_path / "uc", Model([answer()]), saved, [])
    refused = await session.run("/model advise apply")
    assert refused.failed and refused.text == copy.CREW_NO_PROPOSAL
    reply = await session.run("/model advise")
    assert reply.title == copy.CREW_PROPOSAL_TITLE
    assert "kodu iyi yazar" in reply.text and "openai/gpt-6.2-sol" in reply.text
    assert "Maliyet" in reply.text and saved == []
    done = await session.run("/model advise apply")
    assert not done.failed and (session.model, session.effort) == ("gpt-6.3-astra", "high")
    assert saved[0][1] == "openai/gpt-6.3-astra#high"


def test_saved_settings_take_the_leaders_effort_and_lose_only_the_crew_layers(
    settings_file: Path,
) -> None:
    cli.save_settings(Settings(anatomy="files+memory"))
    cli.remember_roles({"worker": "openai/gpt-6-luna"}, "openai/gpt-6.3-astra#high", ADVISE_LAYERS)
    saved = cli.load_settings()
    assert (saved.model, saved.effort) == ("gpt-6.3-astra", "high")
    cli.forget_layers(ADVISE_LAYERS)
    anatomy = get_preset(cli.load_settings().anatomy or "files")
    assert anatomy.memory and not anatomy.model_roles and not anatomy.subagents


# ---------------------------------------------------------------- fallbacks and plans


def two_providers() -> list[crew_proposal.Listed]:
    return [
        crew_proposal.Listed("chatgpt", "gpt-6.2-sol", "a", (), {}, True),
        crew_proposal.Listed(GO, "glm-5.3", "b", ("high",), {}),
        crew_proposal.Listed(GO, "deepseek-v4.1-flash", "c", (), {}),
    ]


def two_provider_answer() -> dict[str, Any]:
    spare = {"model": f"{GO}/glm-5.3", "effort": "high", "reason": "kota biterse"}
    deep = {"model": f"{GO}/deepseek-v4.1-flash", "reason": "ucuz"}
    sol = {"model": "chatgpt/gpt-6.2-sol", "reason": "güçlü", "fallback": spare}
    return {"main": sol, "worker": deep, "researcher": deep, "designer": deep,
            "reviewer": {"model": f"{GO}/glm-5.3", "reason": "başka aile"}}  # fmt: skip


@pytest.mark.parametrize(
    ("role", "change", "word"),
    [
        ("main", {"fallback": None}, "fallback from another provider is required"),
        ("main", {"fallback": {"model": "chatgpt/gpt-6.2-sol", "reason": "x"}}, "another provider"),
        ("researcher", {"model": "chatgpt/gpt-6.2-sol"}, "cannot be read"),
        ("reviewer", {"model": f"{GO}/deepseek-v4.1-flash"}, "family"),
    ],
)
def test_fallback_and_family_rules(role: str, change: dict[str, Any], word: str) -> None:
    listed, given = two_providers(), two_provider_answer()
    picks, problems = crew_proposal.check(given, listed)
    assert problems == [] and picks["main"].fallback == Target(GO, "glm-5.3", "high")
    given[role] = {**given[role], **change}
    (problem,) = crew_proposal.check(given, listed)[1]
    assert problem.startswith(role) and word in problem


def test_the_prompt_says_the_plan_or_that_it_is_unknown() -> None:
    text = crew_proposal.prompt(two_providers(), {"chatgpt": None, GO: "go"})
    assert "- chatgpt: plan unknown" in text and f"- {GO}: plan go" in text
    assert "ChatGPT üyeliğin" in text and "havuz" in text  # the examples and the ban


async def test_fallbacks_are_shown_and_accepted_with_the_roles(
    tmp_path: Path, world: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    spare = {"model": "anthropic/claude-opus-5-5", "effort": None, "reason": "kota biterse"}
    lead = {"model": "openai/gpt-6.3-astra", "reason": "güçlü", "fallback": spare}
    other = {"model": "anthropic/claude-sonnet-5-5", "reason": "başka aile"}
    replies = [answer(main=lead, reviewer=other)]
    saved: list[Any] = []
    session = session_for(tmp_path / "iki", Model(replies), saved, [], ("openai", "anthropic"))
    reply = await session.run("/model advise")
    assert "Yedek" in reply.text and "anthropic/claude-opus-5-5" in reply.text, reply.text
    assert not (await session.run("/model advise apply")).failed
    assert saved[0][3] == {"main": "anthropic/claude-opus-5-5"}
    assert session.roles.fallback_for("main") == Target("anthropic", "claude-opus-5-5")


def test_a_part_takes_the_stored_fallback_while_its_provider_is_out() -> None:
    held: dict[str, object] = {}
    rig = router({"worker": "openai/gpt-6.2-sol"}, main=Target("openai", "gpt-5.5"))
    rig.config = parse_config(
        {"worker": "openai/gpt-6.2-sol"}, fallbacks={"worker": "anthropic/claude-sonnet-5-5"}
    )
    rig._held = lambda: held  # pyright: ignore[reportPrivateUsage]
    rig._ready = lambda name: (True, "")  # pyright: ignore[reportPrivateUsage]
    assert rig.subagent_launch("openhood", "worker").flags[1] == "openai/gpt-6.2-sol"
    held["openai"] = object()
    launch = rig.subagent_launch("openhood", "worker")
    assert launch.flags[1] == "anthropic/claude-sonnet-5-5"
    assert launch.token.reason == "quota_fallback: openai"  # the chat words it
    held["anthropic"] = object()
    assert rig.subagent_launch("openhood", "worker").flags[1] == "openai/gpt-6.2-sol"


async def test_the_plan_is_told_and_set_from_the_window(tmp_path: Path, world: None) -> None:
    stored: list[Any] = []
    session = session_for(tmp_path / "plan", Model([]), [], [], ("openai", "chatgpt"))
    session._save_plan = lambda provider, plan: stored.append((provider, plan))  # pyright: ignore
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        desk = Desk(service, client, [])
        (row,) = (await desk.get("/api/crew"))["plans"]
        assert row == {"provider": "chatgpt", "plan": None, "options": ["plus", "pro", "team"]}
        assert (await desk.post("/api/crew/plan", provider="chatgpt", plan="max"))["ok"] is False
        assert (await desk.post("/api/crew/plan", provider="chatgpt", plan="plus"))["ok"] is True
        assert (await desk.get("/api/crew"))["plans"][0]["plan"] == "plus"
        assert stored == [("chatgpt", "plus")]
    await service.aclose()


def test_saved_settings_keep_the_fallbacks_and_the_plan() -> None:
    cli.remember_roles({}, None, ADVISE_LAYERS, {"main": "opencode-go/glm-5.3#high"})
    cli.remember_plan("chatgpt", "plus")
    saved = cli.load_settings()
    read = parse_config(plan=saved.plan, fallbacks=saved.role_fallbacks)
    assert read.fallbacks == {"main": Target(GO, "glm-5.3", "high")}
    assert read.plan.chatgpt == "plus" and not read.problems


async def test_zen_is_left_out_when_go_is_connected(
    tmp_path: Path, world: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key-not-used")
    for main in ("openai", "opencode"):
        model = Model(["yok", "yok"])
        session = session_for(tmp_path / main, model, [], [], ("openai", "opencode", "opencode-go"))
        session.provider = get_provider(main)
        await session.run("/model advise")
        text = model.asked[0][0].text  # type: ignore[union-attr]
        assert "- opencode-go/" in text
        assert ("- opencode/" in text) is (main == "opencode")


def test_chatgpt_models_show_how_fast_each_uses_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    takes(monkeypatch, {})
    names = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")
    listed = crew_proposal.listing(
        {"chatgpt": candidate_rows("chatgpt", names)},
        {},
        capacity_of,
        {},
        Target("chatgpt", "gpt-6.2-sol"),
    )
    lines = {m.model: m.line for m in listed}
    shown = {n: int(line.split("uses ")[1].split("x")[0]) for n, line in lines.items()}
    assert shown["gpt-6-luna"] == 1 < shown["gpt-6.2-sol"] < shown["gpt-6.3-astra"]


async def test_the_drawer_does_not_refuse_by_the_capacity_gate(window: Window) -> None:
    live_go = json.loads((Path(__file__).parent / "data" / "go_models.json").read_text("utf-8"))
    live_plans.use(GO, live_go)
    activate_plan_table(plan_table.active())
    session = window.service._spare  # pyright: ignore
    session.roles.windows = lambda provider=None: [LimitWindow("ay", 64.0)]
    row = next(r for r in candidate_rows(GO, ("glm-5.3",)))
    assert not session.roles.verdict(Target(GO, "glm-5.3"), leader=True).ok  # the old gate
    assert drawer._why_not(session, "main", row, "") == ""  # pyright: ignore
    session.roles.windows = lambda provider=None: [LimitWindow("ay", 96.0)]
    assert drawer._why_not(session, "main", row, "") == copy.CREW_EXHAUSTED  # pyright: ignore
