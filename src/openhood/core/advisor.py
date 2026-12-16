"""Model advisor: connected plans and their windows in, a role map with reasons out.

Advisory, never automatic: this module only computes a recommendation; the user accepts,
changes or delegates it. Pure function, no LLM and no I/O: every number comes from code
(`llm/plans.py`, `llm/pricing.py`, the plan windows the caller read).

The leader is the first connected provider in `LEADER_ORDER` whose leader model passes the
capacity gate (`core/capacity.py`) and whose plan is not nearly full. Side roles (compact,
refine, subagent) go to the cheapest model that passes the gate across ALL connected
providers: quota share on plans with per-model allowances first (that quota is otherwise
unused), then list price (DeepSeek's own API doubled at peak hours).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from openhood.core import capacity as gate
from openhood.core.roles import PROFILES, PlanConfig, Target
from openhood.llm import plans, pricing
from openhood.llm.limits import LimitWindow

SIDE_ROLES = ("compact", "refine", "subagent")
# Order of preference for the leader: flat-rate subscriptions and frontier APIs first. A choice
# of the product owner's setup (ChatGPT plan leads, Go is spent on side jobs), not a measurement.
LEADER_ORDER = ("chatgpt", "anthropic", "openai", "opencode-go", "deepseek")
# Plans already paid for by the month: side jobs go there before any metered API.
SUBSCRIPTIONS = ("chatgpt", "opencode-go")
DATA_DATE = "2026-12-15"  # date of the plan-limit and price tables


@dataclass(frozen=True)
class AdvisorInputs:
    connected: tuple[str, ...]  # providers with a key or login
    windows: Mapping[str, Sequence[LimitWindow]] = field(default_factory=lambda: {})
    # "provider/model" -> USD of past full tasks (main conversation) and of side pieces
    history: Mapping[str, Sequence[float]] = field(default_factory=lambda: {})
    side_history: Mapping[str, Sequence[float]] = field(default_factory=lambda: {})
    # provider -> window label -> USD per 100% learned from this session (ChatGPT)
    learned: Mapping[str, Mapping[str, float]] = field(default_factory=lambda: {})
    chatgpt_plan: tuple[str, str] | None = None  # (plan type, "settings" | "token")
    plan: PlanConfig = field(default_factory=PlanConfig)
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    served: Mapping[str, Sequence[str]] = field(default_factory=lambda: {})  # provider -> ids


@dataclass(frozen=True)
class RoleAdvice:
    role: str  # "main" or a side role
    target: Target
    verdict: gate.Verdict
    used: float | None  # share of the provider's fullest plan window used (%)
    used_label: str = ""
    list_usd: float | None = None  # reference task at list price (peak included)
    peak: bool = False

    @property
    def label(self) -> str:
        return self.target.label


@dataclass(frozen=True)
class PeakNote:
    provider: str
    multiplier: float
    ends: datetime | None  # UTC


@dataclass(frozen=True)
class Advice:
    leader: RoleAdvice | None
    roles: Mapping[str, RoleAdvice]
    excluded: tuple[gate.Verdict, ...]
    hard: tuple[RoleAdvice, ...]  # models to pick by hand for a hard task
    peak: PeakNote | None
    inputs: Mapping[str, Any]
    chatgpt_plan: tuple[str, str] | None = None

    def role_map(self) -> dict[str, str]:
        """The `roles` setting this advice stands for."""
        return {role: item.label for role, item in self.roles.items()}

    def event_data(self, choice: str) -> dict[str, Any]:
        return {
            "recommendation": {
                "main": self.leader.label if self.leader else None,
                **self.role_map(),
            },
            "excluded": {v.label: [r._asdict() for r in v.reasons] for v in self.excluded},
            "inputs": dict(self.inputs),
            "choice": choice,
        }


def _used(windows: Sequence[LimitWindow]) -> tuple[float | None, str]:
    known = [w for w in windows if w.percent is not None]
    if not known:
        return None, ""
    top = max(known, key=lambda w: w.percent or 0.0)
    return top.percent, top.label


def _pool(provider: str) -> list[str]:
    """Models worth judging on a provider: its profile and its plan allowances."""
    names = list(dict.fromkeys(PROFILES.get(provider, {}).values()))
    names += [m for m in plans.ALLOWANCE_USD.get(provider, {}) if m not in names]
    names += [
        m
        for p, m in pricing.PRICES
        if p == provider and pricing.is_deprecated(p, m) and m not in names
    ]
    return names


def advise(inputs: AdvisorInputs) -> Advice:
    plan, now = inputs.plan, inputs.now
    connected = [p for p in inputs.connected if p in PROFILES or plans.has_allowances(p)]
    live = {p: gate.live_windows(ws, now) for p, ws in inputs.windows.items()}

    def used_of(provider: str) -> dict[str, float]:
        return gate.used_by_label(live.get(provider, ()))

    def verdict(provider: str, model: str, leader: bool = False) -> gate.Verdict:
        key = gate.history_key(provider, model)
        return gate.judge(
            provider,
            model,
            used_of(provider),
            gate_pct=plan.gate_window_pct,
            min_tasks=plan.min_tasks,
            history=tuple((inputs.history if leader else inputs.side_history).get(key, ())),
            leader=leader,
            learned=inputs.learned.get(provider, {}),
        )

    def advice(role: str, provider: str, model: str, v: gate.Verdict) -> RoleAdvice:
        used, label = _used(live.get(provider, ()))
        cost = plans.reference_cost(provider, model)
        factor = pricing.peak_factor(provider, now)
        served = plans.served_id(model, inputs.served.get(provider, ()))
        return RoleAdvice(
            role,
            Target(provider, served),
            v,
            used,
            label,
            None if cost is None else cost * factor,
            factor > 1,
        )

    # -- leader
    leader: RoleAdvice | None = None
    for provider in sorted(connected, key=_leader_rank):
        tiers = PROFILES.get(provider)
        if not tiers:
            continue
        model = tiers["strong" if plans.has_allowances(provider) else "balanced"]
        found = verdict(provider, model, leader=True)
        used, _ = _used(live.get(provider, ()))
        if used is not None and used >= plan.cheap_only:
            found = gate.Verdict(
                provider,
                model,
                found.capacity,
                (*found.reasons, gate.Reason("full", value=used, limit=plan.cheap_only)),
                found.quota_unknown,
            )
        if found.ok:
            leader = advice("main", provider, model, found)
            break

    # -- side roles: cheapest passing model across all connected providers
    options: list[tuple[tuple[int, int, float], RoleAdvice]] = []
    excluded: list[gate.Verdict] = []
    for provider in connected:
        for model in _pool(provider):
            found = verdict(provider, model)
            if not found.ok:
                excluded.append(found)
                continue
            item = advice("side", provider, model, found)
            # Prepaid plans before metered APIs; inside a group, models with a known quota share
            # first (their quota is otherwise idle; a ChatGPT window also feeds the leader).
            tier = 0 if provider in SUBSCRIPTIONS else 1
            if found.capacity is not None and found.capacity.month_pct is not None:
                key = (tier, 0, found.capacity.month_pct)
            elif item.list_usd is not None:
                key = (tier, 1, item.list_usd)
            else:
                continue
            options.append((key, item))
    options.sort(key=lambda pair: pair[0])
    roles: dict[str, RoleAdvice] = {}
    if options:
        best = options[0][1]
        for role in SIDE_ROLES:
            roles[role] = RoleAdvice(role, best.target, best.verdict, best.used, best.used_label,
                                     best.list_usd, best.peak)  # fmt: skip

    # -- hand picks for a hard task: strongest passing model of each connected provider
    hard: list[RoleAdvice] = []
    for provider in connected:
        tiers = PROFILES.get(provider)
        if not tiers:
            continue
        model = tiers["strong"]
        found = verdict(provider, model)
        if found.ok and (leader is None or (provider, model) != tuple(leader.target[:2])):
            hard.append(advice("hard", provider, model, found))

    peak: PeakNote | None = None
    if "deepseek" in connected and pricing.in_peak("deepseek", now):
        peak = PeakNote("deepseek", pricing.PEAK_MULTIPLIER, pricing.peak_ends("deepseek", now))

    snapshot = {
        "connected": list(connected),
        "windows": {
            p: [{"label": w.label, "percent": w.percent} for w in ws] for p, ws in live.items()
        },
        "history_tasks": {k: len(v) for k, v in inputs.history.items()},
        "side_history_tasks": {k: len(v) for k, v in inputs.side_history.items()},
        "learned_usd_per_100pct": {p: dict(v) for p, v in inputs.learned.items() if v},
        "chatgpt_plan": inputs.chatgpt_plan[0] if inputs.chatgpt_plan else None,
        "gate_window_pct": plan.gate_window_pct,
        "min_tasks": plan.min_tasks,
        "now": now.astimezone(UTC).isoformat(timespec="minutes"),
        "tables_dated": DATA_DATE,
    }
    return Advice(leader, roles, tuple(excluded), tuple(hard), peak, snapshot, inputs.chatgpt_plan)


def _leader_rank(provider: str) -> int:
    return LEADER_ORDER.index(provider) if provider in LEADER_ORDER else len(LEADER_ORDER)
