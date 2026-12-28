"""The project's task history, read from its session logs (pure).

A task is one user request and everything the agent did for it, from `task_started` to
`task_finished`. A task that has no end in the log was cut off (the window closed, the process was
killed). Only the few lines that carry these facts are decoded; the big context records are skipped,
and a log is read again only when it has changed.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

MAX_LOGS = 40  # the most recently used session logs that are read
MAX_TASKS = 300
WRITES = frozenset({"edit_file", "write_file", "delete_file"})
KINDS = (
    "task_started",
    "model_started",
    "model_replied",
    "tool_finished",
    "harness_intervened",
    "task_finished",
)


@dataclass(frozen=True)
class TaskRecord:
    path: Path  # the session log it belongs to
    text: str
    reason: str | None  # done / step_limit / error / cancelled; None: no end in the log
    steps: int | None  # without an end: the last step the log saw
    seconds: float | None
    cost: float | None  # USD; None when the price of the model is unknown
    when: datetime
    harness: tuple[int, ...] = ()  # the steps where a layer stepped in (0: before the first one)
    failed: tuple[int, ...] = ()  # the steps where a tool or a command failed
    files: int = 0  # files its edit tools changed (what a command changed is not in the log)
    layers: tuple[tuple[str, int], ...] = ()  # layer -> how many times it stepped in


def scan_tasks(folder: Path) -> list[TaskRecord]:
    """The tasks of the folder's newest logs, the most recent first."""
    if not folder.is_dir():
        return []
    logs = sorted(
        ((stat.st_mtime_ns, stat.st_size, p) for p in folder.glob("*.jsonl") if (stat := p.stat())),
        reverse=True,
    )
    found = [task for changed, size, p in logs[:MAX_LOGS] for task in _read_log(p, changed, size)]
    return sorted(found, key=lambda t: t.when, reverse=True)[:MAX_TASKS]


@dataclass
class _Draft:
    """A task while its lines are being read."""

    text: str
    when: datetime
    cost: float | None = None
    step: int = 0
    harness: set[int] = field(default_factory=lambda: set())
    failed: set[int] = field(default_factory=lambda: set())
    files: set[str] = field(default_factory=lambda: set())
    layers: Counter[str] = field(default_factory=lambda: Counter())

    def add(self, record: dict[str, Any]) -> None:
        match record.get("kind"):
            case "model_started" if isinstance(step := record.get("step"), int):
                self.step = step
            case "model_replied" if isinstance(spent := record.get("cost_usd"), int | float):
                self.cost = (self.cost or 0.0) + float(spent)
            case "harness_intervened" if record.get("layer") != "checkpoint":
                step = record.get("step")
                self.harness.add(step if isinstance(step, int) else self.step)
                self.layers[str(record.get("layer"))] += 1
            case "tool_finished":
                result, details = _part(record, "result"), _part(record, "details")
                if result.get("is_error") or details.get("exit_code"):
                    self.failed.add(self.step)
                elif path := _written(_part(record, "call")):
                    self.files.add(path)
            case _:
                pass

    def close(self, log: Path, end: dict[str, Any] | None) -> TaskRecord:
        steps, seconds = (end or {}).get("steps"), (end or {}).get("duration_seconds")
        return TaskRecord(
            log,
            self.text,
            str(end.get("reason")) if end is not None else None,
            steps if isinstance(steps, int) else self.step or None,
            float(seconds) if isinstance(seconds, int | float) else None,
            self.cost,
            self.when,
            tuple(sorted(self.harness)),
            tuple(sorted(self.failed)),
            len(self.files),
            tuple(self.layers.items()),
        )


def read_run(log: Path) -> TaskRecord | None:
    """The first task of one log (an experiment's run holds a single one)."""
    stat = log.stat()
    return next(iter(_read_log(log, stat.st_mtime_ns, stat.st_size)), None)


@lru_cache(maxsize=2048)
def _read_log(path: Path, changed_ns: int, size: int) -> tuple[TaskRecord, ...]:
    """`changed_ns` and `size` are the log's stamp: with another one it is read again."""
    modified = datetime.fromtimestamp(changed_ns / 1e9)
    tasks: list[TaskRecord] = []
    task: _Draft | None = None
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not any(kind in line for kind in KINDS) or (record := _decode(line)) is None:
                    continue
                kind = record.get("kind")
                if kind == "task_started":
                    if task is not None:  # the earlier task never ended
                        tasks.append(task.close(path, None))
                    text = str(record.get("request") or record.get("task") or "")
                    task = _Draft(text, _stamp(record.get("timestamp"), modified))
                elif task is not None and kind == "task_finished":
                    tasks.append(task.close(path, record))
                    task = None
                elif task is not None:
                    task.add(record)
    except OSError:
        return tuple(tasks)
    if task is not None:
        tasks.append(task.close(path, None))
    return tuple(tasks)


def _decode(line: str) -> dict[str, Any] | None:
    try:
        record: object = json.loads(line)
    except json.JSONDecodeError:
        return None  # a half-written last line
    return cast(dict[str, Any], record) if isinstance(record, dict) else None


def _part(record: dict[str, Any], name: str) -> dict[str, Any]:
    value = record.get(name)
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _written(call: dict[str, Any]) -> str:
    """The file an edit tool changed; "" for any other call."""
    arguments = call.get("arguments")
    if call.get("name") not in WRITES or not isinstance(arguments, str):
        return ""
    return str((_decode(arguments) or {}).get("path") or "")


def _stamp(value: object, fallback: datetime) -> datetime:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).astimezone().replace(tzinfo=None)
        except ValueError:
            pass
    return fallback


def when_text(when: datetime) -> str:
    """Today shows the hour only, an earlier day shows the date too."""
    return f"{when:%H:%M}" if when.date() == datetime.now().date() else f"{when:%d.%m %H:%M}"


def kind_of(task: TaskRecord) -> str:
    """The group a task belongs to: finished, stopped by the user, or anything that went wrong
    (an error, the step limit, a task that has no end in the log)."""
    if task.reason == "done":
        return "done"
    return "stopped" if task.reason == "cancelled" else "problem"
