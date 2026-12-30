"""The provider's own plan fields (OpenCode Go model list) as the first source for the advisor,
and `/model advise --rules apply` opening the layers its roles need. No network."""

import copy as _copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.cli import app, copy
from openhood.cli.commands import ChatSession
from openhood.core import advise_evidence
from openhood.core.advisor import AdvisorInputs, advise, candidate_rows
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.roles import PlanConfig, Target, activate_plan_table, parse_config
from openhood.llm import live_plans, plan_table, plans, pricing
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.llm.opencode import CatalogModel, list_opencode_models
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import TokenUsage

pytestmark = pytest.mark.anyio

GO = "opencode-go"
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)  # a Tuesday, outside the peak hours
PEAK = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
SATURDAY = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
ENTRIES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "data" / "go_models.json").read_text(encoding="utf-8")
)
IDS = tuple(e["id"] for e in ENTRIES)
TRAINING = {"iceman-contributor-free", "beam-contributor"}
ORDER = [
    ("hy4-flash", 0.12),
    ("muse-ember-1.1", 0.22),
    ("deepseek-v4.1-flash", 0.25),
    ("mimo-v2.6-flash", 0.27),
    ("glm-5.3-flash", 0.45),
    ("glm-5.3", 1.20),
    ("gpt-6-luna", 1.35),
    ("deepseek-v4-pro", 6.2),
    ("kimi-k3.1-pro", 6.8),
    ("glm-5.4", 16.0),
]


def live(entries: list[dict[str, Any]] = ENTRIES) -> None:
    live_plans.use(GO, entries)
    activate_plan_table(plan_table.active())


def inputs(**kw: Any) -> AdvisorInputs:
    windows = (LimitWindow("5 saat", 3), LimitWindow("hafta", 20), LimitWindow("ay", 36))
    base: dict[str, Any] = {
        "connected": (GO,),
        "windows": {GO: windows},
        "served": {GO: IDS},
        "now": NOON,
    }
    return AdvisorInputs(**{**base, **kw})


def shares() -> dict[str, float]:
    return {r.model: r.month_pct or 0.0 for r in candidate_rows(GO, IDS)}


# --- parsing and precedence -------------------------------------------------------------------


def test_candidates_are_ranked_by_share_of_the_monthly_quota() -> None:
    live()
    rows = candidate_rows(GO, IDS)
    ranked = [r for r in rows if not r.training]
    assert [r.model for r in ranked] == [m for m, _ in ORDER]
    for row, (_, expected) in zip(ranked, ORDER, strict=True):
        assert row.month_pct == pytest.approx(expected, rel=0.03), row.model
    assert {r.model for r in rows if r.training} == TRAINING
    assert all(r.unlimited for r in rows if r.training)
    assert not {"jev-1.16", "text-embedding-3-small"} & {r.model for r in rows}
    ember = next(r for r in rows if r.model == "muse-ember-1.1")
    assert ember.limited_regions and ember.context == 1048576 and "max" in ember.efforts


def test_the_plan_tier_changes_the_allowance() -> None:
    live()
    assert plans.allowance(GO, "glm-5.3") == 200
    plan = parse_config(plan={"opencode-go": "go-plus"})
    assert plan.problems == () and plan.plan.opencode_go == "go-plus"
    advise(inputs(plan=plan.plan))
    assert plans.allowance(GO, "glm-5.3") == 400
    assert shares()["glm-5.4"] == pytest.approx(4.0, rel=0.03)
    advise(inputs(plan=PlanConfig()))
    assert plans.allowance(GO, "glm-5.3") == 200


def test_a_wrong_plan_tier_is_reported_and_ignored() -> None:
    bad = parse_config(plan={"opencode-go": "platinum", "chatgpt": "plus"})
    assert bad.plan.opencode_go == "go" and bad.plan.chatgpt == "plus"
    assert any("plan.opencode-go" in p for p in bad.problems)
    assert parse_config(plan={"opencode_go": 3}).plan.opencode_go == "go"


