"""list_dir: klasör ağacını derinlik sınırıyla gösterir.

Modelin projeyi tanırken ilk yaptığı iş budur; `search` ile dosya listesi
almaktan daha az yer kaplar çünkü yapıyı gösterir, her yolu tekrar yazmaz.
Skip list and root .gitignore are the same as search and glob (tools/paths.py).

The listing is breadth-first in spirit: every folder shows at most N entries (the number shrinks
until the whole tree fits the line budget), so one huge folder cannot hide its siblings. A
folder that is cut, or not opened because of the depth limit, says how many entries it holds.
"""

import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import Field

from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.hints import missing_path
from openhood.tools.paths import GitIgnore, skipped_dir

_MAX_LINES = 300
_PER_FOLDER = (300, 60, 30, 15, 8, 4, 2, 1)  # tried in order until the listing fits _MAX_LINES


class ListDirParams(StrictParams):
    path: str = Field(default=".", description="Folder path relative to the working directory")
    depth: int = Field(default=2, ge=1, le=5, description="How many levels deep to go")


@dataclass
class _Entry:
    name: str
    path: Path
    is_dir: bool
    is_link: bool
    children: "list[_Entry] | None" = None  # None: not opened
    count: int = 0  # entries inside an opened or counted folder


@dataclass
class _Tree:
    scanned: int = 0
    dirs: int = 0
    files: int = 0
    cut: bool = False
    lines: list[str] = field(default_factory=lambda: [])


class ListDir(Tool[ListDirParams]):
    name = "list_dir"
    description = (
        "Lists the files and subfolders of a folder as a tree (with sizes). A folder that is "
        "cut shows how many entries it has. Use it before read_file to get to know the project."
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
        if folder.is_file():
            raise ToolError(f"{params.path}: is a file; use read_file to read it.")
        if not folder.is_dir():
            raise ToolError(missing_path(self._root, params.path, want_dir=True))
        return await asyncio.to_thread(self._list, folder, params.depth)

    def _list(self, folder: Path, depth: int) -> ToolOutput:
        top = self._scan(folder)
        tree = _Tree()
        for per_folder in _PER_FOLDER:
            tree = _Tree()
            self._render(top, depth, 0, per_folder, tree)
            if len(tree.lines) <= _MAX_LINES:
                break
        lines = tree.lines
        truncated = tree.cut or len(lines) > _MAX_LINES
        if len(lines) > _MAX_LINES:  # even one entry per folder does not fit
            hidden = len(lines) - _MAX_LINES
            lines = lines[:_MAX_LINES] + [f"… (+{hidden} more lines; pick a narrower folder)"]
        content = "\n".join(lines) if lines else "(empty folder)"
        return ToolOutput(
            content,
            summary=f"{tree.dirs} klasör · {tree.files} dosya",
            details={"dirs": tree.dirs, "files": tree.files, "truncated": truncated},
        )

    def _skipped(self, entry: os.DirEntry[str], is_dir: bool) -> bool:
        try:
            rel = Path(entry.path).relative_to(self._root).as_posix()
        except ValueError:
            return False  # outside the root (bypass mode): nothing to match against
        return (is_dir and skipped_dir(rel)) or self._ignore.ignored(rel, is_dir=is_dir)

    def _scan(self, folder: Path) -> list[_Entry]:
        """The visible entries of `folder`: folders first, then by name."""
        try:
            with os.scandir(folder) as found:
                raw = list(found)
        except OSError:
            return []
        out: list[_Entry] = []
        for entry in raw:
            try:
                is_dir = entry.is_dir()
                is_link = entry.is_symlink() or entry.is_junction()
            except OSError:
                continue
            if self._skipped(entry, is_dir):
                continue
            out.append(_Entry(entry.name, Path(entry.path), is_dir, is_link))
        out.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return out

    def _render(
        self, entries: list[_Entry], depth: int, level: int, per_folder: int, tree: _Tree
    ) -> None:
        indent = "  " * level
        for entry in entries[:per_folder]:
            if len(tree.lines) > _MAX_LINES:
                return  # too big for this per-folder limit; the caller tries a smaller one
            if entry.is_dir:
                tree.dirs += 1
                opened = level + 1 < depth and not entry.is_link  # never follow a link into a loop
                if entry.children is None:
                    entry.children = self._scan(entry.path)
                    entry.count = len(entry.children)
                note = "" if opened else f"  ({entry.count} entries)"
                tree.lines.append(f"{indent}{entry.name}/{note}")
                if opened:
                    self._render(entry.children, depth, level + 1, per_folder, tree)
            else:
                tree.files += 1
                tree.lines.append(f"{indent}{entry.name}  ({_size(entry.path)})")
        if len(entries) > per_folder:
            tree.cut = True
            tree.lines.append(f"{indent}… (+{len(entries) - per_folder} more entries here)")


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
