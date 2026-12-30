"""What a tool row of the conversation shows once it is opened: the change of an edit, the output
of a command, or the text that came back. Built from the call and its result alone: the file may
have changed since, so the disk is never read here."""

import json
from dataclasses import dataclass, field
from typing import Any, cast

from openhood.cli import copy
from openhood.cli.diff_view import DiffLine, diff_lines, diff_stat
from openhood.messages import ToolCall

MAX_TEXT = 20_000  # characters of one row's text kept
MAX_ROWS = 400  # diff lines of one row


@dataclass(frozen=True)
class Opened:
    """An opened row: a diff or a text, with a line above it when something needs saying."""

    rows: list[DiffLine] = field(default_factory=lambda: [])
    text: str = ""
    notes: tuple[str, ...] = ()


def kept_text(name: str, text: str) -> tuple[str, bool]:
    """The part of a long result that is kept, and whether it was cut: a command's end (that is
    where the error is), the start of anything else."""
    if len(text) <= MAX_TEXT:
        return text, False
    return (text[-MAX_TEXT:] if name == "bash" else text[:MAX_TEXT]), True


def opened(
    call: ToolCall, details: dict[str, Any], text: str, *, failed: bool, cut: bool
) -> Opened:
    """A failed call shows why it failed, whatever the tool."""
    args = _args(call)
    if not failed and call.name == "edit_file":
        old, new = args.get("old_text"), args.get("new_text")
        if (
            isinstance(old, str)
            and isinstance(new, str)
            and (diff := _edit(old, new, details)).rows
        ):
            return diff
    content = args.get("content")
    if not failed and call.name == "write_file" and isinstance(content, str) and content:
        if details.get("created") is True:
            lines = content.splitlines()
            rows = [DiffLine("add", i, line) for i, line in enumerate(lines[:MAX_ROWS], 1)]
            return Opened(rows=rows, notes=_cut_rows(len(lines)))
        shown, long = kept_text(call.name, content)
        notes = (copy.DESKTOP_ROW_REWRITTEN, *((copy.DESKTOP_ROW_CUT_END,) if long else ()))
        return Opened(text=shown, notes=notes)
    note = copy.DESKTOP_ROW_CUT_START if call.name == "bash" else copy.DESKTOP_ROW_CUT_END
    return Opened(text=text, notes=(note,) if cut else ())


def edit_counts(call: ToolCall, details: dict[str, Any]) -> tuple[int, int] | None:
    """Lines an edit really added and removed, as its opened diff shows them. The tool reports the
    size of the old and the new text, unchanged lines included."""
    args = _args(call)
    old, new = args.get("old_text"), args.get("new_text")
    if call.name != "edit_file" or not isinstance(old, str) or not isinstance(new, str):
        return None
    places = details.get("replaced")
    times = places if isinstance(places, int) else 1
    added, removed = diff_stat(diff_lines(old, new))
    return added * times, removed * times


def _edit(old: str, new: str, details: dict[str, Any]) -> Opened:
    line = details.get("line")
    shift = line - 1 if isinstance(line, int) else 0  # the texts start at this line of the file
    rows = [
        r if r.kind == "gap" else DiffLine(r.kind, r.number + shift, r.text)
        for r in diff_lines(old, new)
    ]
    places = details.get("replaced")
    same = (copy.desktop_row_places(places),) if isinstance(places, int) and places > 1 else ()
    return Opened(rows=rows[:MAX_ROWS], notes=(*same, *_cut_rows(len(rows))))


def _cut_rows(total: int) -> tuple[str, ...]:
    return (copy.DESKTOP_ROW_CUT_END,) if total > MAX_ROWS else ()


def _args(call: ToolCall) -> dict[str, object]:
    try:
        data: object = json.loads(call.arguments)
    except ValueError:
        return {}
    return cast(dict[str, object], data) if isinstance(data, dict) else {}