def test_the_users_plans_file_still_wins_and_the_builtin_table_is_the_fallback(
    tmp_path: Path,
) -> None:
    assert plans.allowance(GO, "glm-5.3") == 200  # offline: built-in
    assert plans.allowance(GO, "hy4-flash") is None
    live()
    assert plans.allowance(GO, "hy4-flash") == 100
    user = tmp_path / "plans.toml"
    user.write_text('[providers.opencode-go.models]\n"hy4-flash" = { usd = 7.0 }\n', "utf-8")
    activate_plan_table(plan_table.load(user))
    assert plans.allowance(GO, "hy4-flash") == 7


def test_live_price_and_peak_multiplier_are_used() -> None:
    usage = TokenUsage(input_tokens=1_000_000, cached_tokens=0, output_tokens=0)
    assert pricing.cost_usd(GO, "deepseek-v4.1-flash", usage, PEAK) == pytest.approx(0.15)
    changed = _copy.deepcopy(ENTRIES)
    flash = next(e for e in changed if e["id"] == "deepseek-v4.1-flash")
    flash["cost"]["text"]["input"]["price"] = 0.2
    live(changed)
    assert pricing.cost_usd(GO, "deepseek-v4.1-flash", usage, NOON) == pytest.approx(0.2)
    assert pricing.cost_usd(GO, "deepseek-v4.1-flash", usage, PEAK) == pytest.approx(0.4)
    assert pricing.cost_usd(GO, "deepseek-v4.1-flash", usage, SATURDAY) == pytest.approx(0.2)
    assert pricing.cost_usd(GO, "glm-5.3", usage, PEAK) == pytest.approx(1.4)
    advice = advise(inputs(now=PEAK, served={GO: ("deepseek-v4.1-flash",)}))
    item = advice.roles["compact"]
    assert item.peak and item.factor == 2
    assert "zirve saati 2× fiyat" in copy.advise_panel(advice, PEAK, layer_on=True)


@pytest.mark.parametrize(
    "broken",
    [
        {"cost": "free"},
        {"cost": {"text": {"input": {"price": "x"}}, "multipliers": 3}},
        {"cost": {"multipliers": [{"when": {"moon": "full"}, "factor": 2}, None]}},
        {"capabilities": {"tools": 1, "reasoning": {"effort": "high"}}},
        {"limit": [], "go": "yes", "release_date": 5},
        {"go": {"monthly_usage": {"go": "lots"}, "training": "no"}},
        {"go": {"monthly_usage": {"go": -1, "go-plus": float("inf")}}},
    ],
)
def test_a_malformed_field_is_skipped_never_raised(broken: dict[str, Any]) -> None:
    good = next(e for e in ENTRIES if e["id"] == "glm-5.3")
    live([{**good, **broken}, None, 3, {"id": 4}, {}])  # type: ignore[list-item]
    advice = advise(inputs(served={GO: ("glm-5.3",)}))
    assert copy.advise_panel(advice, NOON, layer_on=True)
    assert plans.allowance(GO, "glm-5.3") == 200  # the built-in value stands in


def test_a_training_flag_that_cannot_be_read_counts_as_training() -> None:
    entry = _copy.deepcopy(next(e for e in ENTRIES if e["id"] == "hy4-flash"))
    entry["go"]["training"] = "no"
    live([entry])
    assert advise(inputs()).role_map()["compact"] != f"{GO}/hy4-flash"


# --- the advisor ------------------------------------------------------------------------------


def test_side_roles_go_to_the_cheapest_live_model_and_tiers_stay_on_the_table() -> None:
    live()
    advice = advise(inputs())
    roles = advice.role_map()  # no catalog here: no model is known to take images
    assert set(roles) == {"compact", "refine", "worker", "researcher", "reviewer"}
    assert {roles[r] for r in roles if r != "reviewer"} == {f"{GO}/hy4-flash"}
    assert roles["reviewer"] != roles["worker"]
    assert advice.leader is not None and advice.leader.target.model == "glm-5.3"
    assert set(advice.training) == {f"{GO}/{m}" for m in TRAINING}
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert copy.ADVISE_HEAD_TRAINING in panel
    assert f"`{GO}/beam-contributor` · {copy.ADVISE_TRAINING_NOTE}" in panel


def test_a_training_model_is_never_recommended_even_when_it_is_all_there_is() -> None:
    live()
    advice = advise(inputs(served={GO: tuple(TRAINING)}))
    assert advice.role_map() == {} and advice.leader is None and advice.hard == ()


