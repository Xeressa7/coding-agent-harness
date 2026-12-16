"""Flags for git calls the harness makes itself.

A project's `.git/config` and hooks are untrusted input: `core.fsmonitor` or a hook runs an
arbitrary command on a plain `git status` or `git worktree add`. Every harness-internal git call
passes these flags first (`git <GIT_SAFE_ARGS> status ...`).
"""

import os

# os.devnull is NUL on Windows, /dev/null elsewhere.
GIT_SAFE_ARGS = ("-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}")
