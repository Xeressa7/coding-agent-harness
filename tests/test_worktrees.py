"""`create_worktree`/`remove_worktree`: alt ajan izolasyonunun git tarafı."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from openhood.environments import worktrees as worktrees_module
from openhood.environments.worktrees import create_worktree, remove_worktree

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git yok")


def _git_repo(root: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root)]
    subprocess.run([*git, "init", "-q"], check=True)
    (root / "a.txt").write_text("merhaba\n", encoding="utf-8")
    subprocess.run([*git, "add", "a.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "ilk"], check=True)


def _worktree_list(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "worktree", "list"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_creates_a_real_worktree_from_head(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)

    worktree = create_worktree(root)

    assert worktree is not None
    assert worktree.is_relative_to(worktrees_module.WORKTREES_HOME)
    assert (worktree / "a.txt").read_text(encoding="utf-8") == "merhaba\n"
    assert worktree.as_posix() in _worktree_list(root)  # git her zaman "/" ile yazar


def test_two_worktrees_from_the_same_project_do_not_collide(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)

    first = create_worktree(root)
    second = create_worktree(root)

    assert first is not None and second is not None
    assert first != second
    assert first.exists() and second.exists()


def test_remove_worktree_deletes_the_directory_and_the_git_record(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)
    worktree = create_worktree(root)
    assert worktree is not None

    remove_worktree(root, worktree)

    assert not worktree.exists()
    assert worktree.as_posix() not in _worktree_list(root)


def test_remove_worktree_discards_uncommitted_changes_without_raising(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)
    worktree = create_worktree(root)
    assert worktree is not None
    (worktree / "yeni.txt").write_text("alt ajanın yazdığı\n", encoding="utf-8")

    remove_worktree(root, worktree)  # --force: kirli worktree yine de kaldırılır, raise yok

    assert not worktree.exists()


def test_returns_none_when_not_a_git_repo(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()

    assert create_worktree(root) is None


def test_returns_none_when_the_repo_has_no_commits_yet(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), "init", "-q"],
        check=True,
    )

    assert create_worktree(root) is None


def test_remove_worktree_on_an_already_gone_path_does_not_raise(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)

    remove_worktree(root, root / "hiç-var-olmamış")  # raise yok, sessizce yutar


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
def test_worktree_folders_are_private(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)

    worktree = create_worktree(root)

    assert worktree is not None
    assert worktrees_module.WORKTREES_HOME.stat().st_mode & 0o777 == 0o700
    assert worktree.parent.stat().st_mode & 0o777 == 0o700
    assert worktree.stat().st_mode & 0o777 == 0o700  # kaynak kod başka kullanıcıya kapalı


def test_a_stale_worktree_from_a_crashed_run_is_swept(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    _git_repo(root)
    stale = create_worktree(root)
    survivor = create_worktree(root)
    assert stale is not None and survivor is not None
    old = time.time() - worktrees_module.STALE_AFTER_SECONDS - 60
    os.utime(stale, (old, old))

    fresh = create_worktree(root)

    assert fresh is not None
    assert not stale.exists()  # çökmüş koşunun artığı süpürüldü
    assert stale.as_posix() not in _worktree_list(root)  # kaydı da gitti
    assert survivor.exists() and fresh.exists()  # taze kardeşler duruyor
