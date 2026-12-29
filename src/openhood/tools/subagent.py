"""agent, agent_output, agent_stop: delegate work to another harness as a sub-agent process.

Children get `OPENHOOD_AGENT_DEPTH`; an openhood at depth >= 1 does not offer these tools.
An openhood child works in a crew role; what the role may do is enforced in the child
(core/permissions.py), from flags this module puts after every other one.
With `live_id` the message goes to an interactive openhood chat the user already has open."""

import asyncio
import functools
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import Field

from openhood.environments.live_client import LiveError, find_live
from openhood.environments.processes import NO_CURRENT_FOLDER
from openhood.environments.subagents import Subagent, SubagentProcess, SubagentTable
from openhood.environments.worktrees import create_worktree, remove_worktree
from openhood.tools.base import CALL_ID, StrictParams, Tool, ToolError, ToolOutput, short
from openhood.tools.subagent_harnesses import HARNESSES, SubagentResult, build_result, tokens_of
from openhood.tools.subagent_progress import PartFeed, PartUpdate, PartWatcher, whole

AGENT_DEPTH_ENV = "OPENHOOD_AGENT_DEPTH"
AGENT_ROLE_ENV = "OPENHOOD_AGENT_ROLE"  # the child adds this role's brief to its instructions
CREW = ("worker", "researcher", "designer", "reviewer")  # core/roles.py CREW_ROLES
WRITER = "worker"  # the one role that may change files
TITLE_WIDTH = 40
LIVE_PREFIX = "openhood-live:"
LIVE_SENDER = "openhood"  # how a live session names this agent in its approval question
POLL_SECONDS = 0.1


def agent_depth() -> int:
    """Sub-agent depth of this process; a user session is 0."""
    try:
        return max(0, int(os.environ.get(AGENT_DEPTH_ENV, "0")))
    except ValueError:
        return 0


def own_pid() -> int:
    return os.getpid()


ExtraArgs = Callable[[str], list[str]]


@dataclass(frozen=True)
class Launch:
    """What the owner decided for one fresh launch: extra CLI flags and a token that comes back
    with `on_started` and `on_finished` for exactly this child."""

    flags: list[str] = field(default_factory=lambda: [])
    token: Any = None
    provider: str | None = None  # the model the flags name, when they name one
    model: str | None = None
    effort: str | None = None


LaunchArgs = Callable[[str, str], Launch]  # harness, role
Started = Callable[[Any], None]  # the child really started (token of its Launch)
Finished = Callable[[SubagentResult, Any], None]  # its result, once (token of its Launch)


@dataclass(frozen=True)
class PartIdentity:
    """What a sub-agent session started as; a follow-up keeps all of it."""

    harness: str
    role: str
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    token: Any = None  # of its first launch
    own: bool = True  # started by this very leader, not read back from a log

    def flags(self) -> list[str]:
        if not self.provider or not self.model:
            return []
        return ["-m", f"{self.provider}/{self.model}", "--effort", self.effort or "default"]


class WorkerWrites(NamedTuple):
    """Write tools a worker started now gets, and what the leader is told when there are none."""

    tools: frozenset[str] = frozenset()
    why: str = "This session may not write files itself, so this worker can only read."


Recall = Callable[[str], PartIdentity | None]  # a session id this process did not start


@dataclass(frozen=True)
class _Plan:
    """Who does one call: decided the same way for the check, the question and the run."""

    harness: str
    role: str
    known: PartIdentity | None = None  # set for a follow-up


def _no_writes() -> WorkerWrites:
    return WorkerWrites()


def _no_notice(code: str, summary: str) -> None:
    pass


def child_python_path(given: str, root: Path) -> str:
    """PYTHONPATH for a child working in `root`: without relative entries and folders inside the
    project, whose files a worker can write. openhood's own source folder stays."""
    source = Path(__file__).resolve().parents[2]
    kept: list[str] = []
    for entry in given.split(os.pathsep):
        if not os.path.isabs(entry):
            continue
        folder = Path(entry).resolve()
        if folder == source or not folder.is_relative_to(root.resolve()):
            kept.append(entry)
    return os.pathsep.join(kept)


def _no_recall(session_id: str) -> PartIdentity | None:
    return None


