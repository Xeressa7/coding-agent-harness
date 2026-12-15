"""What the desktop workspace shows, derived from the event stream (pure).

The agent core does not know about windows: it yields events (`core/events.py`). This module is the
one place that turns them into screen state: messages, stages, the plan, touched files and usage.
The window only draws it, so everything here is testable without a display.

Stages are not a fixed pipeline: each tool call has a category (read, write, exec...), and a stage
row is added when that kind of work starts and closed when something else begins. What the agent
really did is what shows; nothing is guessed (a "testing" stage would be a guess from a command's
text, so it is not shown).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, cast

from openhood.cli import copy
from openhood.cli.summary import WorkSummary
from openhood.cli.tool_rows import call_target
from openhood.core.events import (
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ToolCall

MessageKind = Literal["user", "agent", "note", "error", "question"]
StageStatus = Literal["running", "done", "failed"]

# Tool category -> stage key. Search is reading too; plan is its own stage.
_STAGE_OF_CATEGORY = {
    "read": "read",
    "search": "read",
    "write": "write",
    "exec": "exec",
    "network": "network",
    "plan": "plan",
}


@dataclass
class Message:
    kind: MessageKind
    text: str


@dataclass
class Stage:
    key: str
    status: StageStatus = "running"
    count: int = 0  # tool calls in this stage
    target: str = ""  # what the latest call acted on (path, command...)

    @property
    def label(self) -> str:
        return copy.label_of(copy.DESKTOP_STAGE_LABELS, self.key)


MAX_COMMAND_OUTPUT = 20_000  # characters of one command's output kept for the terminal page
MAX_COMMANDS = 200


@dataclass
class CommandRun:
    """One shell command the agent ran (or is running) in this session."""

    call_id: str
    command: str
    running: bool = True
    failed: bool = False
    output: str = ""
    outcome: str = ""  # "çıkış kodu 1", "40 satır"... as the tool reported it
    seconds: float | None = None


def _command_of(call: ToolCall) -> str:
    try:
        args: object = json.loads(call.arguments)
    except json.JSONDecodeError:
        return ""
    command = cast(dict[str, object], args).get("command") if isinstance(args, dict) else None
    return command if isinstance(command, str) else ""


@dataclass
class PermissionAsk:
    call: ToolCall
    summary: str


@dataclass
class QuestionAsk:
    question: str
    options: tuple[str, ...]


@dataclass
class SessionView:
    """State of one session's workspace. `changed` is called after every update."""

    messages: list[Message] = field(default_factory=lambda: [])
    stages: list[Stage] = field(default_factory=lambda: [])
    summary: WorkSummary = field(default_factory=WorkSummary)
    commands: list[CommandRun] = field(default_factory=lambda: [])
    memory: list[str] = field(default_factory=lambda: [])  # what the memory layer did
    status: str = ""
    running: bool = False
    permission: PermissionAsk | None = None
    question: QuestionAsk | None = None
    changed: Callable[[], None] = field(default=lambda: None, repr=False)
    _reply: Message | None = field(default=None, repr=False)

    # ------------------------------------------------------------------ user side

    def add_user(self, text: str) -> None:
        self.messages.append(Message("user", text))
        self._notify()

    def add_note(self, text: str, *, error: bool = False) -> None:
        self.messages.append(Message("error" if error else "note", text))
        self._notify()

    def load_transcript(self, transcript: tuple[tuple[str, str], ...]) -> None:
        """A resumed session: earlier messages, no stages (those events are not replayed)."""
        self.reset()
        for role, text in transcript:
            self.messages.append(Message("user" if role == copy.ROLE_USER else "agent", text))
        self._notify()

    def reset(self) -> None:
        self.messages.clear()
        self.stages.clear()
        self.summary.reset()
        self.commands.clear()
        self.memory.clear()
        self.permission = None
        self.question = None
        self.running = False
        self._reply = None
        self.status = ""

    # ------------------------------------------------------------------ events

    def apply(self, event: Event) -> None:
        match event:
            case TaskStarted():
                self.stages.clear()
                self.running = True
                self._open_stage("analyze")
            case ModelStarted():
                self._reply = None
                self.status = copy.ACTIVITY_THINKING
            case ModelTextDelta(text=text):
                if self._reply is None:
                    self._reply = Message("agent", "")
                    self.messages.append(self._reply)
                self._reply.text += text
                self.status = copy.ACTIVITY_WRITING
            case ModelReasoningDelta():
                self.status = copy.ACTIVITY_THINKING  # the reasoning text itself is not shown
            case ModelReplied(text=text):
                if self._reply is None and text:
                    self.messages.append(Message("agent", text))
                self._reply = None
            case PermissionRequested(call=call, summary=summary):
                self.permission = PermissionAsk(call, summary)
                self.status = copy.ACTIVITY_WAITING_PERMISSION
            case QuestionAsked(question=question, options=options):
                self.question = QuestionAsk(question, options)
                lines = [f"{i}. {option}" for i, option in enumerate(options, 1)]
                self.messages.append(Message("question", "\n".join([question, *lines])))
                self.status = copy.ACTIVITY_WAITING_ANSWER
            case ToolStarted(call=call, category=category):
                self.permission = None
                self._tool_started(call, category)
                if call.name == "bash":
                    self.commands.append(CommandRun(call.id, _command_of(call)))
                    del self.commands[:-MAX_COMMANDS]
            case (
                ToolFinished(
                    call=call,
                    result=result,
                    outcome=outcome,
                    duration_seconds=seconds,
                    details=details,
                ) as done
            ):
                if result.is_error and self.stages:
                    self.stages[-1].status = "failed"
                run = next((c for c in reversed(self.commands) if c.call_id == call.id), None)
                if run is not None:
                    text = done.full_content or result.content
                    code = details.get(
                        "exit_code"
                    )  # a command that exits non-zero is no tool error
                    run.running = False
                    run.failed = result.is_error or (isinstance(code, int) and code != 0)
                    run.output, run.outcome, run.seconds = (
                        text[-MAX_COMMAND_OUTPUT:],
                        outcome,
                        seconds,
                    )
            case HarnessIntervened(layer=layer, summary=text, action=action):
                self.messages.append(Message("note", copy.native_intervention(layer, text)))
                if layer == "memory":
                    self.memory.append(copy.desktop_memory_line(action, text))
            case TaskFinished(reason=reason, error=error):
                self._finish(reason, error)
            case _:
                pass
        self.summary.update(event)
        self._notify()

    def answer_question(self) -> None:
        self.question = None

    # ------------------------------------------------------------------ helpers

    def _open_stage(self, key: str) -> Stage:
        if self.stages and self.stages[-1].status == "running":
            self.stages[-1].status = "done"
        stage = Stage(key)
        self.stages.append(stage)
        return stage

    def _tool_started(self, call: ToolCall, category: str | None) -> None:
        key = _STAGE_OF_CATEGORY.get(category or "", "exec")
        current = self.stages[-1] if self.stages else None
        stage = current if current is not None and current.key == key else self._open_stage(key)
        stage.status = "running"
        stage.count += 1
        stage.target = call_target(call)
        self.status = copy.activity_tool(stage.target)

    def _finish(self, reason: str, error: str | None) -> None:
        failed = reason == "error"
        if self.stages and self.stages[-1].status == "running":
            self.stages[-1].status = "failed" if failed else "done"
        done = Stage("done", "failed" if failed else "done")
        self.stages.append(done)
        self.running = False
        self.permission = None
        self.status = copy.native_finished_status(reason, error)
        if failed:
            self.messages.append(Message("error", self.status))

    def _notify(self) -> None:
        self.changed()
