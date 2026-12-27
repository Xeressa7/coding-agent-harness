"""Environment section (`environment` layer): where and on what the agent works.

Appended to the instructions once per session, after the project sections and before the
reply-language line. The stable lines come first (cwd, OS, shell, date, model), the git snapshot
last, so the prefix up to the snapshot is identical for every session in one project and the
system message is never rewritten mid-session (the prompt cache stays valid).
"""

import asyncio
import contextlib
import platform
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from openhood.environments.git import git_environment, git_program, safe_git_args

GIT_TIMEOUT_SECONDS = 3


@dataclass(frozen=True)
class GitSnapshot:
    """`git status` at session start; later changes are not tracked."""

    branch: str  # "HEAD (detached)" when no branch is checked out
    changed: int  # paths with uncommitted changes (staged, unstaged or untracked)


def parse_status(output: str) -> GitSnapshot | None:
    """`git status --porcelain=v1 -b` output -> snapshot; None when it is not a status."""
    lines = output.splitlines()
    if not lines or not lines[0].startswith("## "):
        return None
    head = lines[0][3:]
    if head.startswith("No commits yet on "):
        branch = head.removeprefix("No commits yet on ")
    elif head.startswith("HEAD (no branch)"):
        branch = "HEAD (detached)"
    else:
        branch = head.split("...", 1)[0]
    return GitSnapshot(branch=branch, changed=sum(1 for line in lines[1:] if line.strip()))


async def git_snapshot(root: Path) -> GitSnapshot | None:
    """None when `root` is not inside a git repository, git is missing or it times out."""
    try:
        safe = await asyncio.to_thread(safe_git_args, root)
        process = await asyncio.create_subprocess_exec(
            git_program(),
            *safe,
            "-C",
            str(root),
            "status",
            "--porcelain=v1",
            "-b",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=git_environment(),
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(process.communicate(), GIT_TIMEOUT_SECONDS)
    except TimeoutError:
        # `wait_for` cancels `communicate`, not the child: a stuck git would outlive us.
        with contextlib.suppress(ProcessLookupError):  # it exited between timeout and kill
            process.kill()
        await process.wait()
        return None
    if process.returncode != 0:
        return None
    return parse_status(out.decode("utf-8", errors="replace"))


def os_label() -> str:
    system = platform.system() or sys.platform
    release = platform.release()
    return f"{system} {release}".strip()


def shell_line(*, has_shell: bool, windows: bool) -> str | None:
    """How the shell tool runs commands; None when the agent has no shell tool."""
    if not has_shell:
        return None
    if windows:
        return (
            "- Shell: bash from Git for Windows (not PowerShell or cmd). Write POSIX shell "
            "commands with forward-slash paths; PowerShell and cmd syntax will not work."
        )
    return "- Shell: bash."


def environment_text(
    root: Path,
    *,
    model: str | None,
    today: date,
    git: GitSnapshot | None,
    has_shell: bool,
    windows: bool | None = None,
) -> str:
    """The section body; `git` is None for a directory that is not a repository."""
    is_windows = sys.platform == "win32" if windows is None else windows
    lines = [
        "# Environment",
        f"- Working directory: {root}",
        f"- OS: {os_label()}",
        shell_line(has_shell=has_shell, windows=is_windows),
        f"- Today's date: {today.isoformat()}",
        f"- Model: {model}" if model else None,
    ]
    if git is None:
        lines.append("- Git repository: no")
    else:
        state = f"{git.changed} paths with uncommitted changes" if git.changed else "clean"
        lines.append(f"- Git repository: yes, branch {git.branch}, {state} (at session start)")
    return "\n".join(line for line in lines if line)


def with_model(text: str, model: str | None) -> str:
    """The section with only its model line replaced; the rest (date, git snapshot) is kept.

    The section is built once per session. A model or effort switch rebuilds the agent, and
    rebuilding it from the live repository would rewrite the system message and break the
    prompt cache (and "at session start" would no longer be true)."""
    lines = [line for line in text.splitlines() if not line.startswith("- Model: ")]
    if model:
        git = next((i for i, line in enumerate(lines) if line.startswith("- Git repository")), None)
        lines.insert(len(lines) if git is None else git, f"- Model: {model}")
    return "\n".join(lines)
