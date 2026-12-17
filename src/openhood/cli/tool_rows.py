"""One-line chat rows for tool calls: what was done, how it ended, and which calls are exploration.

Pure text logic (no widgets) so the TUI and its tests share it. Paths are shown relative to the
project root, never as absolute home paths.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from textual.content import Content

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.copy import relativize
from openhood.cli.safe_text import safe_display
from openhood.core.events import ToolFinished
from openhood.messages import ToolCall

LABEL_WIDTH = 48
REASON_WIDTH = 56

_BASH_PREFIX = re.compile(r"^(?:\S+/ )?([$&]) ")  # "{cwd}/ $ cmd" from Bash.describe
_LEADING_CD = re.compile(r"""^cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*&&\s*""")
_SAFE_REDIRECT = re.compile(r"\d?>&\d|\d?>\s*/dev/null")
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")

_FILE_TOOLS = {"read_file": "read", "list_dir": "list", "search": "search", "glob": "search"}
_READ_ONLY = {
    "grep": "search",
    "rg": "search",
    "find": "search",
    "ls": "list",
    "tree": "list",
    "cat": "read",
    "head": "read",
    "tail": "read",
    "wc": "read",
    "nl": "read",
    "stat": "read",
    "file": "read",
    "diff": "read",
    "du": "read",
    "jq": "read",
    "sed": "read",  # only `sed -n`
    "git": "read",  # only the subcommands in _GIT_READ
}
# Read-only helpers that never make a step an "exploration" on their own.
_HARMLESS = {"cd", "echo", "printf", "pwd", "which", "true", "sort", "uniq", "cut", "tr", "column"}
_GIT_READ = {
    "log": "read",
    "diff": "read",
    "status": "read",
    "show": "read",
    "blame": "read",
    "rev-parse": "read",
    "check-ignore": "read",
    "ls-files": "list",
    "grep": "search",
    "branch": "read",  # only without arguments or with --show-current
}
_QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")
_FIND_WRITE = {"-delete", "-exec", "-execdir", "-ok"}


def shorten(text: str, width: int) -> str:
    text = " ".join(safe_display(text).split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


OUTPUT_LINES = 12
OUTPUT_CHARS = 1500


def output_excerpt(content: str, root: Path | None = None) -> str:
    """The tool's result for the expanded row: paths relative, cut to a few lines."""
    lines = relativize(content.strip("\n"), root).splitlines()
    shown = "\n".join(line.rstrip() for line in lines[:OUTPUT_LINES])
    cut = len(lines) - OUTPUT_LINES
    if len(shown) > OUTPUT_CHARS:
        shown, cut = shown[:OUTPUT_CHARS].rstrip(), max(cut, 0) or 1
    return shown + (f"\n{copy.more_lines(cut)}" if cut > 0 else "") if shown else copy.OUTPUT_EMPTY


ERROR_LINES = 6
ERROR_CHARS = 500


def error_summary(error: str | None, root: Path | None) -> str:
    """Error text for the chat card: paths relative, at most a few short lines."""
    text = relativize((error or "").strip(), root)
    if not text:
        return copy.ERROR_UNKNOWN
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    shown = "\n".join(lines[:ERROR_LINES])
    if len(shown) > ERROR_CHARS or len(lines) > ERROR_LINES:
        shown = shown[:ERROR_CHARS].rstrip() + "…"
    return shown


def action_text(call: ToolCall, summary: str, root: Path | None) -> str:
    """What the call does: the command for bash (no `cd … &&`), else the describe() text.

    bash reads the full command from the arguments; the summary is cut at 70 characters.
    """
    text = summary
    background = False
    if call.name == "bash":
        command, background = _bash_args(call)
        if not command:
            found = _BASH_PREFIX.match(summary)
            background = bool(found) and found.group(1) == "&"
            command = summary[found.end() :] if found else summary
        text = _LEADING_CD.sub("", command)
    lines = [line for line in text.splitlines() if line.strip()]
    text = shorten(relativize(lines[0] if lines else "", root), LABEL_WIDTH)
    if len(lines) > 1 and not text.endswith("…"):
        text += " …"  # multi-line command (heredoc): the first line says what it is
    return f"& {text}" if background and text else text


