"""The desktop's brain without a window: sessions, projects, review, terminal, settings.

The Electron window draws what this class returns and tells it what the person did; it holds no
state of its own. Everything is plain Python over the session modules (`Tab`, `Review`,
`SessionView`, the data readers), so one session can never reach another's context: every call that
touches a session names its id and only that tab's objects are used.

Changes are pushed, not polled: a subscriber gets small messages (`{"type": "session", ...}`) and
reads what it needs. A session's snapshot is sent after a short delay, so a streaming reply does
not produce a message per token.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop import crew as crew_data
from openhood.cli.desktop import inside as inside_data
from openhood.cli.desktop import layers as layers_data
from openhood.cli.desktop import settings as settings_data
from openhood.cli.desktop.compare import Comparison
from openhood.cli.desktop.connections import kind_of as connection_kind
from openhood.cli.desktop.connections import links
from openhood.cli.desktop.customizations import load_customizations
from openhood.cli.desktop.experiments import measured_layers
from openhood.cli.desktop.files import MAX_ENTRIES, list_dir, read_log
from openhood.cli.desktop.memory import load_memory, read_note, search
from openhood.cli.desktop.overview import GitInfo, read_git
from openhood.cli.desktop.projects import (
    Project,
    forget,
    load_projects,
    remember,
    same_folder,
    save_projects,
)
from openhood.cli.desktop.review import analyse
from openhood.cli.desktop.sidebar import SessionRow, build_groups, load_pins, save_pins
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.tasks import (
    TaskRecord,
    kind_of,
    scan_tasks,
    when_text,
)
from openhood.cli.desktop.terminal import job_rows, stop_job
from openhood.cli.desktop.viewmodel import Intervention, Message, SessionView
from openhood.cli.diff_view import DiffLine, edit_diff
from openhood.cli.layer_menu import build_menu, layer_names
from openhood.cli.summary import cost_text, elapsed
from openhood.cli.themes import DESKTOP_PALETTES, desktop_css
from openhood.core.anatomy import PRESETS
from openhood.core.checkpoints import CheckpointUnavailable
from openhood.core.compaction import estimate_context
from openhood.core.config import OPENHOOD_HOME, is_unsafe_root, project_sessions_dir
from openhood.core.session_log import SessionSummary, list_sessions
from openhood.environments.local import shutdown_all
from openhood.llm.credentials import key_source
from openhood.llm.providers import PROVIDERS
from openhood.tools.base import is_secret, short

JSON = dict[str, Any]
PUSH_DELAY = 0.05  # seconds: a burst of changes becomes one message
RECENT = 8  # saved sessions in the sidebar when nothing is searched
MAX_PREVIEW = 100_000  # characters of a file the file view reads
MAX_CHANGED_SHOWN = 6
SUBSCRIBER_QUEUE = 256  # pushes a slow window may fall behind before old ones are dropped


def _rows(rows: list[DiffLine]) -> list[JSON]:
    # "note" rows are for the terminal only: the desktop knows add/del/ctx/gap
    return [{"kind": r.kind, "number": r.number, "text": r.text} for r in rows if r.kind != "note"]


def _intervention_json(i: Intervention) -> JSON:
    """A harness row: what it said, the event's own word for what it did, and the facts it has."""
    facts: list[JSON] = []
    if (c := i.compacted) is not None:
        facts.append(
            {
                "label": copy.DESKTOP_IV_FACT_WHEN,
                "value": copy.label_of(copy.DESKTOP_IV_WHEN, c.trigger),
            }
        )
        facts.append(
            {
                "label": copy.DESKTOP_IV_FACT_CONTEXT,
                "value": f"{_n(c.tokens_before)} → {_n(c.tokens_after)}",
            }
        )
        if c.model:
            facts.append({"label": copy.DESKTOP_IV_FACT_MODEL, "value": c.model})
        if c.cost is not None:
            facts.append({"label": copy.DESKTOP_IV_FACT_COST, "value": cost_text(c.cost)})
        if c.seconds is not None:
            facts.append({"label": copy.DESKTOP_IV_FACT_TIME, "value": elapsed(c.seconds)})
    return {
        "n": i.n,
        "step": i.step,
        "layer": i.layer,
        "title": copy.label_of(copy.LAYER_TITLES, i.layer),
        "summary": i.summary,
        "does": copy.DESKTOP_IV_ACTIONS.get(i.action, ""),
        "facts": facts,
    }


def _n(value: int) -> str:
    """12345 -> "12.345" (the Turkish thousands separator)."""
    return f"{value:,}".replace(",", ".")


def _strip_json(view: SessionView) -> list[JSON]:
    """The step strip: a notch per step of the last task and the harness rows that came at it."""
    titles = {i.n: copy.label_of(copy.LAYER_TITLES, i.layer) for i in view.interventions}
    return [
        {
            "n": s.n,
            "marks": s.marks,
            "seconds": s.seconds,
            "context": s.context,
            "tools": [{"verb": t.verb, "bad": t.bad} for t in s.tools],
            "label": copy.desktop_step_label(
                s.n, [titles[m] for m in s.marks if m in titles], s.seconds, s.context
            ),
        }
        for s in view.strip
    ]


def _commands_text(view: SessionView) -> str:
    """How the commands of the last task ended, by their exit codes."""
    ran = [t for step in view.strip for t in step.tools if t.verb == "exec"]
    return copy.desktop_review_commands(len(ran), sum(t.bad for t in ran)) if ran else ""


def _harness_share(view: SessionView) -> JSON | None:
    """What the harness did in the last task: at how many steps, and each layer's count with the
    tokens it took out of the context where an event says so."""
    known = {i.n: i for i in view.interventions}
    found = [known[n] for step in view.strip for n in step.marks if n in known]
    if not found:
        return None
    layers: dict[str, JSON] = {}
    saved: dict[str, int] = {}
    for i in found:
        title = copy.label_of(copy.LAYER_TITLES, i.layer)
        row = layers.setdefault(i.layer, {"layer": i.layer, "title": title, "count": 0})
        row["count"] += 1
        if i.compacted is not None:
            saved[i.layer] = (
                saved.get(i.layer, 0) + i.compacted.tokens_before - i.compacted.tokens_after
            )
    for name, row in layers.items():
        row["effect"] = copy.desktop_tokens_saved(saved[name]) if saved.get(name, 0) > 0 else ""
    touched = sum(1 for step in view.strip if step.n and step.marks)
    return {
        "text": copy.desktop_harness_share(len(view.strip) - 1, touched),
        "layers": sorted(layers.values(), key=lambda row: -row["count"]),
    }


def _message_json(m: Message, task: int) -> JSON:
    """A conversation row: plain text, or for a tool call the verb, target and how it ended.
    `step` only for rows of the last task, the one the strip shows."""
    row: JSON = {"kind": m.kind, "text": m.text}
    if m.step is not None and m.task == task:
        row["step"] = m.step
    if m.n:
        row["n"] = m.n
    if m.layer:
        row["layer"] = m.layer
    if m.role:
        row["role"], row["phase"] = m.role, m.phase
    if m.tool is not None:
        t = m.tool
        row["tool"] = {
            "verb": t.verb,
            "target": t.target,
            "status": t.status,
            "bad": t.bad,
            "outcome": t.outcome,
            "seconds": None if t.seconds is None else round(t.seconds, 1),
            "added": t.added,
            "removed": t.removed,
            "opens": t.n if t.done is not None and t.text else None,
        }
        if t.plan:
            done = sum(status == "completed" for _, status in t.plan)
            row["plan"] = {
                "text": copy.desktop_plan_done(done, len(t.plan)),
                "steps": [{"step": step, "status": status} for step, status in t.plan],
            }
    return row


@dataclass
class Open:
    """An open session: its id (stable while it is open) and its tab."""

    id: str
    tab: Tab


@dataclass(frozen=True)
class _Usage:
    """Steps, tokens and cost of the latest task: leader and crew parts, known values only."""

    leader_steps: int = 0
    leader_tokens: int | None = None
    leader_cost: float | None = None
    crew_parts: int = 0
    crew_steps: int = 0
    crew_tokens: int | None = None
    crew_cost: float | None = None
    tokens_partial: bool = False
    cost_partial: bool = False

    @property
    def steps(self) -> int:
        return self.leader_steps + self.crew_steps

    @property
    def tokens(self) -> int | None:
        known = [v for v in (self.leader_tokens, self.crew_tokens) if v is not None]
        return sum(known) if known else None

    @property
    def cost(self) -> float | None:
        known = [v for v in (self.leader_cost, self.crew_cost) if v is not None]
        return sum(known) if known else None


