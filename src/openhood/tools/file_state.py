"""Which files the model has read, and what they looked like (mtime, size) when it did.

edit_file and write_file refuse a file that was never read in the session or that changed on
disk after the last read or write by a tool. One tracker is shared by every file tool built for
the same root.
"""

import os
import weakref
from pathlib import Path

from openhood.tools.base import ToolError

_trackers: "weakref.WeakValueDictionary[str, FileTracker]" = weakref.WeakValueDictionary()


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class FileTracker:
    def __init__(self) -> None:
        self._seen: dict[Path, tuple[int, int]] = {}

    @classmethod
    def for_root(cls, root: Path) -> "FileTracker":
        """The tracker shared by all tools built directly for one working directory."""
        key = str(root.resolve())
        tracker = _trackers.get(key)
        if tracker is None:
            tracker = _trackers[key] = cls()
        return tracker

    @classmethod
    def for_session(cls, root: Path) -> "FileTracker":
        """A fresh tracker for one tool registry (one chat session); never sees another session."""
        return cls()

    def record(self, path: Path) -> None:
        """The model now knows this file as it is on disk."""
        stamp = _stamp(path)
        if stamp is not None:
            self._seen[path] = stamp

    def _seen_stamp(self, path: Path) -> tuple[int, int] | None:
        return self._seen.get(path)

    def check_fresh(self, path: Path, shown: str, *, verb: str = "editing") -> None:
        seen = self._seen_stamp(path)
        if seen is None:
            raise ToolError(f"{shown}: read it with read_file before {verb} it.")
        if _stamp(path) != seen:
            raise ToolError(
                f"{shown}: changed on disk since you last read it; read it again before {verb} it."
            )
