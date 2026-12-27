"""Görev seti değerlendirmesi (rapor Bölüm 20).

Her görev bir klasördür: `task.md` (agent'a verilecek görev metni), `repo/`
(başlangıç durumu) ve `tests/` (gizli testler — agent görmez, bitince repo
kopyasına eklenip pytest ile koşulur). Her koşu geçici bir kopyada yürütülür;
asıl `repo/` klasörü değişmez. Değerlendirme güvenilir bir ortamda yapıldığı
için izin katmanı baştan "hepsine izin ver" durumuna getirilir — kullanıcıya
soru sorulmaz.

Deney matrisi (`run_matrix`): görevler × varyantlar (model + anatomi) × tekrar.
Modeller her koşuda farklı davranabildiği için tek koşu bir şey kanıtlamaz;
tekrarlar sırayla iç içe koşulur (önce her şeyin 1. tekrarı), böylece yarıda
kesilen bir deney de dengeli bir karşılaştırma bırakır. Her koşunun olayları
ayrı bir oturum kaydına yazılır (replay, inspect ve canlı izleme için).
"""

import configparser
import hashlib
import json
import math
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from openhood.core.agent import Agent
from openhood.core.anatomy import Anatomy
from openhood.core.events import (
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReplied,
    TaskFinished,
    ToolFinished,
)
from openhood.core.instructions import Instructions
from openhood.core.metrics import read_stats, work_stats
from openhood.core.permissions import PermissionManager
from openhood.core.roles import RoleRouter
from openhood.core.session_log import SessionLogger
from openhood.environments import links
from openhood.environments.local import command_environment
from openhood.llm.base import LLMClient


@dataclass(frozen=True)
class TaskResult:
    """Tek bir görevin sonucu: testler geçti mi, kaç adım, ne kadar token/süre.

    `passed` gizli testlerin sonucudur; `reason == "done"` ise modelin kendi
    "bitti" demesidir. İkisi ayrı tutulur: adım sınırına takılan koşu da testleri
    geçmiş olabilir, "bitti" diyen koşu da testlerden kalabilir.
    """

    task_id: str
    passed: bool
    reason: str
    steps: int
    duration_seconds: float
    input_tokens: int | None
    output_tokens: int | None
    detail: str
    cached_tokens: int | None = None
    tool_calls: int = 0
    tool_errors: int = 0
    interventions: int = 0  # harness katmanlarının araya girişi (HarnessIntervened)
    lines_read: int = 0  # read_file'ın gösterdiği satırlar (core/metrics.py)
    reread_lines: int = 0  # bunlardan daha önce okunmuş olanlar
    first_edit_step: int | None = None  # ilk dosya düzenlemesinin model çağrısı (core/metrics.py)
    after_last_edit: int | None = None  # son düzenlemeden sonraki model çağrısı (doğrulama kuyruğu)
    peak_context: int | None = None  # tek çağrıdaki en büyük girdi tokenı
    variant: str = ""
    repeat: int = 1
    effort: str | None = None  # reasoning effort the run used (None: the model's own default)
    # Hash of everything that defines the arm (anatomy, prompt, model, effort); "" in old results.
    fingerprint: str = ""
    log: str | None = None  # bu koşunun oturum kaydı (.jsonl)
    questions: int = 0  # ask_user çağrıları: ajan niyeti sordu mu (eval'de cevap gelmez)
    # Cost of the run in USD (llm/pricing.py; None: no price known) and its split by model
    # (`provider/model`): the main model plus any model a role used.
    cost_usd: float | None = None
    model_costs: dict[str, float] = field(default_factory=lambda: {})
    # Calls per model (`provider/model`); a single key unless a role used another model.
    model_usage: dict[str, int] | None = None
    cost_by_model_usd: dict[str, float] | None = None  # main-loop reply cost only (no side jobs)

    @property
    def completed(self) -> bool:
        return self.reason == "done"


