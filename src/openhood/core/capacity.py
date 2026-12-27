"""Plan-capacity gate: whether one task fits the plan's windows, and whether a model is current.

Pure functions and structured data, no I/O and no user-facing text (the front end renders
`Reason` and `Capacity`). A model is left out of automatic and suggested use when
- one task's estimated share exceeds `gate_pct` of the remaining share of ANY plan window, or
- (leader only) the remaining month holds fewer than `min_tasks` such tasks, or
- it is deprecated, or a newer model of the same line costs no more (`plans.superseded`), or
- a window is unknown and one task would take `UNKNOWN_MAX_MONTH_PCT` or more of the month.

The task cost is the median of the user's past task costs on that model once there are
`MIN_SAMPLES` of them; before that it is the reference task at the model's price, flagged as an
estimate. Explicit user choices are never blocked: callers show these numbers as marks.

A window's dollar budget comes from a dated docs table (`plans.ALLOWANCE_USD`, Go) or from a
rate learned from the session (`learned`: USD per 100% of a window, ChatGPT). Without either
there is no capacity and no gate: nothing is invented.
"""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, NamedTuple, Protocol

from openhood.llm import plans, pricing
from openhood.llm.limits import LimitWindow

ReasonKind = Literal["window", "leader", "deprecated", "superseded", "unknown"]
SourceKind = Literal["measured", "provider", "docs", "estimate", "unknown"]

MIN_SAMPLES = 3  # past tasks needed before they replace the reference task
UNKNOWN_MAX_MONTH_PCT = 2.0  # with a window unknown, only models this cheap per task pass
BASE_ORDER = ("ay", "hafta", "5 saat")  # the window the "tasks left" math uses, longest first


class Reason(NamedTuple):
    kind: ReasonKind
    window: str = ""  # window label ("5 saat"...) for kind "window"
    # window: share of the window one task takes (%); leader: tasks left; full: used %;
    # unknown: share of the month one task takes (%)
    value: float = 0.0
    limit: float = 0.0  # window: allowed share (%); leader: required tasks; unknown: ceiling (%)
    by: str = ""  # superseded: the newer model
    released: str = ""  # superseded: its release date
    ratio: float = 0.0  # superseded: how many times cheaper it is in quota share or price


@dataclass(frozen=True)
class Capacity:
    task_usd: float
    source: SourceKind  # of the task cost: "measured" (history) or "estimate" (reference task)
    window_pct: Mapping[str, float]  # window label -> share of that window one task takes (%)
    base: str  # window the counts below are on
    month_pct: float | None  # share of the monthly allowance one task uses; None: not known
    tasks_full: float  # tasks a whole base window holds
    tasks_left: float  # tasks the remaining base window holds (unknown usage: all of it)
    learned: bool = False  # budget learned from the session, not from the docs table

    @property
    def estimated(self) -> bool:
        return self.source == "estimate"


@dataclass(frozen=True)
class Verdict:
    provider: str
    model: str
    capacity: Capacity | None  # None: no known budget for it, the gate was not applied
    reasons: tuple[Reason, ...] = ()
    quota_unknown: bool = False  # a window the gate needed was unknown

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def ok(self) -> bool:
        return not self.reasons


class Renderer(Protocol):
    """How the front end words gate results; core only passes the structured data."""

    def refused(self, label: str, verdict: Verdict) -> str: ...

    def marks(self, verdict: Verdict) -> str: ...

    def note(self, code: str, label: str) -> str: ...


class PlainRenderer:
    """Neutral wording for callers without a front end (eval, tests)."""

    def note(self, code: str, label: str) -> str:
        return f"{code}: {label}"

    def refused(self, label: str, verdict: Verdict) -> str:
        return f"{label} gate: " + ", ".join(r.kind for r in verdict.reasons)

    def marks(self, verdict: Verdict) -> str:
        cap = verdict.capacity
        text = f"{cap.month_pct:.2f}% of the month per task" if cap and cap.month_pct else ""
        return " · ".join(x for x in (text, ", ".join(r.kind for r in verdict.reasons)) if x)


