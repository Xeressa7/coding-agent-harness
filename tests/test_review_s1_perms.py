"""S1 review guards: private files tighten existing modes, atomic writes keep temp modes."""

import os
import sys
from pathlib import Path

import pytest

from openhood.core import private_files
from openhood.core.private_files import open_private, write_private_bytes
from openhood.tools.base import write_text_atomic

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
posix_platform = pytest.mark.skipif(sys.platform == "win32", reason="POSIX tightens modes")


@posix_only
def test_open_private_append_tightens_an_existing_wide_file(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    path.write_text("old\n", encoding="utf-8")
    path.chmod(0o644)

    with open_private(path, append=True) as stream:
        stream.write("new\n")

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_text(encoding="utf-8") == "old\nnew\n"


@posix_only
def test_write_private_bytes_tightens_an_existing_wide_file(tmp_path: Path) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(b"old")
    path.chmod(0o644)

    write_private_bytes(path, b"new")

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_bytes() == b"new"


@posix_only
def test_atomic_write_has_the_private_mode_while_the_content_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secret.txt"
    path.write_text("old", encoding="utf-8")
    path.chmod(0o600)
    modes: list[int] = []
    real_fsync = os.fsync

    def spy(fd: int) -> None:
        modes.append(os.fstat(fd).st_mode & 0o777)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)

    write_text_atomic(path, "new")

    assert modes == [0o600]
    assert path.read_text(encoding="utf-8") == "new"
    assert path.stat().st_mode & 0o777 == 0o600


@posix_only
def test_atomic_write_keeps_an_existing_files_mode(tmp_path: Path) -> None:
    path = tmp_path / "wide.txt"
    path.write_text("old", encoding="utf-8")
    path.chmod(0o640)

    write_text_atomic(path, "new")

    assert path.read_text(encoding="utf-8") == "new"
    assert path.stat().st_mode & 0o777 == 0o640


@posix_only
def test_atomic_write_of_a_new_file_keeps_the_default_mode(tmp_path: Path) -> None:
    current = os.umask(0)
    os.umask(current)
    path = tmp_path / "fresh.txt"

    write_text_atomic(path, "new")

    assert path.read_text(encoding="utf-8") == "new"
    assert path.stat().st_mode & 0o777 == 0o666 & ~current


def test_atomic_write_works_without_fchmod_and_keeps_the_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "wide.txt"
    path.write_text("old", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o640)
    monkeypatch.delattr(os, "fchmod", raising=False)  # Windows (or a build without it)

    write_text_atomic(path, "new")

    assert path.read_text(encoding="utf-8") == "new"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o640


@posix_platform
def test_open_private_fails_closed_when_tightening_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "chats.json"
    path.write_text("old\n", encoding="utf-8")
    opened: list[int] = []
    closed: list[int] = []
    real_close = os.close

    def deny(fd: int, mode: int) -> None:
        opened.append(fd)
        raise PermissionError("cannot tighten")

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "fchmod", deny)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError), open_private(path) as stream:
        stream.write("new\n")

    assert path.read_text(encoding="utf-8") == "old\n"  # never truncated or written
    assert opened and closed.count(opened[0]) == 1


@posix_platform
def test_write_private_bytes_fails_closed_when_tightening_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(b"old")
    opened: list[int] = []
    closed: list[int] = []
    real_close = os.close

    def deny(fd: int, mode: int) -> None:
        opened.append(fd)
        raise PermissionError("cannot tighten")

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "fchmod", deny)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError):
        write_private_bytes(path, b"new")

    assert path.read_bytes() == b"old"
    assert opened and closed.count(opened[0]) == 1


def test_private_writes_ignore_tightening_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(private_files.sys, "platform", "win32")
    monkeypatch.delattr(os, "fchmod", raising=False)
    path = tmp_path / "log.jsonl"
    path.write_text("old\n", encoding="utf-8")
    wide = 0o644 if os.name != "nt" else 0
    if wide:
        path.chmod(wide)

    with open_private(path, append=True) as stream:
        stream.write("new\n")

    assert path.read_text(encoding="utf-8") == "old\nnew\n"
    if wide:
        assert path.stat().st_mode & 0o777 == wide  # Windows semantics: mode untouched
