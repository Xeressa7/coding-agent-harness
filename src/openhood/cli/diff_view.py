"""Unified diff of an edit_file / write_file call, with line numbers (pure; no widgets).

The file on disk is read before the tool runs, so the diff is what the call is about to change.
Content styles are theme variables (`$success`, `$error`, `$text-muted`), not literals.
"""

import bisect
import difflib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from textual.content import Content

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.safe_text import safe_display
from openhood.messages import ToolCall
from openhood.tools.base import ToolError, resolve_inside, split_lines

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

    Matching is quadratic; a very large change is matched with autojunk to bound the time."""
    return group_rows(old, new, diff_groups(old, new, context=context))


def diff_groups(old: str, new: str, *, context: int = CONTEXT) -> "list[list[Opcode]]":
    """The changed places as line ranges, each with its unchanged lines around it."""
    matcher = _Matcher(split_lines(old), split_lines(new))
    return [list(group) for group in matcher.get_grouped_opcodes(context)]


def group_rows(old: str, new: str, groups: "list[list[Opcode]]") -> list[DiffLine]:
    """The lines to draw for `diff_groups`."""
    before, after = split_lines(old), split_lines(new)
    rows: list[DiffLine] = []
    for index, group in enumerate(groups):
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


def _common_edges(before: list[str], after: list[str]) -> int:
    """Lines shared at the start and the end of both texts."""
    shortest = min(len(before), len(after))
    head = 0
    while head < shortest and before[head] == after[head]:
        head += 1
    tail = 0
    while tail < shortest - head and before[-1 - tail] == after[-1 - tail]:
        tail += 1
    return head + tail


Opcode = tuple[str, int, int, int, int]


class _Matcher(difflib.SequenceMatcher[str]):
    """SequenceMatcher that stays fast on big changes: lines unique to both texts anchor the
    alignment (like patience diff) and only the stretches between anchors are matched."""

    def __init__(self, before: list[str], after: list[str]) -> None:
        super().__init__(None, before, after, autojunk=False)
        self._before, self._after = before, after

    def get_opcodes(self) -> list[Opcode]:
        before, after = self._before, self._after
        if max(len(before), len(after)) - _common_edges(before, after) <= MAX_MATCH_LINES:
            return super().get_opcodes()
        ops: list[Opcode] = []
        start_i = start_j = 0
        for i, j in [*self._anchors(), (len(before), len(after))]:
            ops += self._between(start_i, i, start_j, j)
            if i < len(before):
                ops.append(("equal", i, i + 1, j, j + 1))
            start_i, start_j = i + 1, j + 1
        merged: list[Opcode] = []
        for op in ops:
            if merged and merged[-1][0] == op[0] == "equal":
                merged[-1] = ("equal", merged[-1][1], op[2], merged[-1][3], op[4])
            else:
                merged.append(op)
        return merged

    def _anchors(self) -> list[tuple[int, int]]:
        """(old, new) positions of lines that occur once in each text, in matching order."""
        where_old = {line: i for i, line in enumerate(self._before)}
        counts_old = Counter(self._before)
        counts_new = Counter(self._after)
        pairs = [
            (where_old[line], j)
            for j, line in enumerate(self._after)
            if counts_old.get(line) == 1 and counts_new[line] == 1
        ]
        # longest increasing run of old positions (pairs are already ordered by new position)
        tails: list[int] = []
        chain: list[int] = []
        previous: list[int] = []
        for k, (i, _) in enumerate(pairs):
            at = bisect.bisect_left(_Keys(pairs, tails), i)
            previous.append(tails[at - 1] if at else -1)
            if at == len(tails):
                tails.append(k)
            else:
                tails[at] = k
        k = tails[-1] if tails else -1
        while k >= 0:
            chain.append(k)
            k = previous[k]
        return [pairs[k] for k in reversed(chain)]

    def _between(self, i1: int, i2: int, j1: int, j2: int) -> list[Opcode]:
        if i1 == i2 and j1 == j2:
            return []
        if i1 == i2:
            return [("insert", i1, i2, j1, j2)]
        if j1 == j2:
            return [("delete", i1, i2, j1, j2)]
        if max(i2 - i1, j2 - j1) > MAX_MATCH_LINES:
            return [("replace", i1, i2, j1, j2)]
        inner = difflib.SequenceMatcher(
            None, self._before[i1:i2], self._after[j1:j2], autojunk=False
        )
        return [
            (tag, a1 + i1, a2 + i1, b1 + j1, b2 + j1) for tag, a1, a2, b1, b2 in inner.get_opcodes()
        ]


class _Keys:
    """The old positions of the chain tails, for bisect without building a list per step."""

    def __init__(self, pairs: list[tuple[int, int]], tails: list[int]) -> None:
        self._pairs, self._tails = pairs, tails

    def __len__(self) -> int:
        return len(self._tails)

    def __getitem__(self, index: int) -> int:
        return self._pairs[self._tails[index]][0]


def edit_diff(call: ToolCall, root: Path) -> list[DiffLine] | None:
    """The diff a write call would make, or None for other tools / unreadable arguments."""
    if call.name not in EDIT_TOOLS:
        return None
    args = _args(call)
    path = args.get("path") if args else None
    if args is None or not isinstance(path, str):
        return None
    try:
        inside = root.resolve()
        resolved = resolve_inside(inside, path)
        if not resolved.is_relative_to(inside):
            return None  # the preview never reads outside the project, whatever the permission
        if resolved.exists() and not resolved.is_file():
            return None  # FIFO, folder or another non-regular file: never open it
    except (ToolError, OSError):
        return None
    found = _read(resolved)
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
                Content.assemble(
                    number, " ", (f"+ {safe_display(row.text)}", "$success on $success 18%")
                )
            )
        elif row.kind == "del":
            lines.append(
                Content.assemble(
                    number, " ", (f"- {safe_display(row.text)}", "$error on $error 18%")
                )
            )
        else:
            lines.append(Content.assemble(number, f"   {safe_display(row.text)}"))
    if limit is not None and len(rows) > limit:
        lines.append(Content.assemble((copy.more_lines(len(rows) - limit), MUTED)))
    return Content("\n").join(lines)


def diff_block(rows: list[DiffLine], *, limit: int | None = BLOCK_LINES) -> Content:
    """The change summary line, then the diff (at most `limit` rows; None: all)."""
    return Content.assemble((stat_text(rows), MUTED), "\n", diff_content(rows, limit=limit))


def stat_text(rows: list[DiffLine]) -> str:
    added, removed = diff_stat(rows)
    return f"+{added} −{removed}"
