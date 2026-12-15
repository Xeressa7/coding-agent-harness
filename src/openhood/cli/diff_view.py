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

CONTEXT = 3
MAX_FILE_BYTES = 1_000_000
MUTED = "$text-muted"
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


def _matcher(before: list[str], after: list[str]) -> difflib.SequenceMatcher[str]:
    """A matcher whose blocks were found on the part that differs: the equal first and last lines
    are matched directly, so a one-line edit in a long file costs nothing."""
    head = 0
    while head < min(len(before), len(after)) and before[head] == after[head]:
        head += 1
    tail = 0
    while tail < min(len(before), len(after)) - head and before[-1 - tail] == after[-1 - tail]:
        tail += 1
    inner = difflib.SequenceMatcher(
        None, before[head : len(before) - tail], after[head : len(after) - tail], autojunk=False
    )
    blocks = [(0, 0, head)] if head else []
    for a, b, size in inner.get_matching_blocks()[:-1]:
        if blocks and blocks[-1][0] + blocks[-1][2] == a + head:  # keeps equal runs in one block
            blocks[-1] = (blocks[-1][0], blocks[-1][1], blocks[-1][2] + size)
        else:
            blocks.append((a + head, b + head, size))
    if tail:
        start = (len(before) - tail, len(after) - tail)
        if (
            blocks
            and blocks[-1][0] + blocks[-1][2] == start[0]
            and (blocks[-1][1] + blocks[-1][2] == start[1])
        ):
            blocks[-1] = (blocks[-1][0], blocks[-1][1], blocks[-1][2] + tail)
        else:
            blocks.append((*start, tail))
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    matcher.matching_blocks = [difflib.Match(*b) for b in blocks] + [
        difflib.Match(len(before), len(after), 0)
    ]
    return matcher


def diff_lines(old: str, new: str, *, context: int = CONTEXT) -> list[DiffLine]:
    """Changed hunks with `context` unchanged lines around them; "gap" rows between hunks."""
    before, after = old.splitlines(), new.splitlines()
    matcher = _matcher(before, after)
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


def diff_block(rows: list[DiffLine], *, limit: int | None = None) -> Content:
    """The change summary line, then the diff."""
    return Content.assemble((stat_text(rows), MUTED), "\n", diff_content(rows, limit=limit))


def stat_text(rows: list[DiffLine]) -> str:
    added, removed = diff_stat(rows)
    return f"+{added} −{removed}"
