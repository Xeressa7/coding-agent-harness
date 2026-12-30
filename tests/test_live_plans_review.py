"""Live plan data: what must never be chosen automatically, what `apply` writes, and how old
or tiered prices are read. No network."""

import copy as _copy
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from test_live_plans import ENTRIES, GO, NOON, draft_crew, inputs, live, session_for

from openhood.cli import app, copy
from openhood.core.advisor import advise
from openhood.core.anatomy import DEFAULT_PRESET, get_preset
from openhood.core.config import Settings
from openhood.core.roles import PROFILES, PlanConfig, Target, activate_plan_table, parse_config
from openhood.llm import live_plans, plan_table, plans, pricing
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.messages import TokenUsage

pytestmark = pytest.mark.anyio

ALIAS = "deepseek-v4.1-flash-1214"
DAY = 86_400


def entry(model: str, **changes: Any) -> dict[str, Any]:
    found = _copy.deepcopy(next(e for e in ENTRIES if e["id"] == model))
    found.update(changes)
    return found


def training_alias() -> dict[str, Any]:
    found = entry("deepseek-v4.1-flash", id=ALIAS)
    found["go"]["training"] = True
    return found


# --- 1: a model that trains on prompts is never used by itself ---------------------------------


def test_training_is_read_from_the_served_alias() -> None:
    live([training_alias()])
    assert plans.trains(GO, "deepseek-v4.1-flash")
    advice = advise(inputs(served={GO: (ALIAS, "glm-5.3")}))
    picked = [advice.leader, *advice.roles.values(), *advice.hard]
    assert picked[0] is not None
    assert not [p for p in picked if p is not None and "deepseek" in p.label]
    assert f"{GO}/{ALIAS}" in advice.training


def test_new_facts_rebuild_the_tier_profiles(tmp_path: Path) -> None:
    session = session_for(tmp_path, [], "bash+model_roles")
    assert session.roles.resolve("worker").target == Target(GO, "deepseek-v4.1-flash")
    live_plans.use(GO, [training_alias()])  # arrives with the model list, mid-session
    route = session.roles.resolve("worker")
    assert route.target is None or "deepseek" not in route.target.model
    assert "deepseek-v4.1-flash" not in PROFILES[GO].values()


def test_a_default_tier_refuses_a_training_model_but_an_explicit_role_keeps_it(
    tmp_path: Path,
) -> None:
    user = tmp_path / "plans.toml"
    user.write_text(
        '[providers.opencode-go.tiers]\nstrong = "glm-5.3"\n'
        'balanced = "deepseek-v4.1-flash"\ncheap = "deepseek-v4.1-flash"\n',
        "utf-8",
    )
    activate_plan_table(plan_table.load(user))
    live_plans.use(GO, [training_alias()])
    session = session_for(tmp_path, [], "bash+model_roles")
    assert session.roles.resolve("worker").target is None
    session.roles.config = parse_config({"subagent": f"{GO}/deepseek-v4.1-flash"})
    assert session.roles.resolve("worker").target == Target(GO, "deepseek-v4.1-flash")


# --- 2 and 3: what `apply` saves ----------------------------------------------------------------


