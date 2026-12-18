"""What the sidebar's session list shows, as plain data.

Open sessions are grouped by what they need from the user (waiting for an answer, working, idle),
pinned ones come first, and a search box narrows everything by words in the session's text. The
window only draws these rows. Pins are remembered in a small file of their own.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from openhood.core.config import OPENHOOD_HOME

PINS_FILE = OPENHOOD_HOME / "pins.json"
MAX_PINS = 100
STATE_ORDER = ("running", "waiting", "idle")  # the running one first, then what waits for the user


@dataclass(frozen=True)
class SessionRow:
    """One session in the list: an open tab (`index` set) or a saved one (`index` None)."""

    key: str  # the log path: it names the session whether it is open or saved
    title: str
    first: str  # the first task, for the tooltip and the search
    state: str  # idle | running | waiting for an open tab, "" for a saved one
    project: str
    changed: int = 0  # files the agent changed (open tabs only)
    index: int | None = None


@dataclass(frozen=True)
class Group:
    key: str  # pinned | waiting | running | idle | recent
    rows: list[SessionRow]


def matches(row: SessionRow, query: str) -> bool:
    text = f"{row.title} {row.first} {row.project}".casefold()
    return all(word in text for word in query.casefold().split())


def build_groups(
    open_rows: list[SessionRow], saved: list[SessionRow], pins: set[str], query: str = ""
) -> list[Group]:
    """Pinned first, then the open ones by state, then the project's other saved sessions."""
    open_rows = [r for r in open_rows if matches(r, query)]
    saved = [r for r in saved if matches(r, query)]
    pinned = [r for r in (*open_rows, *saved) if r.key in pins]
    groups = [Group("pinned", pinned)] if pinned else []
    for state in STATE_ORDER:
        rows = [r for r in open_rows if r.state == state and r.key not in pins]
        if rows:
            groups.append(Group(state, rows))
    rest = [r for r in saved if r.key not in pins]
    if rest:
        groups.append(Group("recent", rest))
    return groups


def load_pins(file: Path) -> set[str]:
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {p for p in raw if isinstance(p, str)} if isinstance(raw, list) else set()  # pyright: ignore[reportUnknownVariableType]


def save_pins(pins: set[str], file: Path) -> bool:
    """Writes the list through a temp file so a crash cannot leave half of it. False on failure."""
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(sorted(pins)[:MAX_PINS]), encoding="utf-8")
        os.replace(temp, file)
    except OSError:
        return False
    return True
