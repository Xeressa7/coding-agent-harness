"""The crew a model proposes: the list code prepares, the checks on the answer, the states of
the window and the terminal command. Fake model clients, no network."""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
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
from openhood.core.advisor import Candidate, candidate_rows
from openhood.core.anatomy import get_preset
from openhood.core.capability import CapabilityFacts
from openhood.core.config import Settings
from openhood.core.permissions import PermissionMode
from openhood.core.roles import Target, activate_plan_table, parse_config
from openhood.llm import live_plans, plan_table
from openhood.llm.base import Effort, ModelInfo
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
    anatomy_name: str = "files",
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
        anatomy=get_preset(anatomy_name),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=make_llm,
        load_models=served,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root.with_name(root.name + "-logs"),
        role_ready=lambda name: (name in ready, "anahtar yok"),
        save_roles=lambda roles, main, layers, spares=None: saved.append(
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
        "reviewer": {"model": "openai/c", "reason": "x"},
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

    model = Model(["yok", "yine yok", "hala yok"])
    with pytest.raises(crew_proposal.ProposalFailed) as failed:
        await crew_proposal.ask(model, plain_listing())
    assert failed.value.code == "invalid" and len(model.asked) == 3


def test_a_capable_independent_reviewer_may_be_omitted_when_none_exists() -> None:
    listed = _cap_list(("alpha-lead", 60), ("beta-worker", 60), ("gamma-review", 40))
    given = {
        "main": {"model": "openai/alpha-lead", "reason": "listelenen skor yüksek"},
        "worker": {"model": "openai/beta-worker", "reason": "listelenen skor yüksek"},
        "researcher": {"model": "openai/beta-worker", "reason": "listelenen skor yüksek"},
        "designer": {"model": "openai/beta-worker", "reason": "görsel alır"},
    }
    picks, problems = crew_proposal.check(given, listed)
    assert problems == [] and "reviewer" not in picks


def test_omitting_a_reviewer_is_rejected_when_an_eligible_one_exists() -> None:
    listed = _cap_list(("alpha-lead", 60), ("beta-worker", 55), ("gamma-review", 55))
    given = {
        "main": {"model": "openai/alpha-lead", "reason": "listelenen skor yüksek"},
        "worker": {"model": "openai/beta-worker", "reason": "listelenen skor yüksek"},
        "researcher": {"model": "openai/beta-worker", "reason": "listelenen skor yüksek"},
        "designer": {"model": "openai/beta-worker", "reason": "görsel alır"},
    }
    _, problems = crew_proposal.check(given, listed)
    assert any("reviewer" in problem and "missing" in problem for problem in problems)


async def test_a_third_answer_can_fix_the_last_rule_violation() -> None:
    good = {r: {"model": "openai/b", "reason": "x"} for r in ROLE_NAMES}
    good["reviewer"] = {"model": "openai/c", "reason": "x"}
    model = Model(["yok", "yok", json.dumps(good)])
    picks, usages = await crew_proposal.ask(model, plain_listing())
    assert set(picks) == set(ROLE_NAMES) and len(usages) == 3
    assert len(model.asked) == 3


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
    assert list(rows) == [role for role in ROLE_NAMES if role != "researcher"]
    assert rows["worker"]["reason"] == "kodu iyi yazar" and rows["main"]["effort"] == "high"
    assert window.saved == []
    assert window.model.built[-1][:2] == ("openai", "gpt-5.5")  # the main model proposes
    assert rows["main"]["fallback"] is None and data["plans"] == []
    pushed = [queue.get_nowait()["type"] for _ in range(queue.qsize())]
    assert pushed.count("crew_setup") >= 2  # thinking, then proposed

    refused = await window.post("/api/crew/role", role="researcher", value="openai/gpt-6.2-sol")
    assert refused == {"ok": False, "text": copy.CREW_NO_WEB} and window.saved == []
    reply = await window.post("/api/crew/role", role="worker", value="openai/gpt-6-luna")
    assert reply["ok"] is True and window.saved == []
    rows = {r["role"]: r for r in (await window.get("/api/crew"))["roles"]}
    assert rows["worker"]["model"] == "gpt-6-luna"
    assert rows["worker"]["reason"] == copy.CREW_PICKED

    assert (await window.post("/api/crew/apply"))["ok"] is True
    ((roles, main, layers, spares),) = window.saved
    assert spares == {}  # one provider: nobody to stand in from elsewhere
    assert main == "openai/gpt-6.3-astra#high" and layers == ADVISE_LAYERS
    assert roles == {
        "worker": "openai/gpt-6-luna",
        "designer": "openai/gpt-6.2-sol",
        "reviewer": "openai/gpt-6-luna",
    }
    data = await window.get("/api/crew")
    assert data["status"] == "on" and data["layers_on"] is True
    rows = {row["role"]: row for row in data["roles"]}
    assert rows["main"]["model"] == "gpt-6.3-astra" and rows["main"]["reason"] == "en güçlüsü"
    assert rows["reviewer"]["reason"] == "işçiden farklı"
    assert "researcher" not in roles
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
    window.model.replies[:] = ["yok", "yok", "yok"]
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
    assert refused.failed and refused.text == copy.ADVISE_NO_DRAFT
    reply = await session.run("/model advise --propose")
    assert reply.title == copy.ADVISE_TITLE
    assert "openai/gpt-6.2-sol" in reply.text and "openai/gpt-6.3-astra" in reply.text
    assert reply.data is not None and reply.data["draft_selected"] is True
    assert reply.data["draft"]["source"] == "llm" and saved == []
    assert "kodu iyi yazar" not in reply.text  # LLM rationale is not evidence
    done = await session.run("/model advise apply main")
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
    assert "havuz" in text  # the banned-word rule
    assert "ChatGPT" not in text and "Plus" not in text and "OpenAI" not in text


def test_the_prompt_states_the_effort_quota_family_and_not_for_rules() -> None:
    text = " ".join(crew_proposal.prompt(two_providers(), {"chatgpt": None, GO: "go"}).split())
    assert 'only "NOT FOR" forbids' not in text
    assert 'the "NOT FOR" line plus the mandatory role, effort and quota rules' in text
    assert "another model family than both the worker's and the leader's" in text
    assert "Effort: choose one of the model's listed levels or null." in text
    assert "Never invent a level" in text and "if the model lists no levels, use null" in text
    assert "never promise that it will last" in text
    assert "say that the quota cannot be read or that it is a risk" in text
    assert '"en yetenekli" or "üstün"' in text
    assert "For the researcher, a larger context window alone is not research quality." in text


def test_the_prompt_is_neutral_and_defines_roles_evidence_and_cost_aware_effort() -> None:
    text = " ".join(crew_proposal.prompt(two_providers(), {"chatgpt": None, GO: "go"}).split())
    for banned in ("ChatGPT", "Plus", "OpenAI"):
        assert banned not in text
    assert "external research" in text and "does NOT explore the repository" in text
    assert "web search/fetch tools" in text and "researcher role is unavailable" in text
    assert "marketing description is a vendor claim only" in text
    assert "Context window is a requirement, not a quality score." in text
    assert "leader must be top-tier and must not be weaker than the worker" in text
    assert "omit that role from the answer" in text
    assert 'Never choose "none"' in text
    assert "cheap or free models use high by default" in text
    assert "on mid-cost models use high for the leader and reviewer" in text
    assert "on expensive models use base for every role" in text
    assert (
        "high on every role is intentional there because the marginal cost of more effort" in text
    )
    assert "when the cost is unknown use base" in text
    assert "do not use one level for every model or role" not in text
    assert "mid-cost is the band where effort varies by role" in text
    assert "already discounted for missing signals" in text
    assert "coverage percentage is shown" in text
    assert "facts on a line are verified evidence" in text
    assert "never infer quality from a model's name" in text.lower()
    assert "cite a listed benchmark fact" in text.lower()
    assert "effort hints:" in text
    assert "if another provider" not in text.lower()  # no provider-specific plan branch


def test_effort_errors_name_no_levels_and_a_wrong_level() -> None:
    listed = plain_listing()
    base = {
        "main": {"model": "openai/b", "reason": "x"},
        "worker": {"model": "openai/b", "effort": "low", "reason": "x"},
        "researcher": {"model": "openai/b", "reason": "x"},
        "designer": {"model": "openai/b", "reason": "x"},
        "reviewer": {"model": "openai/c", "reason": "x"},
    }
    (problem,) = crew_proposal.check(base, listed)[1]
    assert problem == "worker: effort of openai/b must be null only (the model lists no levels)"
    wrong = {**base, "worker": {"model": "openai/a", "effort": "max", "reason": "x"}}
    (problem,) = crew_proposal.check(wrong, listed)[1]
    assert problem == "worker: effort of openai/a must be one of: low or null"


@pytest.mark.parametrize(
    "phrase",
    [
        "yetecek",
        "yetecektir",
        "yeter",
        "rahat yeter",
        "bol bol yeter",
        "yeterli olacak",
        "dayanır",
        "dayanacak",
        "dayanacaktır",
        "YETECEK",
    ],
)
def test_a_quota_guarantee_is_rejected_when_quota_cannot_be_read(phrase: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = f"ChatGPT sınırı {phrase}"
    (problem,) = crew_proposal.check(given, two_providers())[1]
    assert problem == (
        "main: quota of chatgpt/gpt-6.2-sol cannot be read, do not promise it will last"
    )


@pytest.mark.parametrize("reason", ["sınır yetmez", "yeterli değil", "kota okunamıyor, riskli"])
def test_a_quota_risk_or_denial_is_accepted_when_quota_cannot_be_read(reason: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = reason
    assert crew_proposal.check(given, two_providers())[1] == []


def test_a_quota_guarantee_in_a_fallback_reason_is_rejected() -> None:
    listed = two_providers()
    given: dict[str, Any] = {
        "main": {
            "model": f"{GO}/glm-5.3",
            "reason": "güçlü",
            "fallback": {"model": "chatgpt/gpt-6.2-sol", "reason": "sınır yeter"},
        },
        "worker": {"model": f"{GO}/glm-5.3", "reason": "kod"},
        "researcher": {"model": f"{GO}/glm-5.3", "reason": "okur"},
        "designer": {"model": f"{GO}/glm-5.3", "reason": "görsel"},
        "reviewer": {"model": f"{GO}/deepseek-v4.1-flash", "reason": "başka aile"},
    }
    (problem,) = crew_proposal.check(given, listed)[1]
    assert problem == (
        "main fallback: quota of chatgpt/gpt-6.2-sol cannot be read, do not promise it will last"
    )
    given["main"]["fallback"]["reason"] = "kota okunamıyor, riskli"
    assert crew_proposal.check(given, listed)[1] == []


def test_reviewer_must_differ_from_the_leader_family_when_another_exists() -> None:
    listed = plain_listing()
    given = {
        "main": {"model": "openai/b", "reason": "x"},
        "worker": {"model": "openai/a", "reason": "x"},
        "researcher": {"model": "openai/b", "reason": "x"},
        "designer": {"model": "openai/b", "reason": "x"},
        "reviewer": {"model": "openai/b", "reason": "x"},
    }
    (problem,) = crew_proposal.check(given, listed)[1]
    assert problem.startswith("reviewer:") and "family" in problem
    given["reviewer"]["model"] = "openai/c"
    assert crew_proposal.check(given, listed)[1] == []


def test_reviewer_fallback_must_differ_from_the_leader_family() -> None:
    given = two_provider_answer()
    given["reviewer"] = {
        "model": f"{GO}/glm-5.3",
        "reason": "başka aile",
        "fallback": {"model": "chatgpt/gpt-6.2-sol", "reason": "kota biterse"},
    }
    (problem,) = crew_proposal.check(given, two_providers())[1]
    assert problem.startswith("reviewer fallback:") and "family" in problem


def test_reviewer_may_match_the_leader_when_no_third_family_exists() -> None:
    listed = [
        crew_proposal.Listed("openai", "alpha", "a", (), {}),
        crew_proposal.Listed("openai", "beta", "b", (), {}),
    ]
    given = {
        "main": {"model": "openai/alpha", "reason": "x"},
        "worker": {"model": "openai/beta", "reason": "x"},
        "researcher": {"model": "openai/alpha", "reason": "x"},
        "designer": {"model": "openai/alpha", "reason": "x"},
        "reviewer": {"model": "openai/alpha", "reason": "x"},
    }
    assert crew_proposal.check(given, listed)[1] == []
    given["reviewer"]["model"] = "openai/beta"
    (problem,) = crew_proposal.check(given, listed)[1]
    assert problem.startswith("reviewer:") and "worker" in problem


def test_reviewer_may_share_the_only_family() -> None:
    listed = [crew_proposal.Listed("openai", "alpha", "a", (), {})]
    given = {role: {"model": "openai/alpha", "reason": "x"} for role in ROLE_NAMES}
    assert crew_proposal.check(given, listed)[1] == []


def _candidate(provider: str, model: str, efforts: tuple[str, ...] = ()) -> Candidate:
    return Candidate(
        provider=provider,
        model=model,
        name=model,
        family="",
        release_date="",
        description="",
        context=None,
        efforts=efforts,
        task_usd=None,
        month_pct=None,
        unlimited=False,
        training=False,
        zdr=None,
        limited_regions=False,
        featured=False,
    )


def test_row_efforts_uses_model_levels_when_the_provider_has_no_fixed_ones() -> None:
    loose = _candidate("chatgpt", "gpt-6.2-sol", ("low", "medium", "high"))
    assert drawer._row_efforts(loose) == ["low", "medium", "high"]  # pyright: ignore
    fixed = _candidate("openai", "gpt-6.2-sol", ("low", "max"))
    assert drawer._row_efforts(fixed) == ["low"]  # pyright: ignore
    fallback = _candidate("openai", "gpt-6.2-sol")
    assert drawer._row_efforts(fallback) == ["minimal", "low", "medium", "high"]  # pyright: ignore


def test_row_efforts_passes_served_model_info_efforts() -> None:
    info = ModelInfo(
        slug="m",
        display_name="m",
        efforts=[Effort(name="high", description=""), Effort(name="low", description="")],
    )
    row = _candidate("openai", "m")
    assert drawer._row_efforts(row, info) == ["low", "high"]  # pyright: ignore
    loose = _candidate("chatgpt", "m")
    assert drawer._row_efforts(loose, info) == ["low", "high"]  # pyright: ignore


class _PlainRoles:
    def verdict(self, target: Target) -> gate.Verdict:
        return gate.Verdict(target.provider, target.model, None)

    def windows(self, provider: str | None = None) -> list[LimitWindow]:
        return []


class _PlainSession:
    roles = _PlainRoles()

    def limited_providers(self) -> dict[str, Any]:
        return {}


def test_drawer_reviewer_reason_names_which_family_is_shared() -> None:
    session: Any = _PlainSession()
    gpt = _candidate("openai", "gpt-test")
    deepseek = _candidate("openai", "deepseek-test")
    glm = _candidate("openai", "glm-test")
    why = drawer._why_not  # pyright: ignore
    assert why(session, "reviewer", gpt, "gpt", "gpt") == copy.CREW_SAME_AS_BOTH
    assert why(session, "reviewer", gpt, "deepseek", "gpt") == copy.CREW_SAME_AS_LEADER
    assert why(session, "reviewer", deepseek, "deepseek", "gpt") == copy.CREW_SAME_AS_WORKER
    assert why(session, "reviewer", glm, "deepseek", "gpt") == ""
    assert why(session, "reviewer", gpt, "", "") == ""


def test_drawer_researcher_reason_is_no_web_without_web_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Session(_PlainSession):
        anatomy = get_preset("files")

    row = _candidate("openai", "gpt-test")
    assert drawer._why_not(Session(), "researcher", row, "") == copy.CREW_NO_WEB  # pyright: ignore
    monkeypatch.setattr(drawer, "researcher_has_web", lambda anatomy: True)
    assert drawer._why_not(Session(), "researcher", row, "") == ""  # pyright: ignore


async def test_desktop_researcher_candidates_are_unfit_without_web(window: Window) -> None:
    session = window.service._spare  # pyright: ignore
    data = await drawer.candidates(session, "researcher")
    assert data is not None and data["candidates"]
    assert all(
        row["suitable"] is False and row["reason"] == copy.CREW_NO_WEB for row in data["candidates"]
    )


async def test_desktop_candidate_efforts_use_served_model_info(window: Window) -> None:
    session = window.service._spare  # pyright: ignore
    session._models["openai"] = [
        ModelInfo(
            slug="gpt-6.2-sol",
            display_name="sol",
            efforts=[Effort(name="high", description=""), Effort(name="medium", description="")],
        )
    ]
    data = await drawer.candidates(session, "worker")
    assert data is not None
    row = next(r for r in data["candidates"] if r["model"] == "gpt-6.2-sol")
    assert row["efforts"] == ["medium", "high"]


async def test_a_level_the_drawer_offers_is_accepted_and_survives_the_settings(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = window.service._spare  # pyright: ignore
    monkeypatch.setattr(session.roles, "ready", lambda name: (name in ("openai", "chatgpt"), ""))
    levels = [Effort(name=n, description="") for n in ("low", "medium", "high")]
    session._models["chatgpt"] = [ModelInfo(slug="gpt-6.2-sol", display_name="sol", efforts=levels)]
    data = await drawer.candidates(session, "worker")
    assert data is not None
    row = next(r for r in data["candidates"] if r["value"] == "chatgpt/gpt-6.2-sol")
    assert row["efforts"] == ["low", "medium", "high"]
    for level in row["efforts"]:
        value = f"{row['value']}#{level}"
        assert (await drawer.set_role(session, "worker", value))["ok"] is True
        assert window.saved[-1][0] == {"worker": value}
        config = parse_config({"worker": value})
        assert config.problems == ()
        assert config.roles["worker"] == Target("chatgpt", "gpt-6.2-sol", level)
    refused = await drawer.set_role(session, "worker", "chatgpt/gpt-6.2-sol#ultra")
    assert refused["ok"] is False


async def test_reviewer_candidates_mark_leader_and_worker_families(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = window.service._spare  # pyright: ignore
    worker = Target(GO, "deepseek-v4.1-flash")

    def target_of(s: ChatSession, role: str) -> Target:
        return worker if role == "worker" else Target("openai", "gpt-5.5")

    class Advice:
        inputs = {"connected": ["openai"]}

    async def noop() -> None:
        return None

    async def advice() -> Advice:
        return Advice()

    rows = (
        _candidate("openai", "gpt-test"),
        _candidate("openai", "deepseek-test"),
        _candidate("openai", "glm-test"),
    )
    monkeypatch.setattr(drawer, "_target_of", target_of)
    monkeypatch.setattr(drawer, "candidate_rows", lambda provider, served: rows)
    monkeypatch.setattr(session, "advice", advice)
    monkeypatch.setattr(session.roles, "refresh_quota", noop)
    data = await drawer.candidates(session, "reviewer")
    found = {row["model"]: row for row in data["candidates"]}
    assert found["gpt-test"]["reason"] == copy.CREW_SAME_AS_LEADER
    assert found["deepseek-test"]["reason"] == copy.CREW_SAME_AS_WORKER
    assert found["glm-test"]["reason"] == "" and found["glm-test"]["suitable"] is True
    assert not found["gpt-test"]["suitable"] and not found["deepseek-test"]["suitable"]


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
    reply = await session.run("/model advise --propose")
    assert "Yedek" in reply.text and "anthropic/claude-opus-5-5" in reply.text, reply.text
    assert reply.data is not None and reply.data["draft"]["roles"]["main"].startswith(
        "openai/gpt-6.3-astra"
    )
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
        model = Model(["yok", "yok", "yok"])
        session = session_for(tmp_path / main, model, [], [], ("openai", "opencode", "opencode-go"))
        session.provider = get_provider(main)
        await session.run("/model advise --propose")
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


# ---------------------------------------------------------------- capability, cost, effort, web


def _syn(
    provider: str,
    model: str,
    *,
    task_usd: float | None = None,
    inputs: tuple[str, ...] | None = ("text", "image"),
) -> Candidate:
    return replace(
        _candidate(provider, model),
        task_usd=task_usd,
        inputs=inputs,
        name=model,
        family="",
    )


def test_listing_shows_bench_cost_and_effort_hint_facts() -> None:
    rows = [
        _syn("openai", "alpha-test", task_usd=0.1),
        _syn("openai", "beta-test", task_usd=1.0),
        _syn("openai", "gamma-test", task_usd=4.0),
    ]
    facts = CapabilityFacts(
        model="alpha-test",
        aa_intelligence=61.0,
        aa_coding_agent=55.0,
        terminal_bench=68.18,
        terminal_bench_agent="Codex",
        terminal_bench_as_of="2026-12-11",
        terminal_bench_benchmark="Terminal-Bench 4.1",
    )
    listed = crew_proposal.listing(
        {"openai": rows},
        {},
        lambda target, leader: gate.Verdict(target.provider, target.model, None),
        {},
        Target("openai", "alpha-test"),
        {"openai/alpha-test": facts},
    )
    by = {m.model: m for m in listed}
    alpha = by["alpha-test"]
    assert alpha.capability == facts and alpha.cost_band == "cheap"
    assert alpha.cost_text == "cost: cheap ($0.10 per task)"
    assert alpha.effort_hints == {
        "main": "high",
        "worker": "high",
        "researcher": "high",
        "designer": "high",
        "reviewer": "high",
    }
    assert alpha.core_score == pytest.approx(0.55 * 55 + 0.45 * 68.18)
    assert alpha.role_scores["main"] == pytest.approx(facts.role_score("main") or 0)
    assert "bench: AA Intelligence 61 (best config)" in alpha.line
    assert "Terminal-Bench 4.1 68.2% (Codex, 2026-12-11)" in alpha.line
    assert "role fit (0-100 incl. coverage):" in alpha.line
    assert "main 60 (100%)" in alpha.line and "designer 48 (55%)" in alpha.line
    assert "cost: cheap ($0.10 per task)" in alpha.line
    hints = "effort hints: main high, worker high, researcher high, designer high, reviewer high"
    assert hints in alpha.line

    beta = by["beta-test"]
    assert beta.capability is None and beta.core_score is None
    assert beta.cost_band == "mid"
    assert "bench: no verified benchmark score" in beta.line
    assert beta.effort_hints["main"] == "high" and beta.effort_hints["worker"] == "medium"
    assert beta.effort_hints["researcher"] == "low"
    assert by["gamma-test"].cost_band == "expensive"
    assert by["gamma-test"].effort_hints["researcher"] == "medium"


def test_without_web_tools_the_researcher_role_is_refused_for_every_model() -> None:
    rows = [_syn("openai", "alpha-test"), _syn("openai", "beta-test"),
            _syn("openai", "gamma-test")]  # fmt: skip
    args = ({"openai": rows}, {}, lambda t, leader: gate.Verdict(t.provider, t.model, None), {})
    old = crew_proposal.listing(*args, Target("openai", "alpha-test"))
    assert all("researcher" not in m.refused for m in old)
    closed = crew_proposal.listing(*args, Target("openai", "alpha-test"), web=False)
    assert all(m.refused.get("researcher") == "no_web" for m in closed)
    assert all("researcher (no web search/fetch tools configured)" in m.line for m in closed)
    assert all("main" not in m.refused for m in closed)

    answer_with = {
        "main": {"model": "openai/beta-test", "effort": "low", "reason": "skor yüksek"},
        "worker": {"model": "openai/alpha-test", "effort": "low", "reason": "skor yüksek"},
        "researcher": {"model": "openai/alpha-test", "effort": "low", "reason": "skor yüksek"},
        "designer": {"model": "openai/alpha-test", "effort": "low", "reason": "skor yüksek"},
        "reviewer": {"model": "openai/gamma-test", "effort": "low", "reason": "skor yüksek"},
    }
    (problem,) = crew_proposal.check(answer_with, closed)[1]
    assert problem.startswith("researcher:") and "no web search/fetch tools configured" in problem
    del answer_with["researcher"]
    picks, problems = crew_proposal.check(answer_with, closed)
    assert problems == [] and "researcher" not in picks


@pytest.mark.parametrize("anatomy_name", ["files", "full"])
async def test_propose_without_web_tools_omits_the_researcher(
    tmp_path: Path, world: None, anatomy_name: str
) -> None:
    model = Model([answer()])
    session = session_for(
        tmp_path / f"noweb-{anatomy_name}", model, [], [], anatomy_name=anatomy_name
    )
    reply = await session.run("/model advise --propose")
    assert not reply.failed and reply.data is not None
    assert reply.data["draft"]["source"] == "llm"
    assert session.crew_setup.proposal is not None
    assert "researcher" not in session.crew_setup.proposal.picks
    sent = model.asked[0][0].text  # type: ignore[union-attr]
    assert "researcher (no web search/fetch tools configured)" in sent
    assert "effort hints:" in sent and "bench: no verified benchmark score" in sent


async def test_propose_includes_the_researcher_when_the_web_helper_is_true(
    tmp_path: Path, world: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli import commands as commands_module

    monkeypatch.setattr(commands_module, "researcher_has_web", lambda anatomy: True)
    picks = json.loads(answer())
    picks["researcher"] = {
        "model": "openai/gpt-6-luna",
        "effort": None,
        "reason": "dış kaynakları tarar",
    }
    model = Model([json.dumps(picks, ensure_ascii=False)])
    session = session_for(tmp_path / "web", model, [], [], anatomy_name="full")
    reply = await session.run("/model advise --propose")
    assert not reply.failed and reply.data is not None
    assert reply.data["draft"]["roles"]["researcher"] == "openai/gpt-6-luna"
    assert session.crew_setup.proposal is not None
    assert "researcher" in session.crew_setup.proposal.picks
    sent = model.asked[0][0].text  # type: ignore[union-attr]
    assert "researcher (no web search/fetch tools configured)" not in sent


async def test_manual_researcher_assignment_is_refused_without_web(
    tmp_path: Path, world: None
) -> None:
    session = session_for(tmp_path / "assign", Model([]), [], [])
    reply = session.assign_role("researcher", "openai/gpt-6-luna")
    assert reply.failed and reply.text == copy.CREW_NO_WEB


def _cap_list(*specs: tuple[str, float | None]) -> list[crew_proposal.Listed]:
    return [
        crew_proposal.Listed("openai", model, model, ("low", "medium", "high"), {}, core_score=core)
        for model, core in specs
    ]


def _cap_answer(main: str, worker: str, reviewer: str) -> dict[str, Any]:
    reason = "listelenen skor daha yüksek"
    return {
        "main": {"model": f"openai/{main}", "reason": reason},
        "worker": {"model": f"openai/{worker}", "reason": reason},
        "researcher": {"model": f"openai/{worker}", "reason": reason},
        "designer": {"model": f"openai/{worker}", "reason": reason},
        "reviewer": {"model": f"openai/{reviewer}", "reason": reason},
    }


def test_the_leader_must_not_be_weaker_than_the_worker_on_shared_evidence() -> None:
    listed = _cap_list(("alpha-lead", 50), ("beta-worker", 60), ("gamma-review", 65))
    given = _cap_answer("alpha-lead", "beta-worker", "gamma-review")
    (problem,) = crew_proposal.check(given, listed)[1]
    assert problem == "main: leader is weaker than worker on shared coding/agentic evidence"

    slightly = _cap_list(("alpha-lead", 58), ("beta-worker", 60), ("gamma-review", 65))
    (problem,) = crew_proposal.check(
        _cap_answer("alpha-lead", "beta-worker", "gamma-review"), slightly
    )[1]
    assert problem == "main: leader is weaker than worker on shared coding/agentic evidence"

    weak_lead = _cap_list(("alpha-lead", 80), ("beta-worker", 60), ("gamma-review", 65),
                          ("delta-other", 100))  # fmt: skip
    ok = _cap_answer("alpha-lead", "beta-worker", "gamma-review")
    assert crew_proposal.check(ok, weak_lead)[1] == []  # 80 >= 0.75 * 100


def test_the_leader_must_clear_the_top_scored_floor_or_have_a_verified_score() -> None:
    listed = _cap_list(("alpha-lead", 40), ("beta-worker", 40), ("gamma-review", 50),
                       ("delta-strong", 60))  # fmt: skip
    (problem,) = crew_proposal.check(
        _cap_answer("alpha-lead", "beta-worker", "gamma-review"), listed
    )[1]
    assert problem.startswith("main:") and "too far below the best scored candidate" in problem

    unknown = _cap_list(("alpha-lead", None), ("beta-worker", 50), ("gamma-review", 50))
    (problem,) = crew_proposal.check(
        _cap_answer("alpha-lead", "beta-worker", "gamma-review"), unknown
    )[1]
    assert problem == "main: leader has no verified benchmark score while scored candidates exist"

    no_scores = _cap_list(("alpha-lead", None), ("beta-worker", None), ("gamma-review", None))
    assert (
        crew_proposal.check(_cap_answer("alpha-lead", "beta-worker", "gamma-review"), no_scores)[1]
        == []
    )


def test_accepting_a_whole_crew_drops_a_role_the_proposal_left_out(settings_file: Path) -> None:
    cli.save_settings(
        Settings(
            roles={
                "worker": "openai/gpt-6-luna",
                "researcher": "openai/gpt-6-luna",
                "compact": "openai/gpt-6-luna",
            }
        )
    )
    cli.remember_roles(
        {"worker": "openai/gpt-6.2-sol"},
        "openai/gpt-6.3-astra#high",
        ADVISE_LAYERS,
        {"main": "opencode-go/glm-5.3#high"},
    )
    saved = cli.load_settings()
    assert "researcher" not in (saved.roles or {})
    assert (saved.roles or {}).get("compact") == "openai/gpt-6-luna"
    assert (saved.roles or {}).get("worker") == "openai/gpt-6.2-sol"


def test_worker_must_not_choose_an_expensive_or_lower_fit_same_cost_model() -> None:
    def row(name: str, worker_fit: float, band: str, *, unreadable: bool = False) -> Any:
        return crew_proposal.Listed(
            "openai",
            name,
            name,
            ("high",),
            {"researcher": "no_web", "designer": "image_unknown"},
            quota_unreadable=unreadable,
            core_score=60.0,
            role_scores={"main": 70.0, "worker": worker_fit, "reviewer": 60.0},
            cost_band=band,
        )

    listed = [
        row("alpha", 50.0, "cheap"),
        row("beta", 56.0, "expensive", unreadable=True),
        row("gamma", 54.0, "cheap"),
        row("delta", 56.0, "cheap"),
    ]
    given = {
        "main": {"model": "openai/gamma", "reason": "lider puanı yüksek"},
        "worker": {"model": "openai/beta", "reason": "işçi puanı yüksek"},
        "reviewer": {"model": "openai/alpha", "reason": "farklı aile"},
    }
    problems = crew_proposal.check(given, listed)[1]
    assert any("cheaper candidate with close verified worker fit" in p for p in problems)
    given["worker"] = {"model": "openai/alpha", "reason": "ucuz"}
    problems = crew_proposal.check(given, listed)[1]
    assert any("same-cost candidate has higher verified worker fit" in p for p in problems)
    given["worker"] = {"model": "openai/gamma", "reason": "denge"}
    assert crew_proposal.check(given, listed)[1] == []


def test_cost_bands_are_only_compared_within_one_provider() -> None:
    def row(
        provider: str, name: str, worker_fit: float, band: str, *, unreadable: bool = False
    ) -> Any:
        return crew_proposal.Listed(
            provider,
            name,
            name,
            ("high",),
            {},
            quota_unreadable=unreadable,
            core_score=60.0,
            role_scores={"main": 70.0, "worker": worker_fit, "reviewer": 60.0},
            cost_band=band,
        )

    cross = [
        row("openai", "alpha", 50.0, "cheap"),
        row("deepseek", "beta", 60.0, "cheap"),
        row("deepseek", "gamma", 60.0, "mid"),
    ]
    given = {
        "main": {"model": "deepseek/gamma", "reason": "lider puanı yüksek"},
        "worker": {"model": "openai/alpha", "reason": "ucuz"},
        "reviewer": {"model": "deepseek/beta", "reason": "başka aile"},
    }
    problems = crew_proposal.check(given, cross)[1]
    assert not any("same-cost candidate" in p for p in problems)

    readable_cheap = [
        row("chatgpt", "alpha", 50.0, "expensive", unreadable=True),
        row("opencode-go", "beta", 45.0, "cheap"),
        row("chatgpt", "gamma", 60.0, "mid"),
    ]
    given = {
        "main": {"model": "chatgpt/gamma", "reason": "lider puanı yüksek"},
        "worker": {"model": "chatgpt/alpha", "reason": "işçi puanı yüksek"},
        "reviewer": {"model": "opencode-go/beta", "reason": "başka aile"},
    }
    problems = crew_proposal.check(given, readable_cheap)[1]
    assert any("cheaper candidate with close verified worker fit" in p for p in problems)

    unreadable_cheap = [
        row("chatgpt", "alpha", 50.0, "expensive", unreadable=True),
        row("opencode-go", "beta", 45.0, "cheap", unreadable=True),
        row("chatgpt", "gamma", 60.0, "mid"),
    ]
    problems = crew_proposal.check(given, unreadable_cheap)[1]
    assert not any("cheaper candidate" in p for p in problems)

    unknowns = [
        row("openai", "alpha", 50.0, "unknown"),
        row("deepseek", "beta", 60.0, "unknown"),
        row("deepseek", "gamma", 60.0, "mid"),
    ]
    given = {
        "main": {"model": "deepseek/gamma", "reason": "lider puanı yüksek"},
        "worker": {"model": "openai/alpha", "reason": "ucuz"},
        "reviewer": {"model": "deepseek/beta", "reason": "başka aile"},
    }
    problems = crew_proposal.check(given, unknowns)[1]
    assert not any("same-cost candidate" in p or "cheaper candidate" in p for p in problems)

    unknowns_same = [
        row("openai", "alpha", 50.0, "unknown"),
        row("openai", "beta", 60.0, "unknown"),
        row("deepseek", "gamma", 60.0, "mid"),
    ]
    given = {
        "main": {"model": "openai/alpha", "reason": "lider puanı yüksek"},
        "worker": {"model": "openai/beta", "reason": "ucuz"},
        "reviewer": {"model": "deepseek/gamma", "reason": "başka aile"},
    }
    problems = crew_proposal.check(given, unknowns_same)[1]
    assert not any("same-cost candidate" in p for p in problems)


def test_the_reviewer_must_not_fall_much_below_the_worker_on_shared_evidence() -> None:
    listed = _cap_list(("alpha-lead", 60), ("beta-worker", 60), ("gamma-review", 45))
    problems = crew_proposal.check(
        _cap_answer("alpha-lead", "beta-worker", "gamma-review"), listed
    )[1]
    assert any(p.startswith("reviewer:") and "much weaker than worker" in p for p in problems)

    fine = _cap_list(("alpha-lead", 60), ("beta-worker", 60), ("gamma-review", 48))
    assert (
        crew_proposal.check(_cap_answer("alpha-lead", "beta-worker", "gamma-review"), fine)[1] == []
    )
    below = _cap_list(("alpha-lead", 60), ("beta-worker", 60), ("gamma-review", 47))
    problems = crew_proposal.check(_cap_answer("alpha-lead", "beta-worker", "gamma-review"), below)[
        1
    ]
    assert any(p.startswith("reviewer:") and "much weaker than worker" in p for p in problems)


def test_an_unverified_reviewer_is_rejected_when_a_scored_candidate_exists() -> None:
    listed = _cap_list(("alpha-lead", 60), ("beta-worker", 60), ("gamma-review", None),
                       ("delta-alt", 55))  # fmt: skip
    (problem,) = crew_proposal.check(
        _cap_answer("alpha-lead", "beta-worker", "gamma-review"), listed
    )[1]
    assert problem == "reviewer: has no verified benchmark score while scored candidates exist"

    no_scores = _cap_list(("alpha-lead", None), ("beta-worker", None),
                          ("gamma-review", None), ("delta-alt", None))  # fmt: skip
    assert (
        crew_proposal.check(_cap_answer("alpha-lead", "beta-worker", "gamma-review"), no_scores)[1]
        == []
    )


def test_an_unverified_reviewer_fallback_is_rejected_when_scored_alternatives_exist() -> None:
    def listed(provider: str, model: str, core: float | None) -> crew_proposal.Listed:
        return crew_proposal.Listed(provider, model, model, ("high",), {}, core_score=core)

    rows = [
        listed("openai", "alpha", 60.0),
        listed("openai", "beta", 60.0),
        listed("openai", "gamma", 60.0),
        listed("chatgpt", "delta", 55.0),
        listed("chatgpt", "epsilon", None),
    ]
    given: dict[str, Any] = {
        "main": {
            "model": "openai/alpha",
            "reason": "lider puanı yüksek",
            "fallback": {"model": "chatgpt/delta", "reason": "kota"},
        },
        "worker": {"model": "openai/beta", "reason": "işçi puanı yüksek"},
        "researcher": {"model": "openai/beta", "reason": "araştırma"},
        "designer": {"model": "openai/beta", "reason": "görsel"},
        "reviewer": {
            "model": "openai/gamma",
            "reason": "denetçi puanı yüksek",
            "fallback": {"model": "chatgpt/epsilon", "reason": "kota"},
        },
    }
    (problem,) = crew_proposal.check(given, rows)[1]
    assert problem == (
        "reviewer fallback: has no verified benchmark score while scored candidates exist"
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "yeterli olur",
        "yeterlidir",
        "yetiyor",
        "yeteceğini",
        "idare eder",
        "bitmez",
        "uzun süre gider",
        "sorun olmaz",
        "kaldırır",
    ],
)
def test_more_quota_promises_are_rejected_when_quota_cannot_be_read(phrase: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = f"ChatGPT sınırı {phrase}"
    (problem,) = crew_proposal.check(given, two_providers())[1]
    assert problem == (
        "main: quota of chatgpt/gpt-6.2-sol cannot be read, do not promise it will last"
    )


def test_yeter_ki_is_not_a_quota_promise() -> None:
    given = two_provider_answer()
    given["main"]["reason"] = "Yeter ki iş bitsin, kalan hakkı yeterli değil"
    assert crew_proposal.check(given, two_providers())[1] == []


@pytest.mark.parametrize(
    "phrase", ["en yetenekli", "en zeki", "en zekisi", "en iyisi", "en üstün", "üstün", "EN İYİSİ"]
)
def test_unsupported_superlatives_are_rejected(phrase: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = f"{phrase} model"
    (problem,) = crew_proposal.check(given, two_providers())[1]
    assert problem.startswith("main:") and "unsupported superiority" in problem


@pytest.mark.parametrize(
    "phrase", ["en güçlüsü", "en yüksek skoru var", "üstün değil", "en iyisi değil"]
)
def test_grounded_comparatives_and_the_existing_fixture_are_accepted(phrase: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = phrase
    assert crew_proposal.check(given, two_providers())[1] == []


@pytest.mark.parametrize(
    "reason", ["Bu model kod yazmada idare eder", "Bu işi kaldırır", "Model bu işi idare eder"]
)
def test_ambiguous_phrases_without_quota_context_are_not_quota_promises(reason: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = reason
    assert crew_proposal.check(given, two_providers())[1] == []


@pytest.mark.parametrize("phrase", ["İDARE EDER", "KALDIRIR"])
def test_quota_context_promises_are_rejected_with_turkish_uppercase(phrase: str) -> None:
    given = two_provider_answer()
    given["main"]["reason"] = f"ChatGPT sınırı {phrase}"
    (problem,) = crew_proposal.check(given, two_providers())[1]
    assert problem == (
        "main: quota of chatgpt/gpt-6.2-sol cannot be read, do not promise it will last"
    )
