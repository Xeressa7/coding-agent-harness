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
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

from openhood.cli import copy
from openhood.cli.desktop.opened import Opened, edit_counts, kept_text, opened
from openhood.cli.summary import WorkSummary
from openhood.cli.tool_rows import call_target
from openhood.core.crew import CrewState
from openhood.core.events import (
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    QuestionAsked,
    Steered,
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ToolCall

MessageKind = Literal["user", "agent", "note", "error", "question", "tool", "part"]
StageStatus = Literal["running", "done", "failed"]

# Harness layers whose intervention leaves a trace in the conversation: the ones that change the
# flow (DESIGN.md, section 6). The rest (pruning, long output, model roles...) shows only in the
# side list.
CHAT_LAYERS = frozenset({"loop_guard", "compaction"})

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
class ToolRun:
    """One tool call as a conversation row: the verb, what it acted on and how it ended.

    Only what the events carry: the tool's own short outcome and, for an edit, the lines it added
    and removed. Whether a command was a test run is not in the events, so nothing says "passed".
    """

    call_id: str
    verb: str  # "read", "search", "write", "exec", "network", "plan", "ask", "other"
    target: str  # path, command, pattern...
    status: StageStatus = "running"
    outcome: str = ""
    seconds: float | None = None
    added: int | None = None
    removed: int | None = None
    plan: list[tuple[str, str]] = field(default_factory=lambda: [])  # update_plan: (step, status)
    n: int = 0  # running number in the session (call ids may repeat): opening a row asks by it
    done: ToolFinished | None = None  # how it ended: what the opened row is built from
    text: str = ""  # what came back, at most `opened.MAX_TEXT` characters of it
    cut: bool = False

    def open(self) -> Opened | None:
        """What the row shows when it is opened; None while the call runs."""
        if self.done is None:
            return None
        failed = self.status == "failed"
        return opened(self.done.call, self.done.details, self.text, failed=failed, cut=self.cut)

    @property
    def bad(self) -> bool:
        """It did not work out: the call failed, or its command ended with an error code (which
        is no tool error)."""
        code = _count(self.done.details.get("exit_code")) if self.done is not None else None
        return self.status == "failed" or bool(code)


@dataclass
class Message:
    kind: MessageKind
    text: str
    tool: ToolRun | None = None
    layer: str = ""  # a note a harness layer left: which one
    role: str = ""  # a part that started or ended: whose, and which of the two
    phase: str = ""
    n: int = 0  # that intervention's running number: the same row of the harness list
    task: int = 0  # which task of the session it came from, and at which step of it
    step: int | None = None  # None: not from a task's events (the user's text, an old transcript)


@dataclass
class StepMark:
    """One notch of the step strip: a model step (0 is the task's start), the interventions
    (their running numbers) that came at it, and for the open strip what the step was made of."""

    n: int
    marks: list[int] = field(default_factory=lambda: [])
    seconds: float | None = None  # how long the model took
    context: int | None = None  # tokens in the window after its reply, as the provider counted
    tools: list[ToolRun] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class Compacted:
    """What a summary replaced: the context before and after, who wrote it, what it cost."""

    trigger: str
    tokens_before: int
    tokens_after: int
    model: str = ""
    cost: float | None = None
    seconds: float | None = None


@dataclass(frozen=True)
class Intervention:
    """One row of the harness list: a layer stepped in at a step, in one phrase.

    `action` is the event's own word for what it did. `compacted` is filled for a compaction row
    once the summary is written (the event that carries it comes after the row)."""

    step: int
    layer: str
    summary: str
    action: str = ""
    compacted: Compacted | None = None
    n: int = 0  # running number in the session: a stable key for the list


@dataclass
class Stage:
    key: str
    status: StageStatus = "running"
    count: int = 0  # tool calls in this stage
    target: str = ""  # what the latest call acted on (path, command...)

    @property
    def label(self) -> str:
        return copy.label_of(copy.DESKTOP_STAGE_LABELS, self.key)


MAX_CALLS = 120  # model calls kept for the cost line (the latest ones)
MAX_FLOW = 200  # steps kept for the live flow; older ones scroll out of memory
MAX_INTERVENTIONS = 300  # harness interventions kept for the side list (the latest ones)


@dataclass(frozen=True)
class CallUse:
    """What one model call used: its number in the session, its cost and tokens when known."""

    n: int
    cost: float | None
    tokens: int | None


@dataclass
class FlowItem:
    """One row of the live flow: a tool call (a step) or a harness layer stepping in (a note).

    Only what the events carry is here: what was done, on what, how long it took and the tool's own
    short outcome. Nothing is guessed: whether a test passed is not in the events, so it is not
    shown.
    """

    kind: Literal["step", "note"]
    key: str = ""  # step: which verb ("read", "search", "write", "exec", ...)
    detail: str = ""  # step: what it acted on. note: what the layer said
    outcome: str = ""  # step: the tool's short outcome ("40 satır", "çıkış kodu 1")
    seconds: float | None = None
    status: StageStatus = "running"
    call_id: str = ""


# Tools whose category says too little ("ask_user" is a plan-category tool): the name decides.
_VERB_OF_TOOL = {"ask_user": "ask", "update_plan": "plan"}


def _verb_of(name: str, category: str | None) -> str:
    return _VERB_OF_TOOL.get(name) or (category if category in copy.DESKTOP_FLOW_DONE else "other")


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


def _plan_steps(steps: object) -> list[tuple[str, str]]:
    """The steps update_plan reports in its details: what to do and how far it is."""
    if not isinstance(steps, list):
        return []
    rows = [cast(dict[str, Any], s) for s in cast(list[object], steps) if isinstance(s, dict)]
    return [(str(r.get("step", "")), str(r.get("status", ""))) for r in rows]


def _count(value: object) -> int | None:
    """A line count a tool reported, or None (a bool is no count)."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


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
    why: str = ""


@dataclass
class SessionView:
    """State of one session's workspace. `changed` is called after every update."""

    messages: list[Message] = field(default_factory=lambda: [])
    stages: list[Stage] = field(default_factory=lambda: [])
    summary: WorkSummary = field(default_factory=WorkSummary)
    commands: list[CommandRun] = field(default_factory=lambda: [])
    memory: list[str] = field(default_factory=lambda: [])  # what the memory layer did
    flow: list[FlowItem] = field(default_factory=lambda: [])
    interventions: list[Intervention] = field(default_factory=lambda: [])
    models: dict[str, int] = field(default_factory=lambda: {})  # "provider · model" -> calls
    model_costs: dict[str, float] = field(default_factory=lambda: {})  # the same, where known
    _main: tuple[str | None, str | None] = field(default=(None, None), repr=False)
    checkpoints: int = 0  # how many times the folder's state was saved before a task
    _seen: int = field(default=0, repr=False)  # interventions seen so far (numbers the rows)
    strip: list[StepMark] = field(default_factory=lambda: [])  # steps of the last task, from 0 on
    task: int = 0  # tasks started so far: step numbers begin again with each one
    _at: int = field(default=0, repr=False)  # the step the task is at
    request: str = ""  # the last task in the person's words
    _spent: float = field(default=0.0, repr=False)  # the session's cost when the task started
    _rows: int = field(default=0, repr=False)  # tool rows so far (numbers them), never reset
    calls: list[CallUse] = field(default_factory=lambda: [])
    crew: CrewState = field(default_factory=CrewState)  # leader and delegated parts
    status: str = ""
    running: bool = False
    permission: PermissionAsk | None = None
    asked: int = 0  # permissions asked so far, never reset: tells one card from the next
    question: QuestionAsk | None = None
    queued: list[str] = field(default_factory=lambda: [])  # written mid-task, not seen yet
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

    def _count_model(self, maker: str | None, model: str | None, cost: float | None) -> None:
        """One more call answered by this model. An event names it only when calls are routed: with
        no name it was the task's main model (an old record has neither: not counted)."""
        if not model:
            maker, model = self._main
        if model:
            name = f"{maker} · {model}" if maker else model
            self.models[name] = self.models.get(name, 0) + 1
            if cost is not None:
                self.model_costs[name] = self.model_costs.get(name, 0.0) + cost

    def _close_compaction(self, done: ContextCompacted) -> None:
        """The summary is written: the compaction row that opened it now knows what it did."""
        for i in range(len(self.interventions) - 1, -1, -1):
            row = self.interventions[i]
            # Only the row that opened this very summary: auto and overflow compactions open one
            # ("start" at the same step), a manual /compact and a failed attempt do not.
            opened = row.layer == "compaction" and row.action == "start" and row.step == done.step
            if opened and row.compacted is None:
                name = f"{done.provider} · {done.model}" if done.provider and done.model else ""
                facts = Compacted(
                    done.trigger,
                    done.tokens_before,
                    done.tokens_after,
                    name or (done.model or ""),
                    done.cost_usd,
                    done.duration_seconds,
                )
                self.interventions[i] = replace(row, compacted=facts)
                return

    def reset(self) -> None:
        self.messages.clear()
        self.stages.clear()
        self.summary.reset()
        self.commands.clear()
        self.memory.clear()
        self.flow.clear()
        self.interventions.clear()
        self.models.clear()
        self.model_costs.clear()
        self.strip.clear()
        self._at, self._spent = 0, 0.0
        self._main = (None, None)
        self.checkpoints = 0
        self._seen = 0
        self.calls.clear()
        self.crew.reset()
        self.permission = None
        self.question = None
        self.queued.clear()
        self.running = False
        self._reply = None
        self.status = ""

    # ------------------------------------------------------------------ events

    def apply(self, event: Event) -> None:
        self.crew.apply(event)
        before = len(self.messages)
        match event:
            case TaskStarted(task=task, request=request, provider=maker, model=model):
                self.request = request or task
                self._main = (maker, model)
                self.task += 1
                self._at = 0
                self._spent = self.summary.cost or 0.0
                self.strip = [StepMark(0)]
                self.stages.clear()
                self.flow.clear()
                self.running = True
                self._open_stage("analyze")
            case Steered(step=at, text=text):  # the agent has it: from the queue to the chat
                if text in self.queued:
                    self.queued.remove(text)
                self._reply = None
                self.messages.append(Message("user", text, step=at))
            case ModelStarted(step=at):
                self._at = at
                self._reach(at)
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
            case ModelReplied(
                text=text,
                usage=usage,
                cost_usd=cost,
                side=side,
                provider=maker,
                model=model,
                duration_seconds=seconds,
            ):
                self._count_model(maker, model, cost)
                tokens = None
                if usage is not None and (usage.input_tokens is not None or usage.output_tokens):
                    tokens = (usage.input_tokens or 0) + (usage.output_tokens or 0)
                self.calls.append(CallUse(self.summary.model_calls + 1, cost, tokens))
                del self.calls[:-MAX_CALLS]
                if not side and (mark := self._mark()) is not None:
                    mark.seconds, mark.context = seconds, tokens
                if not side:  # a job's call leaves the open reply as it is
                    if self._reply is None and text:
                        self.messages.append(Message("agent", text))
                    self._reply = None
            case PermissionRequested(call=call, summary=summary):
                self.permission = PermissionAsk(call, summary)
                self.asked += 1
                self.status = copy.ACTIVITY_WAITING_PERMISSION
            case QuestionAsked(question=question, options=options, why=why):
                self.question = QuestionAsk(question, options, why or "")
                lines = [f"{i}. {option}" for i, option in enumerate(options, 1)]
                head = [question + (f"\n\n{why}" if why else "")]  # its own paragraph
                self.messages.append(Message("question", "\n".join([*head, *lines])))
                self.status = copy.ACTIVITY_WAITING_ANSWER
            case ToolStarted(call=call, category=category, summary=summary):
                self.permission = None
                self._tool_started(call, category)
                self.flow.append(
                    FlowItem(
                        "step",
                        _verb_of(call.name, category),
                        summary or call_target(call),
                        call_id=call.id,
                    )
                )
                del self.flow[:-MAX_FLOW]
                verb = _verb_of(call.name, category)
                if verb != "ask":  # a question has its own card
                    target = summary or call_target(call)
                    shown = "agent" if call.name == "agent" else verb
                    self._rows += 1
                    line = ToolRun(call.id, shown, target, n=self._rows)
                    self.messages.append(Message("tool", target, line))
                    if (mark := self._mark()) is not None:
                        mark.tools.append(line)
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
                step = next((f for f in reversed(self.flow) if f.call_id == call.id), None)
                if step is not None:
                    step.status = "failed" if result.is_error else "done"
                    step.seconds, step.outcome = seconds, outcome
                row = next(
                    (
                        m.tool
                        for m in reversed(self.messages)
                        if m.tool and m.tool.call_id == call.id
                    ),
                    None,
                )
                if row is not None:
                    row.status = "failed" if result.is_error else "done"
                    row.seconds, row.outcome = seconds, outcome
                    row.added, row.removed = (
                        _count(details.get("added")),
                        _count(details.get("removed")),
                    )
                    if row.added is not None and (real := edit_counts(call, details)):
                        row.added, row.removed = real
                    whole = done.full_content or result.content
                    row.text, row.cut = kept_text(call.name, whole)
                    row.done = done
                    if call.name == "update_plan" and not result.is_error:
                        row.plan = _plan_steps(details.get("steps"))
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
            case ContextCompacted() as done:
                self._count_model(done.provider, done.model, done.cost_usd)
                self._close_compaction(done)
            case HarnessIntervened(step=at, layer=layer, summary=summary, action=action):
                text = copy.intervention_text(layer, summary, event.data)
                if layer == "checkpoint":
                    self.checkpoints += 1
                self._seen += 1
                self.interventions.append(Intervention(at, layer, text, action, n=self._seen))
                if self.running and layer != "checkpoint":  # the harness list leaves it out too
                    self._reach(at)
                    self.strip[at].marks.append(self._seen)
                del self.interventions[:-MAX_INTERVENTIONS]
                if layer in CHAT_LAYERS:
                    note = copy.native_intervention(layer, text)
                    # A skipped step (a summary that failed) made no cut: it is a plain note.
                    kept = "" if action == "skip" else layer
                    self.messages.append(Message("note", note, layer=kept, n=self._seen, step=at))
                self.flow.append(FlowItem("note", detail=copy.native_intervention(layer, text)))
                del self.flow[:-MAX_FLOW]
                if layer == "memory":
                    self.memory.append(copy.desktop_memory_line(action, text))
            case SubagentPart(phase=phase) if phase != "progress":
                line = copy.part_line(event.role, event.title, phase, "", event.denials)
                self.messages.append(Message("part", line, role=event.role, phase=phase))
            case TaskFinished(reason=reason, error=error):
                self._finish(reason, error)
            case _:
                pass
        for message in self.messages[before:]:
            message.task = self.task
            if message.step is None:
                message.step = self._at
        self.summary.update(event)
        self._notify()

    def answer_question(self) -> None:
        self.question = None

    # ------------------------------------------------------------------ helpers

    def _mark(self) -> StepMark | None:
        """The notch of the step the task is at; None outside a task."""
        return self.strip[self._at] if self._at < len(self.strip) else None

    @property
    def task_cost(self) -> float | None:
        """What the last task cost so far; None while no price is known."""
        return None if self.summary.cost is None else self.summary.cost - self._spent

    def _reach(self, step: int) -> None:
        """The strip has a notch for every step up to this one (index = step number)."""
        while len(self.strip) <= step:
            self.strip.append(StepMark(len(self.strip)))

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
        for step in self.flow:
            if step.status == "running":  # a call that never reported back (denied, stopped)
                step.status = "failed" if failed else "done"
        done = Stage("done", "failed" if failed else "done")
        self.stages.append(done)
        self.running = False
        self.permission = None
        self.status = copy.native_finished_status(reason, error)
        if failed:
            self.messages.append(Message("error", self.status))

    def _notify(self) -> None:
        self.changed()
