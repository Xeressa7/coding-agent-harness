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
from openhood.llm.providers import get_provider, probe_local

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def model(
    cost_in: float,
    cost_out: float,
    released: str,
    context: int = 1_000_000,
    tools: bool = True,
    status: str | None = None,
) -> dict[str, Any]:
    return {
        "cost": {"input": cost_in, "output": cost_out, "cache_read": cost_in / 10},
        "limit": {"context": context, "output": 8000},
        "release_date": released,
        "status": status,
        "tool_call": tools,
    }


def payload(**models: dict[str, Any]) -> dict[str, Any]:
    return {"opencode": {"models": models}}


# Zen has no tier table entry: its tiers come from its own list. The list holds, besides three
# good models, every kind of model that must never be recommended.
WORLD = payload(
    **{
        "acme-lite-1": model(0.1, 0.2, "2026-10-01"),
        "acme-lite-0.9": model(0.1, 0.2, "2026-08-01"),  # an older version of the same family
        "acme-mid-1": model(0.5, 2.0, "2026-10-01"),
        "acme-max-1": model(2.0, 8.0, "2026-09-01"),
        "acme-healthcare-1": model(0.3, 1.0, "2026-10-01"),  # specialised
        "acme-nocalls-1": model(0.2, 0.4, "2026-10-01", tools=False),
        "acme-tiny-1": model(0.1, 0.2, "2026-10-01", context=32_000),
        "acme-old-1": model(0.01, 0.02, "2025-01-01", status="deprecated"),
        "acme-beta-1": model(0.05, 0.1, "2026-10-01", status="beta"),
        "acme-ancient-1": model(0.3, 0.6, "2025-02-01"),  # a generation behind
    }
)
SERVED = tuple(WORLD["opencode"]["models"]) + ("acme-unpriced-1",)
PROV = "opencode"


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


def ask(served: tuple[str, ...] = SERVED, **kw: Any) -> Any:
    return advise(AdvisorInputs((PROV,), now=NOON, served={PROV: served}, **kw))


# --- tiers come from the provider's own list, the catalog only prices and filters -------------


async def test_tiers_come_from_the_providers_list_and_skip_every_odd_model(tmp_path: Path) -> None:
    state = await load(WORLD, tmp_path)
    assert state.source == "live"
    advice = ask()
    info = advice.providers[0]
    # one family once (newest), no specialised, no tool-less, no tiny window, no deprecated or
    # beta, no old generation, no unpriced model; and no strong tier at all
    assert info.tiers == {"cheap": "acme-lite-1", "balanced": "acme-mid-1"}
    assert info.tiers_source == "price"
    assert advice.role_map()["compact"] == "opencode/acme-lite-1"
    assert advice.leader is None  # not in the leader order, and no quota to judge it by
    assert not advice.hard  # nothing is a strong pick without a known quota
    assert advice.stale is None


