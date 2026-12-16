"""The project's folder tree and its git history, read-only (pure).

The tree is read one folder at a time, when the user opens it, so a big project does not have to
be walked before the page shows. Folders that only hold generated or vendored files are skipped.
The git history is `git log`: what happened, not a way to change it (there is no restore here).
"""

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openhood.cli.desktop.overview import GIT_TIMEOUT_SECONDS
from openhood.cli.desktop.tasks import when_text
from openhood.tools.base import credential_files

SKIP_DIRS = frozenset(
    {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
    | {".ruff_cache", "dist", "build", ".idea", ".vscode"}
)
MAX_ENTRIES = 300  # entries listed for one folder; the rest is counted, not drawn
LOG_LIMIT = 40
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SEP = "\x1f"


_SECRET_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".docker"})
_SECRET_NAMES = frozenset({".env", ".netrc", ".npmrc", ".pypirc", "auth.json", "chatgpt.json"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_SECRET_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".env.")


def is_secret(path: Path) -> bool:
    """Files the preview never shows: keys, tokens and environment files (the file tools refuse
    the same kind of file)."""
    name = path.name.casefold()
    return (
        path.resolve() in credential_files()
        or any(part.casefold() in _SECRET_DIRS for part in path.parts)
        or name in _SECRET_NAMES
        or name.endswith(_SECRET_SUFFIXES)
        or name.startswith(_SECRET_PREFIXES)
    ) and not name.endswith((".pub", ".example", ".sample", ".template"))


def too_broad(folder: Path) -> bool:
    """The file system root and the home folder are no project: everything under them would be
    read, checkpointed and listed."""
    resolved = folder.resolve()
    return resolved == resolved.parent or resolved == Path.home().resolve()


@dataclass(frozen=True)
class Entry:
    name: str
    path: Path
    is_dir: bool


@dataclass(frozen=True)
class Listing:
    entries: list[Entry]
    hidden: int = 0  # entries beyond MAX_ENTRIES


@dataclass(frozen=True)
class Commit:
    short: str
    subject: str
    author: str
    when: str  # the hour for today, else the date (same look as the task list)


def list_dir(folder: Path) -> Listing:
    """Folders first, then files, each in name order. A folder that cannot be read is empty."""
    try:
        with os.scandir(folder) as scan:
            raw = [e for e in scan if not (e.is_dir(follow_symlinks=False) and e.name in SKIP_DIRS)]
    except OSError:
        return Listing([])
    entries = sorted(
        (Entry(e.name, Path(e.path), e.is_dir(follow_symlinks=False)) for e in raw),
        key=lambda e: (not e.is_dir, e.name.casefold()),
    )
    return Listing(entries[:MAX_ENTRIES], max(0, len(entries) - MAX_ENTRIES))


def read_log(root: Path, limit: int = LOG_LIMIT) -> list[Commit] | None:
    """The latest commits of the current branch; None when this is no git repository (an empty
    repository gives an empty list)."""
    try:
        done = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                f"-{limit}",
                f"--pretty=format:%h{_SEP}%s{_SEP}%an{_SEP}%ct",
            ],
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            creationflags=_NO_WINDOW,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        # "does not have any commits yet" is a repository with nothing in it, not "no repository"
        text = done.stderr.decode("utf-8", "replace")
        return [] if "does not have any commits" in text else None
    commits: list[Commit] = []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split(_SEP)
        if len(parts) == 4 and parts[3].isdigit():
            when = when_text(datetime.fromtimestamp(int(parts[3])))
            commits.append(Commit(parts[0], parts[1], parts[2], when))
    return commits