def history_key(provider: str, model: str) -> str:
    return f"{provider}/{pricing.base_id(model)}"


def live_windows(windows: Sequence[LimitWindow], now: datetime) -> list[LimitWindow]:
    """Windows with a known percentage whose reset time has not passed: a window that has reset
    describes a plan period that is over."""
    return [
        w
        for w in windows
        if w.percent is not None
        and (w.resets_at is None or w.resets_at.replace(tzinfo=w.resets_at.tzinfo or UTC) > now)
    ]


def used_by_label(windows: Sequence[LimitWindow]) -> dict[str, float]:
    return {w.label: w.percent for w in windows if w.percent is not None}


def task_estimate(
    provider: str, model: str, history: Sequence[float] = ()
) -> tuple[float, SourceKind] | None:
    """(task cost in USD at list price, source) or None when the price is unknown."""
    if len(history) >= MIN_SAMPLES:
        return statistics.median(history), "measured"
    cost = plans.reference_cost(provider, model)
    return None if cost is None else (cost, "estimate")


def budgets(
    provider: str, model: str, learned: Mapping[str, float]
) -> tuple[dict[str, float], bool]:
    """USD a window holds at 100%, by label, and whether it was learned (else from the docs)."""
    limit = plans.allowance(provider, model)
    if limit:
        return {label: limit * frac for label, frac in plans.WINDOW_FRACTION.items()}, False
    return {label: usd for label, usd in learned.items() if usd > 0}, True


def capacity(
    provider: str,
    model: str,
    used: Mapping[str, float],
    history: Sequence[float] = (),
    learned: Mapping[str, float] = {},  # noqa: B006 - never mutated
) -> Capacity | None:
    window_usd, was_learned = budgets(provider, model, learned)
    estimate = task_estimate(provider, model, history)
    if not window_usd or estimate is None:
        return None
    usd, source = estimate
    shares = {label: 100 * usd / total for label, total in window_usd.items()}
    # An unknown label (a provider's own window name): the largest budget, i.e. the smallest share.
    base = next((label for label in BASE_ORDER if label in shares), None) or min(
        shares, key=lambda label: shares[label]
    )
    share = shares[base]
    left = max(0.0, 100 - used.get(base, 0.0)) / share if share > 0 else float("inf")
    full = 100 / share if share > 0 else float("inf")
    month = shares.get("ay")
    return Capacity(usd, source, shares, base, month, full, left, was_learned)


def lifecycle(provider: str, model: str) -> list[Reason]:
    if pricing.is_deprecated(provider, model):
        return [Reason("deprecated")]
    newer = plans.superseded(provider, model)
    if newer is not None:
        return [Reason("superseded", by=newer.by, released=newer.released, ratio=newer.ratio)]
    return []


def judge(
    provider: str,
    model: str,
    used: Mapping[str, float],
    *,
    gate_pct: float,
    min_tasks: float,
    history: Sequence[float] = (),
    leader: bool = False,
    learned: Mapping[str, float] = {},  # noqa: B006 - never mutated
) -> Verdict:
    """The gate for one model against the provider's window state. `used` holds only the
    windows the provider reported: a missing label is unknown, not empty."""
    reasons = lifecycle(provider, model)
    cap = capacity(provider, model, used, history, learned)
    unknown = False
    if cap is not None:
        for label, share in cap.window_pct.items():
            if label not in used:
                unknown = True
            remaining = max(0.0, 100 - used.get(label, 0.0))
            allowed = gate_pct / 100 * remaining
            if share > allowed:
                reasons.append(Reason("window", label, share, allowed))
        if unknown and cap.month_pct is not None and cap.month_pct >= UNKNOWN_MAX_MONTH_PCT:
            reasons.append(Reason("unknown", value=cap.month_pct, limit=UNKNOWN_MAX_MONTH_PCT))
        if leader and cap.base != "5 saat" and cap.tasks_left < min_tasks:
            reasons.append(Reason("leader", value=cap.tasks_left, limit=min_tasks))
    return Verdict(provider, model, cap, tuple(reasons), unknown)


def fmt_pct(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}" if value >= 1 else f"{value:.2f}"
