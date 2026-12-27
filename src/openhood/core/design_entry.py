"""Modelless picking of a project's entry file, reading plan and README age (design_guide S0)."""

from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openhood.core import secure_fs
from openhood.environments import links
from openhood.environments.git import git_environment, git_program, safe_git_args

SKIP_DIRS = frozenset(
    {"node_modules", "venv", "env", "dist", "build", "target", "site-packages", "wt", "worktrees"}
)
ENTRY_NAMES = frozenset({"main.py", "app.py", "wsgi.py", "asgi.py", "manage.py", "__main__.py"})
WEB_APP = re.compile(
    r"\b(?:FastAPI|Flask|Quart|Starlette|Sanic)\(|\bcreate_app\b|execute_from_command_line"
)
HELPER_DIRS = frozenset({"scripts", "tools", "tests", "test", "examples", "demo", "bench"})
SOURCE_DIRS = frozenset({"src", "lib", "app"})
ENTRY_KIND_POINTS = {
    "web-app": 100, "spring-boot": 100, "script": 90, "package-main": 85, "main": 60,
}  # fmt: skip
MAX_SCAN_DEPTH = 5
MARKERS = ("pyproject.toml", "package.json")
MANIFESTS = (*MARKERS, "requirements.txt", "pom.xml", "build.gradle", "Cargo.toml", "go.mod")


def _walk(root: Path, depth: int) -> list[Path]:
    """Directories up to `depth` levels down, shallow first, noisy ones skipped."""
    out: list[Path] = []
    level = [root]
    for _ in range(depth):
        nxt: list[Path] = []
        for folder in level:
            try:
                children = sorted(p for p in folder.iterdir() if links.kind(p) == "folder")
            except OSError:
                continue
            for child in children:
                name = child.name
                if name.startswith((".", "_")) or name in SKIP_DIRS or name.endswith(".egg-info"):
                    continue
                nxt.append(child)
        out += nxt
        level = nxt
    return out