def test_limited_regions_is_marked_not_excluded() -> None:
    live()
    advice = advise(inputs(served={GO: ("muse-ember-1.1", "glm-5.3")}))
    assert advice.roles["compact"].target.model == "muse-ember-1.1"
    assert copy.ADVISE_LIMITED_REGIONS in copy.advise_panel(advice, NOON, layer_on=True)


# --- fetching and caching ---------------------------------------------------------------------


def serving(entries: list[dict[str, Any]], calls: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"data": entries})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_one_model_list_request_fills_the_picker_the_facts_and_the_cache(
    tmp_path: Path,
) -> None:
    path = tmp_path / "live.json"
    live_plans.persist_to(path)
    calls: list[str] = []
    stale = {"glm-5.3": CatalogModel(name="GLM", route="chat", efforts=("low",))}
    async with serving(ENTRIES, calls) as http:
        models = await list_opencode_models("https://x.test/go", http, "k", stale, provider=GO)
    assert len(calls) == 1
    slugs = {m.slug for m in models}
    assert "glm-5.3" in slugs and not {"jev-1.16", "text-embedding-3-small"} & slugs
    glm = next(m for m in models if m.slug == "glm-5.3")
    assert [e.name for e in glm.efforts] == ["low", "high", "max"]
    assert glm.context_window == 1_000_000
    live_plans.reset()
    assert live_plans.of(GO, "glm-5.3") is None
    live_plans.load_cache(path)
    facts = live_plans.of(GO, "glm-5.3")
    assert facts is not None and facts.allowance["go-teams"] == 205


async def test_a_list_without_plan_fields_and_zen_leave_the_facts_alone(tmp_path: Path) -> None:
    live()
    async with serving([{"id": "glm-5.3"}], []) as http:
        await list_opencode_models("https://x.test/go", http, "k", {}, provider=GO)
    async with serving(ENTRIES, []) as http:
        await list_opencode_models("https://x.test/zen", http, "k", {}, provider="opencode")
    assert live_plans.of(GO, "hy4-flash") is not None
    assert live_plans.of("opencode", "hy4-flash") is None


def test_an_unreadable_cache_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "live.json"
    for text in ("{", "[]", '{"version": 1, "providers": {"opencode-go": 5}}'):
        path.write_text(text, encoding="utf-8")
        live_plans.load_cache(path)
    assert live_plans.of(GO, "hy4-flash") is None


# --- apply ------------------------------------------------------------------------------------


def session_for(tmp_path: Path, saved: list[Any], anatomy: str = "bash", **kw: Any) -> ChatSession:
    async def load_models(provider: Any) -> list[Any]:
        return []

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider(GO),
        model="glm-5.3",
        effort=None,
        make_llm=lambda provider, name, effort: ScriptedLLM([]),
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (name == GO, ""),
        save_roles=lambda roles, main, layers, fallbacks=None: saved.append(
            (roles, main, layers, fallbacks)
        ),
        **kw,
    )


def prime_models(
    session: ChatSession, slugs: tuple[str, ...] = ("glm-5.3", "hy4-flash", "deepseek-v4.1-flash")
) -> None:
    """Pretend the provider lists were already loaded; advise must not fetch them itself."""
    session._models[GO] = [ModelInfo(slug=s, display_name=s) for s in slugs]  # pyright: ignore[reportPrivateUsage]


async def draft_crew(
    session: ChatSession,
    *,
    main: str = "glm-5.3",
    worker: str = "hy4-flash",
    reviewer: str = "deepseek-v4.1-flash",
) -> None:
    live()
    prime_models(session)
    for role, slug in (("main", main), ("worker", worker), ("reviewer", reviewer)):
        reply = await session.run(f"/model advise draft {role} {GO}/{slug}")
        assert not reply.failed, reply.text


async def test_advise_snapshot_marks_served_current_model_available_without_cached_row(
    tmp_path: Path,
) -> None:
    live()
    session = session_for(tmp_path / "served", [])
    session.model = "served-only"
    prime_models(session, ("served-only", "hy4-flash"))
    snap = await session._advise_snapshot()  # pyright: ignore[reportPrivateUsage]
    current = snap.model(GO, "served-only")
    assert current is not None
    assert current.availability == "available" and current.availability_code == ""
    main = {a.model: a for a in advise_evidence.inspect(snap).roles["main"].alternatives}
    assert main["served-only"].availability == "available" and main["served-only"].eligible
    crew = {
        "main": f"{GO}/served-only",
        "worker": f"{GO}/hy4-flash",
        "reviewer": f"{GO}/hy4-flash",
    }
    check = advise_evidence.check_roles(snap, crew)
    assert not any("kullanılabilirlik" in p or "not an id" in p for p in check.problems)


