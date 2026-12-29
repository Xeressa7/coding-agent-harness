"""Plan capacity: quota share instead of list price, the gate, model recency, provider-aware
quota, the DeepSeek peak-hour multiplier, and the advisor (`/model advise`)."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import ChatSession, _GateWords
from openhood.core import capacity as gate
from openhood.core.advisor import LEADER_ORDER, AdvisorInputs, advise
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.events import HarnessIntervened
from openhood.core.roles import (
    PROFILES,
    PlanConfig,
    RoleRouter,
    Target,
    activate_plan_table,
    parse_config,
)
from openhood.llm import plan_table, plans, pricing
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import get_provider, probe_local
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import TokenUsage

pytestmark = pytest.mark.anyio

GO = "opencode-go"
GATE = {"gate_pct": 20.0, "min_tasks": 30.0}
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)  # a Tuesday


@pytest.fixture(autouse=True)
def _classic(classic_world: None) -> None:
    """These tests describe the advisor on a known world (derivation: test_plan_data.py)."""


def go_used(five: float = 0.0, week: float = 0.0, month: float = 0.0) -> dict[str, float]:
    return {"5 saat": five, "hafta": week, "ay": month}


def judge(model: str, used: dict[str, float] | None = None, **kw: Any) -> gate.Verdict:
    return gate.judge(GO, model, used or go_used(), **{**GATE, **kw})


# --- quota share, not list price --------------------------------------------------------------


def test_reference_task_matches_the_measured_glm_share() -> None:
    cost = plans.reference_cost(GO, "glm-5.3")
    assert cost == pytest.approx(2.40, abs=0.02)
    assert plans.month_share_pct(GO, "glm-5.3", cost or 0) == pytest.approx(1.2, abs=0.02)


def test_go_tiers_follow_quota_share_not_list_price() -> None:
    activate_plan_table(plan_table.Loaded(plan_table.load_builtin()))  # no pinned tiers
    # Tiers are derived, not named: strong rests on the documented allowance, the cheaper tiers
    # may be models only the catalog knows (estimated allowance), never the other way round.
    assert PROFILES[GO]["strong"] == "glm-5.3"
    assert plans.derive_tiers(GO) == PROFILES[GO]
    share = {
        t: plans.month_share_pct(GO, m, plans.reference_cost(GO, m) or 0)
        for t, m in PROFILES[GO].items()
    }
    assert (share["cheap"] or 0) <= (share["balanced"] or 0) <= (share["strong"] or 0)
    assert "deepseek-v4-pro" not in PROFILES[GO].values()  # ~25x flash's share, superseded
    pro = plans.month_share_pct(
        GO, "deepseek-v4-pro", plans.reference_cost(GO, "deepseek-v4-pro") or 0
    )
    glm = plans.month_share_pct(GO, "glm-5.3", plans.reference_cost(GO, "glm-5.3") or 0)
    assert pro is not None and glm is not None and pro > 3 * glm


def test_pay_as_you_go_providers_keep_the_list_price_order() -> None:
    assert PROFILES["openai"] == {
        "strong": "gpt-6.3-astra",
        "balanced": "gpt-6.2-sol",
        "cheap": "gpt-6-luna",
    }
    assert plans.derive_tiers("openai") is None


# --- the gate ---------------------------------------------------------------------------------


def test_gate_excludes_kimi_on_the_owners_go_plan_and_names_the_numbers() -> None:
    v = judge("kimi-k3.1-pro")
    assert not v.ok and v.capacity is not None
    (reason,) = [r for r in v.reasons if r.kind == "window"]
    assert reason.window == "5 saat" and reason.value > 20 and reason.limit == pytest.approx(20)
    assert 5 < v.capacity.month_pct < 8  # one task, a few percent of the month
    assert v.capacity.estimated  # no history yet: a reference task


def test_gate_lets_glm_and_flash_through_and_stops_glm_54_and_v4_pro() -> None:
    assert judge("glm-5.3", leader=True).ok
    assert judge("deepseek-v4.1-flash", leader=True).ok
    assert not judge("glm-5.4").ok
    pro = judge("deepseek-v4-pro")  # ~6%/month: the gate stops it, recency does not
    assert not pro.ok and {r.kind for r in pro.reasons} == {"window"}


def test_gate_uses_the_remaining_window_not_the_whole_one() -> None:
    assert judge("glm-5.3", go_used(five=50)).ok  # 6% against 20% of 50
    assert not judge("glm-5.3", go_used(five=75)).ok  # 6% against 20% of 25 = 5


def test_leader_needs_room_for_min_tasks_this_month() -> None:
    assert judge("glm-5.3", go_used(month=40), leader=True).ok
    tight = judge("glm-5.3", go_used(month=75), leader=True)  # ~21 tasks left, 30 wanted
    assert [r.kind for r in tight.reasons] == ["leader"]
    assert judge("glm-5.3", go_used(month=75)).ok  # a side job is not held to it


def test_history_needs_three_samples_before_it_replaces_the_reference_task() -> None:
    assert gate.task_estimate(GO, "glm-5.3", [1.0, 9.0, 2.0]) == (2.0, "measured")
    two = gate.task_estimate(GO, "glm-5.3", [0.1, 0.2])
    assert two is not None and two[1] == "estimate" and two[0] == pytest.approx(2.41, abs=0.02)
    assert not judge("kimi-k3.1-pro", history=[0.3]).ok  # one cheap piece does not clear kimi
    assert not judge("kimi-k3.1-pro", history=[0.3, 0.4]).ok
    cheap = judge("kimi-k3.1-pro", history=[0.3, 0.4, 0.35])
    assert cheap.ok and cheap.capacity is not None and not cheap.capacity.estimated


def test_capacity_numbers_carry_their_source() -> None:
    v = judge("glm-5.3")
    assert v.capacity is not None
    text = copy.capacity_numbers(v.capacity)
    assert text == "görev başı ~%1,2 aylık [tahmin], ayda ~83 görev [tahmin]"
    measured = judge("glm-5.3", history=[2.0, 2.0, 2.0]).capacity
    assert measured is not None and "[ölçüm]" in copy.capacity_numbers(measured)


# --- recency ----------------------------------------------------------------------------------


def test_models_carry_release_date_and_status() -> None:
    assert pricing.release_date(GO, "deepseek-v4.1-flash") == "2026-12-14"
    assert pricing.release_date(GO, "glm-5.4") == "2026-12-03"
    assert pricing.is_deprecated("deepseek", "deepseek-v4-flash")
    assert not pricing.is_deprecated("deepseek", "deepseek-flash")
    assert pricing.price_of(GO, "glm-5.4") is not None  # added from models.dev


def test_ids_split_into_a_line_and_a_version() -> None:
    assert plans.parse_id("gpt-6.2-sol") == ("gpt-sol", (6, 2))
    assert plans.parse_id("glm-5.3-flash") == ("glm-flash", (5, 3))
    assert plans.parse_id("deepseek-v4.1-flash") == ("deepseek-flash", (4, 1))
    assert plans.parse_id("deepseek-v4-pro") == ("deepseek-pro", (4,))
    assert plans.parse_id("qwen3.8-max") == ("qwen-max", (3, 8))
    assert plans.parse_id("kimi-k3.1-pro") == ("kimi-pro", (3, 1))
    assert plans.parse_id("deepseek-v4.1-flash-1214") == ("deepseek-flash", (4, 1))


def test_a_newer_model_of_the_same_line_that_costs_no_more_supersedes() -> None:
    newer = plans.superseded("openai", "gpt-6-sol")
    assert newer is not None and (newer.by, newer.released) == ("gpt-6.2-sol", "2026-11-17")
    astra = plans.superseded("openai", "gpt-6-astra")
    assert astra is not None and astra.by == "gpt-6.3-astra"
    assert plans.superseded("openai", "gpt-6.2-sol") is None  # nothing newer on its line


def test_other_variants_never_supersede_whatever_their_date() -> None:
    # deepseek-v4.1-flash (2026-12-14) is newer and far cheaper, but it is another line
    assert plans.superseded(GO, "deepseek-v4-pro") is None
    assert plans.superseded("deepseek", "deepseek-v4-pro") is None
    # qwen3.8-flash is newer and cheaper than qwen3.8-max; glm-5.3-flash than glm-5.3
    assert plans.superseded(GO, "qwen3.8-max") is None
    assert plans.superseded(GO, "glm-5.3") is None
    assert plans.superseded(GO, "deepseek-v4.1-flash") is None


def test_a_future_cheaper_luna_does_not_take_the_other_chatgpt_tiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(pricing.PRICES, ("openai", "gpt-6.4-luna"), pricing.Price(0.05, 0.005, 0.2))
    monkeypatch.setitem(pricing.META, ("openai", "gpt-6.4-luna"), ("2026-12-30", None))
    for tier_model in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra"):
        assert plans.superseded("openai", tier_model) is None, tier_model
        assert gate.judge("chatgpt", tier_model, {}, **GATE).ok
    old_luna = plans.superseded("openai", "gpt-6-luna")  # its own line: this one is replaced
    assert old_luna is not None and old_luna.by == "gpt-6.4-luna"
    advice = advise(AdvisorInputs(("chatgpt",), now=NOON))
    assert advice.leader is not None and advice.leader.target.model == "gpt-6.2-sol"


def test_superseded_model_is_excluded_with_a_reason_that_names_the_newer_one() -> None:
    v = gate.judge("openai", "gpt-6-sol", {}, **GATE)
    (reason,) = [r for r in v.reasons if r.kind == "superseded"]
    assert reason.by == "gpt-6.2-sol" and reason.released == "2026-11-17"
    text = copy.advise_reason(reason, v)
    assert "aynı hatta daha yeni gpt-6.2-sol var (2026-11-17)" in text
    assert "fiyatı ~1,0× daha düşük [belge]" in text


def test_deprecated_model_is_excluded() -> None:
    v = gate.judge("deepseek", "deepseek-v4-flash", {}, **GATE)
    assert [r.kind for r in v.reasons] == ["deprecated"]


def test_dated_alias_the_provider_serves_wins_and_is_priced_like_its_base() -> None:
    served = ["glm-5.3", "deepseek-v4.1-flash-1214"]
    assert plans.served_id("deepseek-v4.1-flash", served) == "deepseek-v4.1-flash-1214"
    assert plans.served_id("deepseek-v4.1-flash", ["deepseek-v4.1-flash"]) == "deepseek-v4.1-flash"
    assert plans.served_id("deepseek-v4.1-flash", []) == "deepseek-v4.1-flash"
    assert pricing.price_of(GO, "deepseek-v4.1-flash-1214") == pricing.price_of(
        GO, "deepseek-v4.1-flash"
    )
    assert plans.allowance(GO, "deepseek-v4.1-flash-1214") == 100.0
    assert pricing.release_date(GO, "deepseek-v4.1-flash-1214") == "2026-12-14"
    assert pricing.is_deprecated("deepseek", "deepseek-v4-flash-20261214")


def test_only_date_like_suffixes_of_priced_models_are_stripped() -> None:
    assert pricing.base_id("deepseek-v4.1-flash-1214") == "deepseek-v4.1-flash"
    assert pricing.base_id("deepseek-v4.1-flash-20261214") == "deepseek-v4.1-flash"
    assert pricing.base_id("glm-4-0520") == "glm-4-0520"  # glm-4 is not a priced model
    assert pricing.base_id("deepseek-v4.1-flash-9999") == "deepseek-v4.1-flash-9999"
    assert pricing.base_id("gpt-6-luna-1399") == "gpt-6-luna-1399"  # not a date
    assert pricing.price_of("openai", "glm-4-0520") is None


# --- DeepSeek peak hours ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "minute", "peak"),
    [(0, 59, False), (1, 0, True), (3, 59, True), (4, 0, False), (5, 59, False),
     (6, 0, True), (9, 59, True), (10, 0, False), (23, 0, False)],
)  # fmt: skip
def test_peak_hours_in_utc_on_a_weekday(hour: int, minute: int, peak: bool) -> None:
    at = datetime(2026, 12, 15, hour, minute, tzinfo=UTC)  # Tuesday
    assert pricing.in_peak("deepseek", at) is peak


def test_peak_applies_to_weekdays_and_the_direct_api_only() -> None:
    saturday = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
    monday = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)
    assert not pricing.in_peak("deepseek", saturday)
    assert pricing.in_peak("deepseek", monday)
    assert not pricing.in_peak(GO, monday)  # Go has no time-of-day rule
    assert not pricing.in_peak("openai", monday)
    ends = pricing.peak_ends("deepseek", datetime(2026, 12, 15, 9, 40, tzinfo=UTC))
    assert ends == datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def test_peak_doubles_the_estimated_cost_of_the_direct_api_only() -> None:
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000)
    peak, calm = datetime(2026, 12, 15, 2, tzinfo=UTC), datetime(2026, 12, 15, 5, tzinfo=UTC)
    base = pricing.cost_usd("deepseek", "deepseek-flash", usage)
    assert base == pytest.approx(0.75)  # flash $0.15 / $0.60
    assert pricing.cost_usd("deepseek", "deepseek-flash", usage, peak) == pytest.approx(1.5)
    assert pricing.cost_usd("deepseek", "deepseek-flash", usage, calm) == pytest.approx(0.75)
    assert pricing.cost_usd(GO, "deepseek-v4.1-flash", usage, peak) == pytest.approx(0.75)


# --- provider-aware quota ---------------------------------------------------------------------


class Rig:
    """Main on chatgpt; each provider reports its own windows."""

    def __init__(self, roles: dict[str, str] | None = None, plan: dict[str, float] | None = None):
        self.windows: dict[str, list[LimitWindow]] = {}
        self.now = NOON.timestamp()
        self.main = Target("chatgpt", "gpt-6.2-sol")
        self.router = RoleRouter(
            parse_config(roles, None, plan),
            main=lambda: self.main,
            client=lambda t: ScriptedLLM([]),
            ready=lambda name: (True, ""),
            limits=lambda: self.windows.get("chatgpt", []),
            limits_of=lambda name: self.windows.get(name, []),
            clock=lambda: self.now,
            render=_GateWords(),
        )


def test_each_provider_keeps_its_own_windows() -> None:
    rig = Rig()
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 12)], GO: [LimitWindow("5 saat", 61)]}
    assert rig.router.quota().used == 12
    assert rig.router.quota(GO).used == 61
    assert rig.router.quota("chatgpt").used == 12
    assert rig.router.quota("anthropic").known is False


def test_go_side_role_under_a_chatgpt_main_is_paced_against_go_not_chatgpt() -> None:
    rig = Rig({"compact": f"{GO}/deepseek-v4.1-flash"})
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 5)], GO: [LimitWindow("5 saat", 30)]}
    route = rig.router.resolve("compact")
    assert route.target == Target(GO, "deepseek-v4.1-flash")
    assert (route.quota.used, route.quota.source) == (30, "provider")
    rig.windows[GO] = [LimitWindow("5 saat", 100)]  # Go is full, chatgpt is not
    full = rig.router.resolve("compact")
    assert full.target is None and "kota doldu" in full.reason
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 100)], GO: [LimitWindow("5 saat", 30)]}
    assert rig.router.resolve("compact").target is not None  # the main plan's fill is not Go's


def test_unknown_quota_of_another_provider_still_allows_the_explicit_role() -> None:
    rig = Rig({"compact": f"{GO}/deepseek-v4.1-flash"})
    route = rig.router.resolve("compact")
    assert route.target == Target(GO, "deepseek-v4.1-flash") and not route.quota.known
    event = rig.router.event(route)
    assert "kota bilinmiyor" in event.summary and event.data["quota_provider"] == GO  # type: ignore[index]
    assert route.verdict is not None and route.verdict.quota_unknown


def test_explicit_choice_is_never_blocked_but_carries_the_numbers() -> None:
    rig = Rig({"subagent": f"{GO}/kimi-k3.1-pro", "refine": f"{GO}/deepseek-v4-pro"})
    kimi = rig.router.resolve("worker")
    assert kimi.target == Target(GO, "kimi-k3.1-pro") and kimi.action == "route"
    assert "görev başı ~%6,8 aylık [tahmin]" in kimi.marks and "kapıdan geçmezdi" in kimi.marks
    assert kimi.marks in rig.router.event(kimi).summary
    pro = rig.router.resolve("refine")
    assert pro.target is not None and "kapıdan geçmezdi" in pro.marks


def test_an_automatic_tier_that_fails_the_gate_stays_on_main() -> None:
    rig = Rig()
    rig.main = Target(GO, "glm-5.3")
    rig.windows = {GO: [LimitWindow("5 saat", 0), LimitWindow("ay", 99)]}
    ok = rig.router.resolve("compact")  # flash, a side job
    assert ok.target == Target(GO, "deepseek-v4.1-flash") and ok.verdict is not None
    assert ok.verdict.capacity is not None and ok.verdict.ok


def test_task_history_comes_from_closed_tasks_and_skips_cancelled_ones() -> None:
    rig = Rig()
    glm = Target(GO, "glm-5.3")
    usage = TokenUsage(input_tokens=0, output_tokens=1_000_000)
    rig.router.record_main(glm, usage)  # $4.40
    assert rig.router.task_history(glm) == []  # the task is still open
    rig.router.close_task()
    rig.router.record_main(glm, usage)
    rig.router.close_task(keep=False)  # cancelled: not a sample
    assert rig.router.task_history(glm) == [pytest.approx(4.4)]
    cap = rig.router.verdict(glm).capacity
    assert cap is not None and cap.source == "estimate"  # one sample is not enough yet


def test_plan_thresholds_are_settings_with_defaults() -> None:
    assert (PlanConfig().gate_window_pct, PlanConfig().min_tasks) == (20.0, 30.0)
    cfg = parse_config(None, None, {"gate_window_pct": 50, "min_tasks": 10})
    assert not cfg.problems and cfg.plan.gate_window_pct == 50 and cfg.plan.min_tasks == 10
    rig = Rig({"subagent": f"{GO}/kimi-k3.1-pro"}, plan={"gate_window_pct": 50})
    rig.windows = {GO: [LimitWindow(label, 0) for label in ("5 saat", "hafta", "ay")]}
    assert "kapıdan geçmezdi" not in rig.router.resolve("worker").marks  # 34% < 50%


# --- the advisor ------------------------------------------------------------------------------


def owner_inputs(**kw: Any) -> AdvisorInputs:
    base: dict[str, Any] = {
        "connected": ("chatgpt", GO),
        "windows": {
            "chatgpt": (LimitWindow("5 saat", 12),),
            GO: (LimitWindow("5 saat", 3), LimitWindow("hafta", 20), LimitWindow("ay", 36)),
        },
        "now": NOON,
    }
    return AdvisorInputs(**{**base, **kw})


def test_advice_for_chatgpt_plus_and_a_go_key() -> None:
    advice = advise(owner_inputs())
    assert advice.leader is not None
    assert advice.leader.target.provider == "chatgpt"
    assert advice.leader.target.model in ("gpt-6.2-sol", "gpt-6.1-terra")
    assert advice.role_map() == {
        "compact": f"{GO}/deepseek-v4.1-flash",
        "refine": f"{GO}/deepseek-v4.1-flash",
        "worker": f"{GO}/deepseek-v4.1-flash",
        "researcher": f"{GO}/deepseek-v4.1-flash",
        "reviewer": f"{GO}/glm-5.3",
    }
    excluded = {v.label: v for v in advice.excluded}
    assert {f"{GO}/kimi-k3.1-pro", f"{GO}/glm-5.4", f"{GO}/deepseek-v4-pro"} <= set(excluded)
    assert f"{GO}/glm-5.3" not in excluded
    assert {h.label for h in advice.hard} == {"chatgpt/gpt-6.3-astra", f"{GO}/glm-5.3"}
    assert advice.inputs["connected"] == ["chatgpt", GO]


def test_advice_leader_moves_on_when_the_main_plan_is_nearly_full() -> None:
    advice = advise(owner_inputs(windows={"chatgpt": (LimitWindow("5 saat", 92),)}))
    assert advice.leader is not None and advice.leader.target.provider == GO
    assert advice.leader.target.model == "glm-5.3"  # unknown Go windows: gate on the whole plan


def test_unknown_chatgpt_quota_says_the_login_does_not_report_it() -> None:
    advice = advise(owner_inputs(windows={}))
    assert advice.leader is not None and advice.leader.target.provider == "chatgpt"
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert f"{copy.QUOTA_UNKNOWN_CHATGPT} [bilinmiyor]" in panel


def test_advice_with_unknown_quota_still_recommends_and_says_so() -> None:
    advice = advise(owner_inputs(windows={}))
    assert advice.leader is not None and advice.leader.used is None
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert f"{copy.QUOTA_UNKNOWN_SHORT} [bilinmiyor]" in panel
    assert "kimi-k3.1-pro" in panel and "kota bilinmiyor ve tek görev" in panel
    assert advice.role_map()["compact"] == f"{GO}/deepseek-v4.1-flash"  # small enough: passes
    assert {h.label for h in advice.hard} == {"chatgpt/gpt-6.3-astra", f"{GO}/glm-5.3"}


def test_unknown_windows_are_unknown_not_empty() -> None:
    assert gate.used_by_label([LimitWindow("5 saat", None)]) == {}
    flash = gate.judge(GO, "deepseek-v4.1-flash", {}, **GATE)
    glm = gate.judge(GO, "glm-5.3", {}, **GATE)
    assert flash.ok and flash.quota_unknown and glm.ok and glm.quota_unknown  # < 2% a month
    kimi = gate.judge(GO, "kimi-k3.1-pro", {}, **GATE)
    assert {r.kind for r in kimi.reasons} == {"window", "unknown"}
    assert not gate.judge(GO, "glm-5.4", {}, **GATE).ok
    known = judge("glm-5.3")
    assert known.ok and not known.quota_unknown


def test_advice_panel_shows_numbers_reasons_sources_and_the_apply_hint() -> None:
    panel = copy.advise_panel(advise(owner_inputs()), NOON, layer_on=False)
    lines = {line.split("·")[0].strip(): line for line in panel.splitlines()}
    leader = next(line for line in panel.splitlines() if line.startswith("- Lider"))
    assert "`chatgpt/gpt-6.2-sol`" in leader
    assert "5 saatlik pencere %12 dolu [sağlayıcı]" in leader
    assert "referans görev ≈ $3.88 [tahmin] (liste fiyatı, abonelikte faturalanmaz)" in leader
    assert copy.GATE_NOT_APPLIED in leader  # ChatGPT publishes no plan capacity
    assert lines
    assert "görev başı ~%0,25 aylık [tahmin], ayda ~407 görev [tahmin]" in panel
    assert "aylık pencere %36 dolu [sağlayıcı]" in panel
    assert "tek görev ≈ aylık %6,8 [tahmin], 5 saatlik pencerenin %34'ü (eşik %19)" in panel
    assert panel.count("tek görev ≈ aylık %16") == 1  # glm-5.4 fails three windows, one lead
    assert "deepseek-v4-pro" in panel and "aynı hatta" not in panel  # v4-pro: gate, not recency
    assert "OpenCode Go belgeleri, models.dev, DeepSeek fiyat sayfası, 2026-12-15" in panel
    assert "(UTC 12:00)" in panel
    assert "/model advise --rules apply" in panel and copy.ADVISE_LAYER_OFF in panel
    # The layer warning leads the window, the title is the window's own, decimals use commas.
    assert panel.startswith(f"{g.WARN} {copy.ADVISE_LAYER_OFF}\n")
    assert panel.index(copy.ADVISE_LAYER_OFF) < panel.index(f"**{copy.ADVISE_HEAD_ROLES}**")
    assert copy.ADVISE_TITLE not in panel
    assert not re.search(r"%\d+\.\d", panel)
    assert "pencerenin %32'si" in panel and "pencerenin %16'sı" in panel
    on = copy.advise_panel(advise(owner_inputs()), NOON, layer_on=True)
    assert copy.ADVISE_LAYER_OFF not in on


def test_peak_note_appears_for_the_direct_deepseek_key() -> None:
    nine_forty = datetime(2026, 12, 15, 9, 40, tzinfo=UTC)
    advice = advise(AdvisorInputs(("deepseek",), now=nine_forty))
    assert advice.peak is not None and advice.peak.ends is not None
    assert advice.roles["compact"].peak
    panel = copy.advise_panel(advice, nine_forty, layer_on=True)
    assert "(UTC 10:00) saatine kadar zirve fiyatında" in panel  # local time, UTC beside it
    assert "(UTC 09:40)" in panel.splitlines()[0]
    assert "$0.30/$1.20 [belge]" in panel
    assert advise(AdvisorInputs(("deepseek",), now=NOON)).peak is None


def test_side_roles_prefer_prepaid_plans_over_metered_apis() -> None:
    both = advise(AdvisorInputs(("deepseek", GO), now=NOON))
    assert both.role_map()["compact"] == f"{GO}/deepseek-v4.1-flash"
    chat = advise(AdvisorInputs(("anthropic", "chatgpt"), now=NOON))
    assert chat.role_map()["compact"].startswith("chatgpt/")  # a prepaid plan before Anthropic
    metered = advise(AdvisorInputs(("openai", "deepseek"), now=NOON))
    assert metered.role_map()["compact"].startswith("deepseek/")  # by list price among metered
    assert "opencode" not in LEADER_ORDER


def test_chatgpt_leader_gate_applies_only_with_a_learned_window_rate() -> None:
    base = advise(AdvisorInputs(("chatgpt",), now=NOON))
    assert base.leader is not None and base.leader.verdict.capacity is None
    # one task (~$3.88 list) would be 77% of a window that holds $5: far past the gate
    tight = advise(AdvisorInputs(("chatgpt",), now=NOON, learned={"chatgpt": {"5 saat": 5.0}}))
    assert tight.leader is None and any(
        v.label == "chatgpt/gpt-6.2-sol" and v.reasons for v in tight.excluded
    )
    roomy = advise(AdvisorInputs(("chatgpt",), now=NOON, learned={"chatgpt": {"5 saat": 100.0}}))
    assert roomy.leader is not None and roomy.leader.verdict.capacity is not None
    assert roomy.leader.verdict.capacity.learned


def test_chatgpt_plan_type_is_shown_but_gives_no_limits() -> None:
    advice = advise(AdvisorInputs(("chatgpt",), now=NOON, chatgpt_plan=("plus", "token")))
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert "ChatGPT Plus planı (giriş belirteci)" in panel and copy.GATE_NOT_APPLIED in panel
    assert advice.leader is not None and advice.leader.verdict.capacity is None
    assert parse_config(None, None, {"chatgpt": "pro"}).plan.chatgpt == "pro"
    assert parse_config(None, None, {"chatgpt": "gold"}).problems


def test_router_learns_the_window_rate_from_spend_against_reported_percent() -> None:
    rig = Rig()
    sol = Target("chatgpt", "gpt-6.2-sol")
    usage = TokenUsage(input_tokens=0, output_tokens=100_000)  # $1.00 at $10 per million
    for percent in (10, 12, 14):
        rig.windows = {"chatgpt": [LimitWindow("5 saat", percent)]}
        rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt") == {"5 saat": pytest.approx(100 / 2 * 1.0 * 1)}
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 3)]}  # the window reset
    rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt") == {}  # a single observation is not a rate
    verdict = rig.router.verdict(sol, leader=True)
    assert verdict.capacity is None  # nothing learned: the gate is not applied


def test_a_rate_needs_three_observations_and_a_real_rise() -> None:
    rig = Rig()
    sol = Target("chatgpt", "gpt-6.2-sol")
    usage = TokenUsage(input_tokens=0, output_tokens=100_000)
    for percent in (10, 11):  # two observations: not enough
        rig.windows = {"chatgpt": [LimitWindow("5 saat", percent)]}
        rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt") == {}
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 12)]}
    rig.router.record_main(sol, usage)  # three, but only 2 points of rise: noise
    assert rig.router.learned_rates("chatgpt") == {}
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 14)]}
    rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt") == {"5 saat": pytest.approx(100 * 3.0 / 4)}


def test_a_changed_reset_time_restarts_the_observations() -> None:
    rig = Rig()
    sol = Target("chatgpt", "gpt-6.2-sol")
    usage = TokenUsage(input_tokens=0, output_tokens=100_000)
    soon = NOON.replace(hour=15)
    for percent in (10, 12, 14):
        rig.windows = {"chatgpt": [LimitWindow("5 saat", percent, soon)]}
        rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt")
    # a new period that is already past the old percent: only the reset time shows it
    rig.windows = {"chatgpt": [LimitWindow("5 saat", 20, soon.replace(hour=20))]}
    rig.router.record_main(sol, usage)
    assert rig.router.learned_rates("chatgpt") == {}


def test_a_learned_budget_is_tagged_as_measured_and_says_so() -> None:
    cap = gate.capacity("chatgpt", "gpt-6.2-sol", {}, learned={"5 saat": 100.0})
    assert cap is not None and cap.learned
    text = copy.capacity_numbers(cap)
    assert "[ölçüm]" in text and "[tahmin]" not in text and copy.LEARNED_BUDGET in text


def test_the_full_plan_note_keeps_quota_unknown() -> None:
    advice = advise(
        AdvisorInputs((GO,), windows={GO: (LimitWindow("5 saat", 90),)}, now=NOON)
    )  # hafta and ay are unknown, and the Go leader is nearly full on its 5-hour window
    assert advice.leader is None
    glm = next(v for v in advice.excluded if v.label == f"{GO}/glm-5.3")
    assert glm.quota_unknown


def test_leader_history_is_main_tasks_only() -> None:
    rig = Rig()
    glm = Target(GO, "glm-5.3")
    rig.router.config = parse_config({"compact": f"{GO}/glm-5.3"})
    usage = TokenUsage(input_tokens=0, output_tokens=10_000)
    for _ in range(3):  # three cheap SIDE calls on glm-5.3 (a compaction, say)
        acquired = rig.router.acquire("compact")
        rig.router.record(acquired, usage)
        rig.router.close_task()
    assert rig.router.task_history(glm, "side") == [pytest.approx(0.044)] * 3
    assert rig.router.task_history(glm) == []
    leader = rig.router.verdict(glm, leader=True)
    assert leader.capacity is not None and leader.capacity.source == "estimate"
    side = rig.router.verdict(glm)
    assert side.capacity is not None and side.capacity.source == "measured"


def test_advice_prefers_the_id_the_provider_serves() -> None:
    advice = advise(owner_inputs(served={GO: ("glm-5.3", "deepseek-v4.1-flash-1214")}))
    assert advice.roles["compact"].target.model == "deepseek-v4.1-flash-1214"


def test_advice_event_data_is_complete() -> None:
    data = advise(owner_inputs()).event_data("apply")
    assert data["choice"] == "apply" and data["recommendation"]["main"].startswith("chatgpt/")
    assert any(k.endswith("kimi-k3.1-pro") for k in data["excluded"])
    assert data["inputs"]["gate_window_pct"] == 20.0


# --- /model advise in the chat ----------------------------------------------------------------


async def _no_models() -> list:  # type: ignore[type-arg]
    return []


def _models(*slugs: str):  # noqa: ANN202
    async def load(provider: Any) -> list[ModelInfo]:
        return (
            [ModelInfo(slug=x, display_name=x) for x in slugs] if provider.name == "chatgpt" else []
        )

    return load


def advise_session(
    tmp_path: Path,
    saved: list[Any],
    main: tuple[str, str] = ("chatgpt", "gpt-6.2-sol"),
    models: Any = None,
    ready: tuple[str, ...] = ("chatgpt", GO),
) -> ChatSession:
    reports = {
        "chatgpt": [LimitWindow("5 saat", 12)],
        GO: [LimitWindow("5 saat", 3), LimitWindow("hafta", 20), LimitWindow("ay", 36)],
    }

    async def load_limits(provider: Any) -> list[LimitWindow]:
        return reports.get(provider.name, [])

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset("bash+model_roles"),
        provider=get_provider(main[0]),
        model=main[1],
        effort=None,
        make_llm=lambda provider, name, effort: ScriptedLLM([]),
        load_models=models or (lambda provider: _no_models()),
        load_prompt=lambda anatomy: "talimat",
        load_limits=load_limits,
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (name in ready, ""),
        save_roles=lambda roles, main, anatomy: saved.append((roles, main)),
    )


async def test_model_advise_shows_the_panel_and_logs_the_event(tmp_path: Path) -> None:
    saved: list[Any] = []
    session = advise_session(tmp_path, saved)
    reply = await session.run("/model advise --rules")
    assert "chatgpt/gpt-6.2-sol" in reply.text and "deepseek-v4.1-flash" in reply.text
    assert "kimi-k3.1-pro" in reply.text
    assert saved == []  # showing never writes
    assert session.roles.config.roles == {}
    logged = [e for e in _logged(session) if isinstance(e, HarnessIntervened)]
    (event,) = [e for e in logged if e.action == "advise"]
    assert event.layer == "model_roles" and (event.data or {})["choice"] == "shown"


async def test_model_advise_apply_writes_the_roles_and_keeps_the_main_model(
    tmp_path: Path,
) -> None:
    saved: list[Any] = []
    session = advise_session(tmp_path, saved)
    reply = await session.run("/model advise --rules apply")
    roles, main = saved[0]
    assert main is None
    cheap = f"{GO}/deepseek-v4.1-flash"
    same = dict.fromkeys(("compact", "refine", "worker", "researcher"), cheap)
    assert roles == {**same, "reviewer": f"{GO}/glm-5.3"}
    assert session.roles.config.roles["compact"] == Target(GO, "deepseek-v4.1-flash")
    assert session.model == "gpt-6.2-sol" and "Roller yazıldı" in reply.text
    (event,) = [e for e in _logged(session) if isinstance(e, HarnessIntervened)]
    assert (event.data or {})["choice"] == "apply"
    assert (await session.run("/model advise nope")).text == copy.ADVISE_USAGE


async def test_apply_main_switches_first_and_saves_nothing_when_the_switch_fails(
    tmp_path: Path,
) -> None:
    saved: list[Any] = []
    session = advise_session(tmp_path, saved, main=("chatgpt", "gpt-6-luna"), models=_models())
    reply = await session.run("/model advise --rules apply main")
    assert saved == [] and session.model == "gpt-6-luna"
    assert session.roles.config.roles == {} and copy.ADVISE_SWITCH_FAILED in reply.text
    ok = advise_session(
        tmp_path, saved, main=("chatgpt", "gpt-6-luna"), models=_models("gpt-6.2-sol")
    )
    await ok.run("/model advise --rules apply main")
    assert ok.model == "gpt-6.2-sol"
    (roles, main) = saved[0]
    assert main == "chatgpt/gpt-6.2-sol" and "compact" in roles


def test_plan_type_is_read_from_the_saved_id_token(tmp_path: Path) -> None:
    import jwt

    from openhood.llm.chatgpt_auth import Credentials, plan_type, save_credentials

    path = tmp_path / "chatgpt.json"
    assert plan_type(path) is None  # no login yet
    claims = {"https://api.openai.com/auth": {"chatgpt_plan_type": "Plus"}}
    token = jwt.encode(claims, "k" * 32, algorithm="HS256")
    save_credentials(Credentials(host_id="h", id_token=token), path)
    assert plan_type(path) == "plus"
    save_credentials(
        Credentials(host_id="h", id_token=jwt.encode({}, "k" * 32, algorithm="HS256")), path
    )
    assert plan_type(path) is None  # the claim is not there: nothing is assumed


def test_core_gate_and_advisor_carry_no_user_text() -> None:
    import re

    root = Path(__file__).resolve().parents[1] / "src" / "openhood" / "core"
    for name in ("capacity.py", "advisor.py"):
        assert not re.search("[şığüöçŞİĞÜÖÇ]", (root / name).read_text(encoding="utf-8")), name


async def test_apply_main_rolls_the_main_model_back_when_saving_fails(tmp_path: Path) -> None:
    session = advise_session(
        tmp_path, [], main=("chatgpt", "gpt-6-luna"), models=_models("gpt-6.2-sol")
    )

    def broken(*args: object) -> None:
        raise OSError("disk full")

    session._save_roles = broken  # type: ignore[reportPrivateUsage]
    reply = await session.run("/model advise --rules apply main")
    assert copy.ADVISE_SAVE_FAILED in reply.text
    assert session.model == "gpt-6-luna" and session.roles.config.roles == {}


def test_remember_roles_merges_into_the_saved_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from openhood.cli import app

    kept: list[Settings] = []
    monkeypatch.setattr(app, "load_settings", lambda: Settings(roles={"refine": "cheap"}))
    monkeypatch.setattr(app, "save_settings", lambda s: kept.append(s))
    app.remember_roles({"compact": f"{GO}/deepseek-v4.1-flash"}, "chatgpt/gpt-6.2-sol", ())
    (saved,) = kept
    assert saved.roles == {"refine": "cheap", "compact": f"{GO}/deepseek-v4.1-flash"}
    assert (saved.provider, saved.model) == ("chatgpt", "gpt-6.2-sol")


async def test_status_shows_quota_share_and_gate_per_role(tmp_path: Path) -> None:
    session = advise_session(tmp_path, [])
    session.roles.config = parse_config({"compact": f"{GO}/deepseek-v4.1-flash"})
    text = (await session.run("/status")).text
    assert "görev başı ~%0,25 aylık" in text and "kota bilinmiyor" in text
    session.roles.config = parse_config({"compact": f"{GO}/kimi-k3.1-pro"})
    assert "kapıdan geçmezdi" in (await session.run("/status")).text
    auto = advise_session(tmp_path, [], main=(GO, "glm-5.3"))  # tier roles on the Go plan
    shown = (await auto.run("/status")).text
    assert "görev başı ~%0,25 aylık" in shown and copy.GATE_PASSED in shown


def _logged(session: ChatSession) -> list[Any]:
    from openhood.core.session_log import read_session

    return list(read_session(session.log.path))


# --- local providers: shown only when set up or answering on this machine ------------------------


def local_unplanned(advice: Any) -> list[str]:
    return [u.provider for u in advice.unplanned if u.reason == "local_off"]


async def test_a_local_provider_that_is_neither_set_up_nor_answering_is_invisible(
    tmp_path: Path,
) -> None:
    session = advise_session(tmp_path, [], ready=("chatgpt", GO, "ollama", "lmstudio"))
    probed: list[str] = []

    async def silent(provider: Any) -> bool:
        probed.append(provider.name)
        return False

    session._probe_local = silent  # pyright: ignore[reportPrivateUsage]
    advice = await session._advice()  # pyright: ignore[reportPrivateUsage]
    assert local_unplanned(advice) == [] and sorted(probed) == ["lmstudio", "ollama"]
    assert "yerel" not in (await session.run("/model advise --rules")).text


async def test_a_local_provider_that_answers_on_loopback_is_listed(tmp_path: Path) -> None:
    session = advise_session(tmp_path, [], ready=("chatgpt", GO, "ollama", "lmstudio"))

    async def only_ollama(provider: Any) -> bool:
        return provider.name == "ollama"

    session._probe_local = only_ollama  # pyright: ignore[reportPrivateUsage]
    advice = await session._advice()  # pyright: ignore[reportPrivateUsage]
    assert local_unplanned(advice) == ["ollama"]


async def test_a_configured_local_provider_needs_no_probe(tmp_path: Path) -> None:
    async def never(provider: Any) -> bool:
        raise AssertionError("a provider the user set up is not probed")

    # the current model lives on it
    chosen = advise_session(
        tmp_path, [], main=("ollama", "qwen3-coder"), ready=("chatgpt", GO, "ollama")
    )
    chosen._probe_local = never  # pyright: ignore[reportPrivateUsage]
    assert local_unplanned(await chosen._advice()) == ["ollama"]  # pyright: ignore[reportPrivateUsage]
    # a role points at it
    pointed = advise_session(tmp_path, [], ready=("chatgpt", GO, "lmstudio"))
    pointed.roles.config = parse_config({"compact": "lmstudio/qwen3-coder"}, {}, {})
    pointed._probe_local = never  # pyright: ignore[reportPrivateUsage]
    assert local_unplanned(await pointed._advice()) == ["lmstudio"]  # pyright: ignore[reportPrivateUsage]
    # their plans.toml names it
    plans_file = tmp_path / "plans.toml"
    plans_file.write_text('[providers.ollama]\nkind = "local"\n', encoding="utf-8")
    written = advise_session(tmp_path, [], ready=("chatgpt", GO, "ollama"))
    written._plans_file = plans_file  # pyright: ignore[reportPrivateUsage]
    written._probe_local = never  # pyright: ignore[reportPrivateUsage]
    assert local_unplanned(await written._advice()) == ["ollama"]  # pyright: ignore[reportPrivateUsage]


async def test_the_probe_answers_only_for_a_loopback_server_that_replies() -> None:
    import asyncio  # noqa: PLC0415

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ollama = get_provider("ollama")
    async with server:
        assert await probe_local(ollama, {"OLLAMA_HOST": f"127.0.0.1:{port}"})
        # not loopback: never contacted, so never "present"
        assert not await probe_local(ollama, {"OLLAMA_HOST": "192.0.2.1:11434"})
    assert not await probe_local(ollama, {"OLLAMA_HOST": f"127.0.0.1:{port}"})  # closed now
    assert not await probe_local(get_provider("openai"), {})  # not a local provider