class Store:
    """The settings file, in memory."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **saved: Any) -> None:
        self.saved = Settings(**saved)
        self.writes = 0
        monkeypatch.setattr(app, "load_settings", lambda: self.saved)
        monkeypatch.setattr(app, "save_settings", self.write)

    def write(self, settings: Settings) -> None:
        self.saved = settings
        self.writes += 1


def saving_session(tmp_path: Path, anatomy: str = "bash", **kw: Any) -> Any:
    session = session_for(tmp_path, [], anatomy, **kw)
    session._save_choice = app.remember  # type: ignore[reportPrivateUsage]
    session._save_roles = app.remember_roles  # type: ignore[reportPrivateUsage]

    async def models(provider: Any) -> list[ModelInfo]:
        return [ModelInfo(slug=s, display_name=s) for s in ("glm-5.3", "deepseek-v4.1-flash")]

    session._load_models = models  # type: ignore[reportPrivateUsage]
    session.model = "deepseek-v4.1-flash"
    return session


@pytest.mark.parametrize("failing", ["save", "layers"])
async def test_a_failed_apply_main_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    store = Store(monkeypatch, provider=GO, model="deepseek-v4.1-flash")
    session = saving_session(tmp_path)
    await draft_crew(session)

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    name = "_save_roles" if failing == "save" else "_build_tools"
    monkeypatch.setattr(session, name, broken)
    reply = await session.run("/model advise apply main")
    assert reply.failed and "disk full" in reply.text
    assert store.writes == 0 and store.saved.model == "deepseek-v4.1-flash"
    assert session.model == "deepseek-v4.1-flash" and not session.model_chosen


async def test_apply_main_with_a_failed_model_switch_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(monkeypatch, provider=GO, model="deepseek-v4.1-flash")
    session = saving_session(tmp_path)
    await draft_crew(session)

    async def broken(provider: Any) -> list[Any]:
        raise RuntimeError("list failed")

    monkeypatch.setattr(session, "_models_of", broken)
    reply = await session.run("/model advise apply main")
    assert reply.failed and copy.ADVISE_SWITCH_FAILED in reply.text
    assert store.writes == 0 and store.saved.model == "deepseek-v4.1-flash"
    assert session.model == "deepseek-v4.1-flash" and not session.model_chosen
    assert session.roles.config.roles == {}


async def test_apply_main_saves_everything_in_one_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(monkeypatch, provider=GO, model="deepseek-v4.1-flash")
    session = saving_session(tmp_path)
    await draft_crew(session)
    reply = await session.run("/model advise apply main")
    assert not reply.failed, reply.text
    assert store.writes == 1 and store.saved.model == session.model == "glm-5.3"
    assert set(store.saved.roles) == {"worker", "reviewer"}


@pytest.mark.parametrize(
    ("saved", "running", "expected"),
    [
        (None, "files", f"{DEFAULT_PRESET}+model_roles+subagents"),
        ("full+loop_guard+compaction", "files", "full+loop_guard+compaction+model_roles+subagents"),
        ("no-such-pack", "bash", f"{DEFAULT_PRESET}+model_roles+subagents"),
    ],
)
async def test_apply_adds_the_layers_to_the_saved_choice_not_the_running_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    saved: str | None,
    running: str,
    expected: str,
) -> None:
    store = Store(monkeypatch, anatomy=saved)
    session = saving_session(tmp_path, running)  # as started with --anatomy
    await draft_crew(session)
    reply = await session.run("/model advise apply")
    assert not reply.failed, reply.text
    await session.run("/theme dark")  # a later save must not bring the flag's layers in
    assert store.saved.anatomy is not None
    assert get_preset(store.saved.anatomy).model_dump(exclude={"name"}) == get_preset(
        expected
    ).model_dump(exclude={"name"})
    assert session.anatomy.model_roles and session.anatomy.subagents


# --- 4: a leader at every tier ------------------------------------------------------------------


def test_the_leader_falls_back_to_the_next_model_of_the_plan() -> None:
    live()
    advice = advise(inputs(plan=PlanConfig(opencode_go="go-plus")))
    assert advice.leader is not None and advice.leader.target.model == "glm-5.3"
    assert advise(inputs()).leader.target.model == "glm-5.3"  # type: ignore[union-attr]


def test_a_filling_plan_never_makes_the_cheap_model_the_leader() -> None:
    live()
    for used in range(0, 100, 5):
        advice = advise(inputs(windows={GO: (LimitWindow("ay", used),)}))
        assert advice.leader is None or advice.leader.target.model == "glm-5.3", used


async def test_apply_main_without_a_leader_says_so(tmp_path: Path) -> None:
    async def nearly_full(provider: Any) -> list[LimitWindow]:
        return [LimitWindow("ay", 90)]

    session = session_for(tmp_path, [], load_limits=nearly_full)
    reply = await session.run("/model advise --rules apply main")
    assert copy.ADVISE_NO_DRAFT in reply.text
    assert session.model == "glm-5.3"


# --- 5 and 6: what the side roles may go to ------------------------------------------------------


def only(*entries: dict[str, Any]) -> Any:
    live(list(entries))
    windows = {GO: (LimitWindow("ay", 99),)}
    served = tuple(e["id"] for e in entries)
    return advise(inputs(served={GO: served}, windows=windows))


def usage_of(value: Any) -> dict[str, Any]:
    found = entry("hy4-flash", id="acme-new")
    found["go"] = {"training": False, "monthly_usage": value}
    if value == "absent":
        del found["go"]["monthly_usage"]
    return found


@pytest.mark.parametrize("value", ["absent", {}, {"go": 0, "go-plus": 120}, {"go": "x"}])
def test_an_unknown_or_missing_allowance_is_never_chosen(value: Any) -> None:
    advice = only(usage_of(value))
    assert advice.role_map() == {} and advice.leader is None
    assert [u.model for u in advice.unverified] == ["acme-new"]
    assert plans.allowance(GO, "acme-new") is None


def test_zero_means_the_tier_does_not_include_the_model() -> None:
    found = entry("hy4-flash")
    found["go"]["monthly_usage"] = {"go": 0, "go-plus": 120}
    advice = only(found)
    assert plans.allowance(GO, "hy4-flash") is None  # not the built-in or another tier's
    assert advice.unverified[0].reason == "not_included"
    assert copy.ADVISE_NOT_INCLUDED_NOTE in copy.advise_panel(advice, NOON, layer_on=True)


def test_an_explicitly_unlimited_model_may_be_chosen() -> None:
    assert only(usage_of(None)).roles["compact"].target.model == "acme-new"


def test_a_small_context_window_is_not_given_a_role() -> None:
    live([entry("hy4-flash", limit={"context": 8000}), entry("muse-ember-1.1")])
    advice = advise(inputs(served={GO: ("hy4-flash", "muse-ember-1.1")}))
    assert advice.roles["compact"].target.model == "muse-ember-1.1"


# --- 7: long-context prices ---------------------------------------------------------------------


LONG = TokenUsage(input_tokens=500_000, cached_tokens=0, output_tokens=10_000)


def test_long_context_prices_are_read() -> None:
    live()
    assert pricing.cost_usd(GO, "gpt-6-luna", LONG) == pytest.approx(0.1075)
    short = TokenUsage(input_tokens=200_000, cached_tokens=0, output_tokens=10_000)
    assert pricing.cost_usd(GO, "gpt-6-luna", short) == pytest.approx(0.025)


@pytest.mark.parametrize(
    "when", [{"moon": "full"}, {"context": {"gte": 1}}, {"context": {"gt": "big"}}]
)
def test_an_unreadable_condition_keeps_the_catalog_tiers(
    monkeypatch: pytest.MonkeyPatch, when: dict[str, Any]
) -> None:
    tiered = pricing.Tiered(pricing.Price(1, 1, 1), 272_000, pricing.Price(3, 3, 3))
    monkeypatch.setitem(pricing.PRICES, (GO, "gpt-6-luna"), tiered)
    found = entry("gpt-6-luna")
    found["cost"]["text"]["input"]["overrides"][0]["when"] = when
    live([found])
    assert pricing.cost_usd(GO, "gpt-6-luna", LONG) == pytest.approx(1.53)


# --- 8 and 9: the cache file --------------------------------------------------------------------


def cached(path: Path, age_days: float) -> None:
    found = entry("glm-5.3")
    found["cost"]["text"]["input"]["price"] = 9.0
    live_plans.persist_to(path)
    live_plans.use(GO, [found], now=time.time() - age_days * DAY)
    live_plans.reset()
    live_plans.load_cache(path)
    activate_plan_table(plan_table.active())


def test_a_recent_cache_gives_its_prices(tmp_path: Path) -> None:
    cached(tmp_path / "live.json", 0)
    assert pricing.price_of(GO, "glm-5.3") == pricing.Price(9.0, 0.26, 4.4)
    assert advise(inputs()).live_age is None


def test_an_old_cache_gives_no_price_but_keeps_the_rest_and_says_so(tmp_path: Path) -> None:
    path = tmp_path / "live.json"
    cached(path, 30)
    assert pricing.price_of(GO, "glm-5.3") == pricing.Price(1.4, 0.26, 4.4)  # the catalog's
    assert plans.allowance(GO, "glm-5.3") == 200
    advice = advise(inputs())
    assert advice.live_age == 30
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert copy.advise_live_stale(30, expired=True) in panel
    assert json.loads(path.read_text("utf-8"))["providers"][GO]["fetched"] > 0


def test_the_temporary_file_is_per_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = os.replace

    def replace(source: Any, target: Any) -> None:
        seen.append(Path(source).name)
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    live_plans.persist_to(tmp_path / "live.json")
    live_plans.use(GO, [entry("glm-5.3")])
    assert seen == [f"live.json.{os.getpid()}.tmp"]
