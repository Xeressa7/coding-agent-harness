"""`eval` output: run line, variant summary and task x variant table.

The math lives in `core/evaluation.py` (summarize); this module only displays it.
"""

from collections.abc import Sequence

from rich.table import Table
from rich.text import Text

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.core.evaluation import TaskResult, VariantSummary
from openhood.core.headroom import Headroom
from openhood.llm.pricing import format_cost


def tokens(value: float | None) -> str:
    if value is None:
        return copy.EVAL_NO_VALUE
    return f"{copy.decimal(value / 1000)}k" if value >= 1000 else f"{value:.0f}"


def percent(value: float | None) -> str:
    return copy.EVAL_NO_VALUE if value is None else f"%{value * 100:.0f}"


def _short_fingerprint(fingerprint: str) -> str:
    """Short arm identity shown next to a colliding label; legacy empty is an explicit arm."""
    return fingerprint[:6] if fingerprint else copy.EVAL_NO_VALUE


def _arm_name(variant: str, fingerprint: str, collisions: set[str]) -> str:
    """The column/row label for one (variant, fingerprint) arm."""
    if variant not in collisions:
        return variant
    return f"{variant} · {_short_fingerprint(fingerprint)}"


def _collisions(arms: list[tuple[str, str]]) -> set[str]:
    fingerprints: dict[str, set[str]] = {}
    for variant, fingerprint in arms:
        fingerprints.setdefault(variant, set()).add(fingerprint)
    return {variant for variant, found in fingerprints.items() if len(found) > 1}


def result_line(result: TaskResult) -> Text:
    """The single line printed as soon as a run ends."""
    mark = (
        Text(f"{g.OK} {copy.EVAL_PASSED}", style="h.ok")
        if result.passed
        else Text(f"{g.FAIL} {copy.EVAL_FAILED}", style="h.error")
    )
    used = (result.input_tokens or 0) + (result.output_tokens or 0)
    spent = tokens(used) if result.input_tokens is not None else copy.EVAL_NO_VALUE
    variant = (
        f"{result.variant} · {_short_fingerprint(result.fingerprint)}"
        if result.fingerprint
        else result.variant
    )
    parts = [
        copy.eval_run_head(result.task_id, variant, result.repeat),
        copy.eval_steps(result.steps),
        copy.eval_seconds(result.duration_seconds),
        copy.eval_tokens(spent),
    ]
    if not result.completed:
        parts.append(copy.eval_stop_reason(result.reason))
    return Text.assemble(mark, " ", Text(" · ".join(parts), style="h.muted"))


def summary_table(summaries: Sequence[VariantSummary]) -> Table:
    table = Table(title=copy.EVAL_SUMMARY_TITLE, title_justify="left")
    first, *numeric = copy.EVAL_COLUMNS
    collisions = _collisions([(s.variant, s.fingerprint) for s in summaries])
    rows = [
        (
            _arm_name(s.variant, s.fingerprint, collisions),
            f"{s.passed}/{s.runs} ({percent(s.pass_rate)})",
            f"{percent(s.pass_low)}–{percent(s.pass_high)}",
            f"{s.completed}/{s.runs}",
            copy.decimal(s.mean_steps),
            copy.eval_seconds(s.mean_seconds),
            tokens(s.mean_input_tokens),
            tokens(s.mean_output_tokens),
            percent(s.cache_ratio),
            f"{s.tool_errors}/{s.tool_calls}",
            str(s.interventions),
            percent(s.reread_ratio),
            f"{s.asked}/{s.runs}",
        )
        for s in summaries
    ]
    table.add_column(first, overflow="fold", min_width=16)
    for index, header in enumerate(numeric, start=1):
        # Headers may wrap, values never: each number column is at least as wide as its widest.
        widest = max((len(row[index]) for row in rows), default=1)
        table.add_column(header, justify="right", min_width=widest)
    for row in rows:
        table.add_row(*row)
    table.caption = copy.EVAL_SUMMARY_CAPTION
    return table


def task_table(results: Sequence[TaskResult]) -> Table:
    """How many repeats of each task passed in each variant arm (variant + fingerprint)."""
    arms = list(dict.fromkeys((r.variant, r.fingerprint) for r in results))
    collisions = _collisions(arms)
    tasks = list(dict.fromkeys(r.task_id for r in results))
    table = Table(title=copy.EVAL_TASK_TITLE, title_justify="left")
    table.add_column(copy.EVAL_COLUMN_TASK)
    for variant, fingerprint in arms:
        table.add_column(
            _arm_name(variant, fingerprint, collisions), justify="center", overflow="fold"
        )
    for task in tasks:
        row: list[str | Text] = [task]
        for variant, fingerprint in arms:
            runs = [
                r
                for r in results
                if r.task_id == task and (r.variant, r.fingerprint) == (variant, fingerprint)
            ]
            passed = sum(r.passed for r in runs)
            style = (
                "h.ok" if runs and passed == len(runs) else "h.error" if not passed else "h.warn"
            )
            row.append(
                Text(f"{passed}/{len(runs)}", style=style) if runs else Text(copy.EVAL_NO_VALUE)
            )
        table.add_row(*row)
    return table


def model_cost_table(summaries: Sequence[VariantSummary]) -> Table | None:
    """Cost split by model per variant arm; None when no run had a known cost."""
    collisions = _collisions([(s.variant, s.fingerprint) for s in summaries])
    rows = [
        (_arm_name(s.variant, s.fingerprint, collisions), m, c)
        for s in summaries
        for m, c in s.cost_by_model.items()
    ]
    if not rows:
        return None
    table = Table(title=copy.EVAL_COST_TITLE, title_justify="left")
    first, second, third = copy.EVAL_COST_COLUMNS
    table.add_column(first)
    table.add_column(second)
    table.add_column(third, justify="right")
    for variant, model, cost in rows:
        table.add_row(variant, model, format_cost(cost))
    return table


def headroom_table(found: Headroom) -> Table:
    """The oracle against the best single variant, as label/value rows."""
    table = Table(title=copy.HEADROOM_TITLE, title_justify="left", show_header=False)
    table.caption = copy.HEADROOM_CAPTION
    table.add_column()
    table.add_column(justify="right")
    saving = copy.EVAL_NO_VALUE if found.cost_saving is None else percent(found.cost_saving)
    values = (
        str(found.tasks),
        str(found.repeats),
        found.best_variant or copy.EVAL_NO_VALUE,
        f"%{found.best_pass:.0f}",
        f"%{found.oracle_pass:.0f}",
        format_cost(found.best_cost),
        format_cost(found.oracle_cost),
        f"{found.pass_gain:+.0f}",
        copy.headroom_interval(found.gain_low, found.gain_high),
        saving,
        copy.headroom_dropped(found.dropped),
    )
    for label, value in zip(copy.HEADROOM_ROWS, values, strict=True):
        table.add_row(label, value)
    return table
