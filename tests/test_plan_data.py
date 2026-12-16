"""Plan data: the live catalog, the user's plans.toml, learned budgets, the advisor's reach
(unplanned providers, leader order, local models) and the role registry. No network: the
catalog is a fake served through a mock transport."""

import copy as _copy
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.cli import copy
from openhood.core.advisor import AdvisorConfig, AdvisorInputs, advise, parse_advisor_config
from openhood.core.budget_store import BudgetStore
from openhood.core.roles import (
    DEFAULT_TIERS,
    PROFILES,
    ROLE_SPECS,
    ROLES,
    activate_plan_table,
)
from openhood.llm import catalog, plan_table, plans, pricing

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def model(
    cost_in: float, cost_out: float, released: str, context: int = 1_000_000
) -> dict[str, Any]:
    return {
        "cost": {"input": cost_in, "output": cost_out, "cache_read": cost_in / 10},
        "limit": {"context": context, "output": 8000},
        "release_date": released,
        "status": None,
    }


def payload(**models: dict[str, Any]) -> dict[str, Any]:
    return {"deepseek": {"models": models}}


WORLD = payload(
    **{
        "deepseek-big": model(2.0, 8.0, "2026-09-01"),
        "deepseek-mid": model(0.5, 2.0, "2026-10-01"),
        "deepseek-tiny": model(0.1, 0.2, "2026-10-01", context=32_000),  # too small a window
        "deepseek-old": {**model(0.01, 0.02, "2025-01-01"), "status": "deprecated"},
    }
)


def transport(data: dict[str, Any], calls: list[str] | None = None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        if "openrouter" in request.url.host:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json=data)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def offline() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def load(data: dict[str, Any], tmp_path: Path, now: float = 1_000_000.0) -> catalog.State:
    state = await catalog.refresh(transport(data), tmp_path / "catalog.json", now)
    activate_plan_table(plan_table.active())
    return state


# --- the catalog feeds prices and tiers -------------------------------------------------------


async def test_tiers_come_from_the_catalog_not_from_names(tmp_path: Path) -> None:
    state = await load(WORLD, tmp_path)
    assert state.source == "live"
    # deprecated and too-small models are out; of the rest: cheapest, lower middle, dearest
    assert plans.derive_tiers_from_prices("deepseek") == {
        "cheap": "deepseek-mid",
        "balanced": "deepseek-mid",
        "strong": "deepseek-big",
    }
    assert PROFILES["deepseek"]["strong"] == "deepseek-big"
    advice = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert advice.role_map()["compact"] == "deepseek/deepseek-mid"
    assert advice.providers[0].tiers_source == "price"
    assert advice.stale is None


