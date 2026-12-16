"""edit_file: replaces matching text (FR-03).

The file must have been read in the session and unchanged since (tools/file_state.py). old_text
must match once (or use replace_all). When there is no exact match, a ladder of tolerant
matches runs (trailing whitespace, typographic quotes, indentation); a unique tolerant match
is applied and the result says so. Otherwise nothing changes and the error shows where the
text probably is.
"""

import asyncio
import difflib
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from openhood.tools.base import (
    StrictParams,
    Tool,
    ToolError,
    ToolOutput,
    count_lines,
    resolve_inside,
    split_lines,
    write_text_atomic,
)
from openhood.tools.file_state import FileTracker
from openhood.tools.hints import missing_path, nearest_region

MAX_EDIT_BYTES = 32_000_000  # the whole file is held in memory while it is edited


class EditFileParams(StrictParams):
    path: str = Field(description="File path relative to the working directory")
    old_text: str = Field(
        min_length=1, description="Text to replace; must occur exactly once in the file"
    )
    new_text: str = Field(description="Replacement text (empty: delete)")
    replace_all: bool = Field(
        default=False, description="true: replace every occurrence of old_text (renames)"
    )


class EditFile(Tool[EditFileParams]):
    name = "edit_file"
    description = (
        "Replaces old_text, which must occur exactly once in the file, with new_text; with "
        "replace_all, every occurrence. Read the file with read_file first. If there is no match "
        "(or more than one without replace_all) nothing changes and the error says where to look."
    )
    params_model = EditFileParams
    category = "write"

    def __init__(
        self, root: Path, *, show_region: bool = False, tracker: FileTracker | None = None
    ) -> None:
        """show_region (`tool_guidance` layer): the result shows the edited region and the
        description says not to include read_file's line prefix. Off, the result is one line;
        models re-read the file to check their edit (round 5 pilot).

        tracker: shared per root by default (see tools/file_state.py)."""
        self._root = root.resolve()
        self._show_region = show_region
        self._tracker = tracker or FileTracker.for_root(self._root)
        if show_region:
            self.description = (
                f"{EditFile.description} Do not include read_file's line prefix (number + tab) "
                "in old_text; write the indentation as it is in the file. The result shows "
                "the edited region with line numbers: no need to re-read the file to check."
            )

    def describe(self, params: EditFileParams) -> str:
        return params.path

    def precheck(self, params: EditFileParams) -> str | None:
        try:
            self._check(params)
        except ToolError as e:
            return str(e)
        return None

    async def run(self, params: EditFileParams) -> ToolOutput:
        path = self._check(params)
        return await asyncio.to_thread(self._edit, path, params)

    def _check(self, params: EditFileParams) -> Path:
        """What must hold before the file is touched; raises ToolError otherwise."""
        path = resolve_inside(self._root, params.path)
        if path.is_dir():
            raise ToolError(f"{params.path}: is a directory, not a file.")
        if not path.is_file():
            raise ToolError(
                missing_path(self._root, params.path) + " To create a new file, use write_file."
            )
        if params.old_text == params.new_text:
            raise ToolError("old_text and new_text are identical; there is nothing to change.")
        size = path.stat().st_size
        if size == 0:
            raise ToolError(
                f"{params.path}: the file is empty, there is no text to replace; "
                "use write_file to give it content."
            )
        if size > MAX_EDIT_BYTES:
            raise ToolError(
                f"{params.path}: {size / 1e6:.0f} MB is too large for edit_file; "
                "change it with a bash command (sed, python) instead."
            )
        self._tracker.check_fresh(path, params.path)
        return path

    def _edit(self, path: Path, params: EditFileParams) -> ToolOutput:
        try:
            with path.open(encoding="utf-8", newline="") as f:
                text = f.read()
        except UnicodeDecodeError as e:
            raise ToolError(f"{params.path}: not a UTF-8 text file (binary?).") from e
        if "\x00" in text[:8192]:
            raise ToolError(f"{params.path}: not a UTF-8 text file (binary: contains NUL bytes).")
        bom = "\ufeff" if text.startswith("\ufeff") else ""  # read_file hides it; keep it on disk
        text = text.removeprefix("\ufeff")

        matches, how = _find(text, params.old_text, params.new_text)
        if not matches:
            near = nearest_region(text, params.old_text)
            raise ToolError(
                f"{params.path}: old_text not found. Read the file again if it may have "
                "changed." + (f"\n{near}" if near else "")
            )
        if len(matches) > 1 and not params.replace_all:
            lines = ", ".join(str(text.count("\n", 0, m.start) + 1) for m in matches[:10])
            more = f" (+{len(matches) - 10} more)" if len(matches) > 10 else ""
            raise ToolError(
                f"{params.path}: old_text matches {len(matches)} places (lines {lines}{more}). "
                "Add surrounding lines to make it unique, or use replace_all: true."
            )
        chosen = matches if params.replace_all else matches[:1]
        updated = _apply(text, chosen)
        write_text_atomic(path, bom + updated)
        self._tracker.record(path)

        count = len(chosen)
        line = text.count("\n", 0, chosen[0].start) + 1
        removed, added = count_lines(params.old_text), count_lines(params.new_text)
        where = f"{count} places" if count > 1 else f"line {line}"
        content = f"{params.path}: replaced text at {where}."
        if how:
            content += f" old_text matched after ignoring {how}; the file text differs slightly."
        if self._show_region:
            content += "\n" + _region(updated, line, chosen[0].new.count("\n") + 1, count > 1)
        return ToolOutput(
            content,
            summary=f"satır {line}"
            + (f" (+{count - 1} yer)" if count > 1 else "")
            + f" · −{removed} +{added}",
            details={
                "path": params.path,
                "line": line,
                "removed": removed * count,
                "added": added * count,
                "replaced": count,
                "fuzzy": how or None,
            },
        )


