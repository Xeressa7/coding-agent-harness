"""What a running sub-agent reports: its parts' updates, and the reader that makes them from a
child's `--output-format stream-json` lines."""

import json
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

from openhood.tools.base import short
from openhood.tools.subagent_harnesses import SubagentResult, build_result, tokens_of

Phase = Literal["started", "progress", "done", "failed", "stopped"]
ACTION_WIDTH = 80
RESULT_WIDTH = 160
MAX_UNREAD = 16  # progress updates one part may have waiting: a burst of calls, not a flood


@dataclass(frozen=True)
class PartUpdate:
    """One moment of one part; every update carries the whole picture so far."""

    part_id: str
    call_id: str
    role: str
    title: str
    harness: str
    background: bool = False
    phase: Phase = "started"
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    tool: str = ""  # the child's current tool
    action: str = ""  # what it is doing, from the tool's own describe
    steps: int = 0
    cost_usd: float | None = None
    tokens: int | None = None
    result: str = ""  # one line, once it ended
    subtype: str = ""  # how it ended, once it ended
    denials: tuple[str, ...] = ()
    timestamp: datetime | None = None


class PartFeed:
    """Updates waiting to be read. Thread-safe, never blocks the writer: a part's unread progress
    is replaced by the newer one, except that up to MAX_UNREAD different actions wait in line, so
    a step that opens several files shows each of them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: list[PartUpdate] = []
        self._running: set[str] = set()
        self._muted: set[str] = set()

    def push(self, update: PartUpdate) -> None:
        update = replace(update, timestamp=datetime.now(UTC))
        with self._lock:
            if update.part_id in self._muted:
                return
            if update.phase == "started":
                self._running.add(update.part_id)
            elif update.phase != "progress":
                self._running.discard(update.part_id)
            if update.phase == "progress":
                waiting = [
                    i
                    for i, queued in enumerate(self._queue)
                    if queued.part_id == update.part_id and queued.phase == "progress"
                ]
                if waiting:
                    last = self._queue[waiting[-1]]
                    same = (last.tool, last.action) == (update.tool, update.action)
                    if same or not last.tool or len(waiting) >= MAX_UNREAD:
                        self._queue[waiting[-1]] = update
                        return
            self._queue.append(update)

    def drain(self) -> list[PartUpdate]:
        with self._lock:
            updates, self._queue = self._queue, []
        return updates

    def forget(self) -> None:
        """The conversation was left: what its parts still say belongs to no one."""
        with self._lock:
            self._muted |= self._running
            self._running.clear()
            self._queue.clear()

    @property
    def busy(self) -> bool:
        """A part is still running or an update is unread."""
        with self._lock:
            return bool(self._running or self._queue)


def one_line(text: str) -> str:
    """The first line that says something, without markdown marks."""
    for line in text.splitlines():
        bare = line.strip().strip("#*>`- ").strip()
        if bare:
            return short(bare, RESULT_WIDTH)
    return ""


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def whole[N: (int, float)](seen: N | None, reported: N | None) -> N | None:
    """What a child spent, in money or tokens. Its result leaves out the summaries of a long
    conversation, a crashed or stopped child has no result at all, and one that prints no events
    has only the result."""
    known = [spent for spent in (seen, reported) if spent is not None]
    return max(known) if known else None


class PartWatcher:
    """Follows one child (environments/subagents.py calls it from the child's reader thread).

    `streams`: the child prints events while it works (openhood); others report only their start
    and end."""

    def __init__(self, feed: PartFeed, first: PartUpdate) -> None:
        self._feed = feed
        self._now = first
        self.tokens: int | None = None  # used so far, as far as the output says
        self.streams = first.harness == "openhood"

    @property
    def cost_usd(self) -> float | None:
        return self._now.cost_usd

    @property
    def now(self) -> PartUpdate:
        """The part as last seen: also the model the child said it runs on."""
        return self._now

    def begin(self) -> None:
        self._feed.push(self._now)

    def line(self, raw: bytes) -> bool:
        """Reads one output line; False when it was an event (not kept for the result)."""
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return True
        if not isinstance(data, dict):
            return True
        event = cast(dict[str, Any], data)
        kind = event.get("kind")
        if not isinstance(kind, str):
            return True
        changed = self._read(kind, event)
        if changed != self._now:
            self._now = changed
            self._feed.push(replace(changed, phase="progress"))
        return False

    def _read(self, kind: str, event: dict[str, Any]) -> PartUpdate:
        now = self._now
        if kind == "task_started":
            named = {
                key: value
                for key in ("provider", "model")
                if isinstance(value := event.get(key), str)
            }
            effort = event.get("effort", now.effort)  # null says: the model's default
            return replace(now, **named, effort=effort if isinstance(effort, str) else None)
        if kind == "model_started" and isinstance(step := event.get("step"), int):
            return replace(now, steps=step)
        if kind in ("model_replied", "context_compacted"):
            used = tokens_of(event.get("usage"))
            if used is not None:
                self.tokens = (self.tokens or 0) + used
            cost = _number(event.get("cost_usd"))
            if cost is not None:
                return replace(now, tokens=self.tokens, cost_usd=(now.cost_usd or 0.0) + cost)
            return now if self.tokens is None else replace(now, tokens=self.tokens)
        if kind == "tool_started" and isinstance(call := event.get("call"), dict):
            name = str(cast(dict[str, Any], call).get("name") or "")
            summary = event.get("summary")
            action = summary if isinstance(summary, str) and summary else name
            return replace(now, tool=name, action=short(action, ACTION_WIDTH))
        return now

    def close(self, stdout: str, stderr: str, exit_code: int | None, stopped: bool) -> None:
        result = build_result(self._now.harness, stdout, stderr, exit_code, stopped=stopped)
        self._end(result)

    def _end(self, result: SubagentResult) -> None:
        now = self._now
        if result.subtype == "stopped":
            phase: Phase = "stopped"
        elif result.is_error or result.subtype != "success":
            phase = "failed"
        else:
            phase = "done"
        # A failure says why; a refused permission still carries the child's answer.
        why = result.error if phase == "failed" and not result.permission_denials else None
        self._now = now = replace(
            now,
            cost_usd=whole(now.cost_usd, result.total_cost_usd),
            tokens=whole(
                self.tokens,
                result.tokens if result.tokens is not None else tokens_of(result.usage),
            ),
        )
        self._feed.push(
            replace(
                now,
                phase=phase,
                subtype=result.subtype,
                result=one_line(why or result.result),
                steps=now.steps if result.num_turns is None else result.num_turns,
                denials=result.permission_denials,
            )
        )
