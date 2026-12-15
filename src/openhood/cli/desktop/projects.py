"""The projects the desktop app has worked in (pure; no Qt).

The session logs do not record which folder they belong to (their folder name is a hash of the
path), so the list of projects is its own small file: `~/.openhood/projects.json`, written when a
project is opened. The list only remembers folders. Nothing in a project is touched by adding it
or removing it from here.
"""

import contextlib
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openhood.cli.desktop.overview import GitInfo
from openhood.core.config import OPENHOOD_HOME

PROJECTS_FILE = OPENHOOD_HOME / "projects.json"
MAX_PROJECTS = 50


@dataclass(frozen=True)
class Project:
    path: Path
    opened: datetime  # the last time it was opened here

    @property
    def name(self) -> str:
        return self.path.name or str(self.path)

    @property
    def exists(self) -> bool:
        return self.path.is_dir()


@dataclass(frozen=True)
class ProjectRow:
    """A project as the Projects page draws it: the list entry plus what is read about it."""

    project: Project
    active: bool
    open_sessions: int
    git: GitInfo | None


def _key(path: Path) -> str:
    """One spelling of a folder: Windows hands out the same folder as a short `BERNAS~1` path, a
    path with `..` or in another letter case, and those are still one project."""
    with contextlib.suppress(OSError):
        path = path.resolve()
    return os.path.normcase(str(path))


def same_folder(a: Path, b: Path) -> bool:
    return _key(a) == _key(b)


def load_projects(file: Path) -> list[Project]:
    """The saved list, the most recently opened first. A missing or broken file is an empty
    list: the app starts, and the next save writes a fresh one."""
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        found = [
            Project(Path(str(item["path"])), datetime.fromisoformat(str(item["opened"])))
            for item in raw
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return sorted(found, key=lambda p: p.opened, reverse=True)[:MAX_PROJECTS]


def save_projects(projects: list[Project], file: Path) -> None:
    """Temp file then rename, like the settings: a crash never leaves half a file."""
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    data = [{"path": str(p.path), "opened": p.opened.isoformat()} for p in projects]
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, file)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def remember(projects: list[Project], root: Path, now: datetime) -> list[Project]:
    """`root` is now the most recently opened project (added when it is new)."""
    others = [p for p in projects if not same_folder(p.path, root)]
    return [Project(root, now), *others][:MAX_PROJECTS]


def forget(projects: list[Project], root: Path) -> list[Project]:
    return [p for p in projects if not same_folder(p.path, root)]
