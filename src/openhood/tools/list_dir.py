"""list_dir: klasör ağacını derinlik sınırıyla gösterir.

Modelin projeyi tanırken ilk yaptığı iş budur; `search` ile dosya listesi
almaktan daha az yer kaplar çünkü yapıyı gösterir, her yolu tekrar yazmaz.
Skip list and root .gitignore are the same as search and glob (tools/paths.py).
"""

from pathlib import Path

from pydantic import BaseModel, Field

from openhood.tools.base import Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.hints import missing_path
from openhood.tools.paths import GitIgnore, skipped_dir

_MAX_ENTRIES = 300


class ListDirParams(BaseModel):
    path: str = Field(default=".", description="Folder path relative to the working directory")
    depth: int = Field(default=2, ge=1, le=5, description="How many levels deep to go")


class ListDir(Tool[ListDirParams]):
    name = "list_dir"
    description = (
        "Lists the files and subfolders of a folder as a tree (with sizes). "
        "Use it before read_file to get to know the project."
    )
    params_model = ListDirParams
    category = "read"

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._ignore = GitIgnore(self._root)

    def describe(self, params: ListDirParams) -> str:
        return f"{params.path} · derinlik {params.depth}"

    async def run(self, params: ListDirParams) -> ToolOutput:
        folder = resolve_inside(self._root, params.path)
        if not folder.is_dir():
            raise ToolError(missing_path(self._root, params.path, want_dir=True))
        lines: list[str] = []
        counts = {"dirs": 0, "files": 0}
        total = self._walk(folder, params.depth, 0, lines, counts)
        if total > len(lines):
            lines.append(f"… (+{total - len(lines)} more entries; pick a narrower folder)")
        content = "\n".join(lines) if lines else "(empty folder)"
        return ToolOutput(
            content,
            summary=f"{counts['dirs']} klasör · {counts['files']} dosya",
            details={**counts, "truncated": total > _MAX_ENTRIES},
        )

    def _skipped(self, entry: Path) -> bool:
        try:
            rel = entry.relative_to(self._root).as_posix()
        except ValueError:
            return False  # outside the root (bypass mode): nothing to match against
        is_dir = entry.is_dir()
        return (is_dir and skipped_dir(rel)) or self._ignore.ignored(rel, is_dir=is_dir)

    def _walk(
        self, folder: Path, depth: int, level: int, lines: list[str], counts: dict[str, int]
    ) -> int:
        """Ağacı yazar; sınırı aşan girdileri yazmadan sayar. Toplam girdi sayısını döner."""
        try:
            entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return 0
        total = 0
        for entry in entries:
            if self._skipped(entry):
                continue
            total += 1
            indent = "  " * level
            if entry.is_dir():
                counts["dirs"] += 1
                if len(lines) < _MAX_ENTRIES:
                    lines.append(f"{indent}{entry.name}/")
                if level + 1 < depth:
                    total += self._walk(entry, depth, level + 1, lines, counts)
            else:
                counts["files"] += 1
                if len(lines) < _MAX_ENTRIES:
                    lines.append(f"{indent}{entry.name}  ({_size(entry)})")
        return total


def _size(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return "?"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1024 / 1024:.1f} MB"
