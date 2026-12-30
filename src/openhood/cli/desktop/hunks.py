"""The changed places of one file, and putting some of them back.

A place is what the review draws as one block: the changed lines and a little text around them. Its
key is made of the old line numbers and the changed text, so it stays the same while other places
of the file are put back, and becomes another one when its own text changes.

Putting a place back writes the file: the old lines return, everything else stays byte for byte.
Nothing is written when the file on disk is not the one the review showed.
"""

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from openhood.cli import copy
from openhood.cli.diff_view import Opcode
from openhood.core.checkpoints import FileChange
from openhood.tools.base import write_text_atomic

BROKEN = "\ufffd"  # stands where a byte was not UTF-8: that text cannot be written back


class CannotPutBack(Exception):
    """Why nothing was written, in the user's words."""


@dataclass(frozen=True)
class Hunk:
    key: str
    rows: int  # lines it takes in the diff
    spans: tuple[tuple[int, int, int, int], ...]  # changed lines: old from, to, new from, to


def raw_lines(text: str) -> list[str]:
    """The lines with their endings; the same count as `split_lines`."""
    parts = text.split("\n")
    last = parts.pop()
    return [f"{part}\n" for part in parts] + ([last] if last else [])


def find_hunks(change: FileChange, groups: list[list[Opcode]]) -> tuple[Hunk, ...]:
    """One per block of the diff; none when the file can only be decided as a whole."""
    old, new = change.old or "", change.new or ""
    if change.status not in {"A", "M", "D"} or BROKEN in old or BROKEN in new:
        return ()
    after = raw_lines(new)
    found: list[Hunk] = []
    for group in groups:
        spans = tuple((i1, i2, j1, j2) for tag, i1, i2, j1, j2 in group if tag != "equal")
        seen = [change.status, *(repr((i1, i2, after[j1:j2])) for i1, i2, j1, j2 in spans)]
        key = hashlib.sha256("\n".join(seen).encode()).hexdigest()[:16]
        rows = sum(
            j2 - j1 if tag == "equal" else (i2 - i1) + (j2 - j1) for tag, i1, i2, j1, j2 in group
        )
        found.append(Hunk(key, rows, spans))
    return tuple(found)


def _ending(lines: list[str]) -> str | None:
    """The line ending every line has; None when they differ or there is none."""
    ends = {"\r\n" if line.endswith("\r\n") else "\n" for line in lines if line.endswith("\n")}
    return ends.pop() if len(ends) == 1 else None


def without(change: FileChange, hunks: Collection[Hunk]) -> str:
    """The new text with these places as they were before."""
    before, after = raw_lines(change.old or ""), raw_lines(change.new or "")
    was, now = _ending(before), _ending(after)
    # the whole file may have got other line endings: the old lines then take the file's own
    convert = was is not None and now is not None and was != now
    result: list[str] = []
    done = 0
    for i1, i2, j1, j2 in sorted((s for h in hunks for s in h.spans), key=lambda s: s[2]):
        back = before[i1:i2]
        if convert:
            back = [line.removesuffix("\n").removesuffix("\r") + str(now) for line in back]
        result += [*after[done:j1], *back]
        done = j2
    result += after[done:]
    # a last line without an ending is not the last one any more
    end = now or was or "\n"
    result[:-1] = [line if line.endswith("\n") else line + end for line in result[:-1]]
    return "".join(result)


def is_as_shown(root: Path, change: FileChange) -> bool:
    """False when the file changed after the review read it."""
    target = root / change.path
    if target.is_symlink():
        return True  # the text shown is the link's target; the checkpoints handle links
    try:
        return target.read_bytes().decode("utf-8", "replace") == change.new
    except FileNotFoundError:
        return change.status == "D"


def put_back(root: Path, change: FileChange, hunks: Collection[Hunk]) -> None:
    """Writes the file without these changes. Raises CannotPutBack or OSError, and then the file
    is as it was."""
    target = root / change.path
    if target.resolve() != root.resolve() / change.path:  # a link on the way: it may lead out
        raise CannotPutBack(copy.DESKTOP_REJECT_LINKED)
    if not is_as_shown(root, change):
        raise CannotPutBack(copy.DESKTOP_REJECT_STALE)
    write_text_atomic(target, without(change, hunks))
