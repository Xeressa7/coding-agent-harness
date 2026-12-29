"""Work summary: the "summary" view of the full-screen side panel.

The flow log writes every event in order (for teaching); the summary answers "where are we?":
which task, plan progress, files touched, tokens spent. It reads events and runs nothing.
What is happening right now is the status line's job, not the panel's.
"""

import json
import time
from dataclasses import dataclass, field

from rich.text import Text

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.render import plan_lines
from openhood.cli.tool_rows import is_blocked
from openhood.core.events import (
    ContextCompacted,
    Event,
    ModelReplied,
    ModelStarted,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)

# What was done to a file: one code per action; changed files sort first.
FILE_MARKS = {"read_file": "r", "edit_file": "e", "write_file": "w", "delete_file": "d"}
_CHANGED = {"e", "w", "d"}
MAX_FILES = 12


def elapsed(value: float) -> str:
    """Short duration for live counters: 4,2 sn, 37 sn, 2 dk 05 sn."""
    sec, minute = copy.UNIT_SECONDS, copy.UNIT_MINUTES
    if value < 10:
        return f"{value:.1f} {sec}".replace(".", ",")
    if value < 60:
        return f"{value:.0f} {sec}"
    minutes, rest = divmod(int(value), 60)
    return f"{minutes} {minute} {rest:02d} {sec}"


def cost_text(cost: float) -> str:
    """Session cost in dollars: cents are enough above a cent, else the leading digits."""
    return f"${cost:.2f}" if cost >= 0.01 else f"${cost:.4f}"


def _compact(count: int | None) -> str:
    if count is None:
        return "—"
    return f"{copy.decimal(count / 1000)}k" if count >= 1000 else str(count)


def _path_of(arguments: str) -> str | None:
    try:
        data: object = json.loads(arguments)
    except ValueError:
        return None
    if isinstance(data, dict):
        path = data.get("path")  # type: ignore[union-attr]
        return path if isinstance(path, str) and path else None
    return None


def fit_path(path: str, width: int) -> str:
    """Dar panele sığdırır: baştan kısaltılır, dosya adı hep görünür."""
    if len(path) <= width:
        return path
    return "…" + path[-(width - 1) :] if width > 1 else path[-1:]


