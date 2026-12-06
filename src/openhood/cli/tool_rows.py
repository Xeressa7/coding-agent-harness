"""One-line chat rows for tool calls: what was done, how it ended, and which calls are exploration.

Pure text logic (no widgets) so the TUI and its tests share it. Paths are shown relative to the
project root, never as absolute home paths.
"""

import json
import re
from pathlib import Path
from typing import cast

from openhood.cli import glyphs as g
from openhood.core.events import ToolFinished
from openhood.messages import ToolCall

LABEL_WIDTH = 48
REASON_WIDTH = 56

_BASH_PREFIX = re.compile(r"^(?:\S+/ )?([$&]) ")  # "{cwd}/ $ cmd" from Bash.describe
_LEADING_CD = re.compile(r"""^cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*&&\s*""")
_EXIT_ZERO = re.compile(r"^çıkış kodu 0(?: · )?")
_SAFE_REDIRECT = re.compile(r"\d?>&\d|\d?>\s*/dev/null")
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")

_FILE_TOOLS = {"read_file": "okuma", "list_dir": "listeleme", "search": "arama"}
_READ_ONLY = {
    "grep": "arama",
    "rg": "arama",
    "find": "arama",
    "ls": "listeleme",
    "tree": "listeleme",
    "cat": "okuma",
    "head": "okuma",
    "tail": "okuma",
    "wc": "okuma",
    "nl": "okuma",
    "stat": "okuma",
    "file": "okuma",
    "diff": "okuma",
    "du": "okuma",
    "jq": "okuma",
    "sed": "okuma",  # only `sed -n`
    "git": "okuma",  # only the subcommands in _GIT_READ
}
# Read-only helpers that never make a step an "exploration" on their own.
_HARMLESS = {"cd", "echo", "printf", "pwd", "which", "true", "sort", "uniq", "cut", "tr", "column"}
_GIT_READ = {
    "log": "okuma",
    "diff": "okuma",
    "status": "okuma",
    "show": "okuma",
    "blame": "okuma",
    "rev-parse": "okuma",
    "check-ignore": "okuma",
    "ls-files": "listeleme",
    "grep": "arama",
    "branch": "okuma",  # only without arguments or with --show-current
}
_QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")
_FIND_WRITE = {"-delete", "-exec", "-execdir", "-ok"}


def relativize(text: str, root: Path | None) -> str:
    """Project paths become relative, other home paths `~/…`."""
    if root is not None:
        base = re.escape(root.as_posix())
        text = re.sub(rf"(?<![\w.~-]){base}/", "", text)
        text = re.sub(rf"(?<![\w.~-]){base}(?![\w./-])", ".", text)
    return text.replace(Path.home().as_posix(), "~")


def shorten(text: str, width: int) -> str:
    text = " ".join(text.split())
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
    return shown + (f"\n… +{cut} satır" if cut > 0 else "") if shown else "(çıktı yok)"


ERROR_LINES = 6
ERROR_CHARS = 500


def error_summary(error: str | None, root: Path | None) -> str:
    """Error text for the chat card: paths relative, at most a few short lines."""
    text = relativize((error or "").strip(), root)
    if not text:
        return "Bilinmeyen hata · ayrıntılar kayıtta"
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
    return "hata"


def row_glyph(event: ToolFinished) -> str:
    if event.result.is_error:
        return g.FAIL
    code = event.details.get("exit_code")
    return g.WARN if isinstance(code, int) and code != 0 else g.OK


def row_text(event: ToolFinished, root: Path | None, *, with_action: bool = True) -> str:
    """Row: glyph, `grep -rn "Path(" app/api/`, outcome; failures carry a reason."

    with_action=False drops the command/path (narrow flow panel keeps tool name + outcome).
    """
    name = event.call.name
    # The plan's outcome already says everything; its summary would repeat it.
    show_action = with_action and event.category != "plan"
    action = action_text(event.call, event.summary, root) if show_action else ""
    head = action if name == "bash" and action else f"{name} {action}".strip()
    if event.result.is_error:
        refused = event.outcome == "izin verilmedi"
        tail = "izin verilmedi" if refused else _reason(event, root)
    else:
        tail = _EXIT_ZERO.sub("", event.outcome)
    return f"{row_glyph(event)} {head}" + (f" · {tail}" if tail else "")


def running_text(call: ToolCall, summary: str, root: Path | None) -> str:
    action = action_text(call, summary, root)
    head = action if call.name == "bash" and action else f"{call.name} {action}".strip()
    return f"{g.RUNNING} {head} …"


def exploration_kind(call: ToolCall, summary: str = "") -> str | None:
    """`okuma`, `arama` or `listeleme` for a read-only call; None for anything that may change."""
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
    parts = ", ".join(f"{counts[k]} {k}" for k in ("okuma", "arama", "listeleme") if counts.get(k))
    return " · ".join(p for p in ("Keşif", parts, f"{errors} hata" if errors else "", took) if p)
