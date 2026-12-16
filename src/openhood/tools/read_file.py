"""read_file: reads a file with line numbers, optionally a line range (FR-02).

The file is streamed line by line: only the lines shown are held in memory, so a huge log costs
no more than a small file. Lines are split on \\n only (tools/base.py:split_lines)."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, ClassVar

from pydantic import Field

from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.file_state import FileTracker
from openhood.tools.hints import missing_path

MAX_LINES = 2000
# Stays under the output limit (core/context.py) so a read is never cut in the middle.
MAX_CHARS = 22_000
MAX_LINE_CHARS = 2000  # one-line giants (minified JS) must not eat the budget


class ReadFileParams(StrictParams):
    unknown_hints: ClassVar[dict[str, str]] = {
        "offset": "use `start_line` (first line, counting from 1)",
        "limit": "use `end_line` (last line, inclusive; a line number, not a count)",
        "line": "use `start_line` and `end_line`",
        "lines": "use `start_line` and `end_line`",
    }

    path: str = Field(description="File path relative to the working directory")
    start_line: int | None = Field(default=None, ge=1, description="First line (starts at 1)")
    end_line: int | None = Field(default=None, ge=1, description="Last line (inclusive)")


class ReadFile(Tool[ReadFileParams]):
    name = "read_file"
    description = (
        f"Reads a text file with line numbers. One call returns at most {MAX_LINES} lines or "
        f"~{MAX_CHARS:,} characters, whichever comes first; if the file is longer the result says "
        "which lines it showed and which start_line continues. Use start_line and end_line for a "
        "range, and read a larger range at once rather than many small slices. Lines over "
        f"{MAX_LINE_CHARS} characters are shortened."
    )
    params_model = ReadFileParams
    category = "read"

    def __init__(
        self, root: Path, *, tab_prefix: bool = False, tracker: FileTracker | None = None
    ) -> None:
        """tab_prefix (`tool_guidance` layer): the line prefix is "number + tab" and the
        description says so. Off, the prefix is two spaces; models counted them as indentation
        and edit_file did not match (round 5 pilot).

        tracker: records what was read so edit_file can refuse stale edits (default: shared per
        root)."""
        self._root = root.resolve()
        self._separator = "\t" if tab_prefix else "  "
        self._tracker = tracker or FileTracker.for_root(self._root)
        if tab_prefix:
            self.description = (
                f'{ReadFile.description} Each line has the form "number<TAB>content": '
                "the number and tab are not part of the file; do not write them to edit_file."
            )

    def describe(self, params: ReadFileParams) -> str:
        if params.start_line or params.end_line:
            return f"{params.path} · satır {params.start_line or 1}–{params.end_line or 'son'}"
        return params.path

    async def run(self, params: ReadFileParams) -> ToolOutput:
        path = resolve_inside(self._root, params.path)
        if path.is_dir():
            raise ToolError(f"{params.path}: is a directory; use list_dir to see its contents.")
        if not path.is_file():
            raise ToolError(missing_path(self._root, params.path))
        start = params.start_line or 1
        if params.end_line is not None and params.end_line < start:
            raise ToolError(
                f"{params.path}: end_line {params.end_line} is before start_line {start}."
            )
        read = await asyncio.to_thread(_stream, path, params.path, start, params.end_line)
        self._tracker.record(path)
        total, shown = read.total, read.rows
        shown_total = str(total) if read.exact else f"{total}+"
        if total == 0:
            return ToolOutput(
                "(file is empty)",
                summary="boş dosya",
                details={
                    "path": params.path,
                    "lines": 0,
                    "total_lines": 0,
                    "start": 1,
                    "end": 0,
                    "cut": False,
                },
            )
        if start > total:
            raise ToolError(
                f"{params.path}: start_line {start} is past the end; the file has {total} lines."
            )
        end = min(params.end_line or total, total)
        width = len(str(end))
        rows: list[str] = []
        size = 0
        for number, line in shown:
            row = f"{number:>{width}}{self._separator}{line}"
            if rows and (len(rows) >= MAX_LINES or size + len(row) + 1 > MAX_CHARS):
                break
            rows.append(row)
            size += len(row) + 1
        last = start + len(rows) - 1
        content = "\n".join(rows)
        cut = last < end
        if cut:  # budget spent: say where the rest is rather than let the model guess
            content += (
                f"\n\n[showing lines {start}-{last} of {shown_total}; "
                f"continue with start_line={last + 1}]"
            )
        partial = f" / {shown_total}" if len(rows) < total else ""
        return ToolOutput(
            content,
            summary=f"{len(rows)} satır{partial}" + (" · bütçe doldu" if cut else ""),
            details={
                "path": params.path,
                "lines": len(rows),
                "total_lines": total,
                "total_exact": read.exact,
                "start": start,  # the range actually shown, not the one asked for: map strip
                "end": last,
                "cut": cut,
            },
        )


class _Read:
    """What a streamed read found: the wanted lines (number, text) and the file's line count."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, str]] = []
        self.total = 0
        self.exact = (
            True  # False: `total` is a lower bound (a huge file was not scanned to the end)
        )


