"""Status and UI glyphs: every front end (TUI, plain flow, live panel, report) shares one set.

Information is never carried by color alone (WCAG 1.4.1): each state has a glyph that also reads
in the colorblind theme. Changing a glyph means changing it here; no other file writes one
(tests/test_design_sources.py). `glyphs_json()` hands the set to the web pages.
"""

import json

OK = "✓"  # successful tool, finished step
FAIL = "✗"  # error
WARN = "!"  # warning (not a tool error, but needs attention)
INTERVENTION = "⚑"  # Openhood stepped in on the model (a layer)
RUNNING = "●"  # in progress
STEER = "↪"  # the user steered mid-turn
ASK = "?"  # permission or question pending
CURRENT = "▸"  # current plan step; collapsed group marker
PENDING = "·"  # pending plan step
SELECTED = "●"  # current choice in a list
SEPARATOR = "│"  # status line section divider
PROMPT = "›"  # user prompt marker
BRANCH = "⎇"  # git branch
ELLIPSIS = "…"  # a cut label
BAR_FULL = "▰"  # filled bar cell
BAR_EMPTY = "▱"  # empty bar cell
EXPANDED = "▾"  # expanded group marker
IMAGE = "▣"  # attached image
BULLET = "•"  # list entry in a question to the user
ALERT = "⚠"  # standalone caution (plain flow, dependency notes)
CLOSE = "×"  # close a tab
GAP = "⋮"  # skipped lines in a diff
EDITED = "✎"  # file the agent changed (side panel)
DOT = "●"  # transcript row bullet; its color says running / done / warning / error
CHILD = "⎿"  # result line under a transcript row
OFF = "○"  # layer or choice that is off
UPGRADE = "↑"  # a role model that lists above the main model
CHANGED = "≠"  # differs from the product default
FOCUS = "❯"  # focused option in an inline prompt
NAV_HOME = "⌂"  # desktop sidebar: one icon per page, so a narrow sidebar still reads
NAV_PROJECTS = "▦"
NAV_WORKSPACE = "▤"
NAV_REVIEW = "±"
NAV_TASKS = "☑"
NAV_TERMINAL = "›_"
NAV_MEMORY = "❖"
NAV_CUSTOM = "✎"
NAV_FILES = "▤"
NAV_SETTINGS = "⚙"
SIDEBAR_COLLAPSE = "«"
SIDEBAR_EXPAND = "»"
NEW = "+"  # a new session
SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")  # busy animation frames, ~10 fps

ALL = {
    "ok": OK,
    "fail": FAIL,
    "warn": WARN,
    "intervention": INTERVENTION,
    "running": RUNNING,
    "steer": STEER,
    "ask": ASK,
    "current": CURRENT,
    "pending": PENDING,
    "selected": SELECTED,
    "separator": SEPARATOR,
}


def glyphs_json() -> str:
    return json.dumps(ALL, ensure_ascii=False)
