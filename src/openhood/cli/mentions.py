"""`@` file mentions: project file listing and matching (pure; no widgets)."""

import re
import subprocess
from pathlib import Path

from openhood.environments import links
from openhood.environments.git import git_environment, git_program, safe_git_args

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    "dist",
    "build",
}
FILE_LIMIT = 20000
MENTION = re.compile(r"(?:^|\s)@(\S*)$")


def project_files(root: Path, limit: int = FILE_LIMIT) -> list[str]:
    """Relative POSIX paths: git's view (tracked + untracked, ignores honored) or a walk; files
    behind a folder link are left out (Git for Windows walks into junctions)."""
    try:
        done = subprocess.run(
            [
                git_program(),
                *safe_git_args(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            cwd=root,
            env=git_environment(),
            capture_output=True,
            timeout=5,
            check=True,
        )
        names = [n for n in done.stdout.decode("utf-8", "replace").split("\0") if n]
        known: dict[str, links.Kind] = {}
        names = [n for n in names if links.obstacle(root, n.rpartition("/")[0], known) is None]
        if names:
            return sorted(names)[:limit]
    except (OSError, subprocess.SubprocessError):
        pass
    found: list[str] = []
    for folder, dirs, files in links.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        base = folder.relative_to(root)
        found.extend((base / name).as_posix() for name in files)
        if len(found) >= limit:
            break
    return found[:limit]


def mention_at(before_cursor: str) -> tuple[int, str] | None:
    """The `@query` being typed at the end of the text before the cursor: (column, query)."""
    match = MENTION.search(before_cursor)
    if match is None:
        return None
    return match.start(1) - 1, match.group(1)


def _subsequence(query: str, text: str) -> bool:
    it = iter(text)
    return all(char in it for char in query)


def match_files(query: str, files: list[str], limit: int = 8) -> list[str]:
    """Best matches first: name prefix, path prefix, substring, then in-order letters."""
    wanted = query.casefold()
    if not wanted:
        return sorted(files, key=lambda f: (f.count("/"), f))[:limit]
    scored: list[tuple[int, int, str]] = []
    for path in files:
        low = path.casefold()
        name = low.rsplit("/", 1)[-1]
        if name.startswith(wanted):
            rank = 0
        elif low.startswith(wanted):
            rank = 1
        elif wanted in name:
            rank = 2
        elif wanted in low:
            rank = 3
        elif _subsequence(wanted, low):
            rank = 4
        else:
            continue
        scored.append((rank, len(path), path))
    scored.sort()
    return [path for _, _, path in scored[:limit]]