@dataclass(frozen=True)
class Variant:
    """Deneyin bir kolu: hangi model, hangi anatomi. `make_llm` her koşuya yeni istemci verir."""

    label: str
    anatomy: Anatomy
    make_llm: Callable[[], LLMClient]
    system_prompt: str | Instructions
    provider: str | None = None  # kayda (TaskStarted) girer
    model: str | None = None
    effort: str | None = None
    # Fresh role router per run (anatomy `model_roles`); None: every call uses the main model.
    roles: Callable[[], RoleRouter] | None = None


async def run_task(
    task_dir: Path,
    llm: LLMClient,
    anatomy: Anatomy,
    system_prompt: str | Instructions,
    max_steps: int = 20,
    *,
    log: SessionLogger | None = None,
    provider: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    roles: RoleRouter | None = None,
) -> TaskResult:
    """Bir görevi geçici bir kopyada çalıştırır, bitince gizli testlerle değerlendirir."""
    task_id = task_dir.name
    task_text = (task_dir / "task.md").read_text(encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix=f"openhood-eval-{task_id}-") as raw_work:
        work = Path(raw_work)
        shutil.copytree(task_dir / "repo", work, dirs_exist_ok=True)

        tools = anatomy.tool_registry(
            work,
            subagent_launch=roles.subagent_launch if roles and anatomy.model_roles else None,
            subagent_started=roles.subagent_started if roles and anatomy.model_roles else None,
            subagent_done=roles.child_done if roles and anatomy.model_roles else None,
        )
        permissions = PermissionManager(work, tools)
        for spec in tools.specs():
            permissions.grant(spec.name)

        agent = Agent(
            llm,
            tools,
            system_prompt,
            permissions=permissions,
            max_steps=max_steps,
            anatomy=anatomy,
            root=work,
            provider=provider,
            model_label=model,
            effort=effort,
            roles=roles,
        )
        agent.unattended = True  # nobody answers an evaluation run

        steps = 0
        reason = "error"
        duration = 0.0
        input_tokens = output_tokens = cached_tokens = 0
        has_usage = has_cache = False
        tool_calls = tool_errors = interventions = questions = 0
        model_costs: dict[str, float] = {}
        error = ""
        seen: list[Event] = []
        model_usage: dict[str, int] = {}
        cost_by_model: dict[str, float] = {}
        try:
            async for event in agent.run(task_text):
                seen.append(event)
                if log is not None:
                    log.write(event)
                if isinstance(event, ModelReplied):
                    key = f"{event.provider or provider or '?'}/{event.model or model or '?'}"
                    model_usage[key] = model_usage.get(key, 0) + 1
                    if event.cost_usd is not None:
                        cost_by_model[key] = cost_by_model.get(key, 0.0) + event.cost_usd
                if (
                    isinstance(event, ModelReplied | ContextCompacted)
                    and event.cost_usd is not None
                ):
                    key = f"{event.provider or provider or '?'}/{event.model or model or '?'}"
                    model_costs[key] = model_costs.get(key, 0.0) + event.cost_usd
                if isinstance(event, ModelReplied) and event.usage is not None:
                    has_usage = True
                    input_tokens += event.usage.input_tokens or 0
                    output_tokens += event.usage.output_tokens or 0
                    if event.usage.cached_tokens is not None:
                        has_cache = True
                        cached_tokens += event.usage.cached_tokens
                elif isinstance(event, ToolFinished):
                    tool_calls += 1
                    tool_errors += event.result.is_error  # loop-guard blocks too: stays comparable
                    questions += event.call.name == "ask_user"
                elif isinstance(event, HarnessIntervened) and event.is_intervention:
                    interventions += 1
                elif isinstance(event, TaskFinished):
                    steps = event.steps
                    reason = event.reason
                    duration = event.duration_seconds or 0.0
                    error = event.error or ""
        except Exception:
            pass  # TaskFinished(reason="error") zaten geldi; değerlendirme yine yapılır

        # Refinement and sub-agent children have no cost event of their own; they are counted
        # the same way with the layer on and off, so the totals compare.
        for label, cost in agent.side_costs:
            model_costs[label] = model_costs.get(label, 0.0) + cost
        child = child_cost(seen)
        if child:
            model_costs["subagent"] = model_costs.get("subagent", 0.0) + child
        passed, detail = _grade(work, task_dir / "tests", task_dir / "repo")
        reading = read_stats(seen)
        work = work_stats(seen)
        return TaskResult(
            task_id=task_id,
            passed=passed,
            reason=reason,
            steps=steps,
            duration_seconds=duration,
            input_tokens=input_tokens if has_usage else None,
            output_tokens=output_tokens if has_usage else None,
            detail=f"{error}\n{detail}".strip() if error else detail,
            cached_tokens=cached_tokens if has_cache else None,
            tool_calls=tool_calls,
            tool_errors=tool_errors,
            interventions=interventions,
            lines_read=reading.lines_read,
            reread_lines=reading.reread_lines,
            first_edit_step=work.first_edit_step,
            after_last_edit=work.after_last_edit,
            peak_context=work.peak_context,
            model_usage=model_usage or None,
            cost_by_model_usd=cost_by_model or None,
            log=str(log.path) if log is not None else None,
            questions=questions,
            effort=effort,
            cost_usd=sum(model_costs.values()) if model_costs else None,
            model_costs=model_costs,
        )


