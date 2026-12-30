"""What the layers page shows (pure): the packs, every layer with its state, how often it stepped
in lately, and what an experiment measured about it."""

from collections.abc import Sequence
from typing import Any

from openhood.cli import copy
from openhood.cli.desktop.experiments import Measured
from openhood.cli.desktop.settings import plain
from openhood.cli.desktop.tasks import TaskRecord, read_run
from openhood.cli.layer_menu import GROUPS, LayerRow, base_of, build_menu
from openhood.cli.summary import cost_text
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, PRESETS, Anatomy, compose, get_preset
from openhood.core.evaluation import TaskResult, VariantSummary

JSON = dict[str, Any]
RECENT = 30  # the last tasks of the folder that are counted


def page(anatomy: Anatomy, tasks: Sequence[TaskRecord]) -> JSON:
    menu = build_menu(anatomy)
    default = build_menu(get_preset(DEFAULT_PRESET))
    recent = tasks[:RECENT]
    return {
        "pack": menu.base,
        "packs": [
            {
                "name": name,
                "note": copy.label_of(copy.DESKTOP_LAYER_PACKS, name),
                "on": sorted(build_menu(preset).on),
            }
            for name, preset in PRESETS.items()
        ],
        "default": {"pack": default.base, "on": sorted(default.on)},
        "now": copy.desktop_layers_now(
            len(menu.on),
            [r.title for r in menu.rows if r.on and not r.default_on],
            [r.title for r in menu.rows if r.default_on and not r.on],
            menu.base if menu.base != default.base else "",
        ),
        "groups": [
            {
                "key": key,
                "label": copy.label_of(copy.LAYER_GROUPS, key),
                "note": copy.label_of(copy.DESKTOP_LAYER_GROUP_NOTES, key),
                "rows": [_row(r, recent) for r in menu.rows if r.group == key],
            }
            for key, _ in GROUPS
        ],
        "stages": copy.LAYER_GUIDE_STAGES,
    }


def _row(row: LayerRow, recent: Sequence[TaskRecord]) -> JSON:
    counts = [n for n in (dict(task.layers).get(row.name, 0) for task in recent) if n]
    return {
        "name": row.name,
        "title": row.title,
        "detail": plain(row.detail),
        "long": plain(row.long),
        "effect": row.effect,
        "on": row.on,
        "seen": copy.desktop_layer_seen(len(recent), len(counts), sum(counts)),
        # The design guide only runs for architecture documents: ordinary tasks measure nothing.
        "command": "" if row.name == "design_guide" else measure_command(row.name),
    }


def measure_command(layer: str) -> str:
    """Runs the sample tasks with the product default and with this one layer the other way."""
    default = get_preset(DEFAULT_PRESET)
    other = {name for name in LAYERS if getattr(default, name)} ^ {layer}
    flipped = compose(base_of(default), other)
    return f"openhood eval --anatomy {DEFAULT_PRESET} --anatomy {flipped} -n 3"


def measured(item: Measured) -> JSON:
    head, text = copy.desktop_measured_verdict(item.overlap, item.on.pass_rate > item.off.pass_rate)
    rows = [
        (
            copy.DESKTOP_MEASURE_STEPS,
            copy.decimal(item.off.mean_steps),
            copy.decimal(item.on.mean_steps),
        )
    ]
    if item.off.mean_cost_usd is not None and item.on.mean_cost_usd is not None:
        costs = cost_text(item.off.mean_cost_usd), cost_text(item.on.mean_cost_usd)
        rows.append((copy.DESKTOP_MEASURE_COST, *costs))
    if item.off_limit or item.on_limit:
        rows.append((copy.DESKTOP_MEASURE_LIMIT, str(item.off_limit), str(item.on_limit)))
    off, on = item.pair
    return {
        "off": _arm(item.off),
        "on": _arm(item.on),
        "line": copy.desktop_measured_line(item.tasks, item.on.runs, item.model),
        "verdict": head,
        "why": text,
        "rows": rows,
        "task": on.task_id,
        "pair": {"off": _run(item, off), "on": _run(item, on)},
    }


def _arm(summary: VariantSummary) -> JSON:
    return {
        "rate": round(100 * summary.pass_rate),
        "low": round(100 * summary.pass_low),
        "high": round(100 * summary.pass_high),
    }


def _run(item: Measured, run: TaskResult) -> JSON:
    """One run as a step line; without its log only the number of steps is known."""
    log = item.log_of(run)
    record = read_run(log) if log is not None else None
    harness, failed = (record.harness, record.failed) if record is not None else ((), ())
    return {
        "steps": run.steps,
        "harness": list(harness),
        "failed": list(failed),
        "line": copy.desktop_task_line(run.steps, len(harness), len(failed)),
        "outcome": copy.desktop_run_outcome(run.passed, run.reason, run.steps),
    }
