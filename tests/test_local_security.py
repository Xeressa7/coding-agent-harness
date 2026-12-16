"""Local security hardening: credential paths, protected folders, hooks trust, secret env."""

import asyncio
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from openhood.core.environment import git_snapshot
from openhood.environments import worktrees as worktrees_module
from openhood.environments.local import LocalEnvironment, command_environment, find_bash
from openhood.environments.processes import marked_pids
from openhood.tools.base import ToolError, is_credential_path, resolve_inside

pytestmark = pytest.mark.anyio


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


# --- secret filter, undumpable process, escaped children -------------------------------------

posix_bash = pytest.mark.skipif(
    find_bash() is None or sys.platform == "win32", reason="needs bash and POSIX"
)


@pytest.mark.parametrize(
    "name",
    [
        "OPENAI_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "DB_PASSWORD",
        "DB_PASS",
        "GOOGLE_CREDENTIALS",
        "DATABASE_URL",
        "SERVICE_SECRET",
    ],
)
def test_secret_looking_variables_are_not_passed_to_commands(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "hunter2")
    monkeypatch.setenv("GITHUB_TOKEN", "kept")
    monkeypatch.setenv("MONKEY", "ok")
    env = command_environment()
    assert name not in env
    assert env["GITHUB_TOKEN"] == "kept" and env["MONKEY"] == "ok"


_PROBE = textwrap.dedent(
    """
    import os, subprocess, sys
    if sys.argv[1] == "harden":
        from openhood.environments.hardening import make_undumpable
        make_undumpable()
    done = subprocess.run(
        ["bash", "-c", "cat /proc/$PPID/environ"], capture_output=True, text=True
    )
    print("LEAK" if "hunter2" in done.stdout else "SAFE")
    """
)


@posix_bash
@pytest.mark.skipif(not sys.platform.startswith("linux") or os.geteuid() == 0, reason="Linux user")
def test_a_command_cannot_read_the_harness_environment_through_proc(tmp_path: Path) -> None:
    def probe(mode: str) -> str:
        return subprocess.run(
            [sys.executable, "-c", _PROBE, mode],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PROBE_API_KEY": "hunter2"},  # /proc shows the startup environment
        ).stdout.strip()

    assert probe("plain") == "LEAK"  # the attack works without the hardening
    assert probe("harden") == "SAFE"


def _sleeping(seconds: int) -> list[int]:
    out = subprocess.run(
        ["pgrep", "-f", f"^sleep {seconds}$"], capture_output=True, text=True
    ).stdout
    return [int(p) for p in out.split()]


@posix_bash
async def test_shutdown_kills_kept_and_escaped_children(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)
    await env.run("sleep 7311 >/dev/null 2>&1 &", 10)  # kept: output redirected
    await env.run("setsid sleep 7312 >/dev/null 2>&1 < /dev/null &", 10)  # left its group
    assert _sleeping(7311) and _sleeping(7312)

    env.shutdown()
    time.sleep(0.3)

    assert not _sleeping(7311) and not _sleeping(7312)
    assert not marked_pids(env._run_id)


@posix_bash
async def test_an_escaped_process_holding_the_pipe_is_really_stopped(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)

    result = await env.run("setsid sleep 7313 & echo started", 10)

    assert result.left_behind and not result.survivors
    time.sleep(0.2)
    assert not _sleeping(7313)
    env.shutdown()
