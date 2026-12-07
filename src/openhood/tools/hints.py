"""Error hints that tell the model what went wrong and what to try next.

A missing path gets similar names and same-named files elsewhere; text that does not match gets
the nearest region of the file. The scan is bounded, so a hint never slows a big project down.
"""

import difflib
import os
from pathlib import Path

from openhood.tools.paths import skipped_dir

_SCAN_LIMIT = 20_000  # at most this many entries are looked at
_SHOWN = 3
_REGION_MAX_LINES = 5
_QUOTE_CHARS = 160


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
    shown = _clip(text.splitlines()[number - 1])
    note = " (same content, different indentation or whitespace)" if same_content else ""
    return f"Closest line {number}{note}: {shown}"


def nearest_region(text: str, wanted: str) -> str | None:
    """Where `wanted` probably is: the line numbers and a short quote of the nearest region."""
    found = _anchor(text, wanted)
    if found is None:
        return None
    number, same_content = found
    lines = text.splitlines()
    span = min(max(len(wanted.splitlines()), 1), _REGION_MAX_LINES)
    last = min(len(lines), number + span - 1)
    width = len(str(last))
    quote = "\n".join(f"{n:>{width}}\t{_clip(lines[n - 1])}" for n in range(number, last + 1))
    note = " (same content, different indentation or whitespace)" if same_content else ""
    where = f"line {number}" if last == number else f"lines {number}-{last}"
    return f"Nearest match at {where}{note}:\n{quote}"


def _anchor(text: str, wanted: str) -> tuple[int, bool] | None:
    """(line number, content equal ignoring surrounding whitespace) of the best-matching line."""
    first = next((line.strip() for line in wanted.splitlines() if line.strip()), "")
    if not first:
        return None
    stripped = [line.strip() for line in text.splitlines()]
    best = difflib.get_close_matches(first, stripped, n=1, cutoff=0.6)
    if not best:
        return None
    return stripped.index(best[0]) + 1, best[0] == first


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
    for folder, dirs, files in os.walk(root):
        here = Path(folder).relative_to(root).as_posix()
        dirs[:] = [d for d in dirs if not skipped_dir(d if here == "." else f"{here}/{d}")]
        seen += len(dirs) + len(files)
        if name in (dirs if want_dir else files):
            found.append(_relative(root, Path(folder) / name))
            if len(found) >= _SHOWN:
                break
        if seen > _SCAN_LIMIT:
            break
    return found


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()
