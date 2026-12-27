"""Plain-flow rendering of core events: model text, tool calls, permission prompts (Rich)."""

from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.inspector import code_blocks_summary, compaction_summary, intervention_summary
from openhood.cli.safe_text import safe_display
from openhood.cli.tool_rows import call_target, is_blocked, row_text
from openhood.core.events import (
    CodeBlocksSaved,
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    PromptRefined,
    QuestionAsked,
    Steered,
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ToolCall

_MAX_SHOWN_LINES = 12

PermissionChoice = Literal["allow", "deny", "always"]
_CHOICES: dict[str, PermissionChoice] = {key: answer for answer, key in copy.PERM_KEYS.items()}  # type: ignore[misc]


def _answers(tool: str = "") -> str:
    return " / ".join(copy.perm_button(a, tool) for a in ("allow", "always", "deny"))


def render(console: Console, event: Event) -> None:
    """Draws one event. Events are the only thing a front end knows about the core."""
    match event:
        case TaskStarted(task=task):
            console.rule(f"[bold]{copy.TASK}")
            console.print(Text.assemble((f"{g.PROMPT} ", "h.user"), safe_display(task)))
        case ModelReplied(side=True):
            pass  # a job's call: counted in the totals, nothing to print
        case ModelReplied(step=step, text=text, tool_calls=calls, reasoning=reasoning):
            console.print()
            console.print(Text(copy.plain_reply_label(step), style="h.agent"))
            if reasoning:
                console.print(
                    Text(f"{copy.THOUGHT_PREFIX}{safe_display(reasoning)}", style="h.thought")
                )
            if text:
                # Real models format replies as Markdown (bold, lists, code).
                console.print(Markdown(safe_display(text)))
            for call in calls:
                line = f"  {g.CURRENT} {copy.tool_verb(call.name, 'running')} {call_target(call)}"
                console.print(Text(line, style="h.warn"))
        case ToolFinished(result=result):
            style = "h.error" if result.is_error and not is_blocked(event) else "h.ok"
            if is_blocked(event):
                style = "h.harness"
            title = row_text(event, None)
            # Text(): [brackets] in file contents must not be read as Rich markup.
            body = Text(_shorten(safe_display(result.content)))
            console.print(Panel(body, title=Text(safe_display(title)), border_style=style))
        case CodeBlocksSaved():
            console.print(Text(f"{g.INTERVENTION} {code_blocks_summary(event)}", style="h.harness"))
        case HarnessIntervened():
            console.print(
                Text(f"{g.INTERVENTION} {intervention_summary(event)}", style="h.harness")
            )
        case SubagentPart(phase=phase) if phase != "progress":
            line = copy.part_line(event.role, event.title, phase, event.result, event.denials)
            console.print(Text(f"  {g.INTERVENTION} {safe_display(line)}", style="h.harness"))
        case SubagentPart():
            pass
        case ContextCompacted():
            console.print(Text(f"{g.INTERVENTION} {compaction_summary(event)}", style="h.harness"))
        case TaskFinished(reason="done", steps=steps):
            console.print()
            console.rule(f"[h.ok.strong]{copy.plain_finished(copy.DONE, steps)}")
        case TaskFinished(reason="step_limit", steps=steps):
            console.print()
            console.rule(f"[h.warn.strong]{copy.plain_finished(copy.STEP_LIMIT, steps)}")
        case TaskFinished(reason=reason, error=error):
            label = copy.STOPPED if reason == "cancelled" else copy.FAILED
            console.print(Text(f"{label}: {copy.error_text(error)}" if error else label))
        case PermissionRequested(call=call):
            line = f"  {g.ASK} {copy.tool_verb(call.name, 'ask')}: {call_target(call)}"
            console.print(Text(line, style="h.warn"))
        case QuestionAsked(question=question):
            console.print(
                Text.assemble((f"  {g.ASK} {copy.AGENT_ASKS} ", "h.warn"), safe_display(question))
            )
        case PromptRefined(english=english):
            console.print(
                Text.assemble((f"  {g.ASK} {copy.REFINED} ", "h.harness"), safe_display(english))
            )
        case Steered(text=text):
            console.print(
                Text.assemble((f"  {g.STEER} {copy.STEERED} ", "h.user"), safe_display(text))
            )
        case (
            ContextAssembled()
            | ModelStarted()
            | ToolStarted()
            | ModelTextDelta()
            | ModelReasoningDelta()
        ):
            # The detailed replay draws completed ModelReplied; context lives in the HTML report.
            pass


def ask_permission(console: Console, call: ToolCall) -> PermissionChoice:
    """render() only shows PermissionRequested; the question is asked here.

    Allow once, allow for the session (this tool is not asked again), or deny.
    """
    # Text.assemble: [brackets] in tool arguments must not be read as Rich markup.
    prompt = Text.assemble(
        (f"{copy.tool_verb(call.name, 'ask')}: ", "h.warn"),
        call_target(call),
        f"  {_answers(call.name)}",
    )
    choice = Prompt.ask(
        prompt, choices=list(_CHOICES), default=copy.PERM_KEYS["deny"], console=console
    )
    return _CHOICES[choice]


def ask_message(console: Console, sender: str) -> PermissionChoice:
    """Asks whether to accept an outside message (cli/live.py); same choices as `ask_permission`."""
    prompt = Text.assemble(
        (f"{copy.OUTSIDE_MESSAGE} ", "h.warn"), f"({safe_display(sender)})  {_answers()}"
    )
    default = copy.PERM_KEYS["deny"]
    return _CHOICES[Prompt.ask(prompt, choices=list(_CHOICES), default=default, console=console)]


_PLAN_MARK = {"completed": g.OK, "in_progress": g.CURRENT, "pending": g.PENDING}


def live_outcome(event: ToolFinished, root: Path | None = None) -> str:
    """Plain-stream line: tool name and outcome, same glyph/reason rules as the TUI rows.

    The command and paths stay out; a failure reason has its project paths made relative.
    """
    return row_text(event, root, with_action=False)


def plan_lines(details: dict[str, Any]) -> list[str]:
    """The logged steps of update_plan, as lines to show."""
    steps: list[dict[str, Any]] = details.get("steps") or []
    return [
        f"{_PLAN_MARK.get(str(s.get('status')), '·')} {safe_display(str(s.get('step', '')))}"
        for s in steps
    ]


def _shorten(content: str) -> str:
    """Shortens a long result on screen; the model sees it whole."""
    lines = content.splitlines()
    if len(lines) <= _MAX_SHOWN_LINES:
        return content
    hidden = len(lines) - _MAX_SHOWN_LINES
    return "\n".join([*lines[:_MAX_SHOWN_LINES], copy.more_lines(hidden)])
