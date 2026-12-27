"""Flags and environment for git calls the harness makes itself.

A project's `.git/config`, `.gitattributes` and hooks are untrusted input: `core.fsmonitor`, a hook,
a `filter.<name>.clean|smudge|process` driver or a signature program runs an arbitrary command on a
plain `git status`, `git diff`, `git log` or `git worktree add`. Every harness-internal git call
passes `safe_git_args(repo)` first (`git <args> status ...`) and runs with `git_environment()`.
"""

import os
import subprocess
from functools import lru_cache
from pathlib import Path

from openhood.environments.local import command_environment
from openhood.environments.processes import NO_CURRENT_FOLDER, find_program

# os.devnull is NUL on Windows, /dev/null elsewhere.
GIT_SAFE_ARGS = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "log.showSignature=false",
    "-c",
    "credential.helper=",
)
_FILTER_KEYS = ("clean", "smudge", "process")
_TRUSTED_SCOPES = ("system", "global")


def git_program() -> str:
    """git's full path. A bare "git" would start a `git.exe` lying in the current folder on
    Windows. FileNotFoundError when it is not on PATH, as starting it would raise."""
    return _git_on(os.environ.get("PATH", os.defpath))


@lru_cache(maxsize=8)
def _git_on(path: str) -> str:
    found = find_program("git.exe" if os.name == "nt" else "git", path)
    if found is None:
        raise FileNotFoundError("git")
    return found


def git_environment() -> dict[str, str]:
    """Environment of a harness git call: secrets filtered (a model command can read the
    environment of any process of the same user), the rest (HOME, PATH, GIT_*, LANG) kept."""
    own = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    return {**command_environment(), **own, **NO_CURRENT_FOLDER}


def filter_drivers(repo: Path) -> list[str]:
    """Names of the filter drivers configured for `repo`, except a user-level `lfs`.

    Reading the config never runs anything. A driver configured by the project could, so each
    one is switched off by `safe_git_args`."""
    try:
        done = subprocess.run(
            [
                git_program(),
                *GIT_SAFE_ARGS,
                "-C",
                str(repo),
                "config",
                "--show-scope",
                "-z",
                "--get-regexp",
                r"^filter\.",
            ],
            capture_output=True,
            timeout=5,
            check=False,
            env=git_environment(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    names: list[str] = []
    parts = done.stdout.decode("utf-8", "replace").split("\0")  # scope, "key\nvalue", scope, ...
    for scope, entry in zip(parts[0::2], parts[1::2], strict=False):
        key = entry.split("\n", 1)[0]
        if not key.startswith("filter.") or "." not in key[len("filter.") :]:
            continue
        name = key[len("filter.") :].rsplit(".", 1)[0]
        if name == "lfs" and scope in _TRUSTED_SCOPES:
            continue
        if name not in names:
            names.append(name)
    return names


def safe_git_args(repo: Path | None = None) -> tuple[str, ...]:
    """`GIT_SAFE_ARGS` plus, when `repo` is given, an emptied clean/smudge/process for every
    filter driver its config defines."""
    if repo is None:
        return GIT_SAFE_ARGS
    extra: list[str] = []
    for name in filter_drivers(repo):
        for key in _FILTER_KEYS:
            extra += ["-c", f"filter.{name}.{key}="]
        extra += ["-c", f"filter.{name}.required=false"]  # an emptied required filter must not fail
    return (*GIT_SAFE_ARGS, *extra)
