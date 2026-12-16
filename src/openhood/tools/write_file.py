"""write_file: yeni dosya oluşturur ya da dosyanın tamamını yazar (FR-03)."""

from pathlib import Path

from pydantic import Field

from openhood.tools.base import (
    StrictParams,
    Tool,
    ToolError,
    ToolOutput,
    count_lines,
    resolve_inside,
    write_text_atomic,
)
from openhood.tools.file_state import FileTracker


class WriteFileParams(StrictParams):
    path: str = Field(description="File path relative to the working directory")
    content: str = Field(description="The complete new content of the file")


class WriteFile(Tool[WriteFileParams]):
    name = "write_file"
    description = (
        "Creates a file or rewrites its whole content; creates missing folders. "
        "Use edit_file for small changes to an existing file; read an existing file with "
        "read_file before overwriting it."
    )
    params_model = WriteFileParams
    category = "write"

    def __init__(self, root: Path, *, tracker: FileTracker | None = None) -> None:
        self._root = root.resolve()
        self._tracker = tracker or FileTracker.for_root(self._root)

    def describe(self, params: WriteFileParams) -> str:
        return params.path

    def precheck(self, params: WriteFileParams) -> str | None:
        try:
            self._check(params)
        except ToolError as e:
            return str(e)
        return None

    def _check(self, params: WriteFileParams) -> tuple[Path, bool]:
        """What must hold before the file is touched: (path, existed); raises ToolError."""
        path = resolve_inside(self._root, params.path)
        if path.is_dir():
            raise ToolError(f"{params.path}: is a directory; cannot write it as a file.")
        existed = path.exists()
        if existed and not _empty(path):  # an empty file has nothing to lose
            self._tracker.check_fresh(path, params.path, verb="overwriting")
        return path, existed

    async def run(self, params: WriteFileParams) -> ToolOutput:
        path, existed = self._check(params)
        before = _old_line_count(path) if existed else 0
        # read_file hides a byte-order mark; a rewrite keeps it.
        bom = (
            "\ufeff"
            if existed and _has_bom(path) and not params.content.startswith("\ufeff")
            else ""
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, bom + params.content)
        self._tracker.record(path)  # the model knows what it just wrote
        lines = count_lines(params.content)
        state = "overwritten" if existed else "created"
        shown = "üzerine yazıldı" if existed else "oluşturuldu"
        return ToolOutput(
            f"{params.path}: {state} ({lines} lines).",
            summary=f"{shown} · {lines} satır" + (f" (önce {before})" if existed else ""),
            details={
                "path": params.path,
                "created": not existed,
                "lines": lines,
                "previous_lines": before,
                "bytes": len(params.content.encode("utf-8")),
            },
        )


def _empty(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size == 0
    except OSError:
        return False


def _has_bom(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def _old_line_count(path: Path) -> int:
    """Lines of the file about to be replaced, counted by streaming (0 when unreadable)."""
    count, last = 0, b"\n"
    try:
        with path.open("rb") as f:
            while chunk := f.read(1 << 22):
                count += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return 0
    return count + (0 if last == b"\n" else 1)
