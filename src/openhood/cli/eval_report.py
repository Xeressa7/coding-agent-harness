"""`eval` output: run line, variant summary and task x variant table.

The math lives in `core/evaluation.py` (summarize); this module only displays it.
"""

from collections.abc import Sequence

from rich.table import Table
from rich.text import Text

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.core.evaluation import TaskResult, VariantSummary


def tokens(value: float | None) -> str:
    if value is None:
        return copy.EVAL_NO_VALUE
    return f"{value / 1000:.1f}k" if value >= 1000 else f"{value:.0f}"


def percent(value: float | None) -> str:
    return copy.EVAL_NO_VALUE if value is None else f"%{value * 100:.0f}"


def result_line(result: TaskResult) -> Text:
    """The single line printed as soon as a run ends."""
    mark = (
        Text(f"{g.OK} {copy.EVAL_PASSED}", style="h.ok")
        if result.passed
        else Text(f"{g.FAIL} {copy.EVAL_FAILED}", style="h.error")
    )
    used = (result.input_tokens or 0) + (result.output_tokens or 0)
    spent = tokens(used) if result.input_tokens is not None else copy.EVAL_NO_VALUE
    parts = [
        copy.eval_run_head(result.task_id, result.variant, result.repeat),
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
    table.add_column(first)
    for header in numeric:
        table.add_column(header, justify="right")
    for s in summaries:
        table.add_row(
            s.variant,
            f"{s.passed}/{s.runs} ({percent(s.pass_rate)})",
            f"{percent(s.pass_low)}–{percent(s.pass_high)}",
            f"{s.completed}/{s.runs}",
            f"{s.mean_steps:.1f}",
            copy.eval_seconds(s.mean_seconds),
            tokens(s.mean_input_tokens),
            tokens(s.mean_output_tokens),
            percent(s.cache_ratio),
            f"{s.tool_errors}/{s.tool_calls}",
            str(s.interventions),
            percent(s.reread_ratio),
            f"{s.asked}/{s.runs}",
        )
    table.caption = copy.EVAL_SUMMARY_CAPTION
    return table


def task_table(results: Sequence[TaskResult]) -> Table:
    """How many repeats of each task passed in each variant."""
    variants = list(dict.fromkeys(r.variant for r in results))
    tasks = list(dict.fromkeys(r.task_id for r in results))
    table = Table(title=copy.EVAL_TASK_TITLE, title_justify="left")
    table.add_column(copy.EVAL_COLUMN_TASK)
    for variant in variants:
        table.add_column(variant, justify="center")
    for task in tasks:
        row: list[str | Text] = [task]
        for variant in variants:
            runs = [r for r in results if r.task_id == task and r.variant == variant]
            passed = sum(r.passed for r in runs)
            style = (
                "h.ok" if runs and passed == len(runs) else "h.error" if not passed else "h.warn"
            )
            row.append(
                Text(f"{passed}/{len(runs)}", style=style) if runs else Text(copy.EVAL_NO_VALUE)
            )
        table.add_row(*row)
    return table