_LINE_READ_BYTES = 1 << 20  # a longer line is read in pieces; only its start is kept
_COUNT_CHUNK = 1 << 22
_COUNT_LIMIT = 1 << 26  # past this many bytes the line total is given as "N+"


def _shorten(line: str, extra: int) -> str:
    """`line` cut to MAX_LINE_CHARS with a note; `extra` counts characters not even loaded."""
    over = len(line) + extra - MAX_LINE_CHARS
    return line if over <= 0 else f"{line[:MAX_LINE_CHARS]} … [{over} chars truncated]"


def _lines(stream: BinaryIO) -> Iterator[tuple[bytes, int]]:
    """(line without its newline, bytes dropped from a giant line) for every line of the file."""
    keep = MAX_LINE_CHARS * 4
    while True:
        raw = stream.readline(_LINE_READ_BYTES)
        if not raw:
            return
        dropped = 0
        if len(raw) == _LINE_READ_BYTES and not raw.endswith(b"\n"):
            dropped = len(raw) - keep
            raw = raw[:keep]
            while rest := stream.readline(_LINE_READ_BYTES):
                dropped += len(rest)
                if rest.endswith(b"\n"):
                    break
        line = raw.rstrip(b"\n")
        yield (line[:-1] if line.endswith(b"\r") else line), dropped


def _stream(path: Path, shown: str, start: int, end: int | None) -> _Read:
    """Reads lines start..end (and enough after `start` for the budget), then counts the rest."""
    read = _Read()
    # Lines beyond this are never shown: the budget is MAX_LINES rows.
    wanted_last = start + MAX_LINES - 1 if end is None else min(end, start + MAX_LINES - 1)
    with path.open("rb") as stream:
        head = stream.read(8192)
        if b"\x00" in head:
            raise ToolError(f"{shown}: not a UTF-8 text file (binary: contains NUL bytes).")
        stream.seek(0)
        number = 0
        for raw, extra in _lines(stream):
            number += 1
            if number < start:
                continue
            if number > wanted_last:
                break
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as e:
                if extra:
                    text = raw.decode("utf-8", errors="ignore")  # cut inside a character
                else:
                    raise ToolError(f"{shown}: not a UTF-8 text file (binary?).") from e
            if number == 1:
                text = text.removeprefix("\ufeff")  # byte-order mark is not content
            read.rows.append((number, _shorten(text, extra)))
        else:
            read.total = number
            return read
        # stopped early: count the remaining lines without decoding them
        rest, read.exact = _count_rest(stream)
        read.total = number + rest
    return read


def _count_rest(stream: BinaryIO) -> tuple[int, bool]:
    """Lines left in the stream, counted by newline (a last line without one counts too).

    Stops after _COUNT_LIMIT bytes; the flag is False then and the count a lower bound."""
    count = 0
    last = b"\n"
    scanned = 0
    while chunk := stream.read(_COUNT_CHUNK):
        count += chunk.count(b"\n")
        last = chunk[-1:]
        scanned += len(chunk)
        if scanned >= _COUNT_LIMIT:
            return count, False
    return count + (0 if last == b"\n" else 1), True