def child_cost(events: Sequence[Event]) -> float:
    """Sum of the sub-agent children's reported cost: from `agent` results and from
    `agent_output` reads. A background child is read again on every poll, so a result with an
    `agent_id` counts once."""
    counted: set[str] = set()
    total = 0.0
    for event in events:
        if not isinstance(event, ToolFinished) or event.call.name not in ("agent", "agent_output"):
            continue
        cost = event.details.get("total_cost_usd")
        if not isinstance(cost, int | float) or not cost:
            continue  # e.g. the start of a background child
        child_id = event.details.get("agent_id")
        if isinstance(child_id, str):
            if child_id in counted:
                continue
            counted.add(child_id)
        total += float(cost)
    return total


async def run_all(
    tasks_dir: Path,
    llm: LLMClient,
    anatomy: Anatomy,
    system_prompt: str | Instructions,
    max_steps: int = 20,
) -> list[TaskResult]:
    """`tasks_dir` altındaki her görev klasörünü sırayla çalıştırır."""
    return [
        await run_task(task_dir, llm, anatomy, system_prompt, max_steps)
        for task_dir in find_tasks(tasks_dir)
    ]


def find_tasks(tasks_dir: Path, only: Sequence[str] = ()) -> list[Path]:
    """task.md içeren görev klasörleri; `only` verilirse adı bunlardan biriyle başlayanlar."""
    found = sorted(p for p in tasks_dir.iterdir() if p.is_dir() and (p / "task.md").is_file())
    if only:
        found = [p for p in found if any(p.name.startswith(prefix) for prefix in only)]
    return found


