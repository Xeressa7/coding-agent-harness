"""agent, agent_output, agent_stop: delegate work to another harness as a sub-agent process.

Children get `OPENHOOD_AGENT_DEPTH`; an openhood at depth >= 1 does not offer these tools.
With `live_id` the message goes to an interactive openhood chat the user already has open."""

import asyncio
import functools
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import Field

from openhood.environments.live_client import LiveError, find_live
from openhood.environments.subagents import LiveCall, Subagent, SubagentTable
from openhood.environments.worktrees import create_worktree, remove_worktree
from openhood.tools.base import CALL_ID, StrictParams, Tool, ToolError, ToolOutput, short
from openhood.tools.subagent_harnesses import HARNESSES, SubagentResult, build_result
from openhood.tools.subagent_progress import PartFeed, PartUpdate, PartWatcher

AGENT_DEPTH_ENV = "OPENHOOD_AGENT_DEPTH"
AGENT_ROLE_ENV = "OPENHOOD_AGENT_ROLE"  # the child adds this role's brief to its instructions
CREW = ("worker", "researcher", "designer", "reviewer")  # core/roles.py CREW_ROLES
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


def _result_of(process: Subagent) -> SubagentResult:
    return build_result(
        process.harness,
        process.stdout,
        process.stderr,
        process.exit_code,
        stopped=process.stopped,
    )


def _report(process: Subagent, result: SubagentResult, done: Finished | None) -> None:
    """Hands a finished child's result to the owner once (a live-session call is not ours)."""
    if done is None or process.reported or isinstance(process, LiveCall):
        return
    process.reported = True
    done(result, process.launch_token)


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
        description="Harness to run as the sub-agent",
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
        "sub-agent's conversation with prompt as the follow-up",
    )
    role: str = Field(
        default="worker",
        description="Who does this part: worker writes code, researcher reads and searches, "
        "designer does interface work, reviewer checks a finished change",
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
        f"{', '.join(HARNESSES)}. The sub-agent runs non-interactively: tools that need "
        "permission it was not pre-granted are denied and reported as permission_denials. "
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
        briefs: Mapping[str, str] | None = None,
    ) -> None:
        """feed: where a child's progress goes; briefs: role texts for harnesses that take them
        on the command line (openhood reads its own from AGENT_ROLE_ENV).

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
        self._briefs = briefs or {}

    def describe(self, params: AgentParams) -> str:
        follow = (
            " (devam)" if params.session_id else f" @{params.live_id}" if params.live_id else ""
        )
        return f"{params.harness}{follow} {'& ' if params.background else '$ '}" + short(
            params.title or params.prompt, 70
        )

    async def run(self, params: AgentParams) -> ToolOutput:
        if agent_depth() >= 1:
            raise ToolError("A sub-agent cannot start another sub-agent.")
        harness = HARNESSES.get(params.harness)
        if harness is None:
            raise ToolError(
                f"No harness named '{params.harness}'. Available: {', '.join(HARNESSES)}"
            )
        if params.live_id:
            return await self._run_live(params)
        if params.role not in CREW:
            raise ToolError(f"No role named '{params.role}'. Available: {', '.join(CREW)}")
        launch = Launch() if params.session_id else self._launch_args(harness.name, params.role)
        flags = [*launch.flags, *self._extra_args(harness.name)]
        brief = self._briefs.get(params.role)
        if harness.name == "claude" and brief:
            # One line: `claude` may be a .cmd shim, which cuts an argument at a newline.
            flags += ["--append-system-prompt", " ".join(brief.split())]
        argv = harness.argv(params.prompt, params.session_id, flags)
        env = {
            **os.environ,
            AGENT_DEPTH_ENV: str(agent_depth() + 1),
            AGENT_ROLE_ENV: params.role,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        cwd = self._root
        worktree: Path | None = None
        cleanup = None
        note = ""
        if self._worktrees:
            worktree = await asyncio.to_thread(create_worktree, self._root)
            if worktree is not None:
                cwd = worktree
                cleanup = functools.partial(remove_worktree, self._root, worktree)
            else:
                # The layer promises isolation; silently running in the shared tree would
                # hide that it is off (no git, no commit, timeout or a git failure).
                note = (
                    "Worktree isolation is unavailable (git missing, no commit yet, or a git "
                    "failure); the sub-agent runs in the shared working tree."
                )
        try:
            process = self._table.start(
                harness.name,
                params.prompt,
                argv,
                cwd,
                env,
                background=params.background,
                cleanup=cleanup,
                watcher=self._watcher(params, harness.name, launch),
            )
        except (RuntimeError, OSError) as e:
            if cleanup is not None:
                cleanup()
            raise ToolError(str(e)) from e
        process.launch_token = launch.token
        if self._on_started is not None and launch.token is not None:
            self._on_started(launch.token)
        if params.background:
            content = (
                f"Sub-agent {process.agent_id} ({harness.name}) started in the background. "
                f"Read it with agent_output (agent_id {process.agent_id}), "
                "stop it with agent_stop."
            )
            if note:
                content += f"\n{note}"
            return ToolOutput(
                content,
                summary=f"{process.agent_id} · {harness.name} · çalışıyor",
                details={
                    "agent_id": process.agent_id,
                    "harness": harness.name,
                    "running": True,
                    "isolated": worktree is not None,
                },
            )
        await _wait(process, None)
        result = _result_of(process)
        _report(process, result, self._on_finished)
        return _output(result, process.elapsed, note=note)

    def _watcher(self, params: AgentParams, harness: str, launch: Launch) -> PartWatcher | None:
        if self._feed is None:
            return None
        first = PartUpdate(
            part_id=secrets.token_hex(4),
            call_id=CALL_ID.get(),
            role=params.role,
            title=short(params.title or params.prompt, TITLE_WIDTH),
            harness=harness,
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
        return _output(_result_of(call), call.elapsed)


class AgentOutputParams(StrictParams):
    agent_id: str = Field(default="", description="Sub-agent id (e.g. a1); empty: list all")
    wait_seconds: int = Field(
        default=0, ge=0, le=60, description="Maximum wait for the sub-agent to finish (seconds)"
    )


class AgentOutput(Tool[AgentOutputParams]):
    name = "agent_output"
    description = (
        "Returns a background sub-agent's status and, once it has finished, its result "
        "(including session_id for follow-ups); lists the sub-agents when agent_id is empty."
    )
    params_model = AgentOutputParams
    category = "read"

    def __init__(self, table: SubagentTable, on_finished: Finished | None = None) -> None:
        self._table = table
        self._on_finished = on_finished

    def describe(self, params: AgentOutputParams) -> str:
        return params.agent_id or "alt ajanlar"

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
        result = _result_of(process)
        _report(process, result, self._on_finished)
        return _output(result, process.elapsed, agent_id=process.agent_id)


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

    async def run(self, params: AgentStopParams) -> ToolOutput:
        process = self._table.get(params.agent_id)
        if process is None:
            raise ToolError(f"{params.agent_id}: no such sub-agent.")
        if process.finished:
            head = f"{process.agent_id} had already finished."
        else:
            await asyncio.to_thread(process.stop)
            head = f"{process.agent_id} stopped."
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
    briefs: Mapping[str, str] | None = None,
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
            briefs=briefs,
        ),
        AgentOutput(table, on_finished),
        AgentStop(table),
    ]
