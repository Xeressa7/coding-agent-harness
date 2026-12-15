"""The project's task history, read from its session logs (pure; no Qt).

A task is one user request and everything the agent did for it, from `task_started` to
`task_finished`. A task that has no end in the log was cut off (the window closed, the process was
killed). Only the few lines that carry these facts are decoded; the big context records are skipped.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.summary import cost_text, elapsed
from openhood.tools.base import short

OUTCOME_GLYPHS = {"done": g.OK, "error": g.FAIL, "step_limit": g.WARN, "cancelled": g.OFF}
MAX_LOGS = 40  # the most recently used session logs that are read
MAX_TASKS = 300


@dataclass(frozen=True)
class TaskRecord:
    path: Path  # the session log it belongs to
    text: str
    reason: str | None  # done / step_limit / error / cancelled; None: no end in the log
    steps: int | None
    seconds: float | None
    cost: float | None  # USD; None when the price of the model is unknown
    when: datetime


def scan_tasks(folder: Path) -> list[TaskRecord]:
    """The tasks of the folder's newest logs, the most recent first."""
    if not folder.is_dir():
        return []
    logs = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    found: list[TaskRecord] = []
    for path in logs[:MAX_LOGS]:
        found.extend(_read_log(path))
    return sorted(found, key=lambda t: t.when, reverse=True)[:MAX_TASKS]


def _read_log(path: Path) -> list[TaskRecord]:
    modified = datetime.fromtimestamp(path.stat().st_mtime)
    tasks: list[TaskRecord] = []
    text, when, cost = "", modified, None
    open_task = False

    def close(reason: str | None, steps: int | None, seconds: float | None) -> None:
        nonlocal open_task
        tasks.append(TaskRecord(path, text, reason, steps, seconds, cost, when))
        open_task = False

    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if "task_started" in line:
                    record = _decode(line)
                    if record is None or record.get("kind") != "task_started":
                        continue
                    if open_task:  # the earlier task never ended
                        close(None, None, None)
                    text = str(record.get("request") or record.get("task") or "")
                    when = _stamp(record.get("timestamp"), modified)
                    cost, open_task = None, True
                elif "task_finished" in line and open_task:
                    record = _decode(line)
                    if record is not None and record.get("kind") == "task_finished":
                        steps, seconds = record.get("steps"), record.get("duration_seconds")
                        close(
                            str(record.get("reason")),
                            steps if isinstance(steps, int) else None,
                            float(seconds) if isinstance(seconds, int | float) else None,
                        )
                elif "model_replied" in line and open_task:
                    record = _decode(line)
                    if record is not None and record.get("kind") == "model_replied":
                        spent = record.get("cost_usd")
                        if isinstance(spent, int | float):
                            cost = (cost or 0.0) + float(spent)
    except OSError:
        return tasks
    if open_task:
        close(None, None, None)
    return tasks


def _decode(line: str) -> dict[str, object] | None:
    try:
        record: object = json.loads(line)
    except json.JSONDecodeError:
        return None  # a half-written last line
    return record if isinstance(record, dict) else None  # pyright: ignore[reportUnknownVariableType]


def _stamp(value: object, fallback: datetime) -> datetime:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).astimezone().replace(tzinfo=None)
        except ValueError:
            pass
    return fallback


@dataclass(frozen=True)
class TaskTotals:
    total: int
    done: int
    problems: int  # error, step limit, cut off
    stopped: int
    cost: float | None


def totals(tasks: list[TaskRecord]) -> TaskTotals:
    costs = [t.cost for t in tasks if t.cost is not None]
    return TaskTotals(
        total=len(tasks),
        done=sum(t.reason == "done" for t in tasks),
        problems=sum(t.reason in {"error", "step_limit", None} for t in tasks),
        stopped=sum(t.reason == "cancelled" for t in tasks),
        cost=sum(costs) if costs else None,
    )


def when_text(when: datetime) -> str:
    """Today shows the hour only, an earlier day shows the date too."""
    return f"{when:%H:%M}" if when.date() == datetime.now().date() else f"{when:%d.%m %H:%M}"


def task_row(task: TaskRecord, width: int = 80) -> str:
    """Two lines for a list: the outcome glyph and the task, then how it went."""
    label = (
        copy.UNFINISHED if task.reason is None else copy.label_of(copy.FINISH_LABELS, task.reason)
    )
    meta = copy.desktop_task_meta(
        label,
        when_text(task.when),
        task.steps,
        elapsed(task.seconds) if task.seconds is not None else "",
        cost_text(task.cost) if task.cost is not None else "",
    )
    glyph = OUTCOME_GLYPHS.get(task.reason or "", g.WARN)
    return f"{glyph} {short(task.text.replace(chr(10), ' '), width)}\n{meta}"


TASK_KINDS = ("all", "done", "problem", "stopped")


def kind_of(task: TaskRecord) -> str:
    """The group a task belongs to: finished, stopped by the user, or anything that went wrong
    (an error, the step limit, a task that has no end in the log)."""
    if task.reason == "done":
        return "done"
    return "stopped" if task.reason == "cancelled" else "problem"


def filter_tasks(tasks: list[TaskRecord], kind: str = "all", query: str = "") -> list[TaskRecord]:
    """The tasks of one group whose text has every word of `query` (case does not matter)."""
    words = query.casefold().split()
    return [
        t
        for t in tasks
        if (kind == "all" or kind_of(t) == kind) and all(w in t.text.casefold() for w in words)
    ]
