"""What the start page and the workspace panel say about the project (pure).

Everything here is read from the project itself: `git` for the branch and the changed files, the
session logs for the history. Nothing is made up: a folder that is not a git repository has no
git information, and the page says so instead of showing a number.
"""

import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openhood.environments.git import git_environment, git_program, safe_git_args

GIT_TIMEOUT_SECONDS = 5
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash from the windowed app


@dataclass(frozen=True)
class GitInfo:
    branch: str  # "" when HEAD is detached
    changed: tuple[str, ...]  # every path with a change, staged, unstaged or new
    detached: bool = False

    @property
    def clean(self) -> bool:
        return not self.changed


@dataclass(frozen=True)
class ProjectOverview:
    """The numbers of the start page: what the logs and git say, read together off the UI thread."""

    git: GitInfo | None
    sessions: int
    last_work: datetime | None


def read_git(root: Path) -> GitInfo | None:
    """Branch and changed files of the project; None when it is no git repository, git is not
    installed, or git does not answer in time (the page then says there is no git information)."""
    try:
        done = subprocess.run(
            [
                git_program(),
                *safe_git_args(root),
                "-C",
                str(root),
                "status",
                "--porcelain=v1",
                "--branch",
                "-z",
            ],
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            creationflags=_NO_WINDOW,
            env=git_environment(),  # reading must not touch the index
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return parse_status(done.stdout.decode("utf-8", "replace"))


def parse_status(text: str) -> GitInfo:
    """`git status --porcelain=v1 --branch -z` output: a `## ...` header, then `XY path` entries
    separated by NUL (a rename carries the old path as one more entry)."""
    entries = [e for e in text.split("\0") if e]
    header = entries[0][3:] if entries and entries[0].startswith("## ") else ""
    branch, detached = _branch(header)
    changed: list[str] = []
    skip_next = False
    for entry in entries[1:]:
        if skip_next:  # the old name of a rename or a copy
            skip_next = False
            continue
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            skip_next = True
        changed.append(path)
    return GitInfo(branch, tuple(changed), detached)


def _branch(header: str) -> tuple[str, bool]:
    if header.startswith("HEAD (no branch)"):
        return "", True
    if header.startswith("No commits yet on "):
        return header.removeprefix("No commits yet on ").strip(), False
    if header.startswith("Initial commit on "):
        return header.removeprefix("Initial commit on ").strip(), False
    return header.split("...")[0].split(" ")[0], False


def project_overview(root: Path, updated: list[datetime]) -> ProjectOverview:
    """`updated`: the last update time of each saved session of the project."""
    return ProjectOverview(read_git(root), len(updated), max(updated, default=None))
