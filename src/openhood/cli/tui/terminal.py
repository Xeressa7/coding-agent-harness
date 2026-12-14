"""Terminal escape sequences: desktop alerts."""

import os
from collections.abc import Mapping

OSC9_TERMINALS = {"iTerm.app", "WezTerm", "ghostty"}


def alert_sequence(text: str, env: Mapping[str, str] | None = None) -> str:
    """OSC 9 desktop notification for terminals known to show it; the bell for the rest."""
    env = os.environ if env is None else env
    if env.get("TERM_PROGRAM") in OSC9_TERMINALS:
        clean = "".join(c for c in text if c.isprintable())
        return f"\x1b]9;{clean}\x07"
    return "\a"
