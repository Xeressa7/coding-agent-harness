"""Plan-capacity gate: whether one task fits the plan's windows, and whether a model is current.

Pure functions, no I/O. A model is left out of automatic and suggested use when
- one task's estimated share exceeds `gate_pct` of the remaining share of ANY plan window, or
- (leader only) the remaining month holds fewer than `min_tasks` such tasks, or
- it is deprecated, or a newer model of the same family costs no more (`plans.superseded`).

The task cost is the median of the user's past task costs on that model; with no history it is
the reference task at the model's price, flagged `estimated`. Explicit user choices are never
blocked: callers show these numbers as marks instead.
"""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from openhood.llm import plans, pricing
from openhood.llm.limits import LimitWindow

ReasonKind = Literal["window", "leader", "deprecated", "superseded", "full"]


class Reason(NamedTuple):
    kind: ReasonKind
    window: str = ""  # window label ("5 saat"...) for kind "window"
    value: float = (
        0.0  # window: share of the window one task takes (%); leader: tasks left; full: used %
    )
    limit: float = 0.0  # window: allowed share (%); leader: required tasks
    by: str = ""  # superseded: the newer model
    released: str = ""  # superseded: its release date
    ratio: float = 0.0  # superseded: how many times cheaper it is in quota share


@dataclass(frozen=True)
class Capacity:
    task_usd: float
    estimated: bool  # True: reference task, not the user's history
    month_pct: float  # share of the monthly allowance one task uses
    window_pct: Mapping[str, float]  # window label -> share of that window one task takes
    tasks_left: float  # tasks the remaining month holds
    tasks_per_month: float = 0.0  # tasks a whole month holds


@dataclass(frozen=True)
class Verdict:
    provider: str
    model: str
    capacity: Capacity | None  # None: the plan has no per-model allowance for it
    reasons: tuple[Reason, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def ok(self) -> bool:
        return not self.reasons


def used_by_label(windows: Sequence[LimitWindow]) -> dict[str, float]:
    return {w.label: w.percent for w in windows if w.percent is not None}


def task_estimate(
    provider: str, model: str, history: Sequence[float] = ()
) -> tuple[float, bool] | None:
    """(task cost in USD at list price, estimated?) or None when the price is unknown."""
    if history:
        return statistics.median(history), False
    cost = plans.reference_cost(provider, model)
    return None if cost is None else (cost, True)


def capacity(
    provider: str, model: str, used: Mapping[str, float], history: Sequence[float] = ()
) -> Capacity | None:
    limit = plans.allowance(provider, model)
    estimate = task_estimate(provider, model, history)
    if limit is None or estimate is None or limit <= 0:
        return None
    usd, estimated = estimate
    month = 100 * usd / limit
    windows = {label: month / frac for label, frac in plans.WINDOW_FRACTION.items()}
    left = max(0.0, 100 - used.get("ay", 0.0)) / month if month > 0 else float("inf")
    return Capacity(
        usd, estimated, month, windows, left, 100 / month if month > 0 else float("inf")
    )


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
) -> Verdict:
    """The gate for one model against the provider's window state."""
    reasons = lifecycle(provider, model)
    cap = capacity(provider, model, used, history)
    if cap is not None:
        for label, share in cap.window_pct.items():
            remaining = max(0.0, 100 - used.get(label, 0.0))
            allowed = gate_pct / 100 * remaining
            if share > allowed:
                reasons.append(Reason("window", label, share, allowed))
        if leader and cap.tasks_left < min_tasks:
            reasons.append(Reason("leader", value=cap.tasks_left, limit=min_tasks))
    return Verdict(provider, model, cap, tuple(reasons))


def fmt_pct(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}" if value >= 1 else f"{value:.2f}"


def capacity_text(cap: Capacity) -> str:
    """ "görev başı ~%5 aylık, ayda ~18 görev" (+ "tahmin" when no history backs it)."""
    guess = ", tahmin" if cap.estimated else ""
    return (
        f"görev başı ~%{fmt_pct(cap.month_pct)} aylık, ayda ~{cap.tasks_per_month:.0f} görev{guess}"
    )


def short_reason(reason: Reason, model: str = "") -> str:
    """One reason in words, for role events (the advice panel words them in cli/copy.py)."""
    match reason.kind:
        case "window":
            return (
                f"tek görev {reason.window} penceresinin %{fmt_pct(reason.value)}'i "
                f"(eşik %{fmt_pct(reason.limit)})"
            )
        case "leader":
            return f"ay sonuna ~{reason.value:.0f} görev kalır (en az {reason.limit:.0f})"
        case "full":
            return f"plan penceresi %{reason.value:.0f} dolu (eşik %{reason.limit:.0f})"
        case "deprecated":
            return "kullanımdan kalkmış"
        case "superseded":
            return (
                f"aynı ailede daha yeni {reason.by} var ({reason.released}), "
                f"kota payı ~{reason.ratio:.0f}x daha düşük"
            )
