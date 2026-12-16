"""Local security hardening: credential paths, protected folders, hooks trust, secret env."""

from pathlib import Path

import pytest

from openhood.tools.base import ToolError, is_credential_path, resolve_inside


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.mark.parametrize(
    "name",
    [
        ".ssh/id_rsa",
        ".aws/credentials",
        ".gnupg/private-keys-v1.d/x.key",
        ".claude/.credentials.json",
        ".netrc",
        ".pgpass",
        ".config/gh/hosts.yml",
    ],
)
def test_known_credential_paths_are_refused(fake_home: Path, name: str) -> None:
    target = fake_home / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("secret", encoding="utf-8")
    assert is_credential_path(target)
    with pytest.raises(ToolError, match="credentials"):
        resolve_inside(fake_home, name)


def test_ordinary_home_files_are_not_credentials(fake_home: Path) -> None:
    (fake_home / "notes.txt").write_text("x", encoding="utf-8")
    assert not is_credential_path(fake_home / "notes.txt")
    assert resolve_inside(fake_home, "notes.txt") == (fake_home / "notes.txt").resolve()


# --- git calls made by the harness do not run project-controlled commands ------------------

import asyncio
import shutil
import subprocess
import sys

from openhood.core.environment import git_snapshot
from openhood.environments import worktrees as worktrees_module

needs_git = pytest.mark.skipif(
    shutil.which("git") is None or sys.platform == "win32", reason="needs git and POSIX sh"
)


def _repo(root: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root)]
    subprocess.run([*git, "init", "-q"], check=True)
    (root / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run([*git, "add", "a.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "first"], check=True)


@needs_git
def test_git_snapshot_does_not_run_core_fsmonitor(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    _repo(root)
    marker = tmp_path / "ran"
    subprocess.run(
        ["git", "-C", str(root), "config", "core.fsmonitor", f"touch {marker}; true #"], check=True
    )
    # Control: a plain `git status` does run it (the attack is real on this git).
    subprocess.run(["git", "-C", str(root), "status"], check=True, capture_output=True)
    assert marker.exists()
    marker.unlink()

    snapshot = asyncio.run(git_snapshot(root))

    assert snapshot is not None
    assert not marker.exists()


@needs_git
def test_worktree_add_does_not_run_the_post_checkout_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worktrees_module, "WORKTREES_HOME", tmp_path / "wt")
    root = tmp_path / "p"
    root.mkdir()
    _repo(root)
    marker = tmp_path / "hook-ran"
    hook = root / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    hook.chmod(0o755)

    assert worktrees_module.create_worktree(root) is not None
    assert not marker.exists()