def full_command(call: ToolCall, root: Path | None) -> str:
    """The whole bash command (no leading `cd … &&`) when the row label cuts it, else "".

    The expanded row (Ctrl+O) shows it, so a long command can be read in full."""
    if call.name != "bash":
        return ""
    command = _LEADING_CD.sub("", _bash_args(call)[0]).strip()
    if not command:
        return ""
    command = relativize(command, root)
    label = action_text(call, "", root).removeprefix("& ")
    return command if label != " ".join(command.split()) else ""


_TARGET_KEYS = ("path", "command", "pattern", "url", "name", "question", "task", "prompt")


def call_target(call: ToolCall, root: Path | None = None) -> str:
    """What a call acts on, from its arguments alone: the path, command, pattern or url."""
    try:
        args = json.loads(call.arguments)
    except ValueError:
        return ""
    if not isinstance(args, dict):
        return ""
    fields = cast(dict[str, object], args)
    for key in _TARGET_KEYS:
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            lines = [line for line in value.splitlines() if line.strip()]
            text = shorten(relativize(lines[0], root), LABEL_WIDTH)
            return text + (" …" if len(lines) > 1 and not text.endswith("…") else "")
    return ""


def _bash_args(call: ToolCall) -> tuple[str, bool]:
    try:
        args = json.loads(call.arguments)
    except ValueError:
        return "", False
    if not isinstance(args, dict):
        return "", False
    fields = cast(dict[str, object], args)
    command = fields.get("command")
    return (command if isinstance(command, str) else ""), bool(fields.get("background"))


def _reason(event: ToolFinished, root: Path | None) -> str:
    """Short failure reason: first line of the outcome, else of the result content."""
    for source in (event.outcome, event.result.content):
        lines = [line.strip() for line in source.splitlines() if line.strip()]
        if lines:
            return shorten(relativize(lines[0], root), REASON_WIDTH)
    return copy.FAILED.lower()


def is_blocked(event: ToolFinished) -> bool:
    """The harness stopped this call before it ran (loop guard): an intervention, not a failure."""
    return event.details.get("blocked") == "loop_guard"


def blocked_text(event: ToolFinished) -> str:
    return copy.blocked_outcome(event.details.get("repeats"))


def row_glyph(event: ToolFinished) -> str:
    if is_blocked(event):
        return g.INTERVENTION
    if event.result.is_error:
        return g.FAIL
    code = event.details.get("exit_code")
    return g.WARN if isinstance(code, int) and code != 0 else g.OK


def _head(call: ToolCall, action: str, form: str) -> str:
    """Verb first (`Okudu src/a.py`), for bash too (`Çalıştırdı pytest -q`)."""
    return f"{copy.tool_verb(call.name, form)} {action}".strip()


def row_text(event: ToolFinished, root: Path | None, *, with_action: bool = True) -> str:
    """Row: glyph, verb, what it acted on, outcome; failures carry a short reason.

    with_action=False drops the command/path (narrow flow panel keeps verb + outcome).
    """
    # The plan's outcome already says everything; its summary would repeat it.
    show_action = with_action and event.category != "plan"
    action = action_text(event.call, event.summary, root) if show_action else ""
    if is_blocked(event):
        head, tail = f"{copy.TOOL_BLOCKED} {action}".strip(), blocked_text(event)
    else:
        failed = event.result.is_error
        head = _head(event.call, action, "failed" if failed else "done")
        tail = (
            copy.reason_text(_reason(event, root), action)
            if failed
            else copy.outcome_text(event.outcome)
        )
    return safe_display(f"{row_glyph(event)} {head}" + (f" · {tail}" if tail else ""))


# Bullet color per row state: the only color of a transcript row.
BULLET_COLORS = {
    "running": "$text-muted",
    "done": "$success",
    "warn": "$warning",
    "error": "$error",
    "guard": "$text-muted",  # the harness stepped in: same dim flag as its notes
}


