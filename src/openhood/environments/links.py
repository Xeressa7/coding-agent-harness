"""Folder links (symlinks and Windows junctions): telling them apart, walking without entering them.

On Python 3.12 `os.walk` and `Path.rglob` enter junctions, and `is_junction`/`is_symlink` answer
"no" for a path they cannot read (one past 260 characters, for example). Here an entry that cannot
be read is "unknown", which callers treat as unsafe, and Windows paths have no length limit.
"""

import os
import re
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

Kind = Literal["missing", "symlink", "junction", "folder", "file", "unknown"]

_VERBATIM = "\\\\?\\"
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
_NAME_SURROGATE = 0x20000000  # reparse tag bit: the entry stands for another path
_NOT_FOUND = (2, 3)  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
_DRIVE_PATH = re.compile(r"[A-Za-z]:\\")


def long_path(path: str | Path) -> str:
    r"""The path in the `\\?\` form on Windows (no 260 character limit); unchanged elsewhere."""
    text = os.fspath(path)
    if os.name != "nt" or text.startswith((_VERBATIM, "\\\\.\\")):
        return text
    text = text.replace("/", "\\")
    if not os.path.isabs(text):
        text = os.path.abspath(text)
    return f"{_VERBATIM}UNC{text[1:]}" if text.startswith("\\\\") else _VERBATIM + text


def plain_path(text: str) -> str:
    r"""A path without the `\\?\` prefix; a volume without a drive letter keeps it."""
    if text.startswith(f"{_VERBATIM}UNC\\"):
        return "\\" + text[len(_VERBATIM) + 3 :]
    bare = text.removeprefix(_VERBATIM)
    return bare if _DRIVE_PATH.match(bare) else text


def _kind_of(info: os.stat_result) -> Kind:
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    if (
        sys.platform == "win32"
        and info.st_file_attributes & _REPARSE_POINT
        and info.st_reparse_tag & _NAME_SURROGATE
    ):
        return "junction"
    return "folder" if stat.S_ISDIR(info.st_mode) else "file"


def kind(path: str | Path) -> Kind:
    """What is at `path` itself (links are not followed); "unknown" when that cannot be read."""
    try:
        return _kind_of(os.lstat(long_path(path)))
    except (FileNotFoundError, NotADirectoryError) as error:
        code = getattr(error, "winerror", None)
        missing = code is None or code in _NOT_FOUND or isinstance(error, NotADirectoryError)
        return "missing" if missing else "unknown"
    except (OSError, ValueError):
        return "unknown"


def entry_kind(entry: os.DirEntry[str]) -> Kind:
    """`kind` of a scandir entry, without another system call on Windows."""
    try:
        if sys.platform == "win32":
            return _kind_of(entry.stat(follow_symlinks=False))
        if entry.is_symlink():
            return "symlink"
        return "folder" if entry.is_dir(follow_symlinks=False) else "file"
    except OSError:
        return "unknown"


def is_link(path: str | Path) -> bool:
    """True for a symlink or junction, and for an entry that cannot be read."""
    return kind(path) in ("symlink", "junction", "unknown")


def walk(root: Path) -> Iterator[tuple[Path, list[str], list[str]]]:
    """`os.walk(root)` in name order that never enters a link below `root`.

    A link to a folder is listed among the folders; an unreadable folder is left out. As with
    `os.walk`, names removed from the folder list are not visited."""
    pending = [root]
    while pending:
        folder = pending.pop()
        folders: list[str] = []
        files: list[str] = []
        real: set[str] = set()
        try:
            with os.scandir(long_path(folder)) as entries:
                for entry in entries:
                    found = entry_kind(entry)
                    if found == "folder":
                        real.add(entry.name)
                    if found == "folder" or (found != "file" and _leads_to_folder(entry)):
                        folders.append(entry.name)
                    else:
                        files.append(entry.name)
        except OSError:
            continue
        folders.sort()
        files.sort()
        yield folder, folders, files
        pending.extend(folder / name for name in reversed(folders) if name in real)


def _leads_to_folder(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def obstacle(root: Path, folder: str, known: dict[str, Kind]) -> tuple[str, Kind] | None:
    """The first part of `folder` ("/" separated, below `root`) that is not a plain folder, with
    its kind; None when every part is one. `known` remembers answers between calls."""
    current = ""
    for part in folder.split("/") if folder else ():
        current = f"{current}/{part}" if current else part
        found = known.get(current)
        if found is None:
            found = known[current] = kind(root / current)
        if found != "folder":
            return current, found
    return None


def outside(path: Path, root: Path) -> bool:
    """True when the real location of `path` is not below `root`, or cannot be found out."""
    try:
        real = os.path.realpath(long_path(path), strict=True)
        base = os.path.realpath(long_path(root), strict=True)
    except (OSError, ValueError):
        return True
    return not within(real, base)


def within(real: str, base: str) -> bool:
    """True when `real` is `base` or below it; both are resolved paths."""
    inner, outer = (Path(os.path.normcase(plain_path(p))) for p in (real, base))
    return inner.is_relative_to(outer)


def junction_target(path: str | Path) -> str:
    """Where a junction points; "" when it cannot be read."""
    try:
        return plain_path(os.readlink(long_path(path)))
    except (OSError, ValueError):
        return ""


def can_make_junction(target: str) -> bool:
    """True for a target `make_junction` can point to: an existing folder on a drive letter."""
    return bool(_DRIVE_PATH.match(target)) and os.path.isdir(long_path(target))


def make_junction(target: str, path: str | Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(target, long_path(path))
    else:
        raise OSError("junctions exist only on Windows")


def remove_link(path: str | Path) -> None:
    """Removes the link itself, never what it points to; anything else is refused."""
    found = kind(path)
    if found == "junction":
        os.rmdir(long_path(path))
    elif found == "symlink":
        os.unlink(long_path(path))
    else:
        raise OSError(f"not a link: {path}")
