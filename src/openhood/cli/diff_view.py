"""Unified diff of an edit_file / write_file call, with line numbers (pure; no widgets).

The file on disk is read before the tool runs, so the diff is what the call is about to change.
Content styles are theme variables (`$success`, `$error`, `$text-muted`), not literals.
"""

import difflib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from textual.content import Content

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.messages import ToolCall
from openhood.tools.base import split_lines

CONTEXT = 3
MAX_FILE_BYTES = 1_000_000
MAX_MATCH_LINES = 2000  # changed lines per side that are still matched line by line (O(n^2))
BLOCK_LINES = 200  # rows of a diff block when the caller sets no limit
MUTED = "$text-muted"
EDIT_TOOLS = {"edit_file", "write_file"}


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "add", "del", "ctx", "gap" or "note" (text only)
    number: int  # line number: in the new text, or the old one for deleted lines
    text: str


def _args(call: ToolCall) -> dict[str, object] | None:
    try:
        data: object = json.loads(call.arguments)
    except ValueError:
        return None
    return cast(dict[str, object], data) if isinstance(data, dict) else None


class _Current:
    """The file as it is now: its text, or why there is none."""

    def __init__(self, text: str | None = None, unreadable: int | None = None) -> None:
        self.text = text
        self.unreadable = unreadable  # bytes of a file that exists but cannot be shown


def _read(path: Path) -> _Current:
    try:
        size = path.stat().st_size
    except OSError:
        return _Current()  # no such file
    try:
        if size > MAX_FILE_BYTES:
            return _Current(unreadable=size)
        return _Current(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return _Current(unreadable=size)


def diff_lines(old: str, new: str, *, context: int = CONTEXT) -> list[DiffLine]:
    """Changed hunks with `context` unchanged lines around them; "gap" rows between hunks.

    Matching is quadratic, so a huge change is shown as one block of removed then added lines."""
    before, after = split_lines(old), split_lines(new)
    head = 0
    while head < min(len(before), len(after)) and before[head] == after[head]:
        head += 1
    tail = 0
    while tail < min(len(before), len(after)) - head and before[-1 - tail] == after[-1 - tail]:
        tail += 1
    if max(len(before), len(after)) - head - tail > MAX_MATCH_LINES:
        return _block(before, after, head, tail, context)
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


def _block(
    before: list[str], after: list[str], head: int, tail: int, context: int
) -> list[DiffLine]:
    start = max(0, head - context)
    rows = [DiffLine("ctx", k + 1, after[k]) for k in range(start, head)]
    rows += [DiffLine("del", k + 1, before[k]) for k in range(head, len(before) - tail)]
    rows += [DiffLine("add", k + 1, after[k]) for k in range(head, len(after) - tail)]
    rows += [
        DiffLine("ctx", k + 1, after[k])
        for k in range(len(after) - tail, min(len(after), len(after) - tail + context))
    ]
    return rows


def edit_diff(call: ToolCall, root: Path) -> list[DiffLine] | None:
    """The diff a write call would make, or None for other tools / unreadable arguments."""
    if call.name not in EDIT_TOOLS:
        return None
    args = _args(call)
    path = args.get("path") if args else None
    if args is None or not isinstance(path, str):
        return None
    found = _read(root / path)
    current = found.text
    if call.name == "write_file":
        content = args.get("content")
        if not isinstance(content, str):
            return None
        rows = diff_lines(current or "", content)
        if found.unreadable is not None:  # exists but cannot be diffed: the write replaces it
            rows.insert(0, DiffLine("note", 0, copy.diff_replaced_file(found.unreadable)))
        return rows
    old, new = args.get("old_text"), args.get("new_text")
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    if current is not None and old in current:
        count = -1 if args.get("replace_all") else 1
        return diff_lines(current, current.replace(old, new, count))
    return diff_lines(old, new)  # the file or the text is not found: the bare change


def diff_stat(rows: list[DiffLine]) -> tuple[int, int]:
    return sum(r.kind == "add" for r in rows), sum(r.kind == "del" for r in rows)


def diff_content(rows: list[DiffLine], *, limit: int | None = None) -> Content:
    """`  12 + new line`, deleted lines in the error color, added in success.

    Built from parts, never from markup: code lines may hold any bracket sequence."""
    width = max((len(str(r.number)) for r in rows), default=1)
    shown = rows if limit is None else rows[:limit]
    lines: list[Content] = []
    for row in shown:
        if row.kind == "gap":
            lines.append(Content.assemble((f"{' ' * width}  {g.GAP}", MUTED)))
            continue
        if row.kind == "note":
            lines.append(Content.assemble((row.text, MUTED)))
            continue
        number = (f"{row.number:>{width}}", MUTED)
        if row.kind == "add":
            lines.append(
                Content.assemble(number, " ", (f"+ {row.text}", "$success on $success 18%"))
            )
        elif row.kind == "del":
            lines.append(Content.assemble(number, " ", (f"- {row.text}", "$error on $error 18%")))
        else:
            lines.append(Content.assemble(number, f"   {row.text}"))
    if limit is not None and len(rows) > limit:
        lines.append(Content.assemble((copy.more_lines(len(rows) - limit), MUTED)))
    return Content("\n").join(lines)


def diff_block(rows: list[DiffLine], *, limit: int | None = BLOCK_LINES) -> Content:
    """The change summary line, then the diff (at most `limit` rows; None: all)."""
    return Content.assemble((stat_text(rows), MUTED), "\n", diff_content(rows, limit=limit))


def stat_text(rows: list[DiffLine]) -> str:
    added, removed = diff_stat(rows)
    return f"+{added} −{removed}"