@dataclass
class WorkSummary:
    turn: int = 0
    step: int = 0
    started: float | None = None  # sürmekte olan turun başlangıcı (monotonic)
    last_duration: float | None = None
    last_finish: str = ""
    plan: list[str] = field(default_factory=lambda: [])
    files: dict[str, str] = field(default_factory=lambda: {})  # path -> action codes ("re")
    model_calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usage_seen: bool = False
    usage_missing: bool = False  # a model reply did not report its token counts
    cost_missing: bool = False  # a model reply did not carry a price
    cost: float | None = None  # sum of the replies' cost; None while no price is known
    last_context: int | None = None  # son model çağrısının girdi token'ı ≈ bağlam boyutu
    last_output: int | None = None  # son çağrının çıktısı: bir sonraki isteğin girdisine eklenir

    def reset(self) -> None:
        vars(self).update(vars(WorkSummary()))

    def update(self, event: Event) -> None:
        match event:
            case TaskStarted():
                self.turn += 1
                self.step = 0
                self.started = time.monotonic()
            case ModelStarted(step=step):
                self.step = step
            case ModelReplied(usage=usage, cost_usd=cost, side=side):
                self.model_calls += 1
                if cost is not None:
                    self.cost = (self.cost or 0.0) + cost
                else:
                    self.cost_missing = True
                if usage is not None:
                    self.usage_seen = True
                    self.input_tokens += usage.input_tokens or 0
                    self.output_tokens += usage.output_tokens or 0
                    if usage.input_tokens is not None and not side:  # a job's own small context
                        self.last_context = usage.input_tokens
                        self.last_output = usage.output_tokens
                else:
                    self.usage_missing = True
            case ContextCompacted(tokens_after=after, cost_usd=cost):
                if cost is not None:
                    self.cost = (self.cost or 0.0) + cost
                self.last_context = after  # next reply's usage replaces the estimate
                self.last_output = 0
            case ToolStarted():
                pass
            case ToolFinished(call=call, result=result, details=details):
                self.tool_calls += 1
                if result.is_error:
                    self.tool_errors += not is_blocked(event)  # a stopped call is no failure
                    return
                if call.name == "update_plan":
                    self.plan = plan_lines(details)
                mark = FILE_MARKS.get(call.name)
                path = _path_of(call.arguments) if mark else None
                if mark and path:
                    seen = self.files.get(path, "")
                    self.files[path] = seen if mark in seen else seen + mark
            case TaskFinished(reason=reason):
                if self.started is not None:
                    self.last_duration = time.monotonic() - self.started
                self.started = None
                self.last_finish = copy.label_of(copy.FINISH_LABELS, reason)
            case _:
                pass

    @property
    def context_used(self) -> int | None:
        """Bağlamın dolu kısmı: son isteğin girdisi (önbellekten gelen dahil) + çıktısı; çıktı bir
        sonraki isteğin girdisine eklenir (OpenCode ve Codex de böyle sayar)."""
        if self.last_context is None:
            return None
        return self.last_context + (self.last_output or 0)

    def render(self, width: int = 30) -> Text:
        text = Text()
        if self.turn == 0:
            text.append(copy.SUMMARY_EMPTY, style="dim")
            return text
        if self.started is not None:
            header = copy.summary_header(self.turn, elapsed(time.monotonic() - self.started))
        else:
            took = (
                elapsed(self.last_duration)
                if self.last_duration and self.last_duration >= 0.1
                else ""
            )
            header = copy.summary_header(self.turn, took, self.last_finish)
        if len(header) > width and " · " in header:
            # Too long for the panel: the duration gets its own line instead of wrapping.
            head, _, tail = header.rpartition(" · ")
            text.append(head + "\n", style="bold")
            text.append(tail + "\n", style="dim")
        else:
            text.append(header + "\n", style="bold")
        if self.plan:
            text.append(f"\n{copy.SECTION_PLAN}\n", style="bold")
            for line in self.plan:
                text.append(fit_path(line, width) + "\n")
        if self.files:
            text.append(f"\n{copy.SECTION_FILES}\n", style="bold")
            ordered = sorted(self.files.items(), key=lambda item: not (_CHANGED & set(item[1])))
            for path, marks in ordered[:MAX_FILES]:
                changed = bool(_CHANGED & set(marks))
                mark = g.EDITED if changed else " "
                text.append(f"{mark} {fit_path(path, width - 2)}\n", style="" if changed else "dim")
            if len(ordered) > MAX_FILES:
                text.append(copy.files_more(len(ordered) - MAX_FILES) + "\n", style="dim")
        rows: list[tuple[str, str]] = []
        if self.model_calls:
            rows.append((copy.ROW_MODEL, str(self.model_calls)))
        if self.tool_calls:
            errors = f" · {self.tool_errors} {copy.ERRORS_UNIT}" if self.tool_errors else ""
            rows.append((copy.ROW_TOOLS, f"{self.tool_calls}{errors}"))
        if self.usage_seen and (self.input_tokens or self.output_tokens):
            rows.append((copy.ROW_TOKENS_IN, _compact(self.input_tokens)))
            rows.append((copy.ROW_TOKENS_OUT, _compact(self.output_tokens)))
        if self.last_context:
            rows.append((copy.ROW_CONTEXT, _compact(self.last_context)))
        if self.cost is not None and self.cost > 0:
            rows.append((copy.ROW_COST, cost_text(self.cost)))
        if rows:
            text.append(f"\n{copy.SECTION_SESSION}\n", style="bold")
        for label, value in rows:
            text.append(f"{label:<14}", style="dim")
            text.append(f"{value}\n")
        text.rstrip()
        return text