async def test_advise_draft_uses_served_only_model_absent_cached_plan_row(tmp_path: Path) -> None:
    live()
    saved: list[Any] = []
    session = session_for(tmp_path / "served-draft", saved)
    prime_models(session, ("served-only", "hy4-flash", "deepseek-v4.1-flash"))
    snap = await session._advise_snapshot()  # pyright: ignore[reportPrivateUsage]
    evidence = snap.model(GO, "served-only")
    assert evidence is not None
    assert evidence.availability == "available" and evidence.availability_code == ""
    assert evidence.name == "served-only"
    for role, slug in (
        ("main", "served-only"),
        ("worker", "hy4-flash"),
        ("reviewer", "deepseek-v4.1-flash"),
    ):
        reply = await session.run(f"/model advise draft {role} {GO}/{slug}")
        assert not reply.failed, reply.text
    compare = await session.run("/model advise compare")
    assert compare.data is not None
    assert compare.data["check"]["status"] == "check_passed", compare.data["check"]["problems"]
    assert compare.data["apply_preview"]["can_apply"] is True
    alt = next(
        a for a in compare.data["roles"]["main"]["alternatives"] if a["model"] == "served-only"
    )
    assert alt["availability"] == "available" and alt["availability_code"] == ""
    assert alt["refusal_code"] == ""
    done = await session.run("/model advise apply main")
    assert not done.failed, done.text
    assert saved and saved[0][1] == f"{GO}/served-only"
    session.close(own_only=True)


async def test_advise_snapshot_excludes_non_chat_served_models(tmp_path: Path) -> None:
    live()
    session = session_for(tmp_path / "nonchat", [])
    prime_models(session, ("glm-5.3", "hy4-flash", "jev-1.16", "text-embedding-3-small"))
    snap = await session._advise_snapshot()  # pyright: ignore[reportPrivateUsage]
    assert snap.model(GO, "jev-1.16") is None
    assert snap.model(GO, "text-embedding-3-small") is None
    alt = next(
        (
            a
            for a in advise_evidence.inspect(snap).roles["worker"].alternatives
            if a.model == "jev-1.16"
        ),
        None,
    )
    assert alt is None
    crew = {"main": f"{GO}/glm-5.3", "worker": f"{GO}/jev-1.16"}
    check = advise_evidence.check_roles(snap, crew)
    assert not check.ok
    session.close(own_only=True)


async def test_advise_snapshot_marks_known_list_missing_model_unavailable(tmp_path: Path) -> None:
    live()
    session = session_for(tmp_path / "missing", [])
    session.model = "missing-model"
    prime_models(session, ("glm-5.3", "hy4-flash"))
    snap = await session._advise_snapshot()  # pyright: ignore[reportPrivateUsage]
    model = snap.model(GO, "missing-model")
    assert model is not None
    assert model.availability == "unavailable" and model.availability_code == "not_listed"
    alt = {a.model: a for a in advise_evidence.inspect(snap).roles["main"].alternatives}[
        "missing-model"
    ]
    assert alt.availability == "unavailable" and alt.availability_code == "not_listed"
    assert alt.refusal_code == "unavailable"
    crew = {
        "main": f"{GO}/missing-model",
        "worker": f"{GO}/hy4-flash",
        "reviewer": f"{GO}/hy4-flash",
    }
    check = advise_evidence.check_roles(snap, crew)
    assert check.status == "policy_problems"
    assert any("kullanılamıyor" in p and "not_listed" in p for p in check.problems)
    assert not any("is not an id" in p for p in check.problems)