def _head(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(65536)
    except OSError:
        return ""


def _script_targets(root: Path) -> set[str]:
    """Files named by `[project.scripts]` of the root pyproject (`pkg.mod:func`)."""
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    scripts = data.get("project", {}).get("scripts", {})
    found: set[str] = set()
    for target in scripts.values() if isinstance(scripts, dict) else ():
        module = str(target).split(":")[0].strip().replace(".", "/")
        for base in ("src/", ""):
            for tail in (".py", "/__init__.py", "/__main__.py"):
                if (root / f"{base}{module}{tail}").is_file():
                    found.add(f"{base}{module}{tail}")
    return found


def _importers(facts: str) -> dict[str, int]:
    """Importer counts of the reading-order section, by dotted module name."""
    counts: dict[str, int] = {}
    tail = facts.split("## Okuma sırası")[-1]
    for match in re.finditer(r"^- ([\w.]+) \((\d+)\)", tail, re.M):
        counts[match.group(1)] = int(match.group(2))
    return counts


def helper_path(root: Path, rel: str) -> bool:
    """A file under a tools folder of a sub-project root (never a Python package of that name:
    `src/pkg/tools` is product code)."""
    parts = rel.split("/")[:-1]
    for index, part in enumerate(parts):
        if part not in HELPER_DIRS or (root.joinpath(*parts[: index + 1], "__init__.py")).is_file():
            continue
        parent = root.joinpath(*parts[:index])
        if index == 0 or any((parent / m).is_file() for m in MANIFESTS):
            return True
        if index == 1 and parts[0] not in SOURCE_DIRS:
            return True
    return False


def entry_candidates(root: Path, facts: str, structure: dict[str, Any] | None = None) -> list[Path]:
    """Entry file candidates, best first: web apps, package mains, script targets, guards. The
    structure analysis adds JS/TS (package.json main/bin, index/main/server files) and Java
    (main class, Spring Boot) entries."""
    scores: dict[str, int] = {}

    def bump(rel: str, points: int) -> None:
        scores[rel] = max(scores.get(rel, 0), points)

    for rel in _script_targets(root):
        bump(rel, 90)
    for entry in (structure or {}).get("entry_points", []):
        rel, points = str(entry["file"]), ENTRY_KIND_POINTS.get(str(entry["kind"]), 30)
        if (root / rel).is_file():
            bump(rel, points)
    for match in re.finditer(r"^- \S+ → ([\w.]+):\w+", facts, re.M):
        module = match.group(1).replace(".", "/")
        for base in ("src/", ""):
            for tail in (".py", "/__init__.py"):
                if (root / f"{base}{module}{tail}").is_file():
                    bump(f"{base}{module}{tail}", 90)
    for folder in [root, *_walk(root, MAX_SCAN_DEPTH)]:
        for name in ENTRY_NAMES:
            path = folder / name
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if name == "__main__.py":
                bump(rel, 80)
            elif WEB_APP.search(_head(path)):
                bump(rel, 100)
            elif name != "app.py":
                bump(rel, 60)
    for match in re.finditer(r"^- __main__: (\S+)", facts, re.M):
        if (root / match.group(1)).is_file():
            bump(match.group(1), 20)
    counts = _importers(facts)

    def final(rel: str) -> int:
        parts = rel.split("/")
        score = scores[rel] - min(4 * (len(parts) - 1), 12)
        if helper_path(root, rel):
            score -= 40
        stem = ".".join(Path(rel).with_suffix("").parts)
        for name, count in counts.items():  # facts name modules relative to a package root
            if stem == name or stem.endswith("." + name):
                score += min(count, 100) // 5
        return score

    return [root / r for r in sorted(scores, key=lambda r: (-final(r), r))]


def project_documents(root: Path, limit: int) -> list[Path]:
    """README and manifest of sub-projects, when the root has none (monorepo), shallow first."""
    if any(root.glob("README*")) or any((root / m).is_file() for m in MARKERS):
        return []
    found: list[Path] = []
    for folder in _walk(root, 2):
        readmes = sorted(p for p in folder.glob("README*") if p.is_file())
        found += readmes[:1]
        found += [folder / m for m in MARKERS if (folder / m).is_file()]
        if len(found) >= limit:
            break
    return found[:limit]


# --- reading plan: the project cut into packages the model reads one by one ---------------------

MAX_PACKAGES = 8
MAX_START_FILES = 5  # named in the package prompt; the model may read more up to the read cap
MAX_READS = 10  # successful read_file calls per package
MIN_PACKAGE_LINES = 300
MIN_PACKAGE_FILES = 2
MIN_MODELS = 5  # fewer data models than this do not make a data-model package
STALE_DAYS = 90
OUTLINE_MIN_LINES = 300  # a file this long comes with an outline in the prompt


@dataclass(frozen=True)
class PackagePlan:
    id: str  # folder path, e.g. "server/app/services"
    project: str
    lang: str
    files: int
    lines: int
    uses: tuple[str, ...]
    used_by: tuple[str, ...]
    start_files: tuple[tuple[str, str], ...]  # (path, why) most central first
    endpoints: int = 0
    models: int = 0
    jobs: int = 0
    samples: str = ""  # a few endpoint paths, model names and jobs, for the prompt
    outlines: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (file, definitions with line numbers)
    reading_lines: int = 0  # lines the start files add up to (about 220 each at most)

    @property
    def label(self) -> str:
        """A short name for the user: the last two folders."""
        return "/".join(self.id.split("/")[-2:])


@dataclass(frozen=True)
class Plan:
    packages: tuple[PackagePlan, ...]
    files: int  # source files analysed (tests and tool folders left out)
    skipped: int = 0  # packages beyond the cap
    facts: dict[str, Any] = field(default_factory=lambda: {})  # the structure analysis


def package_score(pkg: dict[str, Any]) -> float:
    """What a package is worth reading: its size (sqrt of lines), more when it carries the
    product (endpoints, models, jobs, an entry, screens). A pure helper (nobody it depends on,
    everybody depends on it: instability Ce/(Ca+Ce) near 0) is worth less."""
    score = float(pkg["lines"]) ** 0.5
    boost = 1.0
    boost += 0.5 if int(pkg["endpoints"]) else 0
    boost += 0.4 if int(pkg["models"]) else 0
    boost += 0.4 if int(pkg.get("entries", 0)) else 0
    boost += 0.3 if int(pkg["jobs"]) else 0
    boost += 0.5 if pkg.get("screen") else 0
    ca, ce = int(pkg["fan_in"]), int(pkg.get("fan_out", 0))
    instability = ce / (ca + ce) if ca + ce else 0.5
    purity = 0.5 + 0.5 * min(instability * 2, 1.0)  # 0.5 for a pure helper, 1 from I >= 0.5
    if (
        int(pkg["endpoints"])
        or int(pkg["models"])
        or pkg.get("screen")
        or int(pkg.get("entries", 0))
    ):
        purity = max(purity, 0.9)  # a data or interface package is stable on purpose
    return score * boost * purity * (1 + min(ca, 400) ** 0.5 / 40)


def _roles(pkg: dict[str, Any]) -> list[str]:
    roles = ["domain"]  # any package can be the project's domain layer
    if int(pkg["endpoints"]):
        roles.append("api")
    if int(pkg["models"]) >= MIN_MODELS:
        roles.append("model")
    if pkg.get("screen"):
        roles.append("screen")
    if int(pkg.get("entries", 0)):
        roles.append("entry")
    return roles


def reading_plan(structure: dict[str, Any], limit: int = MAX_PACKAGES) -> Plan:
    """The packages worth reading, at most `limit`. Every sub-project first gets one package of
    each layer it has (API, data model, screens, domain), then the best scores fill up; tiny
    packages are left out unless nothing else is there."""
    everything = list(structure.get("packages", []))
    packages = [
        p
        for p in everything
        if int(p["lines"]) >= MIN_PACKAGE_LINES and int(p["files"]) >= MIN_PACKAGE_FILES
    ]
    if len(packages) < 3:  # a small project: the line floor would leave nothing to read
        packages = [p for p in everything if int(p["files"]) >= MIN_PACKAGE_FILES]
    packages = packages or everything
    ranked = sorted(packages, key=lambda p: (-package_score(p), str(p["id"])))
    chosen: list[dict[str, Any]] = []
    totals: dict[str, int] = {}
    for pkg in ranked:
        totals[str(pkg["project"])] = totals.get(str(pkg["project"]), 0) + int(pkg["lines"])
    for role in ("api", "screen", "model", "entry", "domain"):  # layer by layer, then project
        for project in sorted(totals, key=lambda k: -totals[k]):
            best = next(
                (
                    p
                    for p in ranked
                    if str(p["project"]) == project and p not in chosen and role in _roles(p)
                ),
                None,
            )
            if best is not None and len(chosen) < limit:
                chosen.append(best)
    for pkg in ranked:
        if len(chosen) >= limit:
            break
        if pkg not in chosen:
            chosen.append(pkg)
    chosen = sorted(chosen, key=lambda p: (-package_score(p), str(p["id"])))
    plans = tuple(_plan_of(p) for p in chosen)
    return Plan(
        plans, int(structure.get("files", 0)), max(len(packages) - len(plans), 0), structure
    )


def _plan_of(p: dict[str, Any]) -> PackagePlan:
    reps = list(p["representatives"][:MAX_START_FILES])
    samples = [
        f"{int(p['endpoints'])} endpoints (e.g. {', '.join(p.get('endpoint_paths', [])[:5])})"
        if int(p["endpoints"])
        else "",
        f"{int(p['models'])} data models (e.g. {', '.join(p.get('model_names', [])[:6])})"
        if int(p["models"])
        else "",
        f"{int(p['jobs'])} background jobs ({', '.join(p.get('job_names', [])[:4])})"
        if int(p["jobs"])
        else "",
    ]
    return PackagePlan(
        id=str(p["id"]),
        project=str(p["project"]),
        lang=str(p["lang"]),
        files=int(p["files"]),
        lines=int(p["lines"]),
        uses=tuple(p["uses"]),
        used_by=tuple(p["used_by"]),
        start_files=tuple((str(r["file"]), str(r["why"])) for r in reps),
        endpoints=int(p["endpoints"]),
        models=int(p["models"]),
        jobs=int(p["jobs"]),
        samples="; ".join(s for s in samples if s) or "none found",
        reading_lines=sum(min(int(r["lines"]), 220) for r in reps),
        outlines=tuple(
            (str(r["file"]), tuple(r["outline"]))
            for r in reps
            if r.get("outline") and int(r["lines"]) >= OUTLINE_MIN_LINES
        ),
    )


def structure_digest(structure: dict[str, Any], limit: int = 12) -> str:
    """Endpoints, models, jobs, entries and dependencies in a few lines, for the card prompt."""
    lines: list[str] = []
    counts = structure.get("counts", {})
    entries = [f"{e['file']} ({e['kind']})" for e in structure.get("entry_points", [])[:limit]]
    lines.append("Entry points: " + (", ".join(entries) or "none found"))
    top = [
        (str(e["file"]), int(e["count"])) for e in structure.get("top_endpoint_files", [])[:limit]
    ]
    lines.append(
        f"API endpoints: {counts.get('api_endpoints', 0)}"
        + (" (most in: " + ", ".join(f"{f} {n}" for f, n in top) + ")" if top else "")
    )
    models = [f"{m['name']} ({m['kind']})" for m in structure.get("data_models", [])[: limit * 2]]
    lines.append(
        f"Data models: {counts.get('data_models', 0)}"
        + (": " + ", ".join(models) if models else "")
    )
    jobs = [f"{j['name']} ({j['kind']})" for j in structure.get("background_jobs", [])[:limit]]
    lines.append(
        f"Background jobs: {counts.get('background_jobs', 0)}"
        + (": " + ", ".join(jobs) if jobs else "")
    )
    for project in structure.get("projects", []):
        deps = ", ".join(project.get("dependencies", [])[:15])
        lines.append(f"Dependencies of {project['path']}: {deps or 'none listed'}")
    return "\n".join(lines)


def package_facts(pkg: PackagePlan) -> str:
    """What the analysis knows about one package (counts are exact, not from a cut list)."""
    return pkg.samples


# --- how old the README is against the code ------------------------------------------------------


def _git_time(root: Path, *spec: str) -> int | None:
    try:
        done = subprocess.run(
            [git_program(), *safe_git_args(root), "log", "-1", "--format=%ct", "--", *spec],
            cwd=root,
            env=git_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = done.stdout.decode("utf-8", "replace").strip()
    return int(text) if done.returncode == 0 and text.isdigit() else None


def readme_age(root: Path, folders: tuple[str, ...] = ()) -> int | None:
    """Days the newest code change is ahead of a README's last change (git). The root README is
    compared with all code; in a monorepo each sub-project's README with its own subtree. The
    largest gap wins; None when there is no README, no git history, or no README is behind."""
    gaps: list[int] = []
    for folder in ("", *folders):
        base = root / folder if folder else root
        readmes = sorted(p for p in base.glob("README*") if p.is_file())
        if not readmes:
            continue
        rel = readmes[0].relative_to(root).as_posix()
        doc = _git_time(root, rel)
        code = _git_time(root, folder or ".", ":(exclude)*.md", ":(exclude)docs")
        if doc is not None and code is not None and code > doc:
            gaps.append((code - doc) // 86400)
    return max(gaps) if gaps else None


def readme_is_stale(days: int | None) -> bool:
    return days is not None and days >= STALE_DAYS


# --- what the harness hands a reading job: the start files, large ones skimmed ------------------

SKIM_FULL_LINES = 220  # up to this a file is given whole
SKIM_HEAD = 30
SKIM_WINDOWS = 8
SKIM_WINDOW_LINES = 12
SKIM_FILE_CHARS = 6_000


def _def_lines(outline: tuple[str, ...], total: int) -> list[int]:
    found = [int(m.group(1)) for item in outline if (m := re.match(r"L(\d+)\b", item))]
    return found or list(range(SKIM_HEAD, total, max(total // SKIM_WINDOWS, 1)))


def skim(root: Path, rel: str, outline: tuple[str, ...] = ()) -> tuple[str, int]:
    """(numbered text, line count) of a start file: whole when short, else the head and a few
    windows at its definitions, so one call sees the shape of a 4000-line file. The path is
    checked and read through one dir_fd walk (no symlink component, no second path open)."""
    if not rel or Path(rel).is_absolute():
        return "", 0
    text = secure_fs.read_text(root, rel)
    if text is None:
        return "", 0
    lines = text.split("\n")
    total = len(lines)
    if total <= SKIM_FULL_LINES:
        keep = list(range(total))
    else:
        picks = _def_lines(outline, total)
        step = max(len(picks) // SKIM_WINDOWS, 1)
        keep = set(range(min(SKIM_HEAD, total)))
        for number in picks[::step][:SKIM_WINDOWS]:
            keep.update(range(max(number - 1, 0), min(number - 1 + SKIM_WINDOW_LINES, total)))
        keep = sorted(keep)
    out: list[str] = []
    last = -1
    size = 0
    for index in keep:
        if index != last + 1 and out:
            out.append("   ...")
        row = f"{index + 1:>5}  {lines[index][:200]}"
        size += len(row) + 1
        if size > SKIM_FILE_CHARS:
            out.append("   ... (cut)")
            break
        out.append(row)
        last = index
    return "\n".join(out), total
