"""glob: finds files by name pattern, newest first.

Respects .gitignore and skips dependency and build folders (tools/paths.py). ripgrep lists the
files when it is on PATH; otherwise a Python walk lists them (same skip list and root
.gitignore; nested .gitignore files are honoured by ripgrep only).
"""

from pathlib import Path
from typing import Literal

from pydantic import Field

from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.paths import EMPTY_HINT, find_rg, inside_skipped, list_files

_MAX_PATHS = 100


class GlobParams(StrictParams):
    pattern: str = Field(
        min_length=1,
        description="File pattern: without '/' it matches the file name at any depth "
        "(*.py, *.{ts,tsx}), with '/' the path from the root (src/**/*.py)",
    )
    path: str = Field(
        default=".", description="Folder to search in, relative to the working directory"
    )
    head_limit: int = Field(default=100, ge=1, le=1000, description="Maximum paths to return")
    offset: int = Field(default=0, ge=0, description="Skip this many paths first")


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


class Glob(Tool[GlobParams]):
    name = "glob"
    description = (
        "Finds files by name pattern; returns paths relative to the working directory, newest "
        "first. Respects .gitignore and skips dependency and build folders. Use search to look "
        "inside files."
    )
    params_model = GlobParams
    category = "search"

    def __init__(self, root: Path, *, rg: str | None | Literal["auto"] = "auto") -> None:
        """rg: path of the ripgrep binary; None forces the Python walk (default: look on PATH)."""
        self._root = root.resolve()
        self._rg: str | None = find_rg() if rg == "auto" else rg

    def describe(self, params: GlobParams) -> str:
        where = "" if params.path == "." else f" · {params.path}"
        return f"{params.pattern}{where}"

    async def run(self, params: GlobParams) -> ToolOutput:
        base = resolve_inside(self._root, params.path)
        if not base.is_dir():
            raise ToolError(f"{params.path}: not a folder.")
        try:
            files = await list_files(self._root, base, params.pattern, self._rg)
        except TimeoutError as e:
            raise ToolError("glob timed out after 60s; use a narrower path.") from e
        total = len(files)
        page = files[params.offset : params.offset + params.head_limit]
        details: dict[str, object] = {
            "matches": total,
            "files": len(page),
            "truncated": params.offset + len(page) < total,
            "paths": page[:_MAX_PATHS],
        }
        if not page:
            note = "No files matched." if total == 0 else f"No files at offset {params.offset}."
            if total == 0 and not inside_skipped(_rel(self._root, base)):
                note += EMPTY_HINT
            return ToolOutput(note, summary="eşleşme yok", details=details)
        lines = list(page)
        left = total - params.offset - len(page)
        if left > 0:
            lines.append(
                f"… (+{left} more files; use offset={params.offset + len(page)} or a narrower "
                "pattern)"
            )
        return ToolOutput("\n".join(lines), summary=f"{len(page)} dosya", details=details)
