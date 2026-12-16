"""Process-level hardening applied once at startup."""

import sys

PR_SET_DUMPABLE = 4


def make_undumpable() -> bool:
    """Linux: `prctl(PR_SET_DUMPABLE, 0)` makes /proc/<pid>/environ and /proc/<pid>/mem of this
    process unreadable to its own child commands (they run as the same user), so a model command
    cannot read the harness's environment (API keys) through `/proc/$PPID/environ`.

    Returns True when it took effect; silently False elsewhere or on failure."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False
