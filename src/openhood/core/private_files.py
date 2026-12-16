"""Owner-only storage for what Openhood keeps under `~/.openhood` (chats, prompts, images).

Folders are 0700 and new files 0600 whatever the umask says; on Windows the modes are ignored.
"""

import contextlib
import os
from collections.abc import Iterator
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


@contextmanager
def open_private(path: Path, *, append: bool = False) -> Iterator[IO[str]]:
    """Text file in a private folder; created 0600, never briefly wider. `append` keeps content."""
    private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    descriptor = os.open(path, flags, FILE_MODE)
    with os.fdopen(descriptor, "a" if append else "w", encoding="utf-8") as file:
        yield file


def write_private_bytes(path: Path, data: bytes) -> None:
    private_dir(path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