def _make_room(queue: "asyncio.Queue[JSON]") -> None:
    """A slow subscriber's full queue: drop the stale `session` snapshots first (a newer one
    follows), and the oldest message when nothing else is left to drop."""
    kept: list[JSON] = []
    while not queue.empty():
        message = queue.get_nowait()
        if message.get("type") != "session":
            kept.append(message)
    for message in kept[-(queue.maxsize // 2) :]:
        queue.put_nowait(message)


class DesktopService:
    def __init__(
        self,
        first: ChatSession,
        make_session: Callable[[], ChatSession],
        *,
        make_session_in: Callable[[Path], ChatSession] | None = None,
        settings_path: Path | None = None,
        projects_file: Path | None = None,
        pins_file: Path | None = None,
        evals_dir: Path | None = None,
    ) -> None:
        self._make_session = make_session
        self._make_session_in = make_session_in  # None: one project only
        self._settings_path = settings_path  # None: the user's settings file
        self._projects_file = projects_file  # None: kept in memory, never written
        self._pins_file = pins_file
        self._evals_dir = evals_dir or OPENHOOD_HOME / "evals"  # what `openhood eval` wrote
        self._spare: ChatSession | None = first  # the session the next tab will use
        self._crew_setup = first.crew_setup  # one proposal for the whole app session
        self._first = first.root
        self._first_dir = first.sessions_dir
        self._home_dir = first.sessions_dir.parent
        self._active = first.root
        self._pins: set[str] = load_pins(pins_file) if pins_file else set()
        self.projects: list[Project] = load_projects(projects_file) if projects_file else []
        self._remember(first.root)
        self.opened: list[Open] = []
        self._found: list[SessionSummary] = []
        self._tasks: list[TaskRecord] = []
        self._git: GitInfo | None = None
        self._theme = settings_data.saved_theme(settings_path)
        self._subscribers: set[asyncio.Queue[JSON]] = set()
        self._pending: set[str] = set()
        self._signature: dict[str, tuple[object, ...]] = {}
        self._crew_version: dict[str, int] = {}
        self._background: set[asyncio.Future[Any]] = set()
        self._login: JSON = {"state": "idle", "message": "", "url": ""}  # the browser login
        self._comparisons: dict[str, Comparison] = {}
        self._compare_pending: set[str] = set()

    # ------------------------------------------------------------------ pushing

    def subscribe(self) -> asyncio.Queue[JSON]:
        queue: asyncio.Queue[JSON] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[JSON]) -> None:
        self._subscribers.discard(queue)

    def publish(self, message: JSON) -> None:
        for queue in self._subscribers:
            if queue.full():
                _make_room(queue)
            queue.put_nowait(message)

    def _later(self, work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _touch(self, entry: Open) -> None:
        """A tab's view changed: its snapshot goes out in a moment (streaming sends many)."""
        if entry.id in self._pending:
            return
        self._pending.add(entry.id)
        asyncio.get_running_loop().call_later(PUSH_DELAY, self._flush, entry.id)

    def _flush(self, session_id: str) -> None:
        self._pending.discard(session_id)
        entry = self._entry(session_id)
        if entry is None:
            return
        self.publish({"type": "session", "id": session_id, "data": self.snapshot(entry)})
        version = entry.tab.view.crew.version
        if self._crew_version.get(session_id) != version:
            self._crew_version[session_id] = version
            data = self._crew_json(entry)
            self.publish({"type": "crew", "id": session_id, "data": data})
        signature = (entry.tab.state, entry.tab.title, len(entry.tab.review.items))
        if self._signature.get(session_id) != signature:  # the sidebar shows exactly these
            self._signature[session_id] = signature
            self.publish({"type": "sidebar"})

    # ------------------------------------------------------------------ lookups

    def _entry(self, session_id: str) -> Open | None:
        return next((e for e in self.opened if e.id == session_id), None)

    @property
    def active(self) -> Path:
        return self._active

    def _dir_of(self, root: Path) -> Path:
        if same_folder(root, self._first):
            return self._first_dir
        return project_sessions_dir(root, self._home_dir)

    def _remember(self, root: Path) -> None:
        self.projects = remember(self.projects, root.resolve(), datetime.now())
        if self._projects_file is not None:
            save_projects(self.projects, self._projects_file)

    def _build_session(self, root: Path) -> ChatSession:
        if same_folder(root, self._first) or self._make_session_in is None:
            session = self._make_session()
        else:
            session = self._make_session_in(root)
        session.crew_setup = self._crew_setup
        return session

    def _ensure_spare(self) -> ChatSession:
        """The session kept ready for the next tab: always one of the active project."""
        spare = self._spare
        if spare is not None and same_folder(spare.root, self._active):
            return spare
        fresh = self._build_session(self._active)
        self._spare = fresh
        if spare is not None:
            self._later(spare.aclose(own_only=True))
        return fresh

    def _settings_session(self, session_id: str | None) -> ChatSession:
        entry = self._entry(session_id) if session_id else None
        return entry.tab.session if entry is not None else self._ensure_spare()

    def _folder_busy(self, tab: Tab) -> bool:
        """A task or a background part runs in this tab or in any tab on the same folder: they
        share one checkpoint repository, so the list is a moving target and a reject could undo
        the other task."""
        return any(
            e.tab.working and same_folder(e.tab.session.root, tab.session.root) for e in self.opened
        )

    # ------------------------------------------------------------------ texts and theme

    @staticmethod
    def texts() -> JSON:
        """Every user-visible text the window needs, straight from `copy.py`: constants only (a
        text with a number in it is made here, in the data the window reads)."""
        out: JSON = {}
        for name in dir(copy):
            if not name.startswith(
                (
                    "DESKTOP_",
                    "ACTIVITY_",
                    "THEME_LABELS",
                    "FINISH_",
                    "PERM_",
                    "NATIVE_",
                    "ROLE_",
                    "PART_",
                    "LEADER_",
                    "CREW_",
                )
            ):
                continue
            value = getattr(copy, name)
            if isinstance(value, str | dict | tuple | list):
                out[name] = value
        out["UNFINISHED"] = copy.UNFINISHED
        return out

    def theme_css(self) -> str:
        return desktop_css(DESKTOP_PALETTES[self._theme])

    # ------------------------------------------------------------------ session snapshots

    @staticmethod
    def _usage(entry: Open) -> _Usage:
        """Latest task's use: leader summary plus every crew part, summed where known."""
        summary = entry.tab.view.summary
        parts = entry.tab.view.crew.view()["parts"]
        costs = [p["cost_usd"] for p in parts if p["cost_usd"] is not None]
        tokens = [p["tokens"] for p in parts if p["tokens"] is not None]
        return _Usage(
            leader_steps=summary.model_calls,
            leader_tokens=(
                summary.input_tokens + summary.output_tokens if summary.usage_seen else None
            ),
            leader_cost=summary.cost,
            crew_parts=len(parts),
            crew_steps=sum(p["steps"] for p in parts),
            crew_tokens=sum(tokens) if tokens else None,
            crew_cost=sum(costs) if costs else None,
            tokens_partial=(
                (
                    summary.model_calls > 0
                    and (not summary.usage_seen or getattr(summary, "usage_missing", False))
                )
                or any(p["tokens"] is None for p in parts)
            ),
            cost_partial=(
                (
                    summary.model_calls > 0
                    and (summary.cost is None or getattr(summary, "cost_missing", False))
                )
                or any(p["cost_usd"] is None for p in parts)
            ),
        )

    def snapshot(self, entry: Open) -> JSON:
        tab, view = entry.tab, entry.tab.view
        summary = view.summary
        usage = self._usage(entry)
        asking = view.permission
        permission: JSON | None = None
        if asking is not None:
            diff = edit_diff(asking.call, tab.session.root)
            permission = {
                "id": view.asked,
                "title": copy.permission_title(asking.call.name, asking.summary),
                "name": asking.call.name,
                "summary": asking.summary,
                "diff": _rows(diff) if diff else None,
            }
        warning = ""
        if (
            tab.running
            and sum(
                e.tab.running and same_folder(e.tab.session.root, tab.session.root)
                for e in self.opened
            )
            > 1
        ):
            warning = copy.DESKTOP_SHARED_FOLDER
        return {
            "id": entry.id,
            "title": tab.title,
            "state": tab.state,
            "running": tab.running,
            "task": view.task,
            "queued": list(view.queued),
            "status": view.status,
            "project": tab.session.root.name,
            "path": str(tab.session.root),
            "label": tab.session.label,
            "messages": [_message_json(m, view.task) for m in view.messages],
            "strip": _strip_json(view),
            "interventions": [
                _intervention_json(i) for i in view.interventions if i.layer != "checkpoint"
            ],
            "models": [
                {
                    "name": name,
                    "calls": n,
                    "cost": cost_text(view.model_costs[name]) if name in view.model_costs else "",
                }
                for name, n in view.models.items()
            ],
            "checkpoints": view.checkpoints,
            "steps": usage.steps,
            "duration": (
                elapsed(summary.last_duration) if not tab.running and summary.last_duration else ""
            ),
            "stages": [
                {
                    "key": s.key,
                    "label": s.label,
                    "status": s.status,
                    "count": s.count,
                    "target": s.target,
                }
                for s in view.stages
            ],
            "flow": [
                {
                    "kind": f.kind,
                    "key": f.key,
                    "detail": f.detail,
                    "outcome": f.outcome,
                    "seconds": None if f.seconds is None else round(f.seconds, 1),
                    "status": f.status,
                }
                for f in view.flow
            ],
            "plan": list(summary.plan),
            "memory": list(view.memory),
            "touched": [
                {"path": p, "marks": copy.desktop_file_marks(codes)}
                for p, codes in summary.files.items()
            ],
            "tokens": copy.desktop_tokens(usage.tokens) if usage.tokens is not None else "",
            "cost": cost_text(usage.cost) if usage.cost is not None else "",
            "tokensPartial": usage.tokens_partial,
            "costPartial": usage.cost_partial,
            "stepsTitle": copy.desktop_head_breakdown(usage.leader_steps, usage.crew_steps),
            "leader": {
                "steps": usage.leader_steps,
                "tokens": (
                    copy.desktop_tokens(usage.leader_tokens)
                    if usage.leader_tokens is not None
                    else ""
                ),
                "cost": cost_text(usage.leader_cost) if usage.leader_cost is not None else "",
            },
            "crew": {
                "parts": usage.crew_parts,
                "steps": usage.crew_steps,
                "tokens": (
                    copy.desktop_tokens(usage.crew_tokens) if usage.crew_tokens is not None else ""
                ),
                "cost": cost_text(usage.crew_cost) if usage.crew_cost is not None else "",
            },
            "permission": permission,
            "question": (
                {
                    "question": view.question.question,
                    "options": list(view.question.options),
                    "why": view.question.why,
                }
                if view.question is not None
                else None
            ),
            "changes": len(tab.review.items),
            "warning": warning,
            "git": self._git_json(self._git),
            "logPath": str(tab.log_path),
            "crewOn": crew_data.is_on(tab.session),
            "working": tab.working,
        }

    @staticmethod
    def _git_json(git: GitInfo | None) -> JSON | None:
        if git is None:
            return None
        return {
            "branch": git.branch,
            "detached": git.detached,
            "changed": list(git.changed),
            "line": copy.desktop_git_line(git.branch, len(git.changed)),
        }

    def session(self, session_id: str) -> JSON | None:
        entry = self._entry(session_id)
        return self.snapshot(entry) if entry is not None else None

    def tool_row(self, session_id: str, n: int) -> JSON | None:
        """What tool row `n` shows when it is opened. Asked for on demand: a snapshot goes out
        with every event and must stay small."""
        entry = self._entry(session_id)
        rows = [m.tool for m in entry.tab.view.messages if m.tool] if entry is not None else []
        shown = next((row.open() for row in rows if row.n == n), None)
        if shown is None:
            return None
        return {"rows": _rows(shown.rows), "text": shown.text, "notes": list(shown.notes)}

    # ------------------------------------------------------------------ crew

    def crew_view(self, session_id: str, task: int | None = None) -> JSON | None:
        entry = self._entry(session_id)
        return self._crew_json(entry, task) if entry is not None else None

    @staticmethod
    def _crew_json(entry: Open, task: int | None = None) -> JSON:
        return {
            **crew_data.view(entry.tab.view.crew, task),
            "layers_on": crew_data.is_on(entry.tab.session),
        }

    def _crew_session(self, session_id: str | None) -> ChatSession:
        """The session itself; without one, the session the next task would really run in."""
        if session_id is None and (blank := self._blank_tab()) is not None:
            return blank.tab.session
        return self._settings_session(session_id)

    async def crew(self, session_id: str | None) -> JSON:
        return await crew_data.current(self._crew_session(session_id))

    async def advise(self, session_id: str | None, include_main: bool = False) -> JSON:
        return await crew_data.advise(self._crew_session(session_id), include_main)

    async def advise_draft(self, session_id: str | None, role: str, value: str) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return await crew_data.advise_draft(session, role, value)

        return await self._change_crew(session_id, change, share=False)

    async def advise_fallback(self, session_id: str | None, role: str, value: str) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return await crew_data.advise_fallback(session, role, value)

        return await self._change_crew(session_id, change, share=False)

    async def advise_clear(self, session_id: str | None, role: str) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return await crew_data.advise_clear(session, role)

        return await self._change_crew(session_id, change, share=False)

    async def advise_refresh(self, session_id: str | None) -> JSON:
        return await crew_data.advise_refresh(self._crew_session(session_id))

    async def advise_reset(self, session_id: str | None) -> JSON | None:
        return await self._change_crew(session_id, crew_data.advise_reset, share=False)

    async def advise_apply(self, session_id: str | None, include_main: bool = False) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return await crew_data.advise_apply(session, include_main)

        return await self._change_crew(
            session_id,
            change,
            main=lambda session: include_main and session.advise_draft_has_main(),
        )

    async def crew_candidates(self, session_id: str | None, role: str) -> JSON | None:
        return await crew_data.candidates(self._crew_session(session_id), role)

    async def set_role(self, session_id: str | None, role: str, value: str) -> JSON | None:
        editing = self._crew_setup.proposal is not None
        return await self._change_crew(
            session_id,
            lambda session: crew_data.set_role(session, role, value),
            main=role == "main" and not editing,
            share=not editing,
        )

    async def apply_crew(self, session_id: str | None) -> JSON | None:
        return await self._change_crew(session_id, crew_data.apply, main=True)

    async def propose_crew(self, session_id: str | None) -> JSON | None:
        """Starts the proposal and answers at once: a model may take minutes, and a task must
        not wait for it."""

        async def start(session: ChatSession) -> JSON:
            ticket = session.begin_proposal()
            if ticket is None:
                return {"ok": False, "text": copy.CREW_ALREADY_THINKING}
            self._later(self._run_proposal(session, ticket))
            return {"ok": True, "text": copy.CREW_STARTED}

        return await self._change_crew(session_id, start, share=False)

    async def _run_proposal(self, session: ChatSession, ticket: int) -> None:
        try:
            await session.run_proposal(ticket)
        finally:
            self.publish({"type": "crew_setup"})

    async def dismiss_crew(self, session_id: str | None) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return crew_data.dismiss(session)

        return await self._change_crew(session_id, change, share=False)

    async def set_plan(
        self, session_id: str | None, provider: str, plan: str | None
    ) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return crew_data.set_plan(session, provider, plan)

        return await self._change_crew(session_id, change)

    async def crew_off(self, session_id: str | None) -> JSON | None:
        async def change(session: ChatSession) -> JSON:
            return crew_data.off(session)

        return await self._change_crew(session_id, change, off=True)

    async def _change_crew(
        self,
        session_id: str | None,
        change: Callable[[ChatSession], Awaitable[JSON]],
        *,
        main: bool | Callable[[ChatSession], bool] = False,
        share: bool = True,
        off: bool = False,
    ) -> JSON | None:
        """Runs one change of the crew; None for a session that is closed. A change waits on the
        network and rebuilds the agent: a task sent meanwhile starts after it (`setup`)."""
        if session_id and self._entry(session_id) is None:
            return None
        session = self._crew_session(session_id)
        if self._in_use(session):
            return {"ok": False, "text": copy.CREW_BUSY}
        async with session.setup:
            if self._in_use(session):  # it waited behind another change
                return {"ok": False, "text": copy.CREW_BUSY}
            adopt_main = main(session) if callable(main) else main
            reply = await change(session)
            if reply["ok"] and share:
                self._share_crew(session, adopt_main, off=off)
        self.publish({"type": "crew_setup"})
        return reply

    def _in_use(self, session: ChatSession) -> bool:
        """A change rebuilds the agent and its tools: not under a task or a running part."""
        entry = next((e for e in self.opened if e.tab.session is session), None)
        return session.children_running or (entry is not None and entry.tab.running)

    def _share_crew(self, source: ChatSession, main: bool, *, off: bool = False) -> None:
        """Every session that has not started yet works with the crew just saved, so the page
        never says "on" for a task that would run without it."""
        for entry in self.opened:
            session = entry.tab.session
            if entry.tab.blank and session is not source and not session.setup.locked():
                session.adopt_crew(source, main=main, off=off)
            if entry.tab.blank or session is source:
                self._touch(entry)  # its label and layers may have changed
        if self._spare is not None and not self._spare.setup.locked():
            self._spare.adopt_crew(source, main=main, off=off)

    # ------------------------------------------------------------------ sessions (open, run)

    def _new_tab(self) -> Open:
        session, self._spare = self._ensure_spare(), None
        self._remember(session.root)
        entry = Open(uuid.uuid4().hex[:12], Tab(session, finished=self._on_finished))
        entry.tab.view.changed = lambda: self._touch(entry)
        self.opened.append(entry)
        self.publish({"type": "sidebar"})
        return entry

    def _blank_tab(self) -> Open | None:
        return next(
            (
                entry
                for entry in self.opened
                if entry.tab.blank and same_folder(entry.tab.session.root, self._active)
            ),
            None,
        )

    def _usable(self) -> Open:
        """A blank tab of the active project, else a new one."""
        entry = self._blank_tab()
        return entry if entry is not None else self._new_tab()

    def start(self, text: str) -> str | None:
        """A task from the start page: runs in a blank tab (or a new one). The id of the tab,
        or None when the message was not taken (a file is being put back right now)."""
        entry = self._blank_tab()
        if entry is None:
            if Tab.reverting(self._active):
                return None
            entry = self._new_tab()
        if not entry.tab.send(text):
            return None
        self._touch(entry)
        return entry.id

    def send(self, session_id: str, text: str) -> bool:
        entry = self._entry(session_id)
        if entry is None or not text.strip():
            return False
        if not entry.tab.send(text):
            return False
        self._touch(entry)
        return True

    def take_back(self, session_id: str, text: str) -> bool:
        entry = self._entry(session_id)
        return entry is not None and entry.tab.take_back(text)

    def stop(self, session_id: str) -> bool:
        entry = self._entry(session_id)
        if entry is None:
            return False
        entry.tab.stop()
        return True

    def decide(self, session_id: str, choice: str) -> bool:
        entry = self._entry(session_id)
        if entry is None or choice not in ("allow", "always", "deny"):
            return False
        entry.tab.choose_permission(choice)  # type: ignore[arg-type]
        return True

    async def close(self, session_id: str) -> bool:
        entry = self._entry(session_id)
        if entry is None:
            return False
        self.opened.remove(entry)
        self._signature.pop(session_id, None)
        self._crew_version.pop(session_id, None)
        await entry.tab.aclose()
        self.publish({"type": "closed", "id": session_id})
        await self.reload()
        return True

    def open_saved(self, key: str) -> str | None:
        """A saved session of the project: its tab when it is open already (a log is never open
        twice), else a tab that resumes it. None for a path that is not one of the project's."""
        path = Path(key)
        for entry in self.opened:
            if entry.tab.log_path == path:
                return entry.id
        known = {s.path for s in self._found}
        if path not in known:
            return None
        entry = self._usable()
        entry.tab.resume(path)
        self._touch(entry)
        return entry.id

    def _on_finished(self) -> None:
        for entry in self.opened:
            self._touch(entry)
        self._later(self._after_task())

    async def _after_task(self) -> None:
        await self.reload()
        for entry in self.opened:
            await entry.tab.refresh_review()
            self._touch(entry)

    # ------------------------------------------------------------------ start page and sidebar

    async def reload(self) -> None:
        """Reads the logs and git off the loop's thread, then tells everyone."""
        root = self._active
        folder = self._dir_of(root)
        found = await asyncio.to_thread(lambda: list_sessions(folder) if folder.is_dir() else [])
        tasks = await asyncio.to_thread(scan_tasks, folder)
        git = await asyncio.to_thread(read_git, root)
        if not same_folder(root, self._active):  # another project was opened while this read
            return
        self._found, self._tasks, self._git = found, tasks, git
        self.publish({"type": "sidebar"})
        self.publish({"type": "home"})

    def sidebar(self, query: str = "") -> JSON:
        open_paths = {e.tab.log_path for e in self.opened}
        projects = {e.tab.session.root.name for e in self.opened}
        firsts = [
            next((m.text for m in e.tab.view.messages if m.kind == "user"), "") for e in self.opened
        ]
        rows = [
            SessionRow(
                key=str(e.tab.log_path),
                title=" ".join(firsts[i].split()) or e.tab.title,
                first=firsts[i],
                state=e.tab.state,
                project=e.tab.session.root.name if len(projects) > 1 else "",
                changed=len(e.tab.review.items),
                index=i,
            )
            for i, e in enumerate(self.opened)
        ]
        saved = [
            SessionRow(str(s.path), s.first_task.replace("\n", " "), s.first_task, "", "")
            for s in self._found
            if s.path not in open_paths
        ]
        groups = build_groups(rows, saved[:RECENT] if not query else saved, self._pins, query)
        return {
            "groups": [
                {
                    "key": group.key,
                    "label": copy.label_of(copy.DESKTOP_SIDE_GROUPS, group.key),
                    "rows": [
                        {
                            "key": r.key,
                            "id": self.opened[r.index].id if r.index is not None else None,
                            "title": short(r.title, 60),
                            "tip": short(r.first.replace("\n", " "), 200) or r.title,
                            "state": r.state,
                            "project": r.project,
                            "changed": r.changed,
                            "pinned": r.key in self._pins,
                        }
                        for r in group.rows
                    ],
                }
                for group in groups
            ],
            "searching": bool(query.strip()),
        }

    def toggle_pin(self, key: str) -> bool:
        self._pins ^= {key}
        if self._pins_file is not None:
            save_pins(self._pins, self._pins_file)
        self.publish({"type": "sidebar"})
        return key in self._pins

    def home(self) -> JSON:
        """The working folder and what the next task would run with."""
        self._ensure_spare()  # kept ready even with a blank tab open: settings changes reach it too
        session = self._crew_session(None)
        return {
            "model": session.label,
            "permission": copy.label_of(copy.PERM_LABELS, session.permission_mode.value),
            "layers": copy.desktop_layers_on(len(build_menu(session.anatomy).on)),
            "project": {
                "name": self._active.name,
                "path": str(self._active),
                "shown": copy.relativize(str(self._active), None),
                "git": self._git_json(self._git),
            },
        }

    def tasks(self) -> JSON:
        """The working folder's tasks: the open ones that run or wait for the person, then those
        that ended."""
        here = [e for e in self.opened if same_folder(e.tab.session.root, self._active)]
        rows = [row for e in here if (row := self._open_task(e)) is not None]
        order = ["ask", "run", "review"]
        ended = self._ended({e.tab.log_path for e in here if self._open_state(e) == "review"})
        return {
            "open": sorted(rows, key=lambda r: order.index(r["state"])),
            "done": [self._ended_task(t) for t in ended],
        }

    @staticmethod
    def _open_state(entry: Open) -> str:
        """What an open session wants: "run", "ask", "review", or "" when it is just open."""
        if entry.tab.state in {"running", "waiting"}:
            return "run" if entry.tab.state == "running" else "ask"
        return "review" if entry.tab.review.items else ""

    def _open_task(self, entry: Open) -> JSON | None:
        tab, view, state = entry.tab, entry.tab.view, self._open_state(entry)
        if not state:
            return None
        steps = max(len(view.strip) - 1, 0)
        if state == "review":
            sub = copy.desktop_waits_review(len(tab.review.items))
        elif state == "run":
            sub = copy.desktop_step_now(steps, view.status)
        elif view.permission is not None:
            sub = copy.permission_title(view.permission.call.name, view.permission.summary)
        else:
            sub = view.question.question if view.question is not None else ""
        started, last = view.summary.started, view.summary.last_duration
        seconds = time.monotonic() - started if started is not None else last
        return self._task_row(
            entry.id,
            str(tab.log_path),
            state,
            view.request or tab.title,
            sub,
            steps,
            [s.n for s in view.strip if s.marks],
            [s.n for s in view.strip if any(t.bad for t in s.tools)],
            seconds,
            view.task_cost,
        )

    def _ended(self, waiting: set[Path]) -> list[TaskRecord]:
        """The history without what the open list shows: the task a session is at, and the last
        one of a session whose changes wait for a decision."""
        working = {e.tab.log_path for e in self.opened if e.tab.running}
        rows: list[TaskRecord] = []
        for task in self._tasks:  # the newest first
            if task.path in waiting:
                waiting = waiting - {task.path}
            elif task.reason is not None or task.path not in working:
                rows.append(task)
        return rows

    def _ended_task(self, task: TaskRecord) -> JSON:
        sub = copy.desktop_task_sub(task.reason, task.when, task.steps or 0, task.files)
        return self._task_row(
            None,
            str(task.path),
            kind_of(task),
            task.text,
            sub,
            task.steps or 0,
            list(task.harness),
            list(task.failed),
            task.seconds,
            task.cost,
        )

    @staticmethod
    def _task_row(
        session_id: str | None,
        key: str,
        state: str,
        text: str,
        sub: str,
        steps: int,
        harness: list[int],
        failed: list[int],
        seconds: float | None,
        cost: float | None,
    ) -> JSON:
        return {
            "id": session_id,
            "key": key,
            "state": state,
            "text": short(" ".join(text.split()), 120),
            "sub": short(" ".join(sub.split()), 120),
            "steps": steps,
            "harness": harness,
            "failed": failed,
            "line": copy.desktop_task_line(steps, len(harness), len(failed)),
            "time": elapsed(seconds) if seconds is not None else "",
            "cost": cost_text(cost) if cost is not None else "",
        }

    # ------------------------------------------------------------------ projects

    async def projects_view(self) -> JSON:
        """The folders worked in before, with what their session logs say."""
        found = await asyncio.to_thread(
            lambda: {p.path: scan_tasks(self._dir_of(p.path)) for p in self.projects if p.exists}
        )
        rows: list[JSON] = []
        for project in self.projects:
            active = same_folder(project.path, self._active)
            tasks = found.get(project.path)
            rows.append(
                {
                    "path": str(project.path),
                    "shown": copy.relativize(str(project.path), None),
                    "name": project.name,
                    "exists": tasks is not None,
                    "active": active,
                    "inUse": active
                    or any(same_folder(e.tab.session.root, project.path) for e in self.opened),
                    "meta": copy.DESKTOP_PROJECT_MISSING
                    if tasks is None
                    else copy.desktop_folder_meta(len(tasks), tasks[0].when if tasks else None),
                }
            )
        return {"projects": rows, "canAdd": self._make_session_in is not None}

    def open_project(self, path: str) -> bool:
        """Makes `path` the project new tasks start in. False (nothing changes) when it is no
        folder, or this window cannot open other projects."""
        root = Path(path).expanduser().resolve()
        if (
            not root.is_dir()
            or is_unsafe_root(root)
            or (self._make_session_in is None and not same_folder(root, self._first))
        ):
            return False
        self._remember(root)
        if not same_folder(root, self._active):
            self._active = root
            self._later(self.reload())
        self.publish({"type": "project"})
        return True

    def remove_project(self, path: str) -> bool:
        """Drops a project from the list; never the active one or one with an open session, and
        never anything on disk."""
        target = Path(path)
        if same_folder(target, self._active) or any(
            same_folder(e.tab.session.root, target) for e in self.opened
        ):
            return False
        self.projects = forget(self.projects, target)
        if self._projects_file is not None:
            save_projects(self.projects, self._projects_file)
        self.publish({"type": "project"})
        return True

    # ------------------------------------------------------------------ review

    async def review(self, session_id: str) -> JSON | None:
        entry = self._entry(session_id)
        if entry is None:
            return None
        if not self._folder_busy(entry.tab):
            await entry.tab.refresh_review()
        return self._review_json(entry)

    def _review_json(self, entry: Open) -> JSON:
        """The review as it was last read, with the decisions of now."""
        tab, review = entry.tab, entry.tab.review
        busy = self._folder_busy(tab)
        items: list[JSON] = []
        kept = {c.path for c in review.kept}
        for change in review.all:
            analysis = analyse(change)
            added, removed = analysis.stat
            items.append(
                {
                    "path": change.path,
                    "version": change.new_id,
                    "kept": change.path in kept,
                    "status": copy.label_of(copy.DESKTOP_CHANGE_STATUS, change.status),
                    "code": change.status,
                    "note": copy.label_of(copy.DESKTOP_CHANGE_NOTES, change.note)
                    if change.note
                    else "",
                    "added": added,
                    "removed": removed,
                    "revertable": change.revertable,
                    "rejectText": copy.desktop_reject_text(change.path),
                    "hunks": len(analysis.hunks),
                    "keptHunks": sorted(review.kept_hunks(change)),
                    "rejectHunkText": copy.desktop_reject_hunk_text(change.path),
                }
            )
        return {
            "busy": busy,
            "message": review.message,
            "items": [] if busy else items,
            "decided": copy.desktop_review_decided(len(items), len(kept)),
            "rejectRestText": copy.desktop_reject_rest_text(
                sum(c.revertable for c in review.items),
                len(kept) + sum(bool(review.kept_hunks(c)) for c in review.items),
            ),
            "commands": _commands_text(tab.view),
            "harness": _harness_share(tab.view),
            "history": [
                {
                    "text": copy.desktop_decision(
                        d.path,
                        copy.label_of(copy.DESKTOP_REVIEW_DECISIONS, d.verdict),
                        when_text(d.when),
                    ),
                    "verdict": d.verdict,
                }
                for d in review.history
            ],
            "repo": self._git_json(self._git),
        }

    def review_file(self, session_id: str, path: str) -> JSON | None:
        entry = self._entry(session_id)
        change = entry.tab.review.get(path) if entry is not None else None
        if change is None:
            return None
        analysis = analyse(change)
        return {
            "path": change.path,
            "rows": _rows(analysis.rows),
            "cut": copy.desktop_diff_cut(len(analysis.rows), analysis.cut) if analysis.cut else "",
            "tooLong": analysis.too_long,
            # one key per block of `rows`; "" for a block that is cut or cannot be decided alone
            "hunks": [h.key if analysis.shown(i) else "" for i, h in enumerate(analysis.hunks)],
        }

    def accept(
        self, session_id: str, path: str | None, keep: bool = True, hunk: str | None = None
    ) -> JSON | None:
        """Keeps one change (None: all of them) or one place of it; `keep=False` takes that
        decision back. The review after it: only a mark changed, so the folder is not read."""
        entry = self._entry(session_id)
        if entry is None:
            return None
        if path is None:
            entry.tab.review.accept_all()
        elif keep:
            entry.tab.review.accept(path, hunk)
        else:
            entry.tab.review.undecide(path, hunk)
        self._touch(entry)
        self.publish({"type": "sidebar"})
        return self._review_json(entry)

    async def reject(
        self, session_id: str, path: str, only: Collection[str] | None = None
    ) -> str | None:
        """Puts one file, or `only` these places of it, back; the error text, or None."""
        entry = self._entry(session_id)
        if entry is None:
            return copy.desktop_reject_failed(path)
        error = (
            copy.DESKTOP_REVIEW_RUNNING
            if self._folder_busy(entry.tab)
            else await entry.tab.reject(path, only)
        )
        self._touch(entry)
        self.publish({"type": "sidebar"})
        return error

    async def reject_rest(self, session_id: str) -> str | None:
        """Puts back every change the user did not keep; the errors, or None when all worked."""
        entry = self._entry(session_id)
        if entry is None:
            return copy.desktop_reject_failed(session_id)
        errors: list[str] = []
        review = entry.tab.review
        for change in [c for c in review.items if c.revertable]:
            kept = review.kept_hunks(change)
            rest = {h.key for h in analyse(change).hunks} - kept
            error = await self.reject(session_id, change.path, rest if kept else None)
            if error is not None:
                errors.append(error)
            if error == copy.DESKTOP_REVIEW_RUNNING:  # a task started: the rest waits
                break
        return "\n".join(errors) or None

    # ------------------------------------------------------------------ timeline

    async def timeline(self, session_id: str) -> JSON | None:
        """The session's tasks in order with the files each changed, and the way back to each."""
        entry = self._entry(session_id)
        if entry is None:
            return None
        points = entry.tab.session.checkpoints
        if points is None or points.broken is not None:
            return {"available": False, "busy": False, "steps": []}
        note = copy.label_of(copy.DESKTOP_TIMELINE_RESTORE_PROBLEMS, points.restore_problem)
        if self._folder_busy(entry.tab):
            return {"available": True, "busy": True, "steps": [], "note": note}
        try:
            steps = await asyncio.to_thread(points.timeline)
        except CheckpointUnavailable:
            return {"available": False, "busy": False, "steps": []}
        last = len(steps) - 1
        return {
            "available": True,
            "busy": False,
            "note": note,
            "steps": [
                {
                    "index": step.index,
                    "label": step.label,
                    "time": datetime.fromtimestamp(step.at).strftime("%H:%M") if step.at else "",
                    "latest": step.index == last,
                    "files": [
                        {
                            "path": path,
                            "code": status,
                            "status": copy.label_of(copy.DESKTOP_CHANGE_STATUS, status),
                        }
                        for status, path in step.files
                    ],
                    "restoreText": copy.desktop_restore_text(step.label, last - step.index),
                }
                for step in steps
            ],
        }

    async def timeline_file(self, session_id: str, index: int, path: str) -> JSON | None:
        entry = self._entry(session_id)
        points = entry.tab.session.checkpoints if entry is not None else None
        if points is None or self._folder_busy(entry.tab):  # type: ignore[union-attr]
            return None
        try:
            change = await asyncio.to_thread(points.step_change, index, path)
        except CheckpointUnavailable:
            return None
        if change is None:
            return None
        analysis = analyse(change)
        return {
            "path": change.path,
            "rows": _rows(analysis.rows),
            "cut": copy.desktop_diff_cut(len(analysis.rows), analysis.cut) if analysis.cut else "",
            "tooLong": analysis.too_long,
        }

    async def restore(self, session_id: str, index: int) -> JSON:
        """Puts the folder back as it was before task `index`; that task and the later ones go."""
        entry = self._entry(session_id)
        points = entry.tab.session.checkpoints if entry is not None else None
        if entry is None or points is None or points.broken is not None:
            return {"ok": False, "text": copy.DESKTOP_TIMELINE_OFF}
        if self._folder_busy(entry.tab):
            return {"ok": False, "text": copy.DESKTOP_REVIEW_RUNNING}
        try:
            restored = await entry.tab.restore_to(index)
        except (ValueError, CheckpointUnavailable) as exc:
            return {"ok": False, "text": copy.undo_failed(copy.error_text(exc))}
        skipped = [(s.path, s.reason) for s in restored.skipped] if restored else []
        if restored is None:
            text = copy.DESKTOP_TIMELINE_NOTHING
        elif restored.dropped:
            text = copy.undo_dropped(skipped)
        else:
            files = [*restored.rewritten, *restored.removed]
            shown = ", ".join(f"`{p}`" for p in files[:20]) + (
                f" … (+{len(files) - 20})" if len(files) > 20 else ""
            )
            left = copy.not_restored_note([path for path, _ in skipped]) if skipped else ""
            if files:
                entry.tab.session.agent.notes.append(
                    copy.restore_note(restored.label, shown) + left
                )
            done = copy.desktop_restore_partial if skipped else copy.desktop_restore_done
            text = done(restored.label, len(files))
            if skipped:
                text = f"{text} {copy.undo_skipped(skipped)}"
        if points.uncovered:
            text = f"{text} {copy.undo_uncovered(points.uncovered)}"
        await entry.tab.refresh_review()
        self._touch(entry)
        self.publish({"type": "sidebar"})
        return {"ok": not skipped, "text": text}

    # ------------------------------------------------------------------ terminal

    def terminal(self, session_id: str) -> JSON | None:
        entry = self._entry(session_id)
        if entry is None:
            return None
        tab = entry.tab
        reason = ""
        if tab.running:
            reason = copy.DESKTOP_TERMINAL_BUSY_TASK
        elif not tab.can_run_command:
            reason = copy.DESKTOP_TERMINAL_BUSY_COMMAND
        return {
            "reason": reason,
            "canRun": not reason,
            "nextId": tab.next_command_id,
            "commands": [
                {
                    "id": c.call_id,
                    "command": c.command,
                    "running": c.running,
                    "failed": c.failed,
                    "output": c.output,
                    "outcome": c.outcome,
                }
                for c in tab.view.commands
            ],
            "jobs": [
                {
                    "id": j.job_id,
                    "command": j.command,
                    "running": j.running,
                    "state": copy.desktop_job_state(j.running, j.exit_code),
                    "output": j.output,
                }
                for j in job_rows(tab.session)
            ],
            "yours": [
                {
                    "id": c.command_id,
                    "command": c.command,
                    "running": c.running,
                    "failed": c.failed,
                    "output": c.output,
                    "background": c.job is not None,
                    "state": (
                        copy.DESKTOP_TERMINAL_TIMEOUT
                        if c.timed_out
                        else copy.desktop_job_state(c.running, c.exit_code)
                    ),
                }
                for c in tab.user_commands
            ],
        }

    async def run_command(self, session_id: str, text: str, *, background: bool) -> bool:
        entry = self._entry(session_id)
        if entry is None or not text.strip():
            return False
        tab = entry.tab
        if background:
            started = tab.start_command(text) is not None
        else:
            if not tab.can_run_command:
                return False
            self._later(tab.run_command(text))
            await asyncio.sleep(0)  # the command is listed as running at once
            started = True
        self._touch(entry)
        return started

    async def stop_command(self, session_id: str, scope: str, command_id: str) -> bool:
        entry = self._entry(session_id)
        if entry is None:
            return False
        if scope == "yours":
            return await entry.tab.stop_command(command_id)
        return await stop_job(entry.tab.session, command_id)

    def remove_command(self, session_id: str, command_id: str) -> bool:
        """Deletes one of the person's own finished commands. The agent's commands belong to the
        session log, so they are not deletable here."""
        entry = self._entry(session_id)
        return entry is not None and entry.tab.remove_command(command_id)

    def clear_commands(self, session_id: str) -> int:
        entry = self._entry(session_id)
        return 0 if entry is None else entry.tab.clear_commands()

    # ------------------------------------------------------------------ project files

    def _inside(self, rel: str) -> Path | None:
        root = self._active.resolve()
        target = (root / rel).resolve()
        return target if target == root or root in target.parents else None

    def files(self, rel: str = "") -> JSON:
        target = self._inside(rel)
        if target is None or not target.is_dir():
            return {"entries": [], "hidden": 0, "note": copy.DESKTOP_TREE_PICK}
        listing = list_dir(target)
        root = self._active.resolve()
        return {
            "entries": [
                {
                    "name": e.name,
                    "path": e.path.resolve().relative_to(root).as_posix(),
                    "dir": e.is_dir,
                }
                for e in listing.entries
            ],
            "hidden": listing.hidden,
            "hiddenText": copy.desktop_files_hidden(listing.hidden) if listing.hidden else "",
            "limit": MAX_ENTRIES,
        }

    def file_text(self, rel: str) -> JSON:
        target = self._inside(rel)
        if target is None or not target.is_file():
            return {"text": None, "note": copy.DESKTOP_TREE_PICK}
        if is_secret(target):
            return {"text": None, "note": copy.DESKTOP_TREE_SECRET}
        try:
            with target.open("rb") as stream:
                raw = stream.read(MAX_PREVIEW)
        except OSError:
            return {"text": None, "note": copy.DESKTOP_TREE_BINARY}
        if b"\0" in raw:
            return {"text": None, "note": copy.DESKTOP_TREE_BINARY}
        return {"text": raw.decode("utf-8", "replace"), "note": ""}

    async def git_log(self) -> JSON:
        commits = await asyncio.to_thread(read_log, self._active)
        if commits is None:
            return {"commits": [], "note": copy.DESKTOP_TREE_NO_GIT}
        return {
            "commits": [
                {"short": c.short, "subject": c.subject, "author": c.author, "when": c.when}
                for c in commits
            ],
            "note": "" if commits else copy.DESKTOP_TREE_NO_COMMITS,
        }

    # ------------------------------------------------------------------ memory, customization

    async def memory(self, query: str = "") -> JSON:
        state = await asyncio.to_thread(
            load_memory, self._active, layer_on=self._ensure_spare().anatomy.memory
        )
        notes = search(state.notes, query) if query.strip() else state.notes
        if state.memory_dir is None:
            note = copy.DESKTOP_MEMORY_NONE
        elif not state.notes:
            note = copy.DESKTOP_MEMORY_EMPTY
        else:
            note = ""
        status = copy.DESKTOP_MEMORY_LAYER_ON if state.layer_on else copy.DESKTOP_MEMORY_LAYER_OFF
        warnings: list[str] = []
        if not state.ctx_found:
            warnings.append(copy.DESKTOP_MEMORY_NO_CTX)
        if not state.configured:
            warnings.append(copy.DESKTOP_MEMORY_NO_CONFIG)
        return {
            "note": note,
            "status": status,
            "warnings": warnings,
            "count": copy.desktop_memory_count(len(notes), len(state.notes), state.truncated),
            "notes": [
                {
                    "rel": n.rel,
                    "folder": n.folder,
                    "title": n.title,
                    "summary": n.summary,
                }
                for n in notes
            ],
        }

    async def memory_note(self, rel: str) -> str | None:
        state = await asyncio.to_thread(
            load_memory, self._active, layer_on=self._ensure_spare().anatomy.memory
        )
        found = next((n for n in state.notes if n.rel == rel), None)
        return read_note(found) if found is not None else None

    async def customizations(self) -> JSON:
        data = await asyncio.to_thread(load_customizations, self._active)
        return {
            "skills": [
                {
                    "name": s.name,
                    "description": s.description,
                    "source": copy.label_of(copy.DESKTOP_CUSTOM_SKILL_SOURCES, s.source),
                }
                for s in data.skills
            ],
            "skillProblems": copy.desktop_custom_problems(data.skill_problems)
            if data.skill_problems
            else "",
            "instructions": [
                {
                    "kind": copy.label_of(copy.DESKTOP_CUSTOM_INSTRUCTION_KINDS, i.kind),
                    "text": copy.desktop_instruction_size(i.path.name, i.chars),
                }
                for i in data.instructions
            ],
            "hooks": [
                {
                    "event": copy.label_of(copy.DESKTOP_CUSTOM_HOOK_EVENTS, h.event),
                    "matcher": copy.desktop_hook_matcher(h.matcher),
                    "command": h.command,
                }
                for h in data.hooks
            ],
            "hookProblems": copy.desktop_custom_problems(data.hook_problems)
            if data.hook_problems
            else "",
        }

    # ------------------------------------------------------------------ settings

    async def settings(self, session_id: str | None = None) -> JSON:
        session = self._settings_session(session_id)
        data = await settings_data.load(session)
        return {
            "busy": self._locked(session_id),
            "model": data.model,
            "models": [
                {"value": o.value, "label": o.label, "current": o.current} for o in data.models
            ],
            "modelsNote": data.models_note,
            "efforts": [
                {"value": o.value, "label": o.label, "current": o.current} for o in data.efforts
            ],
            "effortsNote": data.efforts_note,
            "connections": [
                {"name": c.name, "label": c.label, "ready": c.ready} for c in data.connections
            ],
            "themes": [
                {"value": o.value, "label": o.label, "current": o.value == self._theme}
                for o in settings_data.theme_options(self._theme)
            ],
        }

    def _locked(self, session_id: str | None) -> bool:
        entry = self._entry(session_id) if session_id else None
        return entry is not None and entry.tab.working

    async def set_model(self, session_id: str | None, value: str) -> str:
        if self._locked(session_id):
            return copy.DESKTOP_SETTINGS_BUSY
        session = self._settings_session(session_id)
        async with session.setup:  # a task sent meanwhile starts with the new model
            text = await settings_data.set_model(session, value)
        self.publish({"type": "home"})
        return text

    async def set_effort(self, session_id: str | None, value: str) -> str:
        if self._locked(session_id):
            return copy.DESKTOP_SETTINGS_BUSY
        session = self._settings_session(session_id)
        async with session.setup:
            return await settings_data.set_effort(session, value)

    async def layers(self, session_id: str | None = None) -> JSON:
        """Every layer of the session (without one: of the next task), what differs from the
        product default and what the experiments on this computer measured."""
        measured = await asyncio.to_thread(measured_layers, self._evals_dir)
        return {
            "busy": self._locked(session_id),
            **layers_data.page(self._crew_session(session_id).anatomy, self._tasks),
            "measured": await asyncio.to_thread(
                lambda: {name: layers_data.measured(item) for name, item in measured.items()}
            ),
        }

    async def set_layers(self, session_id: str | None, on: list[str], pack: str | None) -> JSON:
        """Switches the session to these layers. Every session that has not started yet follows,
        so the next task runs with what the page shows."""
        if not layer_names() >= set(on) or (pack is not None and pack not in PRESETS):
            return {"ok": False, "text": copy.DESKTOP_COMPARE_UNKNOWN_LAYER}
        source = self._crew_session(session_id)
        if self._in_use(source):
            return {"ok": False, "text": copy.DESKTOP_LAYERS_BUSY}
        async with source.setup:
            if self._in_use(source):  # a task started while it waited
                return {"ok": False, "text": copy.DESKTOP_LAYERS_BUSY}
            reply = source.apply_layers(frozenset(on), pack)
            if reply.failed:
                return {"ok": False, "text": settings_data.plain(reply.text)}
            waiting = [e.tab.session for e in self.opened if e.tab.blank]
            for session in (*waiting, self._ensure_spare()):
                if session is not source and not session.setup.locked():
                    session.adopt_layers(source)
        for entry in self.opened:
            if entry.tab.blank or entry.tab.session is source:
                self._touch(entry)
        self.publish({"type": "home"})
        return {"ok": True, "text": settings_data.plain(reply.text)}

    def set_theme(self, name: str) -> bool:
        if name not in DESKTOP_PALETTES:
            return False
        self._theme = name
        settings_data.save_theme(name, self._settings_path)
        self.publish({"type": "theme"})
        return True

    # ------------------------------------------------------------------ inside and meter

    async def inside(self, session_id: str) -> JSON | None:
        """What the model gets on every step: instruction sections, layers, tools, window use."""
        entry = self._entry(session_id)
        if entry is None:
            return None
        session = entry.tab.session
        agent = session.agent
        specs = session.tools.specs()
        sections = inside_data.section_rows(
            [(s.kind, s.name, s.source, len(s.text)) for s in agent.instructions.sections]
        )
        tools = inside_data.tool_rows(specs)
        counted = entry.tab.view.summary.context_used
        used = counted or estimate_context(agent.history, specs)
        info = await session.model_info()
        window = info.context_window if info is not None else None
        return {
            "sections": [
                {
                    "kind": r.kind,
                    "label": r.label,
                    "name": r.name,
                    "source": r.source,
                    "tokens": r.tokens,
                }
                for r in sections
            ],
            "tools": [
                {"name": r.name, "description": r.description, "tokens": r.tokens} for r in tools
            ],
            "layers": inside_data.layer_rows(session.anatomy),
            "fixed": sum(r.tokens for r in sections) + sum(r.tokens for r in tools),
            "context": inside_data.context_view(used, window),
            "estimated": not counted,
            "steps": inside_data.step_series(
                [(c.n, c.cost, c.tokens) for c in entry.tab.view.calls]
            ),
            "busy": entry.tab.running,
            "model": session.label,
        }

    async def meter(self, session_id: str) -> JSON | None:
        """The title bar gauge: context fullness, tokens, cost and the plan limits."""
        entry = self._entry(session_id)
        if entry is None:
            return None
        session = entry.tab.session
        summary = entry.tab.view.summary
        info = await session.model_info()
        try:
            windows = await asyncio.wait_for(session.limits(), timeout=4)
        except Exception:  # a slow or missing limits answer never blocks the bar
            windows = []
        limits = inside_data.limit_rows(windows, datetime.now().astimezone())
        usage = self._usage(entry)
        return {
            "context": inside_data.context_view(
                summary.context_used, info.context_window if info is not None else None
            ),
            "marks": inside_data.context_marks(
                session.anatomy, info.context_window if info is not None else None
            ),
            "tokens": usage.tokens,
            "cost": cost_text(usage.cost) if usage.cost is not None else "",
            "tokensPartial": usage.tokens_partial,
            "costPartial": usage.cost_partial,
            "leader": {
                "steps": usage.leader_steps,
                "tokens": usage.leader_tokens,
                "cost": cost_text(usage.leader_cost) if usage.leader_cost is not None else "",
            },
            "crew": {
                "parts": usage.crew_parts,
                "steps": usage.crew_steps,
                "tokens": usage.crew_tokens,
                "cost": cost_text(usage.crew_cost) if usage.crew_cost is not None else "",
            },
            "limits": [
                {
                    "label": r.label,
                    "percent": r.percent,
                    "detail": r.detail,
                    "resets": r.resets,
                    "tone": r.tone,
                }
                for r in limits
            ],
        }

    # ------------------------------------------------------------------ layer experiment

    def start_compare(self, session_id: str, task: str, layers: list[str], check: str) -> JSON:
        """Runs one task twice (current layers against `layers`) in two throw-away copies."""
        entry = self._entry(session_id)
        if entry is None or self._make_session_in is None:
            return {"ok": False, "text": copy.DESKTOP_COMPARE_UNAVAILABLE}
        if self._folder_busy(entry.tab):
            return {"ok": False, "text": copy.DESKTOP_COMPARE_TASK_RUNNING}
        if any(c.running for c in self._comparisons.values()):
            return {"ok": False, "text": copy.DESKTOP_COMPARE_BUSY}
        if not task.strip():
            return {"ok": False, "text": copy.DESKTOP_COMPARE_NO_TASK}
        known = {row.name for row in build_menu(entry.tab.session.anatomy).rows}
        if not set(layers) <= known:
            return {"ok": False, "text": copy.DESKTOP_COMPARE_UNKNOWN_LAYER}
        if frozenset(layers) == build_menu(entry.tab.session.anatomy).on:
            return {"ok": False, "text": copy.DESKTOP_COMPARE_SAME}
        comparison = Comparison(
            entry.tab.session,
            self._make_session_in,
            task.strip(),
            frozenset(layers),
            check.strip()[:500],
            lambda: self._compare_changed(comparison.id),
        )
        comparison.start()
        self._comparisons[comparison.id] = comparison
        return {"ok": True, "id": comparison.id}

    def _compare_changed(self, comparison_id: str) -> None:
        """A comparison moved on: the window hears about it, at most a few times a second."""
        if comparison_id in self._compare_pending:
            return
        self._compare_pending.add(comparison_id)

        def flush() -> None:
            self._compare_pending.discard(comparison_id)
            self.publish({"type": "compare", "id": comparison_id})

        asyncio.get_running_loop().call_later(0.3, flush)

    def compare(self, comparison_id: str) -> JSON | None:
        found = self._comparisons.get(comparison_id)
        return found.view() if found is not None else None

    def compare_file(self, comparison_id: str, arm: str, path: str) -> JSON | None:
        found = self._comparisons.get(comparison_id)
        change = found.change_of(arm, path) if found is not None else None
        if change is None:
            return None
        analysis = analyse(change)
        return {
            "path": change.path,
            "rows": _rows(analysis.rows),
            "cut": copy.desktop_diff_cut(len(analysis.rows), analysis.cut) if analysis.cut else "",
            "tooLong": analysis.too_long,
        }

    def stop_compare(self, comparison_id: str) -> bool:
        found = self._comparisons.get(comparison_id)
        if found is None:
            return False
        found.stop()
        return True

    async def close_compare(self, comparison_id: str) -> bool:
        found = self._comparisons.pop(comparison_id, None)
        if found is None:
            return False
        await found.close()
        return True

    # ------------------------------------------------------------------ connections

    def connections(self) -> JSON:
        """Which providers are connected and how. Never a key, only where the connection is from."""
        return {
            "items": [
                {
                    "name": c.name,
                    "label": c.label,
                    "title": copy.DESKTOP_CONN_NAMES.get(c.name, c.label),
                    "blurb": copy.DESKTOP_CONN_BLURBS.get(c.name, ""),
                    "kind": c.kind,
                    "ready": c.ready,
                    "source": c.source,
                }
                for c in links()
            ],
            "login": dict(self._login),
        }

    def _connections_changed(self) -> None:
        self.publish({"type": "connections"})
        self.publish({"type": "home"})  # the model label may change

    async def connect_key(self, name: str, key: str) -> JSON:
        """Saves an API key. The provider checks it by listing its models: a key it rejects is
        not kept. The key is used here and dropped, it is never returned or logged."""
        provider = PROVIDERS.get(name)
        if provider is None or connection_kind(provider) != "key" or provider.api_key_env is None:
            return {"ok": False, "text": copy.DESKTOP_CONN_UNKNOWN}
        key = key.strip()
        if not key:
            return {"ok": False, "text": copy.DESKTOP_CONN_KEY_EMPTY}
        if any(ch.isspace() for ch in key):
            return {"ok": False, "text": copy.DESKTOP_CONN_KEY_SPACE}
        reply = await self._settings_session(None).save_key(name, key)
        ok = key_source(provider.api_key_env) is not None
        self._connections_changed()
        return {"ok": ok, "text": settings_data.plain(reply.text)}

    async def disconnect(self, name: str) -> JSON:
        provider = PROVIDERS.get(name)
        if provider is None:
            return {"ok": False, "text": copy.DESKTOP_CONN_UNKNOWN}
        reply = await self._settings_session(None).run(f"/disconnect {name}")
        self._connections_changed()
        return {"ok": True, "text": settings_data.plain(reply.text)}

    async def check_local(self, name: str) -> JSON:
        provider = PROVIDERS.get(name)
        if provider is None or not provider.local:
            return {"ok": False, "text": copy.DESKTOP_CONN_UNKNOWN}
        reply = await self._settings_session(None).run(f"/connect {name}")
        self._connections_changed()
        return {"ok": reply.picker is not None, "text": settings_data.plain(reply.text)}

    def start_login(self) -> JSON:
        """Starts the ChatGPT browser login and returns at once: it waits for the person in the
        browser. The outcome arrives as a `connections` message."""
        if self._login["state"] == "waiting":
            return {"ok": False, "text": copy.DESKTOP_CONN_BUSY}
        self._login = {"state": "waiting", "message": copy.DESKTOP_CONN_LOGIN_WAITING, "url": ""}
        session = self._settings_session(None)

        def show_url(url: str) -> None:  # only when the browser could not be opened
            self._login = {**self._login, "url": url}
            self.publish({"type": "connections"})

        async def run() -> None:
            try:
                reply = await session.login(show_url)
                message = settings_data.plain(reply.text)
            except Exception as exc:  # the window must never be left waiting
                message = copy.login_failed(copy.error_text(exc))
            self._login = {"state": "idle", "message": message, "url": ""}
            self._connections_changed()

        self._later(run())
        self.publish({"type": "connections"})
        return {"ok": True, "text": copy.DESKTOP_CONN_LOGIN_WAITING}

    # ------------------------------------------------------------------ shutdown

    async def aclose(self) -> None:
        """Every task stops and every session is released, then nothing of ours runs on."""
        await asyncio.gather(*(c.close() for c in self._comparisons.values()))
        self._comparisons.clear()
        await asyncio.gather(*(e.tab.aclose() for e in self.opened))
        if self._spare is not None:
            await self._spare.aclose(own_only=True)
        for task in list(self._background):
            task.cancel()
        shutdown_all()
