"""Unified diff of an edit_file / write_file call, with line numbers (pure; no widgets).

The file on disk is read before the tool runs, so the diff is what the call is about to change.
Markup colors are theme variables (`$success`, `$error`, `$text-muted`), not literals.
"""

import difflib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from textual.markup import escape

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.messages import ToolCall

CONTEXT = 3
MAX_FILE_BYTES = 1_000_000
EDIT_TOOLS = {"edit_file", "write_file"}


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "add", "del", "ctx" or "gap"
    number: int  # line number: in the new text, or the old one for deleted lines
    text: str


def _args(call: ToolCall) -> dict[str, object] | None:
    try:
        data: object = json.loads(call.arguments)
    except ValueError:
        return None
    return cast(dict[str, object], data) if isinstance(data, dict) else None


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def diff_lines(old: str, new: str, *, context: int = CONTEXT) -> list[DiffLine]:
    """Changed hunks with `context` unchanged lines around them; "gap" rows between hunks."""
    before, after = old.splitlines(), new.splitlines()
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    rows: list[DiffLine] = []
    for index, group in enumerate(matcher.get_grouped_opcodes(context)):
        if index:
            rows.append(DiffLine("gap", 0, ""))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                rows += [DiffLine("ctx", j1 + k + 1, after[j1 + k]) for k in range(j2 - j1)]
                continue
            if tag in {"replace", "delete"}:
                rows += [DiffLine("del", i1 + k + 1, before[i1 + k]) for k in range(i2 - i1)]
            if tag in {"replace", "insert"}:
                rows += [DiffLine("add", j1 + k + 1, after[j1 + k]) for k in range(j2 - j1)]
    return rows


def edit_diff(call: ToolCall, root: Path) -> list[DiffLine] | None:
    """The diff a write call would make, or None for other tools / unreadable arguments."""
    if call.name not in EDIT_TOOLS:
        return None
    args = _args(call)
    path = args.get("path") if args else None
    if args is None or not isinstance(path, str):
        return None
    current = _read(root / path)
    if call.name == "write_file":
        content = args.get("content")
        if not isinstance(content, str):
            return None
        return diff_lines(current or "", content)
    old, new = args.get("old_text"), args.get("new_text")
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    if current is not None and old in current:
        count = -1 if args.get("replace_all") else 1
        return diff_lines(current, current.replace(old, new, count))
    return diff_lines(old, new)  # the file or the text is not found: the bare change


def diff_stat(rows: list[DiffLine]) -> tuple[int, int]:
    return sum(r.kind == "add" for r in rows), sum(r.kind == "del" for r in rows)


def diff_markup(rows: list[DiffLine], *, limit: int | None = None) -> str:
    """Textual markup: `  12 + new line`, deleted lines in the error color, added in success."""
    width = max((len(str(r.number)) for r in rows), default=1)
    shown = rows if limit is None else rows[:limit]
    lines: list[str] = []
    for row in shown:
        if row.kind == "gap":
            lines.append(f"[$text-muted]{' ' * width}  {g.GAP}[/]")
            continue
        number = f"{row.number:>{width}}"
        body = escape(row.text)
        if row.kind == "add":
            lines.append(f"[$text-muted]{number}[/] [$success on $success 18%]+ {body}[/]")
        elif row.kind == "del":
            lines.append(f"[$text-muted]{number}[/] [$error on $error 18%]- {body}[/]")
        else:
            lines.append(f"[$text-muted]{number}[/]   {body}")
    if limit is not None and len(rows) > limit:
        lines.append(f"[$text-muted]{copy.more_lines(len(rows) - limit)}[/]")
    return "\n".join(lines)


def stat_text(rows: list[DiffLine]) -> str:
    added, removed = diff_stat(rows)
    return f"+{added} −{removed}"
