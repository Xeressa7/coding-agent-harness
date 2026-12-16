"""Modelless picking of a project's entry file and sub-project documents (design_guide S0)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

SKIP_DIRS = frozenset(
    {"node_modules", "venv", "env", "dist", "build", "target", "site-packages", "wt", "worktrees"}
)
ENTRY_NAMES = frozenset({"main.py", "app.py", "wsgi.py", "asgi.py", "manage.py", "__main__.py"})
WEB_APP = re.compile(
    r"\b(?:FastAPI|Flask|Quart|Starlette|Sanic)\(|\bcreate_app\b|execute_from_command_line"
)
HELPER_DIRS = frozenset({"scripts", "tools", "tests", "test", "examples", "demo", "bench"})
MAX_SCAN_DEPTH = 5
MARKERS = ("pyproject.toml", "package.json")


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


def entry_candidates(root: Path, facts: str) -> list[Path]:
    """Entry file candidates, best first: web apps, package mains, script targets, guards."""
    scores: dict[str, int] = {}

    def bump(rel: str, points: int) -> None:
        scores[rel] = max(scores.get(rel, 0), points)

    for rel in _script_targets(root):
        bump(rel, 90)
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
        score = scores[rel] - 4 * (len(parts) - 1)
        if HELPER_DIRS & set(parts[:-1]):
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


MAX_GROUPS = 6


def module_paths(facts: str) -> list[str]:
    section = facts.split("## Modüller", 1)[-1].split("\n## ", 1)[0]
    return re.findall(r"^- (\S+?\.py) \(\d+\)", section, re.M)


def coverage_groups(facts: str) -> dict[str, int]:
    """Package folders a story card should have touched: folder -> module count.

    The largest folder is split while it holds most of the modules (a single-package monorepo
    would otherwise be one group); tiny folders are ignored."""
    paths = module_paths(facts)
    total = len(paths)
    if total < 20:
        return {}
    groups: dict[str, list[str]] = {"": paths}
    for _ in range(6):
        big = max(groups, key=lambda g: len(groups[g]))
        if len(groups[big]) <= total * 0.6 and big:
            break
        members = groups.pop(big)
        base = f"{big}/" if big else ""
        for path in members:
            rest = path[len(base) :]
            head = rest.split("/", 1)[0]
            key = f"{base}{head}" if "/" in rest else big or "."
            groups.setdefault(key, []).append(path)
    floor = max(3, total // 20)
    sized = {
        g: len(m)
        for g, m in groups.items()
        if len(m) >= floor and not HELPER_DIRS & set(g.split("/"))
    }
    top = sorted(sized, key=lambda g: (-sized[g], g))[:MAX_GROUPS]
    return {g: sized[g] for g in top}


def uncovered(groups: dict[str, int], read: set[str]) -> list[str]:
    """Group folders none of whose files was read."""
    return [g for g in groups if g != "." and not any(r.startswith(f"{g}/") for r in read)]
