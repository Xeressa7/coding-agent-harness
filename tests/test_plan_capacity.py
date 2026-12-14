"""Plan capacity: quota share instead of list price, the gate, model recency, provider-aware
quota, the DeepSeek peak-hour multiplier, and the advisor (`/model advise`)."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core import capacity as gate
from openhood.core.advisor import AdvisorInputs, advise
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.events import HarnessIntervened
from openhood.core.roles import PROFILES, PlanConfig, RoleRouter, Target, parse_config
from openhood.llm import plans, pricing
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import TokenUsage

pytestmark = pytest.mark.anyio

GO = "opencode-go"
GATE = {"gate_pct": 20.0, "min_tasks": 30.0}
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)  # a Tuesday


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
    assert PROFILES[GO] == {
        "strong": "glm-5.3",
        "balanced": "deepseek-v4.1-flash",
        "cheap": "deepseek-v4.1-flash",
    }
    assert plans.derive_tiers(GO) == PROFILES[GO]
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
    pro = judge("deepseek-v4-pro")
    assert not pro.ok and {r.kind for r in pro.reasons} >= {"window", "superseded"}


def test_gate_uses_the_remaining_window_not_the_whole_one() -> None:
    assert judge("glm-5.3", go_used(five=50)).ok  # 6% against 20% of 50
    assert not judge("glm-5.3", go_used(five=75)).ok  # 6% against 20% of 25 = 5


def test_leader_needs_room_for_min_tasks_this_month() -> None:
    assert judge("glm-5.3", go_used(month=40), leader=True).ok
    tight = judge("glm-5.3", go_used(month=75), leader=True)  # ~21 tasks left, 30 wanted
    assert [r.kind for r in tight.reasons] == ["leader"]
    assert judge("glm-5.3", go_used(month=75)).ok  # a side job is not held to it


def test_history_median_replaces_the_reference_task() -> None:
    estimate = gate.task_estimate(GO, "glm-5.3", [1.0, 9.0, 2.0])
    assert estimate == (2.0, False)
    ref = gate.task_estimate(GO, "glm-5.3")
    assert ref is not None and ref[1] is True
    cheap = judge("kimi-k3.1-pro", history=[0.3, 0.4])  # this user's tasks are small on kimi
    assert cheap.ok and cheap.capacity is not None and not cheap.capacity.estimated


def test_capacity_text_has_the_per_task_numbers() -> None:
    v = judge("glm-5.3")
    assert v.capacity is not None
    text = gate.capacity_text(v.capacity)
    assert "görev başı ~%1.2 aylık" in text and "ayda ~83 görev" in text and "tahmin" in text


# --- recency ----------------------------------------------------------------------------------


def test_models_carry_release_date_and_status() -> None:
    assert pricing.release_date(GO, "deepseek-v4.1-flash") == "2026-12-14"
    assert pricing.release_date(GO, "glm-5.4") == "2026-12-03"
    assert pricing.is_deprecated("deepseek", "deepseek-v4-flash")
    assert not pricing.is_deprecated("deepseek", "deepseek-flash")
    assert pricing.price_of(GO, "glm-5.4") is not None  # added from models.dev


def test_older_model_is_superseded_by_a_newer_one_of_the_family_that_costs_no_more() -> None:
    newer = plans.superseded(GO, "deepseek-v4-pro")
    assert newer is not None
    assert (newer.by, newer.released) == ("deepseek-v4.1-flash", "2026-12-14")
    assert newer.ratio > 20  # roughly 25x lower quota share
    assert plans.superseded(GO, "glm-5.3") is None  # glm-5.4 is newer but takes far more quota
    assert plans.superseded(GO, "deepseek-v4.1-flash") is None
    assert plans.superseded("deepseek", "deepseek-v4-pro") is not None  # by list price


def test_superseded_model_is_excluded_with_a_reason_that_names_the_newer_one() -> None:
    v = judge("deepseek-v4-pro")
    (reason,) = [r for r in v.reasons if r.kind == "superseded"]
    assert reason.by == "deepseek-v4.1-flash" and reason.released == "2026-12-14"
    text = copy.advise_reason(reason, v)
    assert "aynı ailede daha yeni deepseek-v4.1-flash var (2026-12-14)" in text
    assert "kota payı" in text and "daha düşük" in text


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
    assert "kota bilinmiyor" in route.reason
    event = rig.router.event(route)
    assert "kota bilinmiyor" in event.summary and event.data["quota_provider"] == GO  # type: ignore[index]


def test_explicit_choice_is_never_blocked_but_carries_the_numbers() -> None:
    rig = Rig({"subagent": f"{GO}/kimi-k3.1-pro", "refine": f"{GO}/deepseek-v4-pro"})
    kimi = rig.router.resolve("subagent")
    assert kimi.target == Target(GO, "kimi-k3.1-pro") and kimi.action == "route"
    assert "görev başı ~%6" in kimi.marks and "kapıdan geçmezdi" in kimi.marks
    assert kimi.marks in rig.router.event(kimi).summary
    pro = rig.router.resolve("refine")
    assert pro.target is not None and "daha yeni deepseek-v4.1-flash" in pro.marks


def test_an_automatic_tier_that_fails_the_gate_stays_on_main() -> None:
    rig = Rig()
    rig.main = Target(GO, "glm-5.3")
    rig.windows = {GO: [LimitWindow("5 saat", 0), LimitWindow("ay", 99)]}
    ok = rig.router.resolve("compact")  # flash, a side job
    assert ok.target == Target(GO, "deepseek-v4.1-flash") and ok.verdict is not None
    assert ok.verdict.capacity is not None and ok.verdict.ok


def test_task_history_comes_from_closed_tasks() -> None:
    rig = Rig()
    usage = TokenUsage(input_tokens=0, output_tokens=1_000_000)
    rig.router.record_main(Target(GO, "glm-5.3"), usage)  # $4.40
    assert rig.router.task_history(Target(GO, "glm-5.3")) == []  # the task is still open
    rig.router.close_task()
    assert rig.router.task_history(Target(GO, "glm-5.3")) == [pytest.approx(4.4)]
    v = rig.router.verdict(Target(GO, "glm-5.3"))
    assert v.capacity is not None and not v.capacity.estimated
    assert v.capacity.month_pct == pytest.approx(2.2)


def test_plan_thresholds_are_settings_with_defaults() -> None:
    assert (PlanConfig().gate_window_pct, PlanConfig().min_tasks) == (20.0, 30.0)
    cfg = parse_config(None, None, {"gate_window_pct": 50, "min_tasks": 10})
    assert not cfg.problems and cfg.plan.gate_window_pct == 50 and cfg.plan.min_tasks == 10
    rig = Rig({"subagent": f"{GO}/kimi-k3.1-pro"}, plan={"gate_window_pct": 50})
    assert "kapıdan geçmezdi" not in rig.router.resolve("subagent").marks  # 34% < 50%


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
        "subagent": f"{GO}/deepseek-v4.1-flash",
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


def test_advice_with_unknown_quota_still_recommends_and_says_so() -> None:
    advice = advise(owner_inputs(windows={}))
    assert advice.leader is not None and advice.leader.used is None
    panel = copy.advise_panel(advice, NOON, layer_on=True)
    assert copy.USED_UNKNOWN in panel
    assert "kimi-k3.1-pro" in panel  # excluded on the reference task alone


def test_advice_panel_shows_numbers_reasons_and_the_apply_hint() -> None:
    panel = copy.advise_panel(advise(owner_inputs()), NOON, layer_on=False)
    assert "`chatgpt/gpt-6.2-sol`" in panel and "5 saatlik pencere %12 dolu" in panel
    assert "görev başı ~%0.25 aylık" in panel
    assert "tek görev ≈ aylık %6.8, 5 saatlik pencerenin %34'i (eşik %19)" in panel
    assert panel.count("tek görev ≈ aylık %16") == 1  # glm-5.4 fails three windows, one lead
    assert "aynı ailede daha yeni deepseek-v4.1-flash var (2026-12-14)" in panel
    assert "/model advise apply" in panel and copy.ADVISE_LAYER_OFF in panel


def test_peak_note_appears_for_the_direct_deepseek_key() -> None:
    nine_forty = datetime(2026, 12, 15, 9, 40, tzinfo=UTC)
    advice = advise(AdvisorInputs(("deepseek",), now=nine_forty))
    assert advice.peak is not None and advice.peak.ends is not None
    assert advice.roles["compact"].peak
    panel = copy.advise_panel(advice, nine_forty, layer_on=True)
    assert "10:00 UTC'ye kadar zirve fiyatında" in panel and "$0.30/$1.20" in panel
    assert advise(AdvisorInputs(("deepseek",), now=NOON)).peak is None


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


def advise_session(
    tmp_path: Path, saved: list[Any], main: tuple[str, str] = ("chatgpt", "gpt-6.2-sol")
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
        load_models=lambda provider: _no_models(),
        load_prompt=lambda anatomy: "talimat",
        load_limits=load_limits,
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (name in ("chatgpt", GO), ""),
        save_roles=lambda roles, main: saved.append((roles, main)),
    )


async def test_model_advise_shows_the_panel_and_logs_the_event(tmp_path: Path) -> None:
    saved: list[Any] = []
    session = advise_session(tmp_path, saved)
    reply = await session.run("/model advise")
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
    reply = await session.run("/model advise apply")
    roles, main = saved[0]
    assert main is None
    assert roles == {r: f"{GO}/deepseek-v4.1-flash" for r in ("compact", "refine", "subagent")}
    assert session.roles.config.roles["compact"] == Target(GO, "deepseek-v4.1-flash")
    assert session.model == "gpt-6.2-sol" and "Roller yazıldı" in reply.text
    (event,) = [e for e in _logged(session) if isinstance(e, HarnessIntervened)]
    assert (event.data or {})["choice"] == "apply"
    assert (await session.run("/model advise nope")).text == copy.ADVISE_USAGE


def test_remember_roles_merges_into_the_saved_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from openhood.cli import app

    kept: list[Settings] = []
    monkeypatch.setattr(app, "load_settings", lambda: Settings(roles={"refine": "cheap"}))
    monkeypatch.setattr(app, "save_settings", lambda s: kept.append(s))
    app.remember_roles({"compact": f"{GO}/deepseek-v4.1-flash"}, "chatgpt/gpt-6.2-sol")
    (saved,) = kept
    assert saved.roles == {"refine": "cheap", "compact": f"{GO}/deepseek-v4.1-flash"}
    assert (saved.provider, saved.model) == ("chatgpt", "gpt-6.2-sol")


async def test_status_shows_quota_share_and_gate_per_role(tmp_path: Path) -> None:
    session = advise_session(tmp_path, [])
    session.roles.config = parse_config({"compact": f"{GO}/deepseek-v4.1-flash"})
    text = (await session.run("/status")).text
    assert "görev başı ~%0.25 aylık" in text and "kota bilinmiyor" in text
    session.roles.config = parse_config({"compact": f"{GO}/kimi-k3.1-pro"})
    assert "kapıdan geçmezdi" in (await session.run("/status")).text
    auto = advise_session(tmp_path, [], main=(GO, "glm-5.3"))  # tier roles on the Go plan
    shown = (await auto.run("/status")).text
    assert "görev başı ~%0.25 aylık" in shown and copy.GATE_PASSED in shown


def _logged(session: ChatSession) -> list[Any]:
    from openhood.core.session_log import read_session

    return list(read_session(session.log.path))