@dataclass(frozen=True)
class _Match:
    start: int
    end: int
    new: str  # replacement text, adapted to the file's line endings and indentation


def _apply(text: str, matches: list[_Match]) -> str:
    out: list[str] = []
    last = 0
    for m in matches:  # sorted, non-overlapping
        out += [text[last : m.start], m.new]
        last = m.end
    out.append(text[last:])
    return "".join(out)


def _to_crlf(text: str) -> str:
    return re.sub(r"(?<!\r)\n", "\r\n", text)


def _crlf_dominant(text: str) -> bool:
    """True when most of the file's line endings are \\r\\n."""
    crlf = text.count("\r\n")
    return crlf > 0 and crlf * 2 > text.count("\n")


def _find(text: str, old: str, new: str) -> tuple[list[_Match], str]:
    """Matches of `old` in `text`: exact first, then each tolerant level until one finds any.

    Returns (matches, description of the tolerance used; empty for an exact match)."""
    crlf = _crlf_dominant(text)
    exact = _exact(text, old, new, crlf)
    if exact:
        return exact, ""
    for how, matches in _tolerant(text, old, new, crlf):
        if matches:
            return matches, how
    return [], ""


def _exact(text: str, old: str, new: str, crlf: bool) -> list[_Match]:
    # the model writes \\n; a Windows file carries \\r\\n (also in the new text; a mixed file too)
    if crlf:
        new = _to_crlf(new)
    if old not in text and "\r\n" in text:
        old, new = _to_crlf(old), _to_crlf(new)
    found: list[_Match] = []
    start = text.find(old)
    while start != -1:
        found.append(_Match(start, start + len(old), new))
        start = text.find(old, start + len(old))
    return found


_QUOTES = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        " ": " ",
    }
)


def _split(text: str) -> list[str]:
    """Lines with their endings kept; only \n separates lines (not \x0c or \u2028)."""
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    return lines + ([parts[-1]] if parts[-1] else [])


def _tolerant(text: str, old: str, new: str, crlf: bool) -> Iterator[tuple[str, list[_Match]]]:
    """Tolerance levels, strictest first, as (description, matches) pairs (lazy)."""
    lines = _split(text)
    body = [_strip_eol(line) for line in lines]
    wanted = [_strip_eol(line) for line in _split(old)]
    if not wanted:
        return
    starts = _offsets(lines)

    def scan(norm: Callable[[str], str], how: str, *, reindent: bool) -> tuple[str, list[_Match]]:
        found = _windows(lines, body, starts, wanted, new, old, norm, reindent, crlf)
        return how, found

    yield scan(lambda s: s.rstrip(), "trailing whitespace", reindent=False)
    yield scan(
        lambda s: s.translate(_QUOTES).rstrip(), "typographic quotes and whitespace", reindent=False
    )
    yield scan(lambda s: s.translate(_QUOTES).rstrip(), "indentation", reindent=True)


