"""What goes to the model on every step, and how full the window is (pure reading).

`inside` answers "what did the model see?": the instruction sections, the open layers, the tool
list, with an estimated token count for each (characters / 4, labelled as an estimate) and the
window usage from the provider's own count. `meter` is the small live gauge of the title bar:
context fullness, tokens, cost and the plan limits. Nothing here changes the session.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from openhood.cli import copy
from openhood.cli.layer_menu import build_menu
from openhood.cli.summary import cost_text
from openhood.core.anatomy import Anatomy
from openhood.core.compaction import TRIGGER_SHARE
from openhood.core.pruning import CHARS_PER_TOKEN, PRUNE_THRESHOLD_TOKENS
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
    return copy.section_name(kind, name)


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
        "short": copy.desktop_context_short(used, window),
        "window": window,
        "percent": percent,
        "tone": tone_of(percent, CONTEXT_WARN_AT, CONTEXT_DANGER_AT),
        "sentence": copy.desktop_ring_text(percent) if percent is not None else "",
    }


def context_marks(anatomy: Anatomy, window: int | None) -> list[dict[str, object]]:
    """Where on the window an open layer steps in by itself: pruning at a token count, the
    summary at a share of the window. A closed layer or an unknown window has no mark."""
    if not window:
        return []
    found = {
        "context_prune": 100 * PRUNE_THRESHOLD_TOKENS / window if anatomy.context_prune else None,
        "compaction": 100 * TRIGGER_SHARE if anatomy.compaction else None,
    }
    return [
        {"layer": layer, "label": copy.DESKTOP_CONTEXT_MARKS[layer], "percent": round(at, 1)}
        for layer, at in found.items()
        if at is not None and at < 100
    ]


def step_series(calls: Sequence[tuple[int, float | None, int | None]]) -> dict[str, object]:
    """The per-step line: cost when any step has a price, else tokens, else nothing to draw.

    The peak is marked only when one step is clearly the biggest (not for a single step or a tie).
    """
    costs = [c for _, c, _ in calls if c]
    tokens = [t for _, _, t in calls if t]
    basis = "cost" if costs else "tokens" if tokens else None
    if basis is None:
        return {"basis": None, "points": [], "peak": None}
    rows = [
        (n, float(cost or 0) if basis == "cost" else float(used or 0), cost, used)
        for n, cost, used in calls
    ]

    def text(cost: float | None, used: int | None) -> str:
        return cost_text(cost or 0.0) if basis == "cost" else f"{used or 0:,}".replace(",", ".")

    top = max(value for _, value, _, _ in rows)
    best = [row for row in rows if row[1] == top]
    peak: dict[str, object] | None = None
    if len(rows) > 1 and len(best) == 1:
        n, _, cost, used = best[0]
        peak = {
            "n": n,
            "text": text(cost, used),
            "label": copy.desktop_peak_text(basis, n, text(cost, used)),
        }
    return {
        "basis": basis,
        "points": [{"n": n, "value": value, "text": text(c, u)} for n, value, c, u in rows],
        "peak": peak,
    }
