"""What the agent changed in one session, and what the user decided about it (pure).

The list comes from the session's checkpoints (`core/checkpoints.py`): the folder as it was before
the session's first task against the folder now, so a change made by a shell command shows up as
well as one made by an edit tool. Keeping a change only marks it (the file is already on disk);
rejecting puts that one file back as it was, and no other file is touched. A kept change waits for
a decision again if the file changes afterwards. Python's own cache files are left out: running a
test writes them, nobody reviews them.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import PurePosixPath

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.diff_view import DiffLine, diff_lines, diff_stat
from openhood.core.checkpoints import (
    Checkpoints,
    CheckpointUnavailable,
    ExistedBefore,
    FileChange,
)

MAX_HISTORY = 50  # decisions kept for the list of recent reviews
MAX_ROWS = 2000  # a longer diff is cut; the file itself is untouched
MAX_DIFF_LINES = 20_000  # above this (old + new) no line diff is computed
# SequenceMatcher without autojunk is superquadratic on repeated lines; the budget bounds
# len(old) * len(new) of the part that differs (an equal head and tail cost nothing).
MAX_DIFF_CELLS = 100_000


def worth_review(change: FileChange) -> bool:
    """False for the bytecode Python writes beside a module (`__pycache__/x.pyc`)."""
    path = PurePosixPath(change.path)
    return path.parent.name != "__pycache__" or path.suffix != ".pyc"


@dataclass(frozen=True)
class Analysis:
    rows: list[DiffLine]  # at most MAX_ROWS; empty when the text is not shown
    stat: tuple[int, int]  # lines added and removed
    cut: int  # rows left out of `rows`
    too_long: bool  # no diff computed (the stat is then a count of differing lines)


@lru_cache(maxsize=32)
def analyse(change: FileChange) -> Analysis:
    """The diff and its numbers, computed once per file content."""
    if change.note:
        return Analysis([], (0, 0), 0, False)
    old, new = (change.old or "").splitlines(), (change.new or "").splitlines()
    if len(old) + len(new) > MAX_DIFF_LINES or _differing_cells(old, new) > MAX_DIFF_CELLS:
        added = sum((Counter(new) - Counter(old)).values())
        removed = sum((Counter(old) - Counter(new)).values())
        return Analysis([], (added, removed), 0, True)
    rows = diff_lines(change.old or "", change.new or "")
    return Analysis(rows[:MAX_ROWS], diff_stat(rows), max(0, len(rows) - MAX_ROWS), False)


def _differing_cells(old: list[str], new: list[str]) -> int:
    """len(old) * len(new) once the equal first and last lines are set aside."""
    head = 0
    for a, b in zip(old, new, strict=False):
        if a != b:
            break
        head += 1
    tail = 0
    for a, b in zip(reversed(old[head:]), reversed(new[head:]), strict=False):
        if a != b:
            break
        tail += 1
    return (len(old) - head - tail) * (len(new) - head - tail)


def diff_of(change: FileChange) -> list[DiffLine]:
    """The lines to show for a change; empty when its text is not shown (binary, too large)."""
    return analyse(change).rows


def stat_of(change: FileChange) -> tuple[int, int]:
    return analyse(change).stat


@dataclass(frozen=True)
class Decision:
    """What the user decided about one change: kept it (`accepted`) or put the file back."""

    path: str
    verdict: str  # accepted | rejected
    when: datetime


@dataclass
class Review:
    items: list[FileChange] = field(default_factory=lambda: [])  # those without a decision
    kept: list[FileChange] = field(default_factory=lambda: [])
    history: list[Decision] = field(default_factory=lambda: [])  # the newest first
    message: str = ""  # why there is no list (checkpoints off, a git error); "" when there is one
    _accepted: dict[str, str] = field(default_factory=lambda: {}, repr=False)
    _source: Checkpoints | None = field(default=None, repr=False)

    @staticmethod
    def _key(change: FileChange) -> str:
        return change.new_id or "deleted"

    async def refresh(self, session: ChatSession) -> None:
        """Reads the changes again (in a thread: a snapshot of a big folder takes a while)."""
        points = session.checkpoints
        if points is not self._source:  # a new or resumed session: earlier decisions are void
            self._accepted.clear()
            self.history.clear()
            self._source = points
        if points is None:
            self.items, self.kept, self.message = [], [], copy.DESKTOP_REVIEW_OFF
            return
        try:
            found = [c for c in await asyncio.to_thread(points.changes) if worth_review(c)]
        except CheckpointUnavailable as exc:
            self.items, self.kept = [], []
            self.message = copy.desktop_review_broken(str(exc))
            return
        self.message = ""
        await asyncio.to_thread(lambda: [analyse(c) for c in found])  # warm before assigning
        self.items = [c for c in found if self._accepted.get(c.path) != self._key(c)]
        self.kept = [c for c in found if self._accepted.get(c.path) == self._key(c)]

    def accept(self, path: str) -> None:
        change = next((c for c in self.items if c.path == path), None)
        if change is not None:
            self._accepted[path] = self._key(change)
            self.items.remove(change)
            self.kept.append(change)
            self._decided(path, "accepted")

    def undecide(self, path: str) -> None:
        """Takes a "keep" back: the change waits for a decision again."""
        change = next((c for c in self.kept if c.path == path), None)
        if change is not None:
            self._accepted.pop(path, None)
            self.kept.remove(change)
            self.items.append(change)

    def accept_all(self) -> None:
        for change in list(self.items):
            self.accept(change.path)

    async def reject(self, session: ChatSession, path: str) -> str | None:
        """Puts the file back as it was before the session; the error text, or None on success."""
        points = session.checkpoints
        if points is None or self.get(path) is None:
            return copy.desktop_reject_failed(path)
        try:
            await asyncio.to_thread(points.revert, path)
        except ExistedBefore:
            return copy.desktop_reject_existed(path)
        except (CheckpointUnavailable, ValueError, OSError) as exc:
            return copy.desktop_reject_failed(str(exc))
        self.items = [c for c in self.items if c.path != path]
        self.kept = [c for c in self.kept if c.path != path]
        self._accepted.pop(path, None)
        self._decided(path, "rejected")
        return None

    def _decided(self, path: str, verdict: str) -> None:
        self.history.insert(0, Decision(path, verdict, datetime.now()))
        del self.history[MAX_HISTORY:]

    def get(self, path: str) -> FileChange | None:
        return next((c for c in self.all if c.path == path), None)

    @property
    def all(self) -> list[FileChange]:
        """Every change of the session, decided or not, by path."""
        return sorted([*self.items, *self.kept], key=lambda c: c.path)
