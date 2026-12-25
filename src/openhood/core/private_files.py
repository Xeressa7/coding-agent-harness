"""Owner-only storage for what Openhood keeps under `~/.openhood` (chats, prompts, images).

Folders are 0700 and new files 0600 whatever the umask says; on Windows the modes are ignored.
"""

import contextlib
import errno
import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

DIR_MODE = 0o700
FILE_MODE = 0o600


def private_dir(path: Path) -> None:
    """Creates the folder (and any missing parents) 0700; an existing `path` is tightened too."""
    missing = [p for p in (path, *path.parents) if not p.exists()]
    path.mkdir(parents=True, exist_ok=True)
    for folder in (*missing, path):
        with contextlib.suppress(OSError):  # a file system without POSIX modes
            folder.chmod(DIR_MODE)


def write_flags(*, append: bool = False) -> int:
    """`os.open` flags; O_BINARY keeps Windows from translating newlines under our own fdopen."""
    mode = os.O_APPEND if append else os.O_TRUNC
    return os.O_WRONLY | os.O_CREAT | mode | getattr(os, "O_BINARY", 0)


def _tighten(descriptor: int) -> None:
    """Applies 0600 to an already-open file: `os.open(path, ..., 0600)` only covers a new file.

    On Windows modes are ignored. On POSIX a failure is fatal: the fd is closed by the caller
    and nothing is written through a file that stayed wider than 0600."""
    if sys.platform == "win32":
        return
    fchmod = getattr(os, "fchmod", None)
    if fchmod is None:
        raise OSError(errno.ENOSYS, "fchmod is unavailable; refusing to write a private file")
    fchmod(descriptor, FILE_MODE)


def _open_untruncated(path: Path, *, append: bool) -> int:
    """Opens for writing without truncating yet: tighten first, truncate only on success."""
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
    flags |= os.O_APPEND if append else 0
    return os.open(path, flags, FILE_MODE)


@contextmanager
def open_private(path: Path, *, append: bool = False, make_dir: bool = True) -> Generator[IO[str]]:
    """Text file in a private folder; created 0600, never briefly wider. `append` keeps content."""
    if make_dir:
        private_dir(path.parent)
    descriptor = _open_untruncated(path, append=append)
    try:
        _tighten(descriptor)
        if not append:
            os.ftruncate(descriptor, 0)
        with os.fdopen(descriptor, "a" if append else "w", encoding="utf-8", newline="\n") as file:
            descriptor = -1
            yield file
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def write_private_bytes(path: Path, data: bytes) -> None:
    private_dir(path.parent)
    descriptor = _open_untruncated(path, append=False)
    try:
        _tighten(descriptor)
        os.ftruncate(descriptor, 0)
        with os.fdopen(descriptor, "wb") as file:
            descriptor = -1
            file.write(data)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
