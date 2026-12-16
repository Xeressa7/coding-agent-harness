"""Routing headroom from existing results: what an oracle that always picked the cheapest
passing variant per task would have gained. No model calls.

The oracle is an upper bound for any router: it knows the outcome in advance. If even that gain
is small, a router cannot pay off (stop rule). Picking the best variant per task on the same
runs it is then scored on counts luck as skill (identical arms look 30 points apart), so the
repeats are split in two halves: the choice is made on one half and scored on the other, in both
directions, and the two are averaged. That needs at least two repeats per cell. A (task,
variant) cell is "passing" in a half when at least half of its repeats there passed; its cost is
the mean cost of those repeats. Only tasks that every variant ran are compared, so a variant
that skipped hard tasks does not look cheap. A bootstrap over tasks gives the interval; the
verdict needs the interval to clear zero as well as the threshold.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass

from openhood.core.evaluation import TaskResult

MIN_PASS_GAIN = 10.0  # pass-points: below this and below MIN_COST_SAVING, routing is not worth it
MIN_COST_SAVING = 0.30
MIN_REPEATS = 2  # the choice and the score need separate runs
BOOTSTRAP_ROUNDS = 1000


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
    gain_low: float = 0.0  # 95% bootstrap interval of `pass_gain` over tasks
    gain_high: float = 0.0
    saving_low: float | None = None  # same for `cost_saving`
    saving_high: float | None = None
    repeats: int = 0  # fewest repeats of any compared cell
    insufficient: bool = False  # too few repeats to separate choice from score: no verdict


class MixedArms(ValueError):
    """The same variant label carries more than one fingerprint: different arms would merge."""


def cells(results: Sequence[TaskResult]) -> list[Cell]:
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for r in results:
        groups.setdefault((r.task_id, r.variant), []).append(r)
    return [_cell(task, variant, runs) for (task, variant), runs in groups.items()]


def _cell(task: str, variant: str, runs: Sequence[TaskResult]) -> Cell:
    costs = [r.cost_usd for r in runs if r.cost_usd is not None]
    return Cell(
        task,
        variant,
        sum(r.passed for r in runs) * 2 >= len(runs),
        sum(costs) / len(costs) if costs else None,
    )


def check_arms(results: Sequence[TaskResult]) -> None:
    """Raises `MixedArms` when one label has runs with different (known) fingerprints."""
    seen: dict[str, str] = {}
    for r in results:
        if not r.fingerprint:
            continue
        if seen.setdefault(r.variant, r.fingerprint) != r.fingerprint:
            raise MixedArms(r.variant)


def _halves(results: Sequence[TaskResult]) -> tuple[dict[tuple[str, str], Cell], ...]:
    """Cells of the odd and the even repeats of each (task, variant)."""
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for r in results:
        groups.setdefault((r.task_id, r.variant), []).append(r)
    halves: tuple[dict[tuple[str, str], Cell], dict[tuple[str, str], Cell]] = ({}, {})
    for (task, variant), runs in groups.items():
        ordered = sorted(runs, key=lambda r: r.repeat)
        for index, half in enumerate(halves):
            part = ordered[index::2]
            if part:
                half[(task, variant)] = _cell(task, variant, part)
    return halves


@dataclass(frozen=True)
class _Pick:
    """One task scored in one direction: choose on `select`, score on `measure`."""

    best_pass: float
    oracle_pass: float
    best_cost: float | None
    oracle_cost: float | None


def _direction(
    select: dict[tuple[str, str], Cell],
    measure: dict[tuple[str, str], Cell],
    variants: Sequence[str],
    common: Sequence[str],
) -> tuple[str, dict[str, _Pick]]:
    def totals(name: str) -> tuple[int, float | None]:
        chosen = [select[(t, name)] for t in common]
        known = [c.cost for c in chosen if c.cost is not None]
        return sum(c.passed for c in chosen), (sum(known) if len(known) == len(chosen) else None)

    best = sorted(variants, key=lambda v: (-totals(v)[0], totals(v)[1] is None, totals(v)[1] or 0))[
        0
    ]
    picks: dict[str, _Pick] = {}
    for task in common:
        options = [select[(task, v)] for v in variants]
        pool = [c for c in options if c.passed] or options
        priced = [c for c in pool if c.cost is not None]
        chosen = min(priced, key=lambda c: c.cost or 0.0) if priced else pool[0]
        scored, best_scored = measure[(task, chosen.variant)], measure[(task, best)]
        picks[task] = _Pick(
            best_pass=float(best_scored.passed),
            oracle_pass=float(scored.passed),
            best_cost=best_scored.cost,
            oracle_cost=scored.cost,
        )
    return best, picks


def _measures(
    per_task: Sequence[tuple[_Pick, _Pick]],
) -> tuple[float, float | None, float, float | None, float | None]:
    """(best_pass, best_cost, oracle_pass, oracle_cost, saving) over tasks, both directions
    averaged. Cost is None unless every task has one in both directions."""
    n = len(per_task)
    best_pass = sum((a.best_pass + b.best_pass) / 2 for a, b in per_task) / n
    oracle_pass = sum((a.oracle_pass + b.oracle_pass) / 2 for a, b in per_task) / n
    costs = [(a.best_cost, b.best_cost, a.oracle_cost, b.oracle_cost) for a, b in per_task]
    if any(c is None for row in costs for c in row):
        return best_pass, None, oracle_pass, None, None
    best_cost = sum((r[0] + r[1]) / 2 for r in costs if r[0] is not None and r[1] is not None)
    oracle_cost = sum((r[2] + r[3]) / 2 for r in costs if r[2] is not None and r[3] is not None)
    saving = 1 - oracle_cost / best_cost if best_cost else 0.0
    return best_pass, best_cost, oracle_pass, oracle_cost, saving


def _interval(values: list[float]) -> tuple[float, float]:
    values.sort()
    low = values[int(0.025 * (len(values) - 1))]
    high = values[int(0.975 * (len(values) - 1) + 0.5)]
    return low, high


def headroom(results: Sequence[TaskResult]) -> Headroom | None:
    """None when there is nothing to compare (no results, or no task every variant ran)."""
    all_cells = cells(results)
    variants = list(dict.fromkeys(c.variant for c in all_cells))
    if not variants:
        return None
    task_sets = [{c.task for c in all_cells if c.variant == v} for v in variants]
    common = set(task_sets[0]).intersection(*task_sets[1:])
    if not common:
        return None
    dropped = tuple(sorted({c.task for c in all_cells} - common))
    tasks = sorted(common)
    per_cell: dict[tuple[str, str], int] = {}
    for r in results:
        if r.task_id in common:
            key = (r.task_id, r.variant)
            per_cell[key] = per_cell.get(key, 0) + 1
    fewest = min(per_cell.values())
    if fewest < MIN_REPEATS:
        return Headroom(
            tasks=len(tasks),
            best_variant=None,
            best_pass=0.0,
            best_cost=None,
            oracle_pass=0.0,
            oracle_cost=None,
            pass_gain=0.0,
            cost_saving=None,
            justified=False,
            dropped=dropped,
            repeats=fewest,
            insufficient=True,
        )

    first, second = _halves(results)
    best_a, picks_a = _direction(first, second, variants, tasks)
    best_b, picks_b = _direction(second, first, variants, tasks)
    per_task = [(picks_a[t], picks_b[t]) for t in tasks]
    best_pass, best_cost, oracle_pass, oracle_cost, saving = _measures(per_task)
    gain = 100 * (oracle_pass - best_pass)

    rng = random.Random(0)
    gains: list[float] = []
    savings: list[float] = []
    for _ in range(BOOTSTRAP_ROUNDS):
        sample = [per_task[rng.randrange(len(per_task))] for _ in per_task]
        b_pass, _, o_pass, _, s = _measures(sample)
        gains.append(100 * (o_pass - b_pass))
        if s is not None:
            savings.append(s)
    gain_low, gain_high = _interval(gains)
    saving_low, saving_high = _interval(savings) if savings else (None, None)

    gain_ok = gain >= MIN_PASS_GAIN and gain_low > 0
    saving_ok = (
        saving is not None
        and saving >= MIN_COST_SAVING
        and saving_low is not None
        and saving_low > 0
    )
    return Headroom(
        tasks=len(tasks),
        best_variant=best_a if best_a == best_b else f"{best_a} / {best_b}",
        best_pass=100 * best_pass,
        best_cost=best_cost,
        oracle_pass=100 * oracle_pass,
        oracle_cost=oracle_cost,
        pass_gain=gain,
        cost_saving=saving,
        justified=gain_ok or saving_ok,
        dropped=dropped,
        gain_low=gain_low,
        gain_high=gain_high,
        saving_low=saving_low,
        saving_high=saving_high,
        repeats=fewest,
    )
