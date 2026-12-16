"""Modelless picking of a project's entry file, reading plan and README age (design_guide S0)."""

from __future__ import annotations

import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openhood.environments.git import git_environment, safe_git_args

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
    "web-app": 100, "spring-boot": 100, "script": 90, "package-main": 85, "main": 60, "ui-root": 50,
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
                children = sorted(p for p in folder.iterdir() if p.is_dir())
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
MAX_READS = 10  # read_file calls per package
MIN_PACKAGE_FILES = 3
STALE_DAYS = 90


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


def _score(pkg: dict[str, Any]) -> float:
    return float(pkg["files"]) ** 0.5 * (1 + float(pkg["fan_in"]) ** 0.5 / 4)


def reading_plan(structure: dict[str, Any], limit: int = MAX_PACKAGES) -> Plan:
    """The most important packages (size and import centrality), every sub-project represented,
    at most `limit`; tool, test and tiny folders are left out unless nothing else is there."""
    packages = [p for p in structure.get("packages", []) if int(p["files"]) >= MIN_PACKAGE_FILES]
    packages = packages or list(structure.get("packages", []))
    ranked = sorted(packages, key=lambda p: (-_score(p), str(p["id"])))
    chosen: list[dict[str, Any]] = []
    for project in dict.fromkeys(str(p["project"]) for p in ranked):  # one per sub-project
        chosen.append(next(p for p in ranked if str(p["project"]) == project))
    for pkg in ranked:
        if len(chosen) >= limit:
            break
        if pkg not in chosen:
            chosen.append(pkg)
    chosen = sorted(chosen[:limit], key=lambda p: (-_score(p), str(p["id"])))
    plans = tuple(
        PackagePlan(
            id=str(p["id"]),
            project=str(p["project"]),
            lang=str(p["lang"]),
            files=int(p["files"]),
            lines=int(p["lines"]),
            uses=tuple(p["uses"]),
            used_by=tuple(p["used_by"]),
            start_files=tuple(
                (str(r["file"]), str(r["why"])) for r in p["representatives"][:MAX_START_FILES]
            ),
            endpoints=int(p["endpoints"]),
            models=int(p["models"]),
            jobs=int(p["jobs"]),
        )
        for p in chosen
    )
    return Plan(
        plans, int(structure.get("files", 0)), max(len(packages) - len(plans), 0), structure
    )


def structure_digest(structure: dict[str, Any], limit: int = 12) -> str:
    """Endpoints, models, jobs, entries and dependencies in a few lines, for the card prompt."""
    lines: list[str] = []
    counts = structure.get("counts", {})
    entries = [f"{e['file']} ({e['kind']})" for e in structure.get("entry_points", [])[:limit]]
    lines.append("Entry points: " + (", ".join(entries) or "none found"))
    by_file: dict[str, int] = {}
    for e in structure.get("api_endpoints", []):
        by_file[str(e["file"])] = by_file.get(str(e["file"]), 0) + 1
    top = sorted(by_file.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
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


def package_facts(pkg: PackagePlan, structure: dict[str, Any], limit: int = 8) -> str:
    """What the analysis knows about one package: its endpoints, models, jobs."""
    prefix = pkg.id + "/"
    nested = [
        str(p["id"]) for p in structure.get("packages", []) if str(p["id"]).startswith(prefix)
    ]

    def inside(item: dict[str, Any]) -> bool:
        path = str(item["file"])
        if not path.startswith(prefix):
            return False
        return not any(path.startswith(n + "/") for n in nested)  # a sub-package has its own

    found: list[str] = []
    for key, label in (
        ("api_endpoints", "endpoints"),
        ("data_models", "data models"),
        ("background_jobs", "jobs"),
    ):
        items = [i for i in structure.get(key, []) if inside(i)]
        if items:
            names = [str(i.get("path") or i.get("name")) for i in items[:limit]]
            found.append(f"{len(items)} {label}: {', '.join(names)}")
    return "; ".join(found) or "none found"


# --- how old the README is against the code ------------------------------------------------------


def _git_time(root: Path, *spec: str) -> int | None:
    try:
        done = subprocess.run(
            ["git", *safe_git_args(root), "log", "-1", "--format=%ct", "--", *spec],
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


def readme_age(root: Path) -> int | None:
    """Days the newest code change is ahead of the README's last change (git); None when there
    is no README, no git history, or the README is not behind."""
    readmes = sorted(p for p in root.glob("README*") if p.is_file())
    if not readmes:
        return None
    doc = _git_time(root, readmes[0].name)
    code = _git_time(root, ".", ":(exclude)*.md", ":(exclude)docs")
    if doc is None or code is None or code <= doc:
        return None
    return (code - doc) // 86400


def readme_is_stale(days: int | None) -> bool:
    return days is not None and days >= STALE_DAYS
