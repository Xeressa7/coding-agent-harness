"""write_file: yeni dosya oluşturur ya da dosyanın tamamını yazar (FR-03)."""

from pathlib import Path

from pydantic import BaseModel, Field

from openhood.tools.base import Tool, ToolError, ToolOutput, count_lines, resolve_inside
from openhood.tools.file_state import FileTracker


class WriteFileParams(BaseModel):
    path: str = Field(description="File path relative to the working directory")
    content: str = Field(description="The complete new content of the file")


class WriteFile(Tool[WriteFileParams]):
    name = "write_file"
    description = (
        "Creates a file or rewrites its whole content; creates missing folders. "
        "Use edit_file for small changes to an existing file."
    )
    params_model = WriteFileParams
    category = "write"

    def __init__(self, root: Path, *, tracker: FileTracker | None = None) -> None:
        self._root = root.resolve()
        self._tracker = tracker or FileTracker.for_root(self._root)

    def describe(self, params: WriteFileParams) -> str:
        return params.path

    async def run(self, params: WriteFileParams) -> ToolOutput:
        path = resolve_inside(self._root, params.path)
        if path.is_dir():
            raise ToolError(f"{params.path}: is a directory; cannot write it as a file.")
        existed = path.exists()
        before = _old_line_count(path) if existed else 0
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="": Windows'ta \n sessizce \r\n'ye çevrilmesin; model ne yazdıysa o.
        with path.open("w", encoding="utf-8", newline="") as f:
            f.write(params.content)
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


def _old_line_count(path: Path) -> int:
    try:
        return count_lines(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, OSError):
        return 0
