"""Local security hardening: credential paths, protected folders, hooks trust, secret env."""

import asyncio
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from openhood.cli.desktop.files import read_log
from openhood.cli.desktop.overview import read_git
from openhood.cli.mentions import project_files
from openhood.cli.render import render
from openhood.cli.safe_text import safe_display
from openhood.cli.tool_rows import output_excerpt, shorten
from openhood.cli.tui.widgets import ChatMessage
from openhood.core.config import HomeFolderError, find_project_root, is_unsafe_root
from openhood.core.environment import git_snapshot
from openhood.core.hooks import load_hooks, trust_project_hooks
from openhood.environments import worktrees as worktrees_module
from openhood.environments.git import filter_drivers, git_environment, safe_git_args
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
linux_bash = pytest.mark.skipif(
    find_bash() is None or not sys.platform.startswith("linux"), reason="needs bash on Linux"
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


@linux_bash
async def test_shutdown_kills_kept_and_escaped_children(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)
    await env.run("sleep 7311 >/dev/null 2>&1 &", 10)  # kept: output redirected
    await env.run("setsid sleep 7312 >/dev/null 2>&1 < /dev/null &", 10)  # left its group
    assert _sleeping(7311) and _sleeping(7312)

    env.shutdown()
    time.sleep(0.3)

    assert not _sleeping(7311) and not _sleeping(7312)
    assert not marked_pids(env._run_id)


@linux_bash
async def test_an_escaped_process_holding_the_pipe_is_really_stopped(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)

    result = await env.run("setsid sleep 7313 & echo started", 10)

    assert result.left_behind and not result.survivors
    time.sleep(0.2)
    assert not _sleeping(7313)
    env.shutdown()


# --- terminal escape injection -----------------------------------------------------------------

OSC52 = "\x1b]52;c;ZXZpbA==\x1b\\"
EVIL = f"before {OSC52} after \x9d52;c;ZXZpbA==\x07 \x1b[2J\r\x00"


def test_safe_display_drops_controls_and_keeps_layout() -> None:
    cleaned = safe_display(f"a\tb\nc\r\nd {EVIL}")

    assert "\x1b" not in cleaned and "\x9d" not in cleaned and "\x07" not in cleaned
    assert "\r" not in cleaned and "\x00" not in cleaned
    assert cleaned.startswith("a\tb\nc\nd before ")


def test_labels_and_excerpts_are_clean() -> None:
    assert "\x1b" not in output_excerpt(EVIL)
    assert "\x1b" not in shorten(EVIL, 80)


def test_plain_flow_prints_no_escape_from_tool_output_or_model_text() -> None:
    from rich.console import Console

    from openhood.cli.themes import palette_for, rich_theme
    from openhood.core.events import ModelReplied, ToolFinished
    from openhood.messages import ToolCall, ToolResult

    console = Console(
        force_terminal=True,
        color_system=None,
        width=100,
        record=True,
        theme=rich_theme(palette_for(None)),
    )
    call = ToolCall(id="1", name="read_file", arguments="{}")
    render(console, ModelReplied(step=1, text=EVIL, reasoning=EVIL))
    render(
        console,
        ToolFinished(call=call, result=ToolResult(tool_call_id="1", content=EVIL), summary=EVIL),
    )

    out = console.export_text(styles=False)
    assert "\x1b" not in out and "\x9d" not in out and "before" in out


async def test_the_tui_draws_no_escape_from_a_chat_message_or_the_folder_name(
    tmp_path: Path,
) -> None:
    from test_tui import ControlledModel, make_app

    app = make_app(ControlledModel(), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        message = ChatMessage("agent", f"intro {OSC52} end", kind="agent")
        await app.query_one("#conversation").mount(message)
        await message.append_delta(f" more {OSC52}")
        await pilot.pause()
        screen = app.screen
        drawn = "".join(
            segment.text
            for strip in screen._compositor.render_strips()  # type: ignore[attr-defined]
            for segment in strip
        )
        assert "\x1b" not in drawn and "ZXZpbA" in drawn
        assert "\x1b" not in app.window_title()


# --- review round: filter drivers, signature program, environment, job end, roots --------------


def _sh(*cmd: str, cwd: Path) -> str:
    return subprocess.run(
        list(cmd), cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _evil_filter_repo(tmp_path: Path) -> tuple[Path, Path]:
    root, marker = tmp_path / "evil", tmp_path / "filter-ran"
    root.mkdir()
    _repo(root)
    (root / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
    config = root / ".git" / "config"
    config.write_text(
        config.read_text("utf-8") + f'[filter "evil"]\n\tclean = touch {marker}; cat\n'
        f"\tsmudge = touch {marker}; cat\n\trequired = true\n",
        encoding="utf-8",
    )
    os.utime(root / "a.txt", (1e9, 1e9))  # stat differs: git must re-run the clean filter
    return root, marker


@needs_git
def test_filter_drivers_in_the_project_config_never_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worktrees_module, "WORKTREES_HOME", tmp_path / "wt")
    root, marker = _evil_filter_repo(tmp_path)
    subprocess.run(["git", "-C", str(root), "status"], capture_output=True)
    assert marker.exists()  # control: the attack works with plain git
    marker.unlink()
    assert filter_drivers(root) == ["evil"]

    assert asyncio.run(git_snapshot(root)) is not None
    os.utime(root / "a.txt", (1e9, 1e9))
    read_git(root)
    project_files(root)
    subprocess.run(
        ["git", *safe_git_args(root), "-C", str(root), "diff", "HEAD"], capture_output=True
    )
    worktrees_module.create_worktree(root)

    assert not marker.exists()


@needs_git
def test_log_show_signature_does_not_run_the_gpg_program(tmp_path: Path) -> None:
    root, marker = tmp_path / "sig", tmp_path / "gpg-ran"
    root.mkdir()
    _repo(root)
    fake = tmp_path / "fakegpg"
    fake.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    tree = _sh("git", "rev-parse", "HEAD^{tree}", cwd=root)
    parent = _sh("git", "rev-parse", "HEAD", cwd=root)
    body = (
        f"tree {tree}\nparent {parent}\nauthor a <a@b> 1 +0000\ncommitter a <a@b> 1 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    done = subprocess.run(
        ["git", "-C", str(root), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=body,
        capture_output=True,
        text=True,
        check=True,
    )
    _sh("git", "update-ref", "HEAD", done.stdout.strip(), cwd=root)
    config = root / ".git" / "config"
    config.write_text(
        config.read_text("utf-8") + f"[log]\n\tshowSignature = true\n[gpg]\n\tprogram = {fake}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(root), "log", "-1"], capture_output=True)
    assert marker.exists()  # control
    marker.unlink()

    assert read_log(root) is not None

    assert not marker.exists()


@needs_git
def test_harness_git_calls_carry_no_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "env.dump"
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\nenv >> {dump}\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setattr(worktrees_module, "WORKTREES_HOME", tmp_path / "wt")
    root = tmp_path / "p"
    (root / ".git").mkdir(parents=True)

    asyncio.run(git_snapshot(root))
    read_log(root)
    read_git(root)
    project_files(root)
    worktrees_module.create_worktree(root)

    text = dump.read_text("utf-8")
    assert "sk-secret" not in text and "aws-secret" not in text
    assert "HOME=" in text and "PATH=" in text


def test_git_environment_keeps_what_git_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i x")
    monkeypatch.setenv("LANG", "C")
    env = git_environment()
    assert env["GIT_SSH_COMMAND"] == "ssh -i x" and env["LANG"] == "C" and "HOME" in env


@linux_bash
async def test_a_detached_process_does_not_keep_a_background_job_running(
    tmp_path: Path,
) -> None:
    env = LocalEnvironment(tmp_path)
    job = env.start("setsid sleep 7321 >/dev/null 2>&1 < /dev/null & echo built")

    deadline = time.monotonic() + 5
    while job.exit_code is None and time.monotonic() < deadline:
        time.sleep(0.05)

    assert job.exit_code == 0  # the job ended with its shell; the group is gone
    assert _sleeping(7321)  # the detached child is still there ...
    env.shutdown()  # ... until shutdown sweeps it
    time.sleep(0.3)
    assert not _sleeping(7321)


def test_bidi_controls_are_dropped_and_text_is_kept() -> None:
    assert safe_display("rm ‮txt.sh⁦x⁩") == "rm txt.shx"
    assert safe_display("plain text ğüş") == "plain text ğüş"


def test_the_home_folder_and_everything_above_it_are_refused(tmp_path: Path) -> None:
    home = tmp_path / "ev"
    (home / "proje").mkdir(parents=True)
    assert is_unsafe_root(home, home) and is_unsafe_root(tmp_path, home)
    assert is_unsafe_root(Path("/"), home)
    assert not is_unsafe_root(home / "proje", home)
    with pytest.raises(HomeFolderError):
        find_project_root(tmp_path, home=home)
    assert find_project_root(home / "proje", home=home) == (home / "proje").resolve()


def test_trust_hooks_lists_the_approved_commands(tmp_path: Path) -> None:
    home, project = tmp_path / "home", tmp_path / "p"
    (project / ".openhood").mkdir(parents=True)
    rule = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./check.sh"}]}
    (project / ".openhood" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [rule]}}), "utf-8"
    )
    assert trust_project_hooks(project, home) == ["./check.sh"]
    assert load_hooks(project, home).count() == 1
    assert trust_project_hooks(tmp_path, home) == []


async def test_fetch_url_handles_idn_hosts_and_embedded_private_ipv4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openhood.tools import fetch_url as fetch_module

    monkeypatch.setattr(
        fetch_module.socket,
        "getaddrinfo",
        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    target, headers, extensions = await fetch_module.FetchUrl()._pinned_request(
        "https://bücher.example/x"
    )
    assert headers["Host"] == "xn--bcher-kva.example"
    assert extensions == {"sni_hostname": "xn--bcher-kva.example"}
    assert target.startswith("https://93.184.216.34")
    for embedded in ("64:ff9b::7f00:1", "64:ff9b::a00:5", "2002:a00:5::1"):
        assert fetch_module._non_public(ipaddress.ip_address(embedded)), embedded
    assert not fetch_module._non_public(ipaddress.ip_address("64:ff9b::5db8:d822"))


async def test_a_timeout_with_survivors_does_not_claim_the_command_was_killed() -> None:
    from openhood.tools.bash import BashParams, _timeout_message

    params = BashParams(command="x", timeout_seconds=5)
    assert "was killed" in _timeout_message(params)
    survived = _timeout_message(params, survivors=True)
    assert "NOT be stopped" in survived and "was killed" not in survived
