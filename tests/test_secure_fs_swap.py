"""secure_fs: a folder swapped for a link between the check and the use never leads outside."""

import os
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest

from openhood.core import secure_fs
from openhood.environments import links

Link = Callable[[Path, Path], None]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows file handles")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "project" / "f").mkdir(parents=True)
    return tmp_path / "project"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    (tmp_path / "outside").mkdir()
    return tmp_path / "outside"


def swap_before(
    call: str, root: Path, outside: Path, link: Link, monkeypatch: pytest.MonkeyPatch
) -> dict[str, bool]:
    """The first `os.<call>` finds the folder `f` already replaced by a link to `outside`."""
    real = getattr(os, call)
    state = {"tried": False, "swapped": False}

    def swapping(*args: object, **kwargs: object) -> object:
        if not state["tried"]:
            state["tried"] = True
            with suppress(PermissionError):  # Windows: the folder is held open
                (root / "f").rename(root / "moved")
                link(outside, root / "f")
                state["swapped"] = True
        return real(*args, **kwargs)

    monkeypatch.setattr(os, call, swapping)
    return state


def test_a_read_after_the_swap_returns_nothing(
    root: Path, outside: Path, dir_link: Link, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "f" / "n.md").write_text("inside", encoding="utf-8")
    (outside / "n.md").write_text("SECRET", encoding="utf-8")
    assert secure_fs.read_text(root, "f/n.md") == "inside"
    state = swap_before("open", root, outside, dir_link, monkeypatch)
    assert secure_fs.read_text(root, "f/n.md") is None
    assert state["swapped"]


@pytest.mark.parametrize("exclusive", [False, True])
@pytest.mark.parametrize("call", ["open", "lstat", "mkdir", "replace", "rename"])
def test_a_write_never_lands_outside(
    root: Path,
    outside: Path,
    dir_link: Link,
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    exclusive: bool,
) -> None:
    (root / "f" / "sub").mkdir()
    (outside / "sub").mkdir()
    swap_before(call, root, outside, dir_link, monkeypatch)
    with suppress(OSError):
        secure_fs.write_text(root, "f/sub/x.txt", "data", mkdirs=True, exclusive=exclusive)
    assert not [p for p in outside.rglob("*") if p.is_file()]


@windows_only
@pytest.mark.parametrize("exclusive", [False, True])
def test_the_new_file_is_checked_before_anything_is_written(
    root: Path, outside: Path, dir_link: Link, monkeypatch: pytest.MonkeyPatch, exclusive: bool
) -> None:
    """The second guard alone: here the folder can be swapped although it is held."""
    monkeypatch.setattr(secure_fs, "_SHARE", 7)
    written: list[str] = []
    monkeypatch.setattr(secure_fs, "_write_descriptor", lambda *args: written.append("x"))
    state = swap_before("open", root, outside, dir_link, monkeypatch)
    with pytest.raises(OSError):
        secure_fs.write_text(root, "f/x.txt", "data", exclusive=exclusive)
    assert state["swapped"] and not written and not list(outside.iterdir())


def test_a_link_out_is_refused_and_a_plain_write_works(
    root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "out")
    with pytest.raises(OSError):
        secure_fs.write_text(root, "out/x.txt", "data")
    with pytest.raises(OSError):
        secure_fs.write_text(root, "out/new/x.txt", "data", mkdirs=True)
    assert not list(outside.iterdir())
    secure_fs.write_text(root, "a/b/x.txt", "bir\n", mkdirs=True)
    secure_fs.write_text(root, "a/b/x.txt", "iki\n")
    assert (root / "a" / "b" / "x.txt").read_bytes() == b"iki\n"
    assert [p.name for p in (root / "a" / "b").iterdir()] == ["x.txt"]  # no temp file left
    with pytest.raises(FileExistsError):
        secure_fs.write_text(root, "a/b/x.txt", "", exclusive=True)
    (root / "a").rename(root / "c")  # no folder is held afterwards


def test_a_path_past_260_characters_can_be_written_and_read(root: Path) -> None:
    rel = "/".join(["d" * 40] * 7) + "/x.txt"
    secure_fs.write_text(root, rel, "deep", mkdirs=True)
    assert secure_fs.read_text(root, rel) == "deep" and secure_fs.is_regular(root, rel)
    assert links.kind(root / rel) == "file"
