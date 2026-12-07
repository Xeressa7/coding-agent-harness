"""read_file: reads a file with line numbers, optionally a line range (FR-02)."""

from pathlib import Path

from pydantic import BaseModel, Field

from openhood.tools.base import Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.file_state import FileTracker
from openhood.tools.hints import missing_path

MAX_LINES = 2000
# Stays under the output limit (core/context.py) so a read is never cut in the middle.
MAX_CHARS = 22_000
MAX_LINE_CHARS = 2000  # one-line giants (minified JS) must not eat the budget


class ReadFileParams(BaseModel):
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
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError as e:
            raise ToolError(f"{params.path}: not a UTF-8 text file (binary?).") from e
        self._tracker.record(path)

        total = len(lines)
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
        start = params.start_line or 1
        if start > total:
            raise ToolError(
                f"{params.path}: start_line {start} is past the end; the file has {total} lines."
            )
        end = min(params.end_line or total, total)
        if end < start:
            raise ToolError(f"{params.path}: end_line {end} is before start_line {start}.")
        width = len(str(end))
        rows: list[str] = []
        size = 0
        for number in range(start, end + 1):
            line = lines[number - 1]
            if len(line) > MAX_LINE_CHARS:
                line = f"{line[:MAX_LINE_CHARS]} … [{len(line) - MAX_LINE_CHARS} chars truncated]"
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
                f"\n\n[showing lines {start}-{last} of {total}; "
                f"continue with start_line={last + 1}]"
            )
        partial = f" / {total}" if len(rows) < total else ""
        return ToolOutput(
            content,
            summary=f"{len(rows)} satır{partial}" + (" · bütçe doldu" if cut else ""),
            details={
                "path": params.path,
                "lines": len(rows),
                "total_lines": total,
                "start": start,  # the range actually shown, not the one asked for: map strip
                "end": last,
                "cut": cut,
            },
        )