async def run_matrix(
    tasks: Sequence[Path],
    variants: Sequence[Variant],
    out_dir: Path,
    *,
    repeats: int = 1,
    max_steps: int = 20,
    on_result: Callable[[TaskResult], None] | None = None,
) -> list[TaskResult]:
    """Her görevi her varyantla `repeats` kez koşar; sonuçları `results.jsonl`'ye ekler."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results_file = out_dir / "results.jsonl"
    results: list[TaskResult] = []
    for repeat in range(1, repeats + 1):
        for task_dir in tasks:
            for variant in variants:
                arm = fingerprint(variant)
                log = SessionLogger(
                    out_dir
                    / "runs"
                    / slug(variant.label)
                    / f"{task_dir.name}-{arm[:8]}-r{repeat}.jsonl"
                )
                result = await run_task(
                    task_dir,
                    variant.make_llm(),
                    variant.anatomy,
                    variant.system_prompt,
                    max_steps,
                    log=log,
                    provider=variant.provider,
                    model=variant.model,
                    effort=variant.effort,
                    roles=variant.roles() if variant.roles else None,
                )
                result = replace(result, variant=variant.label, repeat=repeat, fingerprint=arm)
                results.append(result)
                with results_file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(result), ensure_ascii=False) + "\n")
                if on_result is not None:
                    on_result(result)
    return results


_LEGACY_FIELDS = {
    # Older result files (round runs) -> current field names.
    "task": "task_id",
    "arm": "variant",
    "rep": "repeat",
    "wall_s": "duration_seconds",
    "input": "input_tokens",
    "output": "output_tokens",
    "cached": "cached_tokens",
    "model_calls": "steps",
}
_RESULT_FIELDS = frozenset(TaskResult.__dataclass_fields__)


def result_from_dict(raw: dict[str, Any]) -> TaskResult:
    """A `TaskResult` from a stored row: old field names are mapped, unknown fields dropped."""
    row = dict(raw)
    for old, new in _LEGACY_FIELDS.items():
        if old in row and new not in row:
            row[new] = row.pop(old)
    grade = row.get("grade")
    if "passed" not in row and isinstance(grade, dict):
        row["passed"] = bool(cast(dict[str, Any], grade).get("passed"))
    row.setdefault("reason", "")
    row.setdefault("steps", 0)
    row.setdefault("duration_seconds", 0.0)
    row.setdefault("input_tokens", None)
    row.setdefault("output_tokens", None)
    row.setdefault("detail", "")
    return TaskResult(**{k: v for k, v in row.items() if k in _RESULT_FIELDS})


def read_results(path: Path) -> list[TaskResult]:
    """`results.jsonl` ya da onu içeren deney klasörü. A torn last line (a killed append) is
    skipped; a torn line in the middle is an error."""
    if path.is_dir():
        path = path / "results.jsonl"
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows: list[TaskResult] = []
    for index, line in enumerate(lines):
        try:
            raw = json.loads(line)
        except ValueError:
            if index == len(lines) - 1:
                break
            raise
        rows.append(result_from_dict(raw))
    return rows


def fingerprint(variant: Variant) -> str:
    """Short hash of what defines an arm; two runs with the same label but another hash are not
    the same arm."""
    prompt = variant.system_prompt
    parts = [
        variant.anatomy.model_dump_json(exclude={"name"}),
        prompt.text() if isinstance(prompt, Instructions) else prompt,
        variant.provider or "",
        variant.model or "",
        variant.effort or "",
    ]
    return hashlib.sha1("\x00".join(parts).encode()).hexdigest()[:12]


SLUG_MAX = 60


def slug(text: str) -> str:
    """Folder-safe name; a short hash of the raw label keeps labels that normalize alike apart."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "varyant"
    digest = hashlib.sha1(text.encode()).hexdigest()[:8]
    return f"{name[:SLUG_MAX]}-{digest}"


# ---------------------------------------------------------------- özet


@dataclass(frozen=True)
class VariantSummary:
    """Bir varyantın bütün koşularının özeti; token ortalamaları yalnız sayım bildirenlerden."""

    variant: str
    runs: int
    passed: int
    completed: int
    pass_low: float  # geçme oranı için %95 Wilson aralığı
    pass_high: float
    mean_steps: float
    mean_seconds: float
    mean_input_tokens: float | None
    mean_output_tokens: float | None
    cache_ratio: float | None  # önbellekten okunan girdi / toplam girdi
    tool_calls: int
    tool_errors: int
    interventions: int
    reread_ratio: float | None  # okunan satırların tekrar okunan payı
    asked: int = 0  # en az bir kez ask_user çağıran koşu sayısı
    mean_cost_usd: float | None = None  # per run, over the runs that have a known cost
    cost_by_model: dict[str, float] = field(default_factory=lambda: {})  # summed over all runs
    fingerprint: str = ""  # arm identity; same label with another fingerprint is another summary

    @property
    def pass_rate(self) -> float:
        return self.passed / self.runs if self.runs else 0.0