def _strip_eol(line: str) -> str:
    return line.rstrip("\r\n")


def _offsets(lines: list[str]) -> list[int]:
    out: list[int] = []
    total = 0
    for line in lines:
        out.append(total)
        total += len(line)
    return out


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _common_indent(lines: list[str]) -> str:
    indents = [_indent(line) for line in lines if line.strip()]
    if not indents:
        return ""
    prefix = indents[0]
    for other in indents[1:]:
        while not other.startswith(prefix):
            prefix = prefix[:-1]
    return prefix


def _windows(
    lines: list[str],
    body: list[str],
    starts: list[int],
    wanted: list[str],
    new: str,
    old: str,
    norm: Callable[[str], str],
    reindent: bool,
    crlf_file: bool,
) -> list[_Match]:
    n = len(wanted)
    old_indent = _common_indent(wanted) if reindent else ""
    target = [norm(w[len(old_indent) :] if w.strip() else w) for w in wanted]
    new_lines = _new_lines(new)
    # Which lines the model left alone: they are taken from the file, not from its text.
    ops = difflib.SequenceMatcher(None, wanted, new_lines, autojunk=False).get_opcodes()
    found: list[_Match] = []
    i = 0
    while i + n <= len(body):
        window = body[i : i + n]
        win_indent = _common_indent(window) if reindent else ""
        if all(
            norm(w[len(win_indent) :] if w.strip() else w) == t
            for w, t in zip(window, target, strict=True)
        ):
            start = starts[i]
            end = starts[i + n - 1] + len(body[i + n - 1])
            eol = lines[i + n - 1][len(body[i + n - 1]) :]
            if old.endswith("\n"):
                end += len(eol)
            crlf = _window_crlf(lines[i : i + n], crlf_file)
            replacement = _splice(
                lines[i : i + n],
                window,
                new_lines,
                ops,
                new.endswith("\n"),
                "\r\n" if crlf else "\n",
                old_indent,
                win_indent,
            )
            found.append(_Match(start, end, replacement))
            i += n
        else:
            i += 1
    return found


def _new_lines(new: str) -> list[str]:
    """Lines of the model's new text without line endings (an empty text has none)."""
    if not new:
        return []
    parts = new.split("\n")
    if parts[-1] == "":
        parts.pop()
    return [part.removesuffix("\r") for part in parts]


def _window_crlf(window: list[str], crlf_file: bool) -> bool:
    joined = "".join(window)
    if "\r\n" in joined:
        return True
    if "\n" in joined:
        return False
    return crlf_file  # one line without an ending: follow the file


def _splice(
    lines: list[str],
    window: list[str],
    new_lines: list[str],
    ops: Sequence[tuple[str, int, int, int, int]],
    ends_with_newline: bool,
    eol: str,
    old_indent: str,
    win_indent: str,
) -> str:
    """The replacement for a tolerant match: lines the edit does not change come from the file
    as they are (curly quotes, trailing blanks and all); only changed lines are the model's."""
    out: list[tuple[str, str]] = []  # (line, its original ending or "")
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            out += [(window[k], lines[k][len(window[k]) :]) for k in range(i1, i2)]
        else:
            for line in new_lines[j1:j2]:
                if old_indent != win_indent and line.strip() and line.startswith(old_indent):
                    line = win_indent + line[len(old_indent) :]
                out.append((line, ""))
    pieces: list[str] = []
    for index, (line, original) in enumerate(out):
        last = index == len(out) - 1
        pieces.append(line + ((original or eol) if not last or ends_with_newline else ""))
    return "".join(pieces)


REGION_CONTEXT = 3  # lines shown above and below the edited region
REGION_MAX = 40  # a long new text must not bloat the result


def _region(updated: str, line: int, added: int, many: bool) -> str:
    """Changed lines and their surroundings from the edited file, in read_file's tab format."""
    lines = split_lines(updated)
    first = max(1, line - REGION_CONTEXT)
    last = min(len(lines), line + max(added, 1) - 1 + REGION_CONTEXT)
    shown_last = min(last, first + REGION_MAX - 1)
    width = len(str(shown_last))
    rows = [f"{n:>{width}}\t{lines[n - 1]}" for n in range(first, shown_last + 1)]
    head = "First changed place, after the edit:" if many else "After the edit:"
    tail = f"\n[… {last - shown_last} more lines]" if shown_last < last else ""
    return f"{head}\n" + "\n".join(rows) + tail