async def test_a_new_catalog_model_enters_the_advice_without_touching_code(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    before = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert "deepseek-new" not in before.role_map()["compact"]
    newer = _copy.deepcopy(WORLD)
    newer["deepseek"]["models"]["deepseek-new"] = model(0.05, 0.1, "2026-12-10")
    await catalog.refresh(transport(newer), tmp_path / "catalog.json", 1_000_000.0 + 86_400 * 2)
    activate_plan_table(plan_table.active())
    after = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert after.role_map()["compact"] == "deepseek/deepseek-new"
    assert PROFILES["deepseek"]["cheap"] == "deepseek-new"


async def test_a_price_drop_reorders_the_tiers(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    assert plans.derive_tiers_from_prices("deepseek")["strong"] == "deepseek-big"  # type: ignore[index]
    cheaper = _copy.deepcopy(WORLD)
    cheaper["deepseek"]["models"]["deepseek-big"] = model(0.2, 0.4, "2026-09-01")  # a price cut
    await catalog.refresh(transport(cheaper), tmp_path / "catalog.json", 1_000_000.0 + 86_400 * 2)
    tiers = plans.derive_tiers_from_prices("deepseek")
    assert tiers is not None and tiers["strong"] == "deepseek-mid"
    assert tiers["cheap"] == "deepseek-big"


async def test_served_models_limit_what_the_tiers_can_name(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    advice = advise(AdvisorInputs(("deepseek",), now=NOON, served={"deepseek": ("deepseek-big",)}))
    assert advice.providers[0].tiers == {
        "cheap": "deepseek-big",
        "balanced": "deepseek-big",
        "strong": "deepseek-big",
    }


async def test_a_fresh_cache_needs_no_network(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    calls: list[str] = []
    again = await catalog.refresh(transport(WORLD, calls), tmp_path / "catalog.json", 1_000_100.0)
    assert calls == [] and again.source == "live"


async def test_offline_with_a_cache_uses_it_and_says_it_is_old(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    await load(WORLD, tmp_path)
    week = 1_000_000.0 + 7 * 86_400
    state = await catalog.refresh(offline(), path, week)
    assert state.source == "cache" and state.age_days(week) == 7
    advice = advise(AdvisorInputs(("deepseek",), now=datetime.fromtimestamp(week, UTC)))
    assert advice.stale is not None and advice.stale.source == "cache"
    assert advice.stale.age_days == 7
    assert "7 gün eski" in copy.advise_stale(advice.stale)
    assert advice.role_map()["compact"] == "deepseek/deepseek-mid"  # still the catalog's data


async def test_offline_with_no_cache_runs_on_the_backup_table_and_says_so(tmp_path: Path) -> None:
    state = await catalog.refresh(offline(), tmp_path / "catalog.json", 5.0)
    assert state.source == "fallback"
    advice = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert advice.stale is not None and advice.stale.source == "fallback"
    assert "yedek tablo" in copy.advise_stale(advice.stale)
    assert advice.role_map()  # the backup prices still give an answer


async def test_the_cache_file_is_private_and_dated(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    path = tmp_path / "catalog.json"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    raw = json.loads(path.read_text())
    assert raw["fetched"] == 1_000_000.0 and "deepseek" in raw["data"]


async def test_a_corrupt_cache_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("{not json", encoding="utf-8")
    assert catalog.use_cache(path).source == "fallback"


async def test_openrouter_prices_come_from_its_own_list(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "openrouter" in request.url.host:
            row = {
                "id": "vendor/some-model",
                "pricing": {"prompt": "0.000001", "completion": "0.000004"},
                "context_length": 200_000,
                "created": 1_790_000_000,
            }
            return httpx.Response(200, json={"data": [row]})
        return httpx.Response(200, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await catalog.refresh(http, tmp_path / "catalog.json", 1.0)
    price = pricing.price_of("openrouter", "vendor/some-model")
    assert price is not None and (price.input, price.output) == (1.0, 4.0)
    assert pricing.context_window("openrouter", "vendor/some-model") == 200_000


# --- providers the table cannot place are shown, never dropped ---------------------------------


def test_a_connected_provider_without_prices_is_listed_as_unplanned() -> None:
    advice = advise(AdvisorInputs(("openrouter", "deepseek"), now=NOON))
    names = {u.provider: u for u in advice.unplanned}
    assert names["openrouter"].reason == "no_models"
    assert names["openrouter"].key == "providers.openrouter.tiers"
    assert "openrouter" not in advice.inputs["connected"]
    served = advise(
        AdvisorInputs(("openrouter",), now=NOON, served={"openrouter": ("x/unpriced",)})
    )
    assert served.unplanned[0].reason == "no_prices"
    assert "plans.toml" in copy.advise_unplanned(served.unplanned[0])
    panel = copy.advise_panel(served, NOON, layer_on=True)
    assert copy.ADVISE_HEAD_UNPLANNED in panel


def test_local_providers_stay_out_unless_the_user_allows_them() -> None:
    off = advise(AdvisorInputs(("deepseek",), now=NOON, local=("ollama",)))
    assert [u.reason for u in off.unplanned] == ["local_off"]
    assert off.unplanned[0].key == "advisor.local_side"
    assert not off.roles["compact"].free
    on = advise(
        AdvisorInputs(
            ("deepseek",),
            now=NOON,
            local=("ollama",),
            served={"ollama": ("qwen3-coder",)},
            config=AdvisorConfig(local_side=True),
        )
    )
    assert on.roles["compact"].label == "ollama/qwen3-coder" and on.roles["compact"].free
    assert on.leader is None or on.leader.target.provider != "ollama"  # never leads
    assert copy.ADVISE_LOCAL_NOTE in copy.advise_panel(on, NOON, layer_on=True)


# --- the user's plans.toml ----------------------------------------------------------------------


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "plans.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_user_provider_enters_the_advice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(pricing.PRICES, ("acme", "acme-fast"), pricing.Price(0.01, 0.001, 0.02))
    monkeypatch.setitem(pricing.PRICES, ("acme", "acme-pro"), pricing.Price(3, 0.3, 12))
    path = write(
        tmp_path,
        'leader_order = ["acme"]\n[providers.acme]\nkind = "metered"\n'
        '[providers.acme.tiers]\nstrong = "acme-pro"\n'
        'balanced = "acme-fast"\ncheap = "acme-fast"\n',
    )
    loaded = plan_table.load(path)
    assert loaded.problems == () and loaded.leader_order_is_user
    activate_plan_table(loaded)
    advice = advise(AdvisorInputs(("acme", "deepseek"), now=NOON))
    assert advice.leader is not None and advice.leader.label == "acme/acme-fast"
    assert advice.role_map()["compact"] == "acme/acme-fast"
    assert advice.leader_order_source == "plans_file"
    info = next(p for p in advice.providers if p.provider == "acme")
    assert info.tiers_source == "table" and info.kind == "metered"


def test_a_user_file_adds_allowances_by_dollar_or_percent(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        '[providers.acme]\nkind = "subscription"\nmonthly_usd = 20\n'
        '[providers.acme.models]\n"acme-a" = { usd = 100 }\n"acme-b" = { pct = 50 }\n',
    )
    loaded = plan_table.load(path)
    assert loaded.problems == ()
    assert loaded.table.providers["acme"].allowances() == {"acme-a": 100.0, "acme-b": 10.0}
    activate_plan_table(loaded)
    assert plans.ALLOWANCE_USD["acme"]["acme-b"] == 10.0
    assert "acme" in loaded.table.subscriptions()


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("this is = not toml [", "plans.toml"),
        ('[providers.acme]\nkind = "weird"\n', "providers.acme.kind"),
        ('[providers.acme]\nkind = "metered"\nflavour = 1\n', "flavour"),
        ('[providers.acme]\nkind = "metered"\n[providers.acme.models]\nm = { pct = 5 }\n', "pct"),
        ('[providers.acme]\nkind = "metered"\n[providers.acme.models]\nm = { usd = -1 }\n', "usd"),
        (
            '[providers.acme]\nkind = "metered"\nwindows = [{ label = "x", span = "soon" }]\n',
            "span",
        ),
        ('[providers.acme]\nkind = "metered"\n[providers.acme.tiers]\nstrong = "a"\n', "balanced"),
    ],
)
def test_a_broken_user_file_keeps_the_builtin_table_and_says_why(
    tmp_path: Path, text: str, fragment: str
) -> None:
    loaded = plan_table.load(write(tmp_path, text))
    assert loaded.problems and any(fragment in p for p in loaded.problems)
    assert "acme" not in loaded.table.providers
    assert loaded.table == plan_table.load_builtin()
    activate_plan_table(loaded)
    advice = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert advice.role_map() and advice.table_problems == loaded.problems
    assert copy.ADVISE_PROBLEMS_HEAD in copy.advise_panel(advice, NOON, layer_on=True)


def test_a_missing_user_file_is_not_a_problem(tmp_path: Path) -> None:
    loaded = plan_table.load(tmp_path / "nope.toml")
    assert loaded.problems == () and not loaded.leader_order_is_user


def test_user_tiers_correct_the_derived_ones(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        '[providers.deepseek.tiers]\nstrong = "deepseek-v4-pro"\n'
        'balanced = "deepseek-v4-pro"\ncheap = "deepseek-flash"\n',
    )
    activate_plan_table(plan_table.load(path))
    assert PROFILES["deepseek"]["balanced"] == "deepseek-v4-pro"
    assert plan_table.load(path).table.providers["deepseek"].kind == "metered"  # merged, not lost


# --- leader order is the user's to set ----------------------------------------------------------


def test_the_leader_order_setting_wins_and_the_advice_names_its_source() -> None:
    default = advise(AdvisorInputs(("anthropic", "deepseek"), now=NOON))
    assert default.leader is not None and default.leader.target.provider == "anthropic"
    assert default.leader_order_source == "default"
    mine = advise(
        AdvisorInputs(
            ("anthropic", "deepseek"),
            now=NOON,
            config=parse_advisor_config({"leader_order": ["deepseek", "anthropic"]}),
        )
    )
    assert mine.leader is not None and mine.leader.target.provider == "deepseek"
    assert mine.leader_order == ("deepseek", "anthropic")
    assert mine.leader_order_source == "settings"
    panel = copy.advise_panel(mine, NOON, layer_on=True)
    assert "deepseek > anthropic (senin ayarın)" in panel
    assert "(varsayılan)" in copy.advise_panel(default, NOON, layer_on=True)


def test_advisor_setting_problems_are_reported_not_raised() -> None:
    config = parse_advisor_config({"leader_order": "chatgpt", "local_side": "yes", "x": 1})
    assert len(config.problems) == 3 and config.leader_order == () and not config.local_side
    assert parse_advisor_config(None).problems == ()
    assert parse_advisor_config({"leader_order": ["a", "a", "b"]}).leader_order == ("a", "b")
    advice = advise(AdvisorInputs(("deepseek",), now=NOON, config=config))
    assert advice.table_problems == config.problems


# --- learned budgets persist --------------------------------------------------------------------


def test_learned_budgets_persist_across_sessions_after_enough_periods(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    store = BudgetStore(path)
    assert store.record("chatgpt", "5 saat", "p1", 10.0, NOON)
    assert store.record("chatgpt", "5 saat", "p2", 12.0, NOON)
    assert store.rates("chatgpt") == {}  # two periods are not enough
    store.record("chatgpt", "5 saat", "p3", 11.0, NOON)
    again = BudgetStore(path)  # a new session
    assert again.rates("chatgpt") == {"5 saat": pytest.approx(11.0)}
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_outlier_period_is_not_stored_and_a_period_updates_in_place(tmp_path: Path) -> None:
    store = BudgetStore(tmp_path / "learned.json")
    for i, usd in enumerate((10.0, 11.0, 12.0)):
        store.record("go", "ay", f"p{i}", usd, NOON)
    assert not store.record("go", "ay", "p9", 500.0, NOON)  # far beyond 3x the median
    assert store.record("go", "ay", "p0", 10.5, NOON)  # same period: replaced, not added
    assert store.rates("go") == {"ay": pytest.approx(11.0)}
    assert not store.record("go", "ay", "px", -1.0, NOON)


def test_a_corrupt_budget_file_reads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    path.write_text('{"samples": 5}', encoding="utf-8")
    assert BudgetStore(path).rates("chatgpt") == {}


def test_the_router_stores_what_any_percentage_provider_teaches(tmp_path: Path) -> None:
    from openhood.core.roles import RoleConfig, RoleRouter, Target  # noqa: PLC0415
    from openhood.llm.limits import LimitWindow  # noqa: PLC0415
    from openhood.messages import TokenUsage  # noqa: PLC0415

    path = tmp_path / "learned.json"
    percent = {"now": 10.0}
    reset = NOON + timedelta(hours=3)
    router = RoleRouter(
        RoleConfig(),
        main=lambda: Target("opencode-go", "glm-5.3"),
        client=lambda t: (_ for _ in ()).throw(AssertionError("no model call")),
        ready=lambda name: (True, ""),
        limits=lambda: [LimitWindow("5 saat", percent["now"], reset)],
        clock=lambda: NOON.timestamp(),
        budget_store=BudgetStore(path),
    )
    usage = TokenUsage(input_tokens=1_000_000, cached_tokens=0, output_tokens=100_000)
    for pct in (10.0, 12.0, 14.0, 16.0):  # Go has allowances; its windows teach all the same
        percent["now"] = pct
        router.record_main(Target("opencode-go", "glm-5.3"), usage)
        router._observe("opencode-go")  # pyright: ignore[reportPrivateUsage]
    assert router.learned_rates("opencode-go")["5 saat"] > 0
    stored = json.loads(path.read_text())["samples"]["opencode-go"]["5 saat"]
    assert len(stored) == 1 and stored[0]["usd"] > 0  # one sample per window period


# --- roles come from one registry ---------------------------------------------------------------


def test_roles_are_defined_once() -> None:
    assert tuple(r.id for r in ROLE_SPECS if r.background) == ROLES
    assert set(DEFAULT_TIERS) == set(ROLES)
    assert set(copy.ROLE_LABELS) == set(ROLES)
    assert copy.ADVISE_ROLE_LABELS["main"] == "Lider"
    advice = advise(AdvisorInputs(("deepseek",), now=NOON))
    assert tuple(advice.roles) == ROLES
