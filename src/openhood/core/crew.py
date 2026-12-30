"""The crew view of a session: who leads, which parts a task was split into, how each one is
doing and in what order it happened. A fold over the session's events, so a live session and a
saved log read the same. Every task of the session stays readable."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

from openhood.core.events import (
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReplied,
    ModelStarted,
    PermissionRequested,
    QuestionAsked,
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ToolCall
from openhood.tools.base import short

PartState = Literal["waiting", "running", "done", "failed", "stopped"]
LeaderState = Literal["idle", "working", "waiting", "done", "failed", "stopped"]
_LEADER_END: dict[str, LeaderState] = {
    "done": "done",
    "error": "failed",
    "cancelled": "stopped",
    "step_limit": "stopped",
}
MAX_ACTIONS = 60  # the latest ones a part keeps; the view is pushed on every change


@dataclass(frozen=True)
class Part:
    id: str  # "" while it only waits (the call has not started a child)
    call_id: str
    role: str
    title: str
    state: PartState = "waiting"
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    background: bool = False
    started_at: datetime | None = None
    ended_at: datetime | None = None
    cost_usd: float | None = None
    tokens: int | None = None
    steps: int = 0
    tool: str = ""
    action: str = ""
    result: str = ""
    subtype: str = ""
    denials: tuple[str, ...] = ()
    carried: bool = False  # still running from an earlier task
    asked: str = ""  # what the leader told it to do
    answer: str = ""  # its whole answer, when the leader waited for it
    actions: tuple[tuple[str, str], ...] = ()  # (tool, target) in order, a repeat counts once
    actions_cut: int = 0  # earlier ones left out of `actions`
    agent_id: str = ""  # a background part's id for agent_output
    log_path: str = ""  # the child's own session log, known once its result was read


def _elapsed(start: datetime | None, end: datetime | None, now: datetime) -> float | None:
    return None if start is None else max(0.0, round(((end or now) - start).total_seconds(), 1))


def _waiting(call: ToolCall) -> Part | None:
    """The part an `agent` call of a reply will start; None for one that starts none."""
    if call.name != "agent":
        return None
    try:
        raw: object = json.loads(call.arguments)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    args = cast(dict[str, Any], raw)
    if args.get("live_id"):  # a message into an open chat, not a part
        return None
    title = str(args.get("title") or args.get("prompt") or "")
    harness = str(args.get("harness") or "openhood")
    role = str(args.get("role") or "worker") if harness == "openhood" else harness
    return Part("", call.id, role, short(title, 40), asked=str(args.get("prompt") or ""))


def _answer(content: str) -> str:
    """The child's own text of an `agent` result, without the lines about the run."""
    _, marker, text = content.partition("\n--- result ---\n")
    return text if marker else content


@dataclass
class _Task:
    """One task of the session."""

    title: str = ""
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    state: LeaderState = "idle"
    started: datetime | None = None
    ended: datetime | None = None
    cost: float | None = None
    split: bool = False  # this task started a part
    parts: list[Part] = field(default_factory=lambda: [])
    notes: list[dict[str, Any]] = field(default_factory=lambda: [])  # why the crew fell short
    flow: list[dict[str, Any]] = field(default_factory=lambda: [])  # hand-outs, in order
    steps: int = 0  # the leader's replies since its last hand-out
    acted: bool = False  # it wrote or ran something itself since then
    last_text: str = ""  # its latest reply that called no tool


