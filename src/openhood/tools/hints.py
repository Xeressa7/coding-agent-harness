"""Error hints that tell the model what went wrong and what to try next.

A missing path gets similar names and same-named files elsewhere; text that does not match gets
the nearest region of the file. The scan is bounded, so a hint never slows a big project down.
"""

import difflib
import os
import time
from pathlib import Path

from openhood.environments import links
from openhood.tools.base import split_lines
from openhood.tools.paths import skipped_dir

_SCAN_LIMIT = 20_000  # at most this many entries are looked at
_SHOWN = 3
_REGION_MAX_LINES = 5
_QUOTE_CHARS = 160
_ANCHOR_SECONDS = 1.0  # the nearest-line search of a failed edit gives up after this long
_ANCHOR_LINE_CHARS = 400  # longer lines are compared by their start


def missing_path(root: Path, raw: str, *, want_dir: bool = False) -> str:
    """`raw` does not exist: similar names in its folder, else same-named paths in the project."""
    kind = "folder" if want_dir else "file"
    target = (root / raw).resolve()
    hints: list[str] = []
    if target.parent.is_dir() and target.parent.is_relative_to(root):
        names = [entry.name for entry in _entries(target.parent) if entry.is_dir() == want_dir]
        close = difflib.get_close_matches(target.name, names, n=_SHOWN, cutoff=0.6)
        hints = [_relative(root, target.parent / name) for name in close]
    if not hints:
        hints = _same_name(root, target.name, want_dir)
    message = f"{raw}: no such {kind}."
    if hints:
        shown = ", ".join(f"`{hint}`" for hint in hints)
        message += f" Did you mean: {shown}?"
    else:
        message += " Find the path with list_dir or search."
    return message + " Paths are relative to the working directory root."


def closest_line(text: str, wanted: str) -> str | None:
    """The file line most like the first non-empty line of `wanted`: "Closest line 12: ..."."""
    found = _anchor(text, wanted)
    if found is None:
        return None
    number, same_content = found
    shown = _clip(split_lines(text)[number - 1])
    note = " (same content, different indentation or whitespace)" if same_content else ""
    return f"Closest line {number}{note}: {shown}"


def nearest_region(text: str, wanted: str) -> str | None:
    """Where `wanted` probably is: the line numbers and a short quote of the nearest region."""
    found = _anchor(text, wanted)
    if found is None:
        return None
    number, same_content = found
    lines = split_lines(text)
    span = min(max(len(split_lines(wanted)), 1), _REGION_MAX_LINES)
    last = min(len(lines), number + span - 1)
    width = len(str(last))
    quote = "\n".join(f"{n:>{width}}\t{_clip(lines[n - 1])}" for n in range(number, last + 1))
    note = " (same content, different indentation or whitespace)" if same_content else ""
    where = f"line {number}" if last == number else f"lines {number}-{last}"
    return f"Nearest match at {where}{note}:\n{quote}"


def _anchor(text: str, wanted: str) -> tuple[int, bool] | None:
    """(line number, content equal ignoring surrounding whitespace) of the best-matching line.

    Bounded by time: on a huge file the best line found so far is used."""
    first = next((line.strip() for line in split_lines(wanted) if line.strip()), "")
    if not first:
        return None
    matcher = difflib.SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(first[:_ANCHOR_LINE_CHARS])
    deadline = time.monotonic() + _ANCHOR_SECONDS
    best, best_number = 0.6, 0
    for number, line in enumerate(split_lines(text), 1):
        stripped = line.strip()
        if stripped == first:
            return number, True
        if number % 256 == 0 and time.monotonic() > deadline:
            break
        matcher.set_seq1(stripped[:_ANCHOR_LINE_CHARS])
        if (
            matcher.real_quick_ratio() > best
            and matcher.quick_ratio() > best
            and (ratio := matcher.ratio()) > best
        ):
            best, best_number = ratio, number
    return (best_number, False) if best_number else None


def _clip(line: str) -> str:
    return line if len(line) <= _QUOTE_CHARS else line[: _QUOTE_CHARS - 1] + "…"


def _entries(folder: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(folder) as found:
            return list(found)
    except OSError:
        return []


def _same_name(root: Path, name: str, want_dir: bool) -> list[str]:
    found: list[str] = []
    seen = 0
    for folder, dirs, files in links.walk(root):
        here = folder.relative_to(root).as_posix()
        dirs[:] = [d for d in dirs if not skipped_dir(d if here == "." else f"{here}/{d}")]
        seen += len(dirs) + len(files)
        if name in (dirs if want_dir else files):
            found.append(_relative(root, folder / name))
            if len(found) >= _SHOWN:
                break
        if seen > _SCAN_LIMIT:
            break
    return found


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()