async def test_apply_opens_the_layers_keeps_the_others_and_says_so(tmp_path: Path) -> None:
    saved: list[Any] = []
    session = session_for(tmp_path, saved, "bash+loop_guard")
    before = set(session.anatomy_layers())
    await draft_crew(session)
    reply = await session.run("/model advise apply")
    assert not reply.failed, reply.text
    assert set(session.anatomy_layers()) == before | {"model_roles", "subagents"}
    assert "agent" in [spec.name for spec in session.tools.specs()]
    assert session.agent._anatomy == session.anatomy  # pyright: ignore[reportPrivateUsage]
    assert not session.anatomy_chosen  # a later save keeps the saved pack, not this run's
    ((roles, main, layers, fallbacks),) = saved
    assert main is None and layers == ("model_roles", "subagents") and fallbacks == {}
    assert roles == {
        "worker": f"{GO}/hy4-flash",
        "reviewer": f"{GO}/deepseek-v4.1-flash",
    }
    assert (
        copy.advise_layers_opened(
            [copy.LAYER_TITLES["model_roles"], copy.LAYER_TITLES["subagents"]]
        )
        in reply.text
    )


async def test_apply_says_nothing_about_layers_that_were_open(tmp_path: Path) -> None:
    saved: list[Any] = []
    session = session_for(tmp_path, saved, "bash+model_roles+subagents")
    tools = session.tools
    await draft_crew(session)
    reply = await session.run("/model advise apply")
    assert not reply.failed, reply.text
    assert saved and saved[0][1] is None and session.tools is tools
    assert "Katman açıldı" not in reply.text


async def test_apply_opens_nothing_when_saving_fails(tmp_path: Path) -> None:
    session = session_for(tmp_path, [])
    await draft_crew(session)

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    session._save_roles = broken  # type: ignore[reportPrivateUsage]
    anatomy, tools, permissions = session.anatomy, session.tools, session.permissions
    reply = await session.run("/model advise apply")
    assert reply.failed and copy.ADVISE_SAVE_FAILED in reply.text
    assert (session.anatomy, session.tools, session.permissions) == (anatomy, tools, permissions)
    assert session.agent._anatomy == anatomy  # type: ignore[reportPrivateUsage]
    assert not session.anatomy_chosen
    assert session.roles.config.roles == {}


async def test_apply_writes_nothing_when_the_layers_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[Any] = []
    session = session_for(tmp_path, saved)
    anatomy, tools = session.anatomy, session.tools
    await draft_crew(session)

    def broken(picked: Any) -> Any:
        raise OSError("no tools")

    monkeypatch.setattr(session, "_build_tools", broken)
    reply = await session.run("/model advise apply")
    assert reply.failed and copy.ADVISE_LAYERS_FAILED in reply.text
    assert saved == [] and session.anatomy == anatomy and session.tools is tools
    assert session.roles.config.roles == {}


def test_saved_settings_get_roles_and_layers_in_one_write(monkeypatch: pytest.MonkeyPatch) -> None:
    kept: list[Settings] = []
    before = Settings(roles={"refine": "cheap"}, anatomy="files")
    monkeypatch.setattr(app, "load_settings", lambda: before)
    monkeypatch.setattr(app, "save_settings", kept.append)
    app.remember_roles({"compact": f"{GO}/hy4-flash"}, None, ("model_roles",))
    (saved,) = kept
    assert saved.anatomy == "files+model_roles"
    assert saved.roles == {"refine": "cheap", "compact": f"{GO}/hy4-flash"}


async def test_an_applied_explicit_role_is_routed(tmp_path: Path) -> None:
    session = session_for(tmp_path, [])
    await draft_crew(session)
    reply = await session.run("/model advise apply")
    assert not reply.failed, reply.text
    route = session.roles.resolve("worker")
    assert route.action == "route" and route.target == Target(GO, "hy4-flash")


def test_input_types_given_as_mime_types_are_named_by_kind() -> None:
    entry = {
        **ENTRIES[0],
        "id": "mime-model",
        "modalities": {
            "input": [
                "text/plain",
                "image/jpeg",
                "image/png",
                "video/mp4",
                "audio/wav",
                "application/pdf",
                "application/x-unknown",
            ]
        },
    }
    live([*ENTRIES, entry])
    assert pricing.input_types(GO, "mime-model") == ("text", "image", "video", "audio", "pdf")
    plain = {**entry, "id": "plain-model", "modalities": {"input": ["text", "image", "file"]}}
    live([plain])
    assert pricing.input_types(GO, "plain-model") == ("text", "image", "pdf")