def _no_launch(harness: str, role: str) -> Launch:
    return Launch()


def _no_args(harness: str) -> list[str]:
    return []


async def _wait(process: Subagent, seconds: float | None) -> None:
    """Wait until the process ends or the time runs out; kill its tree on cancellation."""
    loop = asyncio.get_running_loop()
    deadline = None if seconds is None else loop.time() + seconds
    try:
        while not process.finished and (deadline is None or loop.time() < deadline):
            await asyncio.sleep(POLL_SECONDS)
    except asyncio.CancelledError:
        process.stop()
        raise


def _settled(process: Subagent) -> SubagentResult:
    """Result of an ended child. The first call also hands it to the owner (session, cost), so
    that happens exactly once, whoever notices the end first."""
    result = build_result(
        process.harness,
        process.stdout,
        process.stderr,
        process.exit_code,
        stopped=process.stopped,
    )
    result = replace(
        result,
        total_cost_usd=whole(process.cost_seen, result.total_cost_usd),
        tokens=whole(process.tokens_seen, tokens_of(result.usage)),
    )
    if not process.reported and process.owner is not None:
        process.reported = True
        process.owner(result)
    return result


def _header(result: SubagentResult, elapsed: float) -> str:
    live = result.harness.startswith(LIVE_PREFIX)
    parts = [f"{result.harness} · {result.subtype}"]
    if result.num_turns is not None:
        parts.append(f"{result.num_turns} turns")
    parts.append(f"{elapsed:.1f} s")
    if result.total_cost_usd is not None:
        parts.append(f"${result.total_cost_usd:.4f}")
    lines = [" · ".join(parts)]
    if result.session_id:
        hint = "" if live else " (pass it as session_id to send a follow-up)"
        lines.append(f"session_id: {result.session_id}{hint}")
    if result.log_path:
        lines.append(f"log_path: {result.log_path}")
    if result.permission_denials:
        lines.append(
            "permission_denials: "
            + ", ".join(result.permission_denials)
            + " (denied: the sub-agent has no permission for these)"
        )
    return "\n".join(lines)


def _output(
    result: SubagentResult, elapsed: float, *, agent_id: str | None = None, note: str = ""
) -> ToolOutput:
    text = _header(result, elapsed)
    if note:
        text = f"{note}\n{text}"
    if result.error:
        text += f"\nerror: {result.error}"
    if result.result:
        text += f"\n--- result ---\n{result.result.rstrip()}"
    elif not result.error:
        text += "\n(no result text)"
    cost = f" · ${result.total_cost_usd:.4f}" if result.total_cost_usd is not None else ""
    turns = f" · {result.num_turns} adım" if result.num_turns is not None else ""
    details = result.details()
    if agent_id is not None:
        details["agent_id"] = agent_id
    return ToolOutput(
        text,
        summary=f"{result.harness} · {result.subtype}{turns}{cost}",
        details=details,
    )


class AgentParams(StrictParams):
    harness: str = Field(
        default="openhood",
        description="Harness to run as the sub-agent. claude only when the user asked for it by "
        "name: it takes no role and none of the models chosen for the roles",
        json_schema_extra={"enum": list(HARNESSES)},
    )
    prompt: str = Field(
        min_length=1,
        description="The task or follow-up message; the sub-agent does not see this conversation, "
        "so make it self-contained",
    )
    session_id: str | None = Field(
        default=None,
        description="session_id from an earlier result of the same harness: continue that "
        "sub-agent's conversation with prompt as the follow-up; it keeps its role and model",
    )
    role: str = Field(
        default="worker",
        description="Who does this part: worker changes files, researcher does external "
        "web/docs research when web tools are configured, designer plans interface work, "
        "reviewer checks a finished change. Only worker writes; none runs commands or uses "
        "the network",
        json_schema_extra={"enum": list(CREW)},
    )
    title: str = Field(default="", description="A few words naming this part")
    background: bool = Field(
        default=False,
        description="true: start it and return an agent id immediately; read it with "
        "agent_output, stop it with agent_stop",
    )
    live_id: str | None = Field(
        default=None,
        description="id (or unique prefix) of an interactive openhood chat the user has open "
        "(`openhood sessions --live`): send prompt into that chat instead of starting a "
        "process; harness must be openhood; the user is asked to approve it",
    )


