"""Routing headroom from existing results: what an oracle that always picked the cheapest
passing variant per task would have gained. No model calls.

The oracle is an upper bound for any router: it knows the outcome in advance. If even that gain
is small, a router cannot pay off (stop rule). A (task, variant) cell is "passing" when at least
half of its repeats passed; its cost is the mean cost of its repeats. Only tasks that every
variant ran are compared, so a variant that skipped hard tasks does not look cheap.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from openhood.core.evaluation import TaskResult

MIN_PASS_GAIN = 10.0  # pass-points: below this and below MIN_COST_SAVING, routing is not worth it
MIN_COST_SAVING = 0.30


@dataclass(frozen=True)
class Cell:
    task: str
    variant: str
    passed: bool
    cost: float | None  # None: no repeat had a known cost


@dataclass(frozen=True)
class Headroom:
    tasks: int  # tasks every variant ran
    best_variant: str | None
    best_pass: float  # pass rate in percent
    best_cost: float | None
    oracle_pass: float
    oracle_cost: float | None
    pass_gain: float  # oracle minus best, in pass-points
    cost_saving: float | None  # share of the best variant's cost the oracle saves; None: unknown
    justified: bool
    dropped: tuple[str, ...] = ()  # tasks left out: not every variant ran them


def cells(results: Sequence[TaskResult]) -> list[Cell]:
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for r in results:
        groups.setdefault((r.task_id, r.variant), []).append(r)
    found: list[Cell] = []
    for (task, variant), runs in groups.items():
        costs = [r.cost_usd for r in runs if r.cost_usd is not None]
        found.append(
            Cell(
                task,
                variant,
                sum(r.passed for r in runs) * 2 >= len(runs),
                sum(costs) / len(costs) if costs else None,
            )
        )
    return found


def headroom(results: Sequence[TaskResult]) -> Headroom | None:
    """None when there is nothing to compare (no results, or no task every variant ran)."""
    all_cells = cells(results)
    variants = list(dict.fromkeys(c.variant for c in all_cells))
    if not variants:
        return None
    common = set.intersection(*({c.task for c in all_cells if c.variant == v} for v in variants))
    if not common:
        return None
    by_variant = {v: {c.task: c for c in all_cells if c.variant == v} for v in variants}

    def totals(name: str) -> tuple[int, float | None]:
        chosen = [by_variant[name][t] for t in common]
        known = [c.cost for c in chosen if c.cost is not None]
        return sum(c.passed for c in chosen), (sum(known) if len(known) == len(chosen) else None)

    ranked = sorted(
        variants, key=lambda v: (-totals(v)[0], totals(v)[1] is None, totals(v)[1] or 0)
    )
    best = ranked[0]
    best_passed, best_cost = totals(best)

    solved = 0
    oracle_cost: float | None = 0.0
    for task in sorted(common):
        options = [by_variant[v][task] for v in variants]
        passing = [c for c in options if c.passed]
        solved += bool(passing)
        pool = passing or options
        priced = [c.cost for c in pool if c.cost is not None]
        if not priced:
            oracle_cost = None
        elif oracle_cost is not None:
            oracle_cost += min(priced)
    n = len(common)
    gain = 100 * (solved - best_passed) / n
    saving: float | None = None
    if oracle_cost is not None and best_cost is not None:
        # A best variant that costs nothing leaves nothing to save.
        saving = 1 - oracle_cost / best_cost if best_cost else 0.0
    justified = gain >= MIN_PASS_GAIN or (saving or 0.0) >= MIN_COST_SAVING
    return Headroom(
        tasks=n,
        best_variant=best,
        best_pass=100 * best_passed / n,
        best_cost=best_cost,
        oracle_pass=100 * solved / n,
        oracle_cost=oracle_cost,
        pass_gain=gain,
        cost_saving=saving,
        justified=justified,
        dropped=tuple(sorted({c.task for c in all_cells} - common)),
    )
