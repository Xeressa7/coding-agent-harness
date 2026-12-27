"""The crew view of a session: who leads, which parts the task was split into and how each one
is doing. A fold over the session's events, so a live session and a saved log read the same."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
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
    steps: int = 0
    tool: str = ""
    action: str = ""
    result: str = ""
    subtype: str = ""
    denials: tuple[str, ...] = ()
    carried: bool = False  # still running from an earlier task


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
    return Part("", call.id, role, short(title, 40))


class CrewState:
    """The fold. `version` changes whenever what the view shows does (elapsed time aside)."""

    def __init__(self) -> None:
        self.version = 0
        self.reset()

    def reset(self) -> None:
        self._parts: list[Part] = []
        self._provider: str | None = None
        self._model: str | None = None
        self._effort: str | None = None
        self._state: LeaderState = "idle"
        self._started: datetime | None = None
        self._ended: datetime | None = None
        self._cost: float | None = None
        self._split = False  # this task started a part
        self._seen: set[str] = set()  # part ids of the whole session
        self._notes: list[dict[str, Any]] = []  # why the crew did not work as set up
        self.version += 1

    def apply(self, event: Event) -> None:
        match event:
            case TaskStarted():
                self._parts = [
                    replace(p, carried=True) for p in self._parts if p.state == "running"
                ]
                self._provider, self._model = event.provider, event.model
                self._effort = event.effort
                self._state, self._split, self._cost = "working", False, None
                self._notes = []
                self._started, self._ended = event.timestamp, None
            case ModelReplied():
                self._spend(event.cost_usd)
                if not event.side:
                    self._parts += [p for p in map(_waiting, event.tool_calls) if p is not None]
            case ContextCompacted():
                self._spend(event.cost_usd)
            case PermissionRequested() | QuestionAsked():
                self._state = "waiting"
            case ModelStarted() | ToolStarted():
                if self._state != "waiting" or isinstance(event, ToolStarted):
                    self._state = "working"
            case ToolFinished(call=call):
                self._state = "working"
                # Refused or failed before a child started: nothing is waiting any more.
                self._parts = [
                    p for p in self._parts if not (p.call_id == call.id and p.state == "waiting")
                ]
            case SubagentPart():
                self._part(event)
            case HarnessIntervened():
                if not self._note(event):
                    return
            case TaskFinished(reason=reason):
                self._state, self._ended = _LEADER_END[reason], event.timestamp
                self._parts = [p for p in self._parts if p.state != "waiting"]
                if reason in ("cancelled", "error"):  # the waits were cut: their children too
                    self._parts = [
                        replace(p, state="stopped", ended_at=event.timestamp)
                        if p.state == "running" and not p.background
                        else p
                        for p in self._parts
                    ]
            case _:
                return
        self.version += 1

    def settle(self) -> None:
        """A replayed log: nothing in it can still be running."""
        self._parts = [
            replace(p, state="stopped", ended_at=p.ended_at or p.started_at)
            if p.state == "running"
            else p
            for p in self._parts
            if p.state != "waiting"
        ]
        if self._state in ("working", "waiting"):
            self._state = "stopped"
            self._ended = self._ended or self._started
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
        new = (told or routed_away) and note not in self._notes
        if new:
            self._notes.append(note)
        return new

    def _spend(self, cost: float | None) -> None:
        if cost is not None:
            self._cost = (self._cost or 0.0) + cost

    def _part(self, event: SubagentPart) -> None:
        index = next((i for i, p in enumerate(self._parts) if p.id == event.part_id), None)
        if index is None and event.part_id in self._seen:
            return  # the late end of an earlier task's part
        self._seen.add(event.part_id)
        if index is None:
            index = next(
                (
                    i
                    for i, p in enumerate(self._parts)
                    if p.state == "waiting" and p.call_id == event.call_id
                ),
                len(self._parts),
            )
            old = Part(event.part_id, event.call_id, event.role, event.title)
            self._split = True
        else:
            old = self._parts[index]
        running = event.phase in ("started", "progress")
        state: PartState = (
            "running" if running else cast(PartState, event.phase)  # done, failed, stopped
        )
        part = replace(
            old,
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
            steps=event.steps,
            tool=event.tool,
            action=event.action,
            result=event.result,
            subtype=event.subtype,
            denials=event.denials,
        )
        self._parts[index : index + 1] = [part]

    def view(self, now: datetime | None = None) -> dict[str, Any]:
        """JSON-ready. `elapsed_s` of a running part counts up to `now`."""
        now = now or datetime.now(UTC)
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
                "steps": p.steps,
                "tool": p.tool,
                "action": p.action,
                "result": p.result,
                "subtype": p.subtype,
                "denials": list(p.denials),
            }
            for p in self._parts
        ]
        costs = [c for c in (self._cost, *(p.cost_usd for p in self._parts)) if c is not None]
        elapsed = _elapsed(self._started, self._ended, now)
        counts = {
            state: sum(p.state == state for p in self._parts)
            for state in ("waiting", "running", "done", "failed", "stopped")
        }
        finished = self._state in ("done", "failed", "stopped")
        return {
            "leader": {
                "provider": self._provider,
                "model": self._model,
                "effort": self._effort,
                "state": self._state,
                "started_at": self._started.isoformat() if self._started else None,
                "elapsed_s": elapsed,
                "cost_usd": self._cost,
            },
            "parts": parts,
            "totals": {
                "parts": len(parts),
                **counts,
                "cost_usd": sum(costs) if costs else None,
                "elapsed_s": elapsed,
            },
            "not_split": finished and not self._split,
            "notes": [dict(n) for n in self._notes],
        }


def crew_view(events: Iterable[Event], now: datetime | None = None) -> dict[str, Any]:
    """The crew view of these events (see `CrewState.view`)."""
    state = CrewState()
    for event in events:
        state.apply(event)
    return state.view(now)