async def test_a_new_catalog_model_enters_the_advice_without_touching_code(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    assert "acme-new-1" not in str(ask().providers[0].tiers)
    newer = _copy.deepcopy(WORLD)
    newer[PROV]["models"]["acme-new-1"] = model(0.05, 0.1, "2026-12-10")
    await catalog.refresh(transport(newer), tmp_path / "catalog.json", 1_000_000.0 + 86_400 * 2)
    activate_plan_table(plan_table.active())
    after = ask((*SERVED, "acme-new-1"))
    assert after.role_map()["compact"] == "opencode/acme-new-1"
    assert ask().role_map()["compact"] == "opencode/acme-lite-1"  # but only if the list has it


async def test_a_price_drop_reorders_the_tiers(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    assert ask().providers[0].tiers == {"cheap": "acme-lite-1", "balanced": "acme-mid-1"}
    cheaper = _copy.deepcopy(WORLD)
    cheaper[PROV]["models"]["acme-max-1"] = model(0.02, 0.04, "2026-09-01")  # a price cut
    await catalog.refresh(transport(cheaper), tmp_path / "catalog.json", 1_000_000.0 + 86_400 * 2)
    activate_plan_table(plan_table.active())
    assert ask().providers[0].tiers == {"cheap": "acme-max-1", "balanced": "acme-lite-1"}


async def test_only_what_the_provider_serves_can_be_named(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    tiers = ask(("acme-mid-1", "acme-max-1")).providers[0].tiers
    assert tiers == {"cheap": "acme-mid-1", "balanced": "acme-mid-1"}


async def test_no_model_list_means_unknown_tiers_not_guessed_ones(tmp_path: Path) -> None:
    await load(WORLD, tmp_path)
    advice = advise(AdvisorInputs((PROV,), now=NOON))
    assert advice.providers == () and advice.role_map() == {}
    assert advice.unplanned[0].reason == "no_list"
    text = copy.advise_unplanned(advice.unplanned[0])
    assert "kademe bilinmiyor" in text and "liste alınamadı" in text


def test_specialised_ids_are_never_candidates() -> None:
    # real ids from models.dev, OpenCode Zen/Go and OpenRouter lists
    for odd in (
        "gpt-6.2-sol-healthcare",
        "gpt-6.3-astra-cyber",
        "muse-spark-1.2-contributor",
        "gpt-live-1",
        "gpt-image-2.5-sunburst",
        "gpt-transcribe",
        "text-embedding-3-small",
        "qwen3-embedding-8b",
        "deepseek-v4.1-flash-fast",
        "deepseek-v4.1-flash-ultra-fast",
        "gpt-6-luna-decision",
        "whisper-large-v3",
        "grok-voice-tts-1.0",
        "veo-3.1",
        "seedance-2.5",
        "voyage-code-4",
        "iceman-contributor-free",
    ):
        assert plans.is_specialized(odd), odd
    for fine in (
        "glm-5.3",
        "glm-5.3-flash",
        "deepseek-v4.1-flash",
        "deepseek-v4-pro",
        "kimi-k3.1-pro",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "gpt-6.2-sol",
        "gpt-6-luna",
        "minimax-m4",
        "qwen4-max",
        "mistral-large-4",
        # brand and family words are not variant suffixes
        "muse-ember-1.1",
        "muse-wonder-1.0",
        "qwen3.8-omni-flash",
        "nemotron-3-ultra",
        "subq-savant-1.4",
    ):
        assert not plans.is_specialized(fine), fine


def test_one_family_is_listed_once_by_its_newest_version() -> None:
    chosen = plans.latest_per_family(
        "opencode-go",
        ["glm-5.3", "glm-5.4", "glm-5.3-flash", "deepseek-v4.1-flash", "deepseek-v4-pro"],
    )
    assert sorted(chosen) == ["deepseek-v4-pro", "deepseek-v4.1-flash", "glm-5.3-flash", "glm-5.4"]


# --- a plan with allowances: documented quota decides, unknown share is only listed ------------

GO = "opencode-go"
GO_SERVED = (
    "glm-5.3", "glm-5.4", "deepseek-v4.1-flash", "deepseek-v4-pro", "kimi-k3.1-pro",
    "muse-spark-1.2-contributor", "gpt-6-luna", "hy4-flash", "qwen4-max",
    "text-embedding-3-small", "deepseek-v4.1-flash-fast",
)  # fmt: skip


def test_go_recommends_only_documented_models_that_pass_the_gate() -> None:
    advice = advise(AdvisorInputs((GO,), now=NOON, served={GO: GO_SERVED}))
    assert advice.providers[0].tiers == {
        "cheap": "deepseek-v4.1-flash",
        "balanced": "deepseek-v4.1-flash",
        "strong": "glm-5.3",
    }
    assert advice.providers[0].tiers_source == "quota"
    recommended = {
        i.target.model for i in (advice.leader, *advice.roles.values(), *advice.hard) if i
    }
    # documented but too big a share of a 5-hour window: not recommended
    assert not recommended & {"kimi-k3.1-pro", "deepseek-v4-pro", "glm-5.4"}
    # no documented share: listed as unverified, never recommended, no share invented
    listed = {u.model for u in advice.unverified}
    assert {"gpt-6-luna", "hy4-flash", "qwen4-max"} <= listed
    assert not recommended & listed
    assert listed.isdisjoint({"muse-spark-1.2-contributor", "text-embedding-3-small"})
    assert plans.allowance(GO, "hy4-flash") is None
    assert "kota payı bilinmiyor" in copy.advise_panel(advice, NOON, layer_on=True)


def test_go_models_the_provider_does_not_serve_are_not_recommended() -> None:
    advice = advise(AdvisorInputs((GO,), now=NOON, served={GO: ("deepseek-v4.1-flash",)}))
    assert advice.providers[0].tiers == {
        "cheap": "deepseek-v4.1-flash",
        "balanced": "deepseek-v4.1-flash",
        "strong": "deepseek-v4.1-flash",
    }
    assert {i.target.model for i in advice.roles.values()} == {"deepseek-v4.1-flash"}


# --- tier table: a retired model gives way to its family's newest ------------------------------


def test_a_table_model_that_is_gone_moves_to_its_family_newest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        pricing.PRICES, ("anthropic", "claude-sonnet-5-6"), pricing.Price(2, 0.1, 10)
    )
    monkeypatch.setitem(pricing.META, ("anthropic", "claude-sonnet-5-6"), ("2026-12-01", None))
    monkeypatch.setitem(
        pricing.META, ("anthropic", "claude-sonnet-5-5"), ("2026-09-28", "deprecated")
    )
    assert plans.current_of("anthropic", "claude-sonnet-5-5") == "claude-sonnet-5-6"
    assert plans.current_of("anthropic", "claude-opus-5-5") == "claude-opus-5-5"  # still current
    served = ("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-5")
    tiers = advise(AdvisorInputs(("anthropic",), now=NOON, served={"anthropic": served})).providers[
        0
    ]
    assert tiers.tiers is not None and tiers.tiers["balanced"] == "claude-sonnet-5-6"
    assert tiers.tiers["strong"] == "claude-opus-5-5" and tiers.tiers_source == "table"


def test_the_frontier_providers_keep_their_table_tiers_whatever_the_prices() -> None:
    assert PROFILES["anthropic"] == {
        "strong": "claude-opus-5-5",
        "balanced": "claude-sonnet-5-5",
        "cheap": "claude-haiku-5-5",
    }
    for name in ("chatgpt", "openai"):
        assert PROFILES[name] == {
            "strong": "gpt-6.3-astra",
            "balanced": "gpt-6.2-sol",
            "cheap": "gpt-6-luna",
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
    advice = advise(
        AdvisorInputs((PROV,), now=datetime.fromtimestamp(week, UTC), served={PROV: SERVED})
    )
    assert advice.stale is not None and advice.stale.source == "cache"
    assert advice.stale.age_days == 7
    assert "7 gün eski" in copy.advise_stale(advice.stale)
    assert advice.role_map()["compact"] == "opencode/acme-lite-1"  # still the catalog's data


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
    assert raw["fetched"] == 1_000_000.0 and "opencode" in raw["data"]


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
    assert names["openrouter"].reason == "no_list"
    assert names["openrouter"].key == "providers.openrouter.tiers"
    assert "openrouter" not in advice.inputs["connected"]
    served = advise(
        AdvisorInputs(("openrouter",), now=NOON, served={"openrouter": ("x/unpriced",)})
    )
    assert served.unplanned[0].reason == "no_prices"  # served, but nothing priced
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


def test_price_tiers_ignore_the_long_context_price(monkeypatch: pytest.MonkeyPatch) -> None:
    low = pricing.Tiered(pricing.Price(0.1, 0.01, 0.5), 272_000, pricing.Price(9, 0.9, 45))
    monkeypatch.setitem(pricing.PRICES, ("acme", "alpha-1"), low)
    monkeypatch.setitem(pricing.PRICES, ("acme", "beta-1"), pricing.Price(3, 0.3, 12))
    tiers = plans.derive_tiers_from_prices("acme", ["alpha-1", "beta-1"])
    assert tiers is not None and tiers["cheap"] == "alpha-1"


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
    # no model is known to take images here, so no designer is proposed
    assert tuple(advice.roles) == tuple(r for r in ROLES if r != "designer")


# --- review round: data that must never break the chat ---------------------------------------


@pytest.mark.parametrize(
    "windows", ["windows = []", 'windows = [{ label = "5h", span = "5h", share = 0.2 }]']
)
def test_a_go_table_without_a_5_hour_window_does_not_break_startup(
    tmp_path: Path, windows: str
) -> None:
    path = write(tmp_path, f'[providers.opencode-go]\nkind = "subscription"\n{windows}\n')
    loaded = plan_table.load(path)
    activate_plan_table(loaded)  # must not raise
    assert plans.derive_tiers("opencode-go") is None  # no gate window: no derived tiers
    assert advise(AdvisorInputs(("opencode-go", "anthropic"), now=NOON)).role_map()


def test_a_table_that_cannot_be_applied_falls_back_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import roles  # noqa: PLC0415

    real = roles.build_profiles
    calls: list[int] = []

    def broken(table: plan_table.PlanTable) -> dict[str, dict[str, str]]:
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("5 saat")
        return real(table)

    monkeypatch.setattr(roles, "build_profiles", broken)
    activate_plan_table(plan_table.load(write(tmp_path, '[providers.acme]\nkind = "metered"\n')))
    active = plan_table.active()
    assert "acme" not in active.table.providers  # the built-in table is in force
    assert any("could not be applied" in p for p in active.problems)
    assert PROFILES["anthropic"]  # and works
    assert advise(AdvisorInputs(("anthropic",), now=NOON)).table_problems == active.problems


def test_ids_with_two_version_numbers_order_correctly() -> None:
    assert plans.parse_id("claude-opus-4-10") == ("claude-opus", (4, 10))
    assert plans.parse_id("claude-opus-4-10")[1] > plans.parse_id("claude-opus-4-9")[1]
    assert plans.parse_id("gpt-6.2-sol") == ("gpt-sol", (6, 2))
    assert plans.latest_per_family("anthropic", ["claude-opus-4-9", "claude-opus-4-10"]) == [
        "claude-opus-4-10"
    ]


# --- learned budgets: plan type and plan changes ---------------------------------------------


def test_budgets_are_kept_per_plan_type(tmp_path: Path) -> None:
    store = BudgetStore(tmp_path / "learned.json")
    for i, usd in enumerate((10.0, 11.0, 12.0)):
        store.record("chatgpt", "5 saat", f"p{i}", usd, NOON, "plus")
    for i, usd in enumerate((100.0, 110.0, 120.0)):  # Pro holds ten times as much
        assert store.record("chatgpt", "5 saat", f"q{i}", usd, NOON, "pro")
    assert store.rates("chatgpt", "plus") == {"5 saat": pytest.approx(11.0)}
    assert store.rates("chatgpt", "pro") == {"5 saat": pytest.approx(110.0)}
    assert store.rates("chatgpt") == {}  # an unknown plan shares neither


def test_a_changed_plan_starts_a_new_series_after_three_periods_in_a_row(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    store = BudgetStore(path)
    for i, usd in enumerate((10.0, 11.0, 12.0)):
        store.record("go", "ay", f"p{i}", usd, NOON)
    assert not store.record("go", "ay", "n1", 100.0, NOON)  # misfits, kept out for now
    assert not store.record("go", "ay", "n1", 101.0, NOON)  # the same period is not a new one
    assert not store.record("go", "ay", "n2", 105.0, NOON)
    assert store.rates("go") == {"ay": pytest.approx(11.0)}
    assert BudgetStore(path).rates("go") == {"ay": pytest.approx(11.0)}  # counted on disk too
    assert not store.record("go", "ay", "n3", 110.0, NOON)  # third in a row: the series restarts
    assert store.rates("go") == {}  # the old series is gone
    store.record("go", "ay", "n4", 100.0, NOON)
    store.record("go", "ay", "n5", 102.0, NOON)
    store.record("go", "ay", "n6", 104.0, NOON)
    assert store.rates("go") == {"ay": pytest.approx(102.0)}


def test_a_fitting_period_ends_the_run_of_misfits(tmp_path: Path) -> None:
    store = BudgetStore(tmp_path / "learned.json")
    for i, usd in enumerate((10.0, 11.0, 12.0)):
        store.record("go", "ay", f"p{i}", usd, NOON)
    store.record("go", "ay", "n1", 100.0, NOON)
    store.record("go", "ay", "n2", 100.0, NOON)
    assert store.record("go", "ay", "fit", 11.5, NOON)
    store.record("go", "ay", "n3", 100.0, NOON)  # counted from zero again
    assert store.rates("go")["ay"] < 20


# --- catalog hardening ------------------------------------------------------------------------


async def test_an_oversized_catalog_is_not_read_and_the_reason_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "MAX_BYTES", 1000)
    big = {"opencode": {"models": {f"m{i}": model(1, 2, "2026-01-01") for i in range(200)}}}
    state = await catalog.refresh(transport(big), tmp_path / "catalog.json", 1.0)
    assert state.source == "fallback" and "larger than" in state.problem
    advice = advise(AdvisorInputs((PROV,), now=NOON, served={PROV: SERVED}))
    assert advice.stale is not None and "larger than" in advice.stale.problem
    assert "larger than" in copy.advise_stale(advice.stale)
    assert advice.inputs["catalog_problem"] == advice.stale.problem


@pytest.mark.parametrize("body", [[], {"opencode": []}, {"opencode": {"models": 5}}, "text"])
async def test_a_malformed_catalog_is_a_visible_problem_not_a_crash(
    tmp_path: Path, body: Any
) -> None:
    state = await catalog.refresh(transport(body), tmp_path / "catalog.json", 1.0)
    assert state.source == "fallback" and state.problem


async def test_after_a_failed_fetch_the_network_is_left_alone_for_ten_minutes(
    tmp_path: Path,
) -> None:
    await load(WORLD, tmp_path)
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        raise httpx.ConnectError("down")

    down = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    path = tmp_path / "catalog.json"
    day2 = 1_000_000.0 + 2 * 86_400
    first = await catalog.refresh(down, path, day2)
    assert first.source == "cache" and "ConnectError" in first.problem and len(attempts) == 1
    await catalog.refresh(down, path, day2 + 300)
    assert len(attempts) == 1  # too soon: no new request
    await catalog.refresh(down, path, day2 + 601)
    assert len(attempts) == 2  # ten minutes later it tries again


async def test_a_catalog_that_is_too_slow_is_given_up_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio  # noqa: PLC0415

    monkeypatch.setattr(catalog, "TOTAL_SECONDS", 0.05)

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            await asyncio.sleep(1)
            yield b"{}"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Slow())

    slow = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    state = await catalog.refresh(slow, tmp_path / "catalog.json", 1.0)
    assert state.source == "fallback" and "TimeoutError" in state.problem


async def test_catalog_output_modalities_keep_non_text_models_out(tmp_path: Path) -> None:
    world = _copy.deepcopy(WORLD)
    world[PROV]["models"]["acme-pixel-1"] = {
        **model(0.1, 0.2, "2026-10-01"),
        "modalities": {"input": ["text"], "output": ["text", "image"]},
    }
    world[PROV]["models"]["acme-free-1"] = model(0, 0, "2026-10-01")  # free: no price to rank by
    await load(world, tmp_path)
    served = (*SERVED, "acme-pixel-1", "acme-free-1")
    assert ask(served).providers[0].tiers == {"cheap": "acme-lite-1", "balanced": "acme-mid-1"}
    assert pricing.text_output(PROV, "acme-pixel-1") is False
    assert plans.usable(PROV, "acme-mid-1")


# --- local providers --------------------------------------------------------------------------


async def test_probe_survives_odd_hosts_and_reads_0_0_0_0_as_loopback() -> None:
    import asyncio  # noqa: PLC0415

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    ollama = get_provider("ollama")
    assert not await probe_local(ollama, {"OLLAMA_HOST": "::1"})  # an invalid URL: no raise
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        assert await probe_local(ollama, {"OLLAMA_HOST": f"0.0.0.0:{port}"})


def test_a_local_model_without_tiers_is_never_an_embedding_model() -> None:
    advice = advise(
        AdvisorInputs(
            (),
            now=NOON,
            local=("ollama",),
            served={"ollama": ("nomic-embed-text", "qwen3-coder")},
            config=AdvisorConfig(local_side=True),
        )
    )
    assert advice.roles["compact"].label == "ollama/qwen3-coder"


def test_copy_keeps_the_same_side_roles_as_the_registry() -> None:
    assert copy.SIDE_ROLES == ROLES
