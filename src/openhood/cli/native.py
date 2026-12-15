"""The part of the desktop entry that is independent of PySide6 and stays in strict mode.

Only pure functions live here (`Block`, `block_html`, `render_blocks`, `available()`); none
touches Qt, so pyright checks them with full type information in strict mode. The app itself is
`cli/desktop/` (its Qt modules are checked more loosely by `# pyright: basic` because PySide6 may
be missing and its types are then unknown). `run_native()` here is only a lazy forward to it, so
`cli/app.py` can always call `native.run_native(...)`.

PySide6 and qasync are optional (`[project.optional-dependencies] desktop`); this module can be
imported without either.
"""

import html
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.themes import DEFAULT_THEME, PALETTES

MISSING = copy.NATIVE_MISSING

# Color/style per block kind: the web UI's CSS language reduced to the subset Qt rich text
# supports (p/b + inline style).
_ROLE = copy.NATIVE_ROLES
_PALETTE = PALETTES[DEFAULT_THEME]
_PRIMARY = _PALETTE.primary
_MUTED = _PALETTE.muted
_DANGER = _PALETTE.error
_BORDER = _PALETTE.border


@dataclass
class Block:
    """One line/paragraph of the chat log; `text` may grow with streamed text."""

    kind: str  # "turn" | "user" | "agent" | "question" | "thought" | "note" | "note-error"
    text: str = ""


def available() -> bool:
    """Whether PySide6 and qasync can both be imported."""
    try:
        import PySide6.QtWidgets  # noqa: F401  # pyright: ignore[reportMissingImports,reportUnusedImport]
        import qasync  # noqa: F401  # pyright: ignore[reportMissingImports,reportMissingTypeStubs,reportUnusedImport]
    except ImportError:
        return False
    return True


def _escape(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


def block_html(block: Block) -> str:
    """HTML of one block; independent of Qt, testable by hand."""
    if block.kind == "turn":
        return (
            f'<p style="color:{_MUTED};font-weight:bold;margin:14px 0 4px;">'
            f"{_escape(block.text)}</p>"
        )
    if block.kind in ("note", "note-error"):
        color = _DANGER if block.kind == "note-error" else _MUTED
        return f'<p style="color:{color};font-size:90%;margin:2px 0;">{_escape(block.text)}</p>'
    if block.kind == "thought":
        return (
            f'<p style="color:{_MUTED};font-style:italic;font-size:90%;margin:4px 0;'
            f'border-left:2px solid {_BORDER};padding-left:8px;">{_escape(block.text)}</p>'
        )
    role = _ROLE.get(block.kind, block.kind)
    return (
        f'<p style="margin:10px 0 2px;"><b style="color:{_PRIMARY};">{role}</b></p>'
        f'<p style="margin:0 0 8px;">{_escape(block.text)}</p>'
    )


def render_blocks(blocks: list[Block]) -> str:
    """HTML of the whole log; redrawn on every change (fast enough for streaming)."""
    return "".join(block_html(b) for b in blocks)


def run_native(
    make_session: Callable[[httpx.AsyncClient], ChatSession],
    *,
    title: str = "Openhood",
    initial_task: str | None = None,
    make_session_in: Callable[[httpx.AsyncClient, Path], ChatSession] | None = None,
    remember_projects: bool = True,
) -> Path:
    """Opens the native window; returns the session log path when it closes.

    `make_session_in` builds a session in another project folder (the Projects page); without it
    the window works in the one project it was opened in. `remember_projects=False` (the demo)
    keeps the list of projects out of the user's file.

    `make_session` has the same signature as in `run_tui()` of `cli/tui/`, so the same
    `ChatSession` factories (e.g. `cli/app.py:chat_session`) can be passed directly. The real
    app is `cli/desktop/` (PySide6/qasync are imported only there, after `available()` has
    already checked).
    """
    from openhood.cli.desktop.window import run_desktop

    return run_desktop(
        make_session,
        title=title,
        initial_task=initial_task,
        make_session_in=make_session_in,
        remember_projects=remember_projects,
    )