def wilson_interval(successes: int, trials: int, z: float = 1.96) -> tuple[float, float]:
    """Az sayıda denemede de anlamlı kalan geçme oranı aralığı (Wilson skoru)."""
    if trials == 0:
        return 0.0, 1.0
    p = successes / trials
    denominator = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denominator
    margin = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def summarize(results: Sequence[TaskResult]) -> list[VariantSummary]:
    """Bir varyant ve parmak izi başına özet; ilk görüldükleri sırada.

    Aynı etiket farklı parmak izleriyle (model, anatomi ya da talimat değişmiş) geldiyse ayrı
    özetlerdir: iki kolu tek satırda birleştirmek yanlış karşılaştırma üretir."""
    groups: dict[tuple[str, str], list[TaskResult]] = {}
    for result in results:
        groups.setdefault((result.variant, result.fingerprint), []).append(result)
    summaries: list[VariantSummary] = []
    for (variant, fp), runs in groups.items():
        passed = sum(r.passed for r in runs)
        low, high = wilson_interval(passed, len(runs))
        counted = [r for r in runs if r.input_tokens is not None]
        cached = [r for r in counted if r.cached_tokens is not None]
        cached_input = sum(r.input_tokens or 0 for r in cached)
        summaries.append(
            VariantSummary(
                variant=variant,
                runs=len(runs),
                passed=passed,
                completed=sum(r.completed for r in runs),
                pass_low=low,
                pass_high=high,
                mean_steps=sum(r.steps for r in runs) / len(runs),
                mean_seconds=sum(r.duration_seconds for r in runs) / len(runs),
                mean_input_tokens=_mean([r.input_tokens or 0 for r in counted]),
                mean_output_tokens=_mean([r.output_tokens or 0 for r in counted]),
                cache_ratio=(
                    sum(r.cached_tokens or 0 for r in cached) / cached_input
                    if cached_input
                    else None
                ),
                tool_calls=sum(r.tool_calls for r in runs),
                tool_errors=sum(r.tool_errors for r in runs),
                interventions=sum(r.interventions for r in runs),
                reread_ratio=(
                    sum(r.reread_lines for r in runs) / read
                    if (read := sum(r.lines_read for r in runs))
                    else None
                ),
                asked=sum(r.questions > 0 for r in runs),
                mean_cost_usd=_mean([r.cost_usd for r in runs if r.cost_usd is not None]),
                cost_by_model=_sum_costs(runs),
                fingerprint=fp,
            )
        )
    return summaries


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _sum_costs(runs: Sequence[TaskResult]) -> dict[str, float]:
    total: dict[str, float] = {}
    for run in runs:
        for model, cost in run.model_costs.items():
            total[model] = total.get(model, 0.0) + cost
    return total


# Files that change how pytest (or the interpreter) runs: restored to the original or removed
# before grading, so agent-written ones cannot decide the result.
_CONFIG_NAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "sitecustomize.py",
        "usercustomize.py",
    }
)
_SKIPPED_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__"})


def _drop_outward_links(work: Path) -> None:
    """Removes the links leading out of `work` (folder links also in skipped folders), never
    their targets: restoring configs and copying tests would otherwise write files outside."""
    for folder, dirs, _ in links.walk(work):
        for name in dirs:
            path = folder / name
            if links.is_link(path) and links.outside(path, work):
                links.remove_link(path)


def _clear(path: Path) -> None:
    """Makes `path` free: a link goes without its target, a folder with its content."""
    found = links.kind(path)
    if found in ("symlink", "junction"):
        links.remove_link(path)
    elif found == "folder":
        shutil.rmtree(path)
    elif found != "missing":
        path.unlink()


def _place(source: Path, target: Path) -> None:
    """Copies one file; the old entry is removed first, since writing into a hard or symbolic
    link would change a file somewhere else."""
    _clear(target)
    shutil.copy2(source, target)


def _real_folder(work: Path, relative: Path) -> Path:
    """`work / relative` as plain folders all the way: links and files in the way are removed."""
    folder = work
    for part in relative.parts:
        folder = folder / part
        if links.kind(folder) != "folder":
            _clear(folder)
            folder.mkdir()
    return folder


def _config_files(root: Path) -> Iterator[Path]:
    """Relative paths of the config files under `root`, outside skipped and linked folders."""
    for folder, dirs, files in links.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIPPED_DIRS]
        for name in files:
            if name in _CONFIG_NAMES:
                yield (folder / name).relative_to(root)


def _restore_config(work: Path, original: Path | None) -> None:
    for relative in list(_config_files(work)):
        _clear(work / relative)
    if original is None:
        return
    for relative in _config_files(original):  # also brings back one the agent deleted
        if (original / relative).is_file():
            _real_folder(work, relative.parent)
            _place(original / relative, work / relative)