class AgentTool(Tool[AgentParams]):
    name = "agent"
    description = (
        "Delegates a task to another coding-agent harness (a sub-agent) running as a separate "
        f"process in the working directory; returns its final answer. Harnesses: "
        f"{', '.join(HARNESSES)}. The sub-agent runs non-interactively: what it may not do is "
        "denied and reported as permission_denials. "
        "Foreground calls wait until it finishes. The result carries a session_id; pass it back "
        "to send a follow-up to the same sub-agent. With live_id the prompt is instead sent into "
        "a chat the user already has open; their approval is needed and it runs there. When the "
        "subagent_worktrees layer is on, the sub-agent runs in a git worktree of the last "
        "commit: uncommitted changes are not visible, and its working-tree edits are discarded "
        "when it finishes. The worktree shares the repository's .git (config, refs, objects): a "
        "branch, tag, ref or git config change it makes is not isolated and is kept."
    )
    params_model = AgentParams
    category = "exec"

    def __init__(
        self,
        table: SubagentTable,
        root: Path,
        extra_args: ExtraArgs | None = None,
        *,
        worktrees: bool = False,
        launch_args: LaunchArgs | None = None,
        on_started: Started | None = None,
        on_finished: Finished | None = None,
        feed: PartFeed | None = None,
        crew: bool = False,
        recall: Recall | None = None,
    ) -> None:
        """feed: where a child's progress goes; crew: the user turned the crew on, so a role of
        it starts without a question; recall: looks up a session this process did not start.

        launch_args: decided per fresh launch (not for a resumed `session_id`, which keeps
        the model its session started with); on_started: told once the child really started;
        on_finished: told each result once. All three get the launch's own token."""
        self._table = table
        self._root = root
        self._extra_args: ExtraArgs = extra_args or _no_args
        self._launch_args: LaunchArgs = launch_args or _no_launch
        self._on_started = on_started
        self._worktrees = worktrees
        self._on_finished = on_finished
        self._feed = feed
        self._crew = crew
        self._recall: Recall = recall or _no_recall
        self._sessions: dict[str, PartIdentity] = {}  # session id -> what it started as
        self._queue = asyncio.Lock()  # foreground launches, one at a time
        # Write tools a worker may get: what the leader may use itself (set by its Agent).
        self.leader_writes: Callable[[], WorkerWrites] = _no_writes
        self.notice: Callable[[str, str], None] = _no_notice  # (code, summary) for the record
        self._told_worktree = False

    def describe(self, params: AgentParams) -> str:
        follow = (
            " (devam)" if params.session_id else f" @{params.live_id}" if params.live_id else ""
        )
        return f"{params.harness}{follow} {'& ' if params.background else '$ '}" + short(
            params.title or params.prompt, 70
        )

    def _plan(self, params: AgentParams) -> _Plan:
        """Harness and role of the call; ToolError for one that must not start."""
        if params.harness not in HARNESSES:
            raise ToolError(
                f"No harness named '{params.harness}'. Available: {', '.join(HARNESSES)}"
            )
        if params.role not in CREW:
            raise ToolError(f"No role named '{params.role}'. Available: {', '.join(CREW)}")
        chosen = params.model_fields_set
        harness, known = params.harness, None
        if params.session_id:
            known = self._sessions.get(params.session_id) or self._recall(params.session_id)
            if known is not None and "harness" not in chosen:
                harness = known.harness
            if known is not None and harness != known.harness:
                raise ToolError(
                    f"Session {params.session_id} belongs to {known.harness}, not {harness}."
                )
        if harness != "openhood":
            if "role" in chosen:
                raise ToolError(
                    f"{harness} takes no role: it works under its own permission rules. Leave "
                    "role out, or use the openhood harness for this role."
                )
            return _Plan(harness, harness, known)
        if not params.session_id:
            return _Plan(harness, params.role)
        if known is None:
            raise ToolError(
                f"{params.session_id}: no sub-agent session of this project with a known role. "
                "Start a new part instead."
            )
        if "role" in chosen and params.role != known.role:
            raise ToolError(
                f"Session {params.session_id} is a {known.role}; a follow-up cannot change that. "
                f"Leave role out, or start a new {params.role}."
            )
        return _Plan(harness, known.role, known)

    def precheck(self, params: AgentParams) -> str | None:
        if not params.live_id:
            self._plan(params)  # raises what the model is told, before the user is asked
        return None

    def needs_no_question(self, params: AgentParams) -> bool:
        """With the crew on the user already chose who works, and the role limits what it can
        do. Another harness, an open chat or a session from an earlier run is still asked."""
        if not self._crew or params.live_id:
            return False
        try:
            plan = self._plan(params)
        except ToolError:
            return False
        return plan.harness == "openhood" and (plan.known is None or plan.known.own)

    async def run(self, params: AgentParams) -> ToolOutput:
        if agent_depth() >= 1:
            raise ToolError("A sub-agent cannot start another sub-agent.")
        if params.live_id:
            return await self._run_live(params)
        plan = self._plan(params)
        if params.background:
            process, note, isolated = await self._launch(params, plan)
        else:  # more parts than slots: the rest wait here, first come first served
            async with self._queue:
                while not self._table.has_room:
                    await asyncio.sleep(POLL_SECONDS)
                process, note, isolated = await self._launch(params, plan)
        if params.background:
            content = (
                f"Sub-agent {process.agent_id} ({plan.harness}) started in the background. "
                f"Read it with agent_output (agent_id {process.agent_id}), "
                "stop it with agent_stop."
            )
            if note:
                content += f"\n{note}"
            return ToolOutput(
                content,
                summary=f"{process.agent_id} · {plan.harness} · çalışıyor",
                details={
                    "agent_id": process.agent_id,
                    "harness": plan.harness,
                    "running": True,
                    "isolated": isolated,
                },
            )
        await _wait(process, None)
        process.collected = True
        return _output(_settled(process), process.elapsed, note=note)

    async def _launch(self, params: AgentParams, plan: _Plan) -> tuple[SubagentProcess, str, bool]:
        """Starts the child: (process, note for the model, whether it has its own worktree)."""
        harness = HARNESSES[plan.harness]
        known = plan.known
        if known is None:
            launch = self._launch_args(harness.name, plan.role)
        else:
            launch = Launch([], known.token, known.provider, known.model, known.effort)
        flags = [*launch.flags, *self._extra_args(harness.name)]
        env = {
            **os.environ,
            **NO_CURRENT_FOLDER,  # `claude` may be a script that calls `node` by bare name
            AGENT_DEPTH_ENV: str(agent_depth() + 1),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        env.pop(AGENT_ROLE_ENV, None)
        notes: list[str] = []
        writes = frozenset[str]()
        if harness.name == "openhood":
            env["PYTHONPATH"] = child_python_path(env.get("PYTHONPATH", ""), self._root)
            if plan.role == WRITER:
                writes, why = self.leader_writes()
                if not writes:
                    notes.append(why)
            if known is not None:
                flags += known.flags()
                if not known.flags():
                    notes.append("The model this session started with is unknown: saved one used.")
            # Last, so that no extra flag above can widen the role.
            flags += [f"--agent-role={plan.role}", f"--agent-writes={','.join(sorted(writes))}"]
            env[AGENT_ROLE_ENV] = plan.role
        argv = harness.argv(params.prompt, params.session_id, flags)
        cwd = self._root
        worktree: Path | None = None
        cleanup = None
        # A crew worker's changes belong to the task: in a worktree they would be thrown away.
        if self._worktrees and self._crew and writes:
            if not self._told_worktree:
                self._told_worktree = True
                notes.append(
                    "Workers of the crew write in the project itself, not in a git worktree."
                )
                self.notice("worktree_skipped", "crew workers do not use the worktree layer")
        elif self._worktrees:
            worktree = await asyncio.to_thread(create_worktree, self._root)
            if worktree is not None:
                cwd = worktree
                cleanup = functools.partial(remove_worktree, self._root, worktree)
            else:
                # The layer promises isolation; silently running in the shared tree would
                # hide that it is off (no git, no commit, timeout or a git failure).
                notes.append(
                    "Worktree isolation is unavailable (git missing, no commit yet, or a git "
                    "failure); the sub-agent runs in the shared working tree."
                )
        note = "\n".join(notes)
        watcher = self._watcher(params, plan, launch)
        loop = asyncio.get_running_loop()

        def closed(process: SubagentProcess) -> None:  # reader thread
            try:
                loop.call_soon_threadsafe(_settled, process)
            except RuntimeError:  # the loop is gone, nobody else will do it
                _settled(process)

        try:
            process = self._table.start(
                harness.name,
                params.prompt,
                argv,
                cwd,
                env,
                background=params.background,
                cleanup=cleanup,
                watcher=watcher,
                on_close=closed,
            )
        except (RuntimeError, OSError) as e:
            if cleanup is not None:
                cleanup()
            raise ToolError(str(e)) from e
        process.owner = functools.partial(self._ended, plan, launch, watcher)
        process.may_write = bool(writes) or harness.name != "openhood"
        if self._on_started is not None and known is None and launch.token is not None:
            self._on_started(launch.token)
        return process, note, worktree is not None

    def _ended(
        self, plan: _Plan, launch: Launch, watcher: PartWatcher | None, result: SubagentResult
    ) -> None:
        """A child ended: what a follow-up needs is kept and its cost is booked."""
        if result.session_id:
            now = watcher.now if watcher is not None else launch
            self._sessions[result.session_id] = PartIdentity(
                plan.harness, plan.role, now.provider, now.model, now.effort, launch.token
            )
        if self._on_finished is not None:
            token: Any = launch.token
            if token is None and (launch.provider or launch.model):
                token = launch  # a resumed child still carries its actual model
            self._on_finished(result, token)

    def open_parts(self) -> list[Subagent]:
        """Background parts whose result the model has not seen."""
        return self._table.uncollected()

    def late_results(self) -> list[tuple[str, str]]:
        """(agent id, result) of ended background parts nobody read; each is told once."""
        late: list[tuple[str, str]] = []
        for process in self._table.uncollected():
            if process.finished:
                process.collected = True
                output = _output(_settled(process), process.elapsed, agent_id=process.agent_id)
                head = f"Sub-agent {process.agent_id} ({short(process.prompt, 60)}) has ended:"
                late.append((process.agent_id, f"{head}\n{output.content}"))
        return late

    def _watcher(self, params: AgentParams, plan: _Plan, launch: Launch) -> PartWatcher | None:
        if self._feed is None:
            return None
        first = PartUpdate(
            part_id=secrets.token_hex(4),
            call_id=CALL_ID.get(),
            role=plan.role,
            title=short(params.title or params.prompt, TITLE_WIDTH),
            harness=plan.harness,
            background=params.background,
            provider=launch.provider,
            model=launch.model,
            effort=launch.effort,
        )
        return PartWatcher(self._feed, first)

    async def _run_live(self, params: AgentParams) -> ToolOutput:
        if params.harness != "openhood":
            raise ToolError("live_id works only with the openhood harness.")
        if params.session_id:
            raise ToolError("live_id and session_id cannot be combined.")
        try:
            entry = await find_live(params.live_id or "")
            if entry.pid == own_pid():
                raise ToolError(
                    "You cannot message your own session (it would wait for this turn to end)."
                )
            call = self._table.start_live(
                entry, params.prompt, LIVE_SENDER, background=params.background
            )
        except (LiveError, RuntimeError) as e:
            raise ToolError(str(e)) from e
        if params.background:
            return ToolOutput(
                f"Message sent to live session {entry.live_id} in the background as "
                f"{call.agent_id}. Read it with agent_output (agent_id {call.agent_id}), "
                "stop it with agent_stop.",
                summary=f"{call.agent_id} · {entry.live_id} · çalışıyor",
                details={"agent_id": call.agent_id, "harness": call.harness, "running": True},
            )
        await _wait(call, None)
        call.collected = True
        return _output(_settled(call), call.elapsed)


class AgentOutputParams(StrictParams):
    agent_id: str = Field(default="", description="Sub-agent id (e.g. a1); empty: list all")
    wait_seconds: int = Field(
        default=60,
        ge=0,
        le=60,
        description="Maximum wait for the sub-agent to finish (seconds); returns as soon as it "
        "has. Call again while it is still running",
    )


class AgentOutput(Tool[AgentOutputParams]):
    name = "agent_output"
    description = (
        "Returns a background sub-agent's status and, once it has finished, its result "
        "(including session_id for follow-ups); lists the sub-agents when agent_id is empty."
    )
    params_model = AgentOutputParams
    category = "read"

    def __init__(self, table: SubagentTable) -> None:
        self._table = table

    def describe(self, params: AgentOutputParams) -> str:
        return params.agent_id or "alt ajanlar"

    def is_waiting(self, params: AgentOutputParams) -> bool:
        process = self._table.get(params.agent_id)
        return process is not None and not process.finished

    async def run(self, params: AgentOutputParams) -> ToolOutput:
        if not params.agent_id:
            agents = self._table.background()
            if not agents:
                return ToolOutput(
                    "No background sub-agents.", summary="alt ajan yok", details={"agents": 0}
                )
            lines = [
                f"{a.agent_id} · {a.harness} · "
                + ("running" if not a.finished else "finished")
                + f" · {a.elapsed:.0f} s · {short(a.prompt, 80)}"
                for a in agents
            ]
            return ToolOutput(
                "\n".join(lines),
                summary=f"{len(agents)} alt ajan",
                details={"agents": len(agents)},
            )
        process = self._table.get(params.agent_id)
        if process is None:
            raise ToolError(
                f"{params.agent_id}: no such sub-agent; leave agent_id empty to list them."
            )
        await _wait(process, params.wait_seconds)
        if not process.finished:
            return ToolOutput(
                f"{process.agent_id} · {process.harness} · running · {process.elapsed:.0f} s",
                summary=f"{process.agent_id} · çalışıyor",
                details={"agent_id": process.agent_id, "harness": process.harness, "running": True},
            )
        process.collected = True
        return _output(_settled(process), process.elapsed, agent_id=process.agent_id)


class AgentStopParams(StrictParams):
    agent_id: str = Field(description="Id of the sub-agent to stop (e.g. a1)")


class AgentStop(Tool[AgentStopParams]):
    name = "agent_stop"
    description = "Stops a running sub-agent together with every process it started."
    params_model = AgentStopParams
    category = "exec"

    def __init__(self, table: SubagentTable) -> None:
        self._table = table

    def describe(self, params: AgentStopParams) -> str:
        return params.agent_id

    def precheck(self, params: AgentStopParams) -> str | None:
        known = self._table.get(params.agent_id) is not None
        return None if known else f"{params.agent_id}: no such sub-agent."

    def needs_no_question(self, params: AgentStopParams) -> bool:
        """A part this session started is its own to stop; a message in a chat the user has open
        is not."""
        return isinstance(self._table.get(params.agent_id), SubagentProcess)

    async def run(self, params: AgentStopParams) -> ToolOutput:
        process = self._table.get(params.agent_id)
        if process is None:
            raise ToolError(f"{params.agent_id}: no such sub-agent.")
        if process.finished:
            head = f"{process.agent_id} had already finished."
        else:
            await asyncio.to_thread(process.stop)
            process.collected = True
            head = f"{process.agent_id} stopped."
            if process.may_write:
                head += " It may have left changes half done: check the files it worked on."
        return ToolOutput(
            head,
            summary=f"{process.agent_id} · durdu",
            details={"agent_id": process.agent_id, "harness": process.harness},
        )


def agent_tools(
    table: SubagentTable,
    root: Path,
    extra_args: ExtraArgs | None = None,
    *,
    worktrees: bool = False,
    launch_args: LaunchArgs | None = None,
    on_started: Started | None = None,
    on_finished: Finished | None = None,
    feed: PartFeed | None = None,
    crew: bool = False,
    recall: Recall | None = None,
) -> list[Tool[Any]]:
    return [
        AgentTool(
            table,
            root,
            extra_args,
            worktrees=worktrees,
            launch_args=launch_args,
            on_started=on_started,
            on_finished=on_finished,
            feed=feed,
            crew=crew,
            recall=recall,
        ),
        AgentOutput(table),
        AgentStop(table),
    ]
