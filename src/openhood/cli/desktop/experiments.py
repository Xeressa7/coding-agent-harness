"""What the experiments on this computer say about one layer (pure).

`openhood eval` writes every run of an experiment to `<evals>/<experiment>/results.jsonl`. Two arms
of one experiment that use the same model and differ in exactly one layer measure that layer. Only
the runs both arms have (same task, same repeat) are counted, so a stopped experiment does not
favour an arm. Nothing here starts a run.
"""

from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from pathlib import Path, PureWindowsPath

from openhood.cli.layer_menu import layer_names
from openhood.core.anatomy import Anatomy, get_preset
from openhood.core.evaluation import TaskResult, VariantSummary, read_results, summarize

MAX_EXPERIMENTS = 60  # the newest ones that are read


@dataclass(frozen=True)
class Measured:
    """One layer, measured: the runs with it closed against the same runs with it open."""

    layer: str
    model: str
    off: VariantSummary
    on: VariantSummary
    off_limit: int  # runs that ended at the step limit
    on_limit: int
    tasks: int
    pair: tuple[TaskResult, TaskResult]  # one task's two runs, closed first
    folder: Path

    @property
    def overlap(self) -> bool:
        """The two ranges share values: the runs do not show which arm is better."""
        return self.off.pass_low <= self.on.pass_high and self.on.pass_low <= self.off.pass_high

    def log_of(self, run: TaskResult) -> Path | None:
        """The run's session log. The stored path can be of another folder name (the app was
        renamed) or another computer: only its last parts are used, inside this experiment."""
        parts = PureWindowsPath(run.log or "").parts[-3:]
        if len(parts) != 3 or parts[0] != "runs" or ".." in parts:
            return None
        path = self.folder.joinpath(*parts)
        return path if path.is_file() else None


def measured_layers(evals: Path) -> dict[str, Measured]:
    """Layer -> its newest measurement."""
    if not evals.is_dir():
        return {}
    files = [f for f in evals.glob("*/results.jsonl") if f.is_file()]
    found: dict[str, Measured] = {}
    for file in sorted(files, key=lambda f: f.parent.name, reverse=True)[:MAX_EXPERIMENTS]:
        stat = file.stat()
        for item in _read(file, stat.st_mtime_ns, stat.st_size):
            found.setdefault(item.layer, item)
    return found


@lru_cache(maxsize=256)
def _read(file: Path, changed_ns: int, size: int) -> tuple[Measured, ...]:
    """`changed_ns` and `size` are the file's stamp: with another one it is read again."""
    try:
        results = read_results(file)
    except (OSError, ValueError, TypeError):
        return ()
    arms: dict[tuple[str, str], list[TaskResult]] = {}
    for result in results:
        arms.setdefault((result.variant, result.fingerprint), []).append(result)
    known = [(arm, runs) for (label, _), runs in arms.items() if (arm := _arm(label)) is not None]
    found: dict[str, Measured] = {}
    for ((model, one), runs), ((other_model, other), other_runs) in combinations(known, 2):
        layer = _only_layer(one, other)
        if model != other_model or layer is None:
            continue
        off, on = (other_runs, runs) if getattr(one, layer) else (runs, other_runs)
        item = _compare(layer, model, off, on, file.parent)
        if item is not None and (layer not in found or item.on.runs > found[layer].on.runs):
            found[layer] = item
    return tuple(found.values())


def _arm(label: str) -> tuple[str, Anatomy] | None:
    """`provider/model · bash+loop_guard #high` -> (model with its effort, layers)."""
    model, separator, rest = label.partition(" · ")
    name, _, effort = rest.partition(" #")
    if not separator:
        return None
    try:
        return f"{model} · {effort}" if effort else model, get_preset(name)
    except ValueError:
        return None  # a pack or a layer this version does not know


def _only_layer(one: Anatomy, other: Anatomy) -> str | None:
    a, b = one.model_dump(exclude={"name"}), other.model_dump(exclude={"name"})
    differs = [key for key in a if a[key] != b[key]]
    return differs[0] if len(differs) == 1 and differs[0] in layer_names() else None


def _compare(
    layer: str, model: str, off: list[TaskResult], on: list[TaskResult], folder: Path
) -> Measured | None:
    left = {(r.task_id, r.repeat): r for r in off}
    right = {(r.task_id, r.repeat): r for r in on}
    both = [key for key in left if key in right]
    if not both:
        return None
    off, on = [left[k] for k in both], [right[k] for k in both]
    # The pair that shows the difference best: one passed and the other did not, else the first.
    shown = next((k for k in both if left[k].passed != right[k].passed), both[0])
    return Measured(
        layer=layer,
        model=model,
        off=summarize(off)[0],
        on=summarize(on)[0],
        off_limit=sum(r.reason == "step_limit" for r in off),
        on_limit=sum(r.reason == "step_limit" for r in on),
        tasks=len({task for task, _ in both}),
        pair=(left[shown], right[shown]),
        folder=folder,
    )