def _copy_tests(tests_dir: Path, work: Path, inside: Path = Path()) -> None:
    folder = _real_folder(work, inside)
    for entry in sorted((tests_dir / inside).iterdir()):
        if entry.name == "__pycache__":
            continue
        if entry.is_dir():
            _copy_tests(tests_dir, work, inside / entry.name)
        else:
            _place(entry, folder / entry.name)


def _hidden_test_paths(tests_dir: Path) -> list[str]:
    return sorted(
        p.name
        for p in tests_dir.iterdir()
        if p.name != "__pycache__"
        and (p.is_dir() or (p.suffix == ".py" and p.name != "conftest.py"))
    )


def _grading_ini(out: Path, work: Path, original: Path | None) -> Path:
    """The pytest config the hidden tests run with: written by the harness outside the work
    folder (the task's own `pytest.ini`, when it has one, is the base), importing from `work`."""
    parser = configparser.ConfigParser(interpolation=None)
    if original is not None and (original / "pytest.ini").is_file():
        try:
            parser.read(original / "pytest.ini", encoding="utf-8")
        except configparser.Error:
            parser = configparser.ConfigParser(interpolation=None)
    if not parser.has_section("pytest"):
        parser.add_section("pytest")
    kept = parser.get("pytest", "pythonpath", fallback="").split()
    parser.set("pytest", "xfail_strict", "true")  # an unexpected pass is a failure
    # pytest splits this with shlex: backslashes and spaces must survive it.
    paths = [work, *(work / k for k in kept)]
    parser.set("pytest", "pythonpath", " ".join(shlex.quote(p.as_posix()) for p in paths))
    ini = out / "pytest.ini"
    with ini.open("w", encoding="utf-8") as f:
        parser.write(f)
    return ini


def _junit_counts(path: Path) -> tuple[int, int]:
    """(tests that ran, bad outcomes) from a junit file; (0, 1) when it is missing or broken.
    Hidden tests are not expected to skip or xfail, so a skipped test counts as bad."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return 0, 1
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    skipped = sum(int(x.get("skipped", 0)) for x in suites)
    ran = sum(int(x.get("tests", 0)) for x in suites) - skipped
    bad = skipped + sum(int(x.get("failures", 0)) + int(x.get("errors", 0)) for x in suites)
    return ran, bad


def _grade(work: Path, tests_dir: Path, original: Path | None = None) -> tuple[bool, str]:
    """Runs the hidden tests in `work`. The verdict is the junit file (outside `work`, random
    path), not the exit code: tests must have run and none failed. Config comes from the
    harness (`-c`, `--rootdir`, `--confcutdir`), `-P` keeps `work` off the interpreter's path so
    it cannot shadow pytest. Open: agent code that the tests import can still patch pytest
    inside the test process."""
    if not tests_dir.is_dir():
        return False, f"{tests_dir}: tests/ klasörü yok."
    try:
        _drop_outward_links(work)
        _restore_config(work, original)
        _copy_tests(tests_dir, work)
    except OSError as error:  # a file that cannot be replaced safely: not a pass
        return False, str(error)
    drop = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "PYTHONSTARTUP")
    env = {k: v for k, v in command_environment().items() if k not in drop}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    with tempfile.TemporaryDirectory(prefix="openhood-grade-") as raw_out:
        out = Path(raw_out)
        env["PYTHONPYCACHEPREFIX"] = str(out / "pycache")
        report = out / f"junit-{secrets.token_hex(8)}.xml"
        ini = _grading_ini(out, work, original)
        command = [
            sys.executable,
            "-P",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-c",
            str(ini),
            "--rootdir",
            str(work),
            "--confcutdir",
            str(work),
            f"--junitxml={report}",
        ]
        try:
            result = subprocess.run(
                [*command, *_hidden_test_paths(tests_dir)],
                cwd=work,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return False, "Gizli testler 120 saniyede bitmedi."
        ran, bad = _junit_counts(report)
    detail = (result.stdout + result.stderr)[-2000:]
    return result.returncode == 0 and ran > 0 and bad == 0, detail