class CrewState:
    """The fold. `version` changes whenever what the view shows does (elapsed time aside)."""

    def __init__(self) -> None:
        self.version = 0
        self.reset()

    def reset(self) -> None:
        self._past: list[_Task] = []
        self._task = _Task()
        self._seen: set[str] = set()  # part ids of the whole session
        self.version += 1

    def apply(self, event: Event) -> None:
        task = self._task
        match event:
            case TaskStarted():
                carried = [replace(p, carried=True) for p in task.parts if p.state == "running"]
                if task.started is not None:
                    self._past.append(task)
                self._task = _Task(
                    title=event.request or event.task,
                    provider=event.provider,
                    model=event.model,
                    effort=event.effort,
                    state="working",
                    started=event.timestamp,
                    parts=carried,
                )
            case ModelReplied():
                self._spend(event.cost_usd)
                if not event.side:
                    self._reply(event)
            case ContextCompacted():
                self._spend(event.cost_usd)
            case PermissionRequested() | QuestionAsked():
                task.state = "waiting"
            case ModelStarted():
                if task.state != "waiting":
                    task.state = "working"
            case ToolStarted(category=category):
                task.state = "working"
                task.acted = task.acted or category in ("write", "exec")
            case ToolFinished(call=call):
                task.state = "working"
                # Refused or failed before a child started: nothing is waiting any more.
                task.parts = [
                    p for p in task.parts if not (p.call_id == call.id and p.state == "waiting")
                ]
                if call.name == "agent":
                    text = _answer(event.full_content or event.result.content)
                    task.parts = [
                        replace(p, answer=text) if p.call_id == call.id and not p.background else p
                        for p in task.parts
                    ]
                self._link(event)
            case SubagentPart():
                self._part(event)
            case HarnessIntervened():
                if not self._note(event):
                    return
            case TaskFinished(reason=reason):
                task.state, task.ended = _LEADER_END[reason], event.timestamp
                task.parts = [p for p in task.parts if p.state != "waiting"]
                if reason in ("cancelled", "error"):  # the waits were cut: their children too
                    task.parts = [
                        replace(p, state="stopped", ended_at=event.timestamp)
                        if p.state == "running" and not p.background
                        else p
                        for p in task.parts
                    ]
                if task.split:
                    self._say(task.last_text, final=True)
            case _:
                return
        self.version += 1

    def _reply(self, event: ModelReplied) -> None:
        task = self._task
        task.steps += 1
        task.last_text = "" if event.tool_calls else event.text.strip()
        started = [p for p in map(_waiting, event.tool_calls) if p is not None]
        if not started:
            return
        task.parts += started
        task.steps -= 1  # the hand-out itself is not the leader looking around
        self._say(event.text.strip())
        calls = [p.call_id for p in started]
        task.flow.append({"kind": "round", "parts": calls})

    def _say(self, text: str, *, final: bool = False) -> None:
        """The leader's entry before a hand-out, and the one that closes the task."""
        task = self._task
        entry = {"kind": "leader", "text": text, "steps": task.steps, "acted": task.acted}
        task.flow.append({**entry, "final": final})
        task.steps, task.acted = 0, False

    def settle(self) -> None:
        """A replayed log: nothing in it can still be running."""
        for task in (*self._past, self._task):
            task.parts = [
                replace(p, state="stopped", ended_at=p.ended_at or p.started_at)
                if p.state == "running"
                else p
                for p in task.parts
                if p.state != "waiting"
            ]
            if task.state in ("working", "waiting"):
                task.state = "stopped"
                task.ended = task.ended or task.started
        self.version += 1

    def _note(self, event: HarnessIntervened) -> bool:
        data = event.data or {}
        role = data.get("role")
        told = event.layer == "subagents" and data.get("code") != "late_results"
        routed_away = (
            event.layer == "model_roles"
            and event.action in ("unrouted", "fallback")
            and role not in ("compact", "refine")
        )
        note = {"code": data.get("code"), "role": role, "summary": event.summary}
        new = (told or routed_away) and note not in self._task.notes
        if new:
            self._task.notes.append(note)
        return new

    def _link(self, event: ToolFinished) -> None:
        """Which log a part wrote: its result names it, a background part's comes later."""
        if event.call.name not in ("agent", "agent_output"):
            return
        agent_id = str(event.details.get("agent_id") or "")
        log_path = str(event.details.get("log_path") or "")
        every = [p for t in (*self._past, self._task) for p in t.parts]
        if event.call.name == "agent":
            part_id = next((p.id for p in every if p.call_id == event.call.id), "")
        else:  # ids start over when a session is resumed: the latest one is meant
            part_id = next(
                (p.id for p in reversed(every) if agent_id and p.agent_id == agent_id), ""
            )
        if not part_id:
            return
        for task in (*self._past, self._task):
            task.parts = [
                replace(p, agent_id=agent_id or p.agent_id, log_path=log_path or p.log_path)
                if p.id == part_id
                else p
                for p in task.parts
            ]

    def _spend(self, cost: float | None) -> None:
        if cost is not None:
            self._task.cost = (self._task.cost or 0.0) + cost

    def _part(self, event: SubagentPart) -> None:
        task = self._task
        owners = [t for t in (*self._past, task) if any(p.id == event.part_id for p in t.parts)]
        if not owners:
            if event.part_id in self._seen:
                return
            self._seen.add(event.part_id)
            index = next(
                (
                    i
                    for i, p in enumerate(task.parts)
                    if p.state == "waiting" and p.call_id == event.call_id
                ),
                len(task.parts),
            )
            if index == len(task.parts):  # no reply announced it: it joins the latest round
                self._join_round(event)
                task.parts.append(Part(event.part_id, event.call_id, event.role, event.title))
            task.parts[index] = self._moved(task.parts[index], event)
            task.split = True
            return
        for owner in owners:  # a carried part moves in the task that handed it out too
            owner.parts = [
                self._moved(p, event) if p.id == event.part_id else p for p in owner.parts
            ]

    def _join_round(self, event: SubagentPart) -> None:
        flow = self._task.flow
        if flow and flow[-1]["kind"] == "round":
            flow[-1] = {**flow[-1], "parts": [*flow[-1]["parts"], event.call_id]}
        else:
            flow.append({"kind": "round", "parts": [event.call_id]})

    @staticmethod
    def _moved(old: Part, event: SubagentPart) -> Part:
        running = event.phase in ("started", "progress")
        state: PartState = (
            "running" if running else cast(PartState, event.phase)  # done, failed, stopped
        )
        action = (event.tool, event.action)
        actions = old.actions
        if event.tool and actions[-1:] != (action,):
            actions = (*actions, action)
        cut = max(0, len(actions) - MAX_ACTIONS)
        return replace(
            old,
            actions=actions[cut:],
            actions_cut=old.actions_cut + cut,
            id=event.part_id,
            role=event.role,
            title=event.title,
            state=state,
            provider=event.provider,
            model=event.model,
            effort=event.effort,
            background=event.background,
            started_at=old.started_at or event.timestamp,
            ended_at=None if running else event.timestamp,
            cost_usd=event.cost_usd,
            tokens=event.tokens,
            steps=event.steps,
            tool=event.tool,
            action=event.action,
            result=event.result,
            subtype=event.subtype,
            denials=event.denials,
        )

    def view(self, now: datetime | None = None, task: int | None = None) -> dict[str, Any]:
        """JSON-ready view of one task (`task` counts from 0, None: the latest; out of range:
        the latest). `elapsed_s` of a running part counts up to `now`."""
        now = now or datetime.now(UTC)
        every = [*self._past, self._task] if self._task.started is not None else [self._task]
        index = task if task is not None and 0 <= task < len(every) else len(every) - 1
        shown = every[index]
        parts = [
            {
                "id": p.id or None,
                "call_id": p.call_id,
                "role": p.role,
                "title": p.title,
                "state": p.state,
                "provider": p.provider,
                "model": p.model,
                "effort": p.effort,
                "background": p.background,
                "carried": p.carried,
                "started_at": p.started_at.isoformat() if p.started_at else None,
                "elapsed_s": _elapsed(p.started_at, p.ended_at, now),
                "cost_usd": p.cost_usd,
                "tokens": p.tokens,
                "steps": p.steps,
                "tool": p.tool,
                "action": p.action,
                "result": p.result,
                "subtype": p.subtype,
                "denials": list(p.denials),
                "asked": p.asked,
                "answer": p.answer,
                "actions": [list(a) for a in p.actions],
                "actions_cut": p.actions_cut,
                "log_path": p.log_path,
                "ended_at": p.ended_at.isoformat() if p.ended_at else None,
            }
            for p in shown.parts
        ]
        costs = [c for c in (shown.cost, *(p.cost_usd for p in shown.parts)) if c is not None]
        tokens = [t for t in (p.tokens for p in shown.parts) if t is not None]
        elapsed = _elapsed(shown.started, shown.ended, now)
        counts = {
            state: sum(p.state == state for p in shown.parts)
            for state in ("waiting", "running", "done", "failed", "stopped")
        }
        finished = shown.state in ("done", "failed", "stopped")
        kept = {p.call_id for p in shown.parts}
        flow: list[dict[str, Any]] = []
        for entry in shown.flow:
            if entry["kind"] != "round":
                flow.append(dict(entry))
            elif calls := [c for c in entry["parts"] if c in kept]:
                flow.append({**entry, "parts": calls})
            elif flow and flow[-1]["kind"] == "leader":
                flow.pop()  # every call of the hand-out was refused: there was none
        return {
            "leader": {
                "provider": shown.provider,
                "model": shown.model,
                "effort": shown.effort,
                "state": shown.state,
                "started_at": shown.started.isoformat() if shown.started else None,
                "elapsed_s": elapsed,
                "cost_usd": shown.cost,
            },
            "parts": parts,
            "flow": flow,
            "totals": {
                "parts": len(parts),
                **counts,
                "cost_usd": sum(costs) if costs else None,
                "steps": sum(p.steps for p in shown.parts),
                "tokens": sum(tokens) if tokens else None,
                "elapsed_s": elapsed,
            },
            "not_split": finished and not shown.split,
            "notes": [dict(n) for n in shown.notes],
            "task": index,
            "tasks": [
                {
                    "index": i,
                    "title": short(t.title, 80),
                    "state": t.state,
                    "parts": len(t.parts),
                    "at": t.started.isoformat() if t.started else None,
                }
                for i, t in enumerate(every)
                if t.started is not None
            ],
        }


def crew_view(events: Iterable[Event], now: datetime | None = None) -> dict[str, Any]:
    """The crew view of these events (see `CrewState.view`)."""
    state = CrewState()
    for event in events:
        state.apply(event)
    return state.view(now)
