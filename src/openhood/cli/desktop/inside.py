"""What goes to the model on every step, and how full the window is (pure reading).

`inside` answers "what did the model see?": the instruction sections, the open layers, the tool
list, with an estimated token count for each (characters / 4, labelled as an estimate) and the
window usage from the provider's own count. `meter` is the small live gauge of the title bar:
context fullness, tokens, cost and the plan limits. Nothing here changes the session.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime

from openhood.cli import copy
from openhood.cli.layer_menu import build_menu
from openhood.core.anatomy import Anatomy
from openhood.core.pruning import CHARS_PER_TOKEN
from openhood.llm.limits import LimitWindow
from openhood.tools.base import ToolSpec

WARN_AT = 60.0  # plan limits: warning colour from here, error colour from the next
DANGER_AT = 85.0
CONTEXT_WARN_AT = 70.0  # context fullness
CONTEXT_DANGER_AT = 90.0


def tokens_of(chars: int) -> int:
    return round(chars / CHARS_PER_TOKEN)


def tone_of(percent: float | None, warn: float, danger: float) -> str:
    if percent is None:
        return ""
    return "err" if percent > danger else "warn" if percent > warn else "ok"


@dataclass(frozen=True)
class SectionRow:
    kind: str
    label: str
    name: str
    source: str
    tokens: int


@dataclass(frozen=True)
class ToolRow:
    name: str
    description: str
    tokens: int


@dataclass(frozen=True)
class LimitRow:
    label: str
    percent: float | None
    detail: str
    resets: str
    tone: str


@dataclass
class Inside:
    sections: list[SectionRow] = field(default_factory=lambda: [])
    tools: list[ToolRow] = field(default_factory=lambda: [])
    fixed: int = 0  # tokens every call carries: instructions + tool schemas
    used: int | None = None
    window: int | None = None
    estimated: bool = False  # `used` is an estimate (the provider has not counted yet)


def section_rows(sections: list[tuple[str, str, str, int]]) -> list[SectionRow]:
    return [
        SectionRow(
            kind,
            copy.label_of(copy.SECTION_KINDS, kind),
            _name_of(kind, name),
            copy.SECTION_SOURCES.get(source, source),
            tokens_of(chars),
        )
        for kind, name, source, chars in sections
    ]


def _name_of(kind: str, name: str) -> str:
    """The section's name in Turkish where the code names it in English; files keep their name."""
    if kind == "layer":
        return copy.label_of(copy.LAYER_TITLES, name)
    if kind == "style":
        return copy.label_of(copy.STYLE_LABELS, name)
    return copy.SECTION_NAMES.get((kind, name), name)


def tool_rows(specs: list[ToolSpec]) -> list[ToolRow]:
    return [
        ToolRow(
            spec.name,
            copy.TOOL_DESCRIPTIONS.get(spec.name, copy.TOOL_DESCRIPTION_FALLBACK),
            tokens_of(len(spec.name) + len(spec.description) + len(json.dumps(spec.parameters))),
        )
        for spec in specs
    ]


def layer_rows(anatomy: Anatomy) -> list[dict[str, object]]:
    menu = build_menu(anatomy)
    return [
        {"name": r.name, "title": r.title, "detail": r.detail, "on": r.on, "group": r.group}
        for r in menu.rows
    ]


def limit_rows(windows: list[LimitWindow], now: datetime) -> list[LimitRow]:
    rows: list[LimitRow] = []
    for window in windows:
        resets = ""
        if window.resets_at is not None:
            resets = copy.desktop_resets(window.resets_at.astimezone(now.tzinfo).strftime("%H:%M"))
        rows.append(
            LimitRow(
                window.label,
                window.percent,
                window.detail,
                resets,
                tone_of(window.percent, WARN_AT, DANGER_AT),
            )
        )
    return rows


def context_view(used: int | None, window: int | None) -> dict[str, object] | None:
    if not used:
        return None
    percent = round(100 * used / window, 1) if window else None
    return {
        "used": used,
        "window": window,
        "percent": percent,
        "tone": tone_of(percent, CONTEXT_WARN_AT, CONTEXT_DANGER_AT),
    }