@dataclass(frozen=True)
class RowView:
    """A transcript row: bullet state, verb, target, a dim note and an optional result line.

    `result` is the text of the line under the row (its own glyph included); the bullet color
    never carries meaning alone: warnings and errors repeat in the result line.
    """

    state: str
    verb: str
    target: str = ""
    note: str = ""
    result: str = ""

    @property
    def bullet(self) -> str:
        return g.INTERVENTION if self.state == "guard" else g.DOT

    def plain(self) -> str:
        """The row as plain text (tests, copy)."""
        head = " ".join(p for p in (f"{self.bullet} {self.verb}", self.target) if p)
        if self.note:
            head += f"  {self.note}"
        return head + (f"\n   {g.CHILD} {self.result}" if self.result else "")

    def content(self) -> Content:
        """Styled content: colored bullet, verb and target plain, note dim, result below.

        Built from parts, never from a markup string: the target is a command or a path and may
        hold any bracket sequence."""
        parts: list[str | tuple[str, str]] = [
            (self.bullet, BULLET_COLORS[self.state]),
            " ",
            self.verb,
        ]
        if self.target:
            parts += [" ", self.target]
        if self.note:
            parts += ["  ", (self.note, "$text-muted")]
        if self.result:
            parts += ["\n   ", (g.CHILD, "$text-muted"), " ", self.result]
        return Content.assemble(*parts)


def running_view(call: ToolCall, summary: str, root: Path | None) -> RowView:
    action = action_text(call, summary, root)
    return RowView("running", copy.tool_verb(call.name, "running"), action, copy.RUNNING_MARK)


def finished_view(event: ToolFinished, root: Path | None, took: str = "") -> RowView:
    """The finished row: success shows its outcome inline, a warning or failure gets a result
    line; the duration (when long enough to matter) is the last inline note."""
    action = action_text(event.call, event.summary, root) if event.category != "plan" else ""
    if is_blocked(event):
        return RowView("guard", copy.TOOL_BLOCKED, action, "", blocked_text(event))
    if event.result.is_error:
        verb = copy.tool_verb(event.call.name, "failed")
        reason = copy.reason_text(_reason(event, root), action)
        return RowView("error", verb, action, took, f"{g.FAIL} {reason}")
    verb = copy.tool_verb(event.call.name, "done")
    tail = safe_display(copy.outcome_text(event.outcome))
    if row_glyph(event) == g.WARN:
        return RowView("warn", verb, action, took, f"{g.WARN} {tail}" if tail else "")
    return RowView("done", verb, action, " · ".join(p for p in (tail, took) if p))


def exploration_kind(call: ToolCall, summary: str = "") -> str | None:
    """`read`, `search` or `list` for a read-only call; None for anything that may change."""
    if call.name != "bash":
        return _FILE_TOOLS.get(call.name)
    command = _bash_args(call)[0] or _LEADING_CD.sub("", _BASH_PREFIX.sub("", summary))
    if re.search(r"`|\$\(", command):
        return None  # substitution runs even inside double quotes
    # Quoted text (patterns with `|`, `>` or `;`) is not shell syntax: blank it before splitting.
    text = _QUOTED.sub("Q", _SAFE_REDIRECT.sub("", command))
    if re.search(r"[<>]", text):
        return None  # redirect or heredoc: may write
    kind: str | None = None
    for part in _SEGMENT_SPLIT.split(text):
        words = part.split()
        if not words:
            continue
        word = Path(words[0]).name
        if word in _HARMLESS:
            if word == "sort" and any(a.startswith(("-o", "--output")) for a in words[1:]):
                return None  # writes its result to a file
            continue
        found = _READ_ONLY.get(word)
        if found is None or not _read_only_args(word, words[1:]):
            return None
        if word == "git":
            found = _GIT_READ[words[1]]
        kind = kind or found
    return kind


def _read_only_args(word: str, args: list[str]) -> bool:
    match word:
        case "sed":
            return any(a.startswith("-n") for a in args) and not any(
                a.startswith("-i") or a == "--in-place" for a in args
            )
        case "git":
            if not args or args[0] not in _GIT_READ:
                return False
            return args[0] != "branch" or args[1:] in ([], ["--show-current"])
        case "find":
            return not _FIND_WRITE & set(args)
        case "tree":
            return "-o" not in args
        case _:
            return True


def group_title(counts: dict[str, int], errors: int, took: str) -> str:
    parts = [
        f"{counts[k]} {copy.EXPLORE_LABELS[k]}" for k in ("read", "search", "list") if counts.get(k)
    ]
    return copy.group_title(parts, errors, took)
