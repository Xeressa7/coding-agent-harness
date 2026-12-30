"""In-chat slash commands: model, effort, connections, layers and sessions.

The full-screen TUI (cli/tui/) and the plain chat (app.py) share one ChatSession; this module
decides what a command does, the front ends decide how it looks. Replies are Markdown text.

Commands that need a choice (`/model`, `/effort`, `/connect`, `/anatomy`, `/resume`) return a
`Picker` when typed without an argument: the front end shows the list and hands the chosen row
back through `choose`. One choice can open the next (model -> effort, provider -> its models).
Model, effort and layer choices are saved: the next `openhood` starts with them.
"""

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.context_view import context_text
from openhood.cli.deps_view import deps_detail, deps_notice, deps_summary, deps_table
from openhood.cli.inspector import compaction_summary, reread_text, work_rows
from openhood.cli.layer_menu import LayerMenu, build_menu, layer_changes, layer_names, status_text
from openhood.cli.safe_text import safe_display
from openhood.cli.themes import THEME_FILE, available, palette_for, theme_name
from openhood.cli.tool_rows import is_blocked
from openhood.cli.watch import WatchServer
from openhood.core import advise_draft, advise_evidence, capability, crew_proposal, effort_policy
from openhood.core import capacity as gate
from openhood.core import model_scorecard as scorecard
from openhood.core.advisor import (
    Advice,
    AdvisorConfig,
    AdvisorInputs,
    Candidate,
    advise,
    candidate_rows,
)
from openhood.core.agent import Agent, HandoverBudgetExceeded, HandoverOffer, part_event
from openhood.core.anatomy import (
    DEFAULT_PRESET,
    LAYERS,
    PRESETS,
    Anatomy,
    compose,
    get_preset,
    is_product_default,
    researcher_has_web,
)
from openhood.core.budget_store import BudgetStore
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable
from openhood.core.compaction import ContextBudget
from openhood.core.dependencies import scan as scan_dependencies
from openhood.core.dependency_lookup import check as check_dependencies
from openhood.core.events import (
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReplied,
    PromptRefined,
    SubagentPart,
    TaskStarted,
    ToolFinished,
)
from openhood.core.instructions import Instructions, style_section
from openhood.core.metrics import read_stats, work_stats
from openhood.core.permissions import Decision, PermissionManager, PermissionMode, RolePolicy
from openhood.core.project_context import ctx_command
from openhood.core.provider_limits import LimitStore, ProviderLimit
from openhood.core.pruning import PRUNE_KEEP_STEPS, estimate_tokens, prune
from openhood.core.roles import (
    CHATGPT_PLANS,
    CREW_ROLES,
    HANDOVER_OUTPUT_RESERVE,
    SHARED_ROLE,
    RoleConfig,
    RoleRouter,
    RoleStatus,
    Route,
    Target,
    Unrouted,
    activate_plan_table,
    parse_config,
)
from openhood.core.session_log import (
    SessionLogger,
    SessionSummary,
    fork_session,
    history_from_events,
    list_sessions,
    part_identity,
    read_session,
)
from openhood.environments.git import git_environment, git_program, safe_git_args
from openhood.environments.local import shutdown_all
from openhood.llm import live_plans, plan_table, plans, pricing
from openhood.llm.base import LLMClient, LLMError, ModelInfo
from openhood.llm.chatgpt_auth import DEFAULT_PATH as CHATGPT_CREDENTIALS
from openhood.llm.credentials import (
    CredentialsError,
    key_source,
    load_keys,
    remove_key,
    save_key,
)
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import PROVIDERS, Provider, probe_local, readiness
from openhood.messages import Message, TokenUsage, UserMessage
from openhood.tools.base import ToolRegistry, short
from openhood.tools.file_state import FileTracker
from openhood.tools.skill import SkillSet, SkillTool, invocation_text
from openhood.tools.subagent import Launch, PartIdentity

LLMFactory = Callable[[Provider, str, str | None], LLMClient]
ModelLoader = Callable[[Provider], Awaitable[list[ModelInfo]]]
LimitLoader = Callable[[Provider], Awaitable[list[LimitWindow]]]
LIMIT_REFRESH_SECONDS = 60.0  # the limits endpoint is asked at most once a minute
LIMIT_STALE_SECONDS = 300.0  # fetched limits older than this no longer steer the model roles
PromptLoader = Callable[[Anatomy], Instructions | str]  # plain text: a single section
# Browser login; the URL is passed to the callback only if the browser cannot be opened.
# Returns the account e-mail.
LoginRunner = Callable[[Callable[[str], None]], Awaitable[str | None]]


@dataclass(frozen=True)
class Command:
    """A slash command: the help table, the palette and the suggestions are built from these."""

    name: str
    summary: str
    group: str  # key of copy.GROUP_TITLES
    usage: str = ""  # argument example: "<ad>", "[sorgu]"


def _command(name: str, group: str, usage: str = "") -> Command:
    return Command(name, copy.COMMAND_SUMMARIES[name], group, usage)


COMMANDS: tuple[Command, ...] = (
    _command("/model", "model"),
    _command("/effort", "model"),
    _command("/connect", "model"),
    _command("/disconnect", "model", "<ad>"),
    _command("/anatomy", "agent"),
    _command("/style", "agent"),
    _command("/memory", "agent"),
    _command("/tools", "agent"),
    _command("/permissions", "agent"),
    _command("/skills", "agent"),
    _command("/design", "agent", "[--ask] [istek]"),
    _command("/sessions", "session"),
    _command("/resume", "session", "[sorgu]"),
    _command("/new", "session"),
    _command("/undo", "session"),
    _command("/compact", "session", "[odak]"),
    _command("/export", "session", "[dosya]"),
    _command("/copy", "session"),
    _command("/status", "info"),
    _command("/context", "info"),
    _command("/usage", "info"),
    _command("/diff", "info"),
    _command("/deps", "info", "[all|offline|refresh]"),
    _command("/watch", "watch"),
    _command("/inspect", "watch"),
    _command("/theme", "view"),
    _command("/panel", "view"),
    _command("/thinking", "view"),
    _command("/help", "view"),
    _command("/exit", "view"),
)


def help_text(commands: Sequence[Command] = COMMANDS) -> str:
    """Grouped two-column list in a code block: one line per command, group name on its first."""
    name_width = max(len(f"{c.name} {c.usage}".strip()) for c in commands)
    group_width = max(len(title) for title in copy.GROUP_TITLES.values())
    lines: list[str] = []
    shown: set[str] = set()
    for c in commands:
        title = "" if c.group in shown else copy.GROUP_TITLES[c.group]
        shown.add(c.group)
        usage = f"{c.name} {c.usage}".strip()
        lines.append(f"{title:<{group_width}}  {usage:<{name_width}}  {c.summary}")
    return "```\n" + "\n".join(lines) + "\n```\n\n" + copy.HELP_FOOTER


HELP = help_text()


def matching_commands(prefix: str) -> list[Command]:
    """Commands starting with what is being typed (suggestions and Tab completion)."""
    wanted = prefix.casefold()
    known = [c for c in COMMANDS if c.name.startswith(wanted)]
    aliases = [
        next(c for c in COMMANDS if c.name == target)
        for alias, target in ALIASES.items()
        if alias.startswith(wanted) and target not in {c.name for c in known}
    ]
    return known + [a for i, a in enumerate(aliases) if a not in aliases[:i]]


# Commands whose answer opens in a closing window instead of the chat (title from copy).
PANEL_COMMANDS = copy.WINDOW_TITLES

ALIASES = {
    "/clear": "/new",
    "/quit": "/exit",
    "/q": "/exit",
    "/cost": "/usage",
    "/models": "/model",
    "/provider": "/model",
    "/providers": "/connect",
    "/login": "/connect",
    "/logout": "/disconnect",
    "/flow": "/panel",
    "/thoughts": "/thinking",
}
DEFAULT_EFFORT_WORDS = {"default", "none", *copy.EFFORT_DEFAULT_ALIASES}
SESSION_LIMIT = 100
# Most model steps one chat message may take; a looping model is also caught by `+loop_guard`.
CHAT_STEP_LIMIT = 150
BYPASS_WARNING = copy.BYPASS_WARNING
STEP_LIMIT_HINT = copy.STEP_LIMIT_HINT

PickerKind = Literal[
    "model",
    "effort",
    "connect",
    "anatomy",
    "resume",
    "theme",
    "panel",
    "thinking",
    "style",
    "permissions",
    "refine",
    "sessions",
    "session",
    "command",
    "history",
]
# Right panel and thinking views (full screen). Keys are the saved values and command
# arguments; the dict order is Ctrl+B's cycling order. Values are the one-line details.
PANEL_MODES = copy.PANEL_DETAILS
DEFAULT_PANEL = "off"
THINKING_MODES = copy.THINKING_DETAILS
DEFAULT_THINKING = "folded"
# Reply style (/style): enters the instructions as its own section (core/instructions.py).
STYLE_MODES = copy.STYLE_DETAILS
STYLE_LABELS = copy.STYLE_LABELS
VIEW_ALIASES = copy.VIEW_ALIASES


def view_name(value: str | None, modes: Mapping[str, str], default: str) -> str:
    """Typed or saved view name -> internal value ("akis" -> "flow"); unknown: default."""
    key = (value or "").strip().translate(copy.ASCII_FOLD).lower()
    key = VIEW_ALIASES.get(key, key)
    return key if key in modes else default


# Where a reply is shown (full screen): in the chat, in a closing window, or as a short note.
# The plain chat prints all of them the same way.
ReplyView = Literal["chat", "panel", "note"]


def new_session_log(folder: Path) -> SessionLogger:
    # The clock is coarse on Windows; the random suffix keeps `/new` from reusing a file.
    return SessionLogger(folder / f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}.jsonl")


LAYER_TITLES = copy.LAYER_TITLES
# Layers shown under the daily group; the rest are experiment layers.
DAILY_LAYERS = (
    "environment",
    "tool_guidance",
    "skills",
    "context_prune",
    "compaction",
    "output_limit",
    "agents_md",
    "persistent_cwd",
    "ask_user",
)


@dataclass(frozen=True)
class Choice:
    """One list row. With `kind` the row opens another choice (e.g. connect)."""

    value: str
    label: str
    detail: str = ""
    group: str = ""
    current: bool = False
    enabled: bool = True
    kind: PickerKind | None = None


@dataclass(frozen=True)
class Picker:
    """A choice list for the front end; the chosen row goes to `ChatSession.choose`."""

    kind: PickerKind
    title: str
    choices: tuple[Choice, ...]


def refine_picker(event: PromptRefined) -> Picker:
    """`prompt_refine`: which text goes to the agent. The first row (English) is the default."""
    english = event.english == event.refined
    choices = (
        Choice("english", copy.REFINE_ENGLISH, event.english),
        *(() if english else (Choice("refined", copy.REFINE_REFINED, event.refined),)),
        Choice("original", copy.REFINE_ORIGINAL, event.original),
    )
    return Picker("refine", copy.PICK_REFINE, choices)


def refine_choice(event: PromptRefined, value: str | None) -> str:
    """Text of the chosen row; on cancel (Esc) the text as typed."""
    return {"english": event.english, "refined": event.refined}.get(value or "", event.original)


@dataclass(frozen=True)
class KeyRequest:
    """The front end opens a hidden field; the entered key goes to `ChatSession.save_key`."""

    provider: str
    prompt: str


@dataclass(frozen=True)
class CommandReply:
    """A command result: the front end shows the text and updates the screen per the flags."""

    text: str = ""
    exit: bool = False
    inspect: bool = False
    # The conversation changed (new or resumed session): clear the screen, draw the transcript.
    reset: bool = False
    transcript: tuple[tuple[str, str], ...] = ()  # (role, text)
    picker: Picker | None = None  # next choice
    layers: LayerMenu | None = (
        None  # the layer menu (full-screen front end; plain flow uses picker)
    )
    key: KeyRequest | None = None  # next step: hidden key entry
    login: bool = False  # next step: ChatGPT browser login (`ChatSession.login`)
    theme: str | None = None  # theme changed: the front end applies it
    display: bool = False  # panel or thinking view changed: the front end re-lays out
    # Keep the chat clean: info commands open a window, confirmations are short notes.
    view: ReplyView = "note"
    title: str = ""  # window title
    clipboard: str | None = None  # the front end copies this to the clipboard
    # The front end gives this to the agent as a task (the typed command shows): `/<skill>`.
    task: str | None = None
    failed: bool = False  # a change that was asked for was not made
    # Structured counterpart of a panel reply (same contract for CLI and desktop).
    data: Mapping[str, Any] | None = None


SOURCE_LABELS = copy.SOURCE_LABELS
ADVISE_LAYERS = ("model_roles", "subagents")  # without them an applied role never runs
PLAN_OPTIONS = {"chatgpt": CHATGPT_PLANS, "opencode-go": live_plans.TIERS}


def is_command(text: str) -> bool:
    return text.startswith("/")


def known_command(text: str) -> str | None:
    """The slash command a text starts with (aliases included), else None: a path such as
    `/etc/hosts oku` is an ordinary task, not a command."""
    words = text.split()
    name = words[0].casefold() if words else ""
    return name if name in {c.name for c in COMMANDS} or name in ALIASES else None


async def close_client(llm: object) -> None:
    """Closes a model client that owns its HTTP client; a failed close never matters."""
    closer = getattr(llm, "aclose", None)
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer()


def adapter_limits(llm: object) -> list[LimitWindow]:
    """Plan windows the adapter read from its last reply; the retry wrapper hides the adapter
    in `inner`."""
    for candidate in (llm, getattr(llm, "inner", None)):
        found: list[LimitWindow] = getattr(candidate, "rate_limits", None) or []
        if found:
            return found
    return []


class _GateWords:
    """Words for the capacity gate: core hands over data, the catalog words it."""

    def refused(self, label: str, verdict: gate.Verdict) -> str:
        return copy.gate_refused(label, verdict)

    def marks(self, verdict: gate.Verdict) -> str:
        return copy.gate_marks(verdict)

    def note(self, code: str, label: str) -> str:
        return copy.role_note(code, label)


def _role_numbers(route: Route) -> str:
    """Quota share of a role's model and the gate state: marks for an explicit choice."""
    if route.marks:
        return route.marks
    cap = route.verdict.capacity if route.verdict else None
    return f"{copy.capacity_numbers(cap)} · {copy.GATE_PASSED}" if cap else ""


class _MainHandover:
    """The ChatSession side of a running-leader handover: validate, build, swap in memory.

    Only the live session's provider/model/effort and the agent's client change; saved
    settings, tools, permissions, checkpoints and the log stay as they are.
    """

    def __init__(self, session: "ChatSession") -> None:
        self._session = session
        self._pending: LLMClient | None = None  # built spare not committed yet

    def discard(self) -> None:
        """Drop a built but uncommitted spare (cancellation before the swap)."""
        llm, self._pending = self._pending, None
        if llm is not None:
            self._session._retire(llm)

    async def prepare(
        self, current: Target, *, context_tokens: int | None, needs: Sequence[str]
    ) -> HandoverOffer:
        session = self._session
        spare = session.roles.config.fallbacks.get("main")
        policy = session.roles.config.fallback_policy
        info: ModelInfo | None = None
        llm: LLMClient | None = None
        try:
            if spare is not None and policy.enabled and spare.provider in PROVIDERS:
                missing_window = session._role_window(spare) is None
                missing_efforts = bool(spare.effort) and not session._role_efforts(spare)
                if missing_window or missing_efforts:
                    with contextlib.suppress(Exception):  # unknown stays a safe refusal
                        await session._models_of(PROVIDERS[spare.provider])
                info = session._role_model_info(spare)
            estimate = context_tokens
            if estimate is not None and policy.enabled:
                reserve = (
                    info.max_output
                    if info is not None and info.max_output and info.max_output > 0
                    else HANDOVER_OUTPUT_RESERVE
                )
                estimate += reserve
            choice = session.roles.handover_target(current, context_tokens=estimate, needs=needs)
            if choice.target is None:
                return HandoverOffer(
                    None,
                    reason=choice.reason,
                    skip_summary=copy.handover_skip_summary(
                        choice.reason,
                        hint=copy.FALLBACK_POLICY_HINT if choice.code == "policy_disabled" else "",
                    ),
                    context_tokens=choice.context_tokens,
                    price_known=choice.price_known,
                    code=choice.code,
                    crew_integrity=choice.crew_integrity,
                    max_cost_usd=policy.max_cost_usd,
                )
            target = choice.target
            provider = PROVIDERS.get(target.provider)
            if provider is None:
                reason = copy.handover_unknown_provider(target.provider)
                return HandoverOffer(
                    None,
                    reason=reason,
                    skip_summary=copy.handover_skip_summary(reason),
                    context_tokens=choice.context_tokens,
                    max_cost_usd=policy.max_cost_usd,
                )
            try:
                llm = session._make_llm(provider, target.model, target.effort)
            except Exception as exc:  # no client, no switch: the original refusal stands
                reason = copy.handover_build_failed(target.label, exc)
                return HandoverOffer(
                    None,
                    reason=reason,
                    skip_summary=copy.handover_skip_summary(reason),
                    context_tokens=choice.context_tokens,
                    max_cost_usd=policy.max_cost_usd,
                )
            self._pending = llm
            return HandoverOffer(
                target,
                llm=llm,
                reason=choice.reason,
                summary=copy.handover_summary(current.label, target.label),
                price_known=choice.price_known,
                context_tokens=choice.context_tokens,
                code=choice.code,
                crew_integrity=choice.crew_integrity,
                max_cost_usd=policy.max_cost_usd,
            )
        except BaseException:
            if llm is not None:
                self._pending = None
                session._retire(llm)
            raise

    def swapped(self, old_llm: LLMClient, old: Target, new_llm: LLMClient, new: Target) -> None:
        session = self._session
        if self._pending is new_llm:
            self._pending = None
        if session.handover_choice is None:
            session.handover_choice = (
                old.provider,
                old.model,
                old.effort,
                session.model_chosen,
                session.effort_chosen,
            )
        # The pre-handover choices are captured above; the live session now runs the spare, so an
        # unrelated later save (or an effort tweak) must not save it as the user's choice.
        session.model_chosen = False
        session.effort_chosen = False
        session.provider = PROVIDERS[new.provider]
        session.model = new.model
        session.effort = new.effort
        session._retire(old_llm)

    def failed(self, target: Target, error: BaseException) -> None:
        self._session.roles.mark_broken(target, copy.handover_failed_reason(error))


class ChatSession:
    """The chat's current provider, model, effort, layers, agent and log file.

    The agent is rebuilt with the same history when provider, model, effort or layers change;
    every task records its own provider/model in TaskStarted. Session-wide permission grants
    survive model and effort changes; /new, /resume and a layer change (the tools change)
    reset them.
    """

    def __init__(
        self,
        *,
        root: Path,
        anatomy: Anatomy,
        provider: Provider,
        model: str,
        effort: str | None,
        make_llm: LLMFactory,
        load_models: ModelLoader,
        load_prompt: PromptLoader,
        sessions_dir: Path,
        save_choice: Callable[["ChatSession"], None] | None = None,
        load_limits: LimitLoader | None = None,
        login: LoginRunner | None = None,
        open_url: Callable[[str], None] | None = None,
        theme: str | None = None,
        panel: str | None = None,
        thinking: str | None = None,
        style: str | None = None,
        permission_mode: PermissionMode = PermissionMode.DEFAULT,
        role_policy: RolePolicy | None = None,
        max_steps: int = CHAT_STEP_LIMIT,
        checkpoints: bool = True,
        subagent_args: Mapping[str, Sequence[str]] | None = None,
        role_config: RoleConfig | None = None,
        role_ready: Callable[[str], tuple[bool, str]] | None = None,
        save_roles: Callable[..., None] | None = None,
        chatgpt_plan: Callable[[], str | None] | None = None,
        advisor_config: AdvisorConfig | None = None,
        plans_file: Path | None = None,
        refresh_catalog: Callable[[], Awaitable[object]] | None = None,
        budget_store: BudgetStore | None = None,
        limit_store: LimitStore | None = None,
        close_layers: Callable[[Sequence[str]], None] | None = None,
        save_plan: Callable[[str, str | None], None] | None = None,
    ) -> None:
        """checkpoints: a snapshot before every task (`/undo`). Off for single-task runs (-p):
        nothing to undo, and the snapshot cost stays out of experiment timings.
        role_policy: this process is a crew part; it limits every tool call."""
        self._role_policy = role_policy
        # Held while the crew or the model is being changed; a task waits for it to start.
        self.setup = asyncio.Lock()
        self.root = root
        self._use_checkpoints = checkpoints
        self.max_steps = max_steps  # step budget per task (against a looping model)
        self.anatomy: Anatomy = anatomy
        # True once the chat changed the layers: only then `remember` saves the anatomy (a
        # one-run `--anatomy` flag must not become the saved choice with the next `/theme`).
        self.anatomy_chosen = False
        # Same for the model (`--model`, `--effort` are one-run flags): set by `/model`, `/effort`.
        self.model_chosen = False
        self.effort_chosen = False
        # Set by an automatic leader handover: what would have been saved before it, so a later
        # `/theme`-like save never writes the fallback as the user's preference. A manual
        # `/model` or `/effort` clears it.
        self.handover_choice: tuple[str, str, str | None, bool, bool] | None = None
        self.provider: Provider = provider
        self.model: str = model
        self.effort: str | None = effort
        self._make_llm = make_llm
        self._load_models = load_models
        self._load_prompt = load_prompt
        self._save_choice = save_choice
        self._load_limits = load_limits
        self._limits: tuple[str, float, list[LimitWindow]] | None = None  # provider, time, data
        self._other_limits: dict[str, tuple[float, list[LimitWindow]]] = {}  # not the main one
        self._save_roles = save_roles
        self._close_layers = close_layers
        self._save_plan = save_plan
        # The window shares one object between its sessions: a proposal belongs to the app.
        self.crew_setup = crew_proposal.CrewSetup()
        # User-selected evidence draft (core/advise_draft.py). Separate from the opt-in LLM
        # proposal so the default path never asks a model or falls back to the old advisor.
        self._advise_draft: advise_draft.AdviceDraft | None = None
        self._advise_seen_fingerprint: str | None = None
        self._chatgpt_plan = chatgpt_plan
        self._login = login
        self._open_url = open_url
        self.theme: str = palette_for(theme).name
        self.panel: str = view_name(panel, PANEL_MODES, DEFAULT_PANEL)
        self.thinking: str = view_name(thinking, THINKING_MODES, DEFAULT_THINKING)
        self.style: str = style if style in STYLE_MODES else "default"
        self.permission_mode: PermissionMode = permission_mode
        self._watch: WatchServer | None = None
        self._closing: set[asyncio.Task[None]] = set()  # replaced clients being closed
        self._models: dict[str, list[ModelInfo]] = {}
        self._capabilities: capability.Capabilities | None = None
        self.sessions_dir = sessions_dir
        self.log = new_session_log(sessions_dir)
        self._subagent_args = subagent_args
        # Model roles (`model_roles` layer): the router lives as long as the chat, so spending and
        # quota survive a model or layer change. It is idle while the layer is off.
        self.roles = RoleRouter(
            role_config or RoleConfig(),
            main=lambda: Target(self.provider.name, self.model, self.effort),
            client=lambda t: self._make_llm(PROVIDERS[t.provider], t.model, t.effort),
            ready=role_ready or (lambda name: readiness(PROVIDERS[name])),
            limits=self._known_limits,
            limits_of=self._known_limits_of,
            window_of=self._role_window,
            efforts_of=self._role_efforts,
            capability_of=self._role_capability,
            refresh=self._refresh_limits,
            render=_GateWords(),
            budget_store=budget_store,
            plan_of=self._plan_name,
            held=self._limited,
        )
        live_plans.set_tier(self.roles.config.plan.opencode_go)
        self._main_handover = _MainHandover(self)
        self._limit_store = limit_store
        self._advisor_config = advisor_config or AdvisorConfig()
        self._plans_file = plans_file
        self._refresh_catalog = refresh_catalog
        self._probe_local = probe_local
        # One read-state tracker per chat session: rebuilding tools on an anatomy change must keep
        # files already read; another session's reads stay unseen.
        self.file_tracker = FileTracker.for_session(self.root)
        self.tools: ToolRegistry = self._build_tools(anatomy)
        # Grants given at startup with `--allow` ("all" included) are applied again to every new
        # permission manager (new session, resume, layer change). Session-wide grants given in
        # the chat last only as long as their manager.
        self.allowed: tuple[str, ...] = ()
        self.session_grants: set[str] = set()  # "session-long" grants given in the chat
        self.dropped_grants: list[str] = []  # grants the last permission reset removed
        self.permissions = self._new_permissions()
        # Snapshot of the working folder before every task (core/checkpoints.py); `/undo` restores.
        self.checkpoints = self._new_checkpoints()
        self.agent = self._build_agent([])

    def _build_tools(self, anatomy: Anatomy) -> ToolRegistry:
        if not anatomy.model_roles:
            self.roles.pending.clear()  # decisions of a layer that is now off must not surface
        return anatomy.tool_registry(
            self.root,
            tracker=self.file_tracker,
            subagent_args=self._subagent_args,
            subagent_launch=self._role_launch if anatomy.model_roles else None,
            subagent_started=self.roles.subagent_started if anatomy.model_roles else None,
            subagent_done=self._subagent_done,
            subagent_recall=self._recall_part,
        )

    def _subagent_done(self, result: Any, token: Any = None) -> None:
        self.roles.child_done(result, token)

    def _recall_part(self, session_id: str) -> PartIdentity | None:
        """What a crew part of an earlier run started as, from its own log."""
        ran = part_identity(self.log_of(session_id))
        if ran is None or ran.agent_role is None:
            return None
        return PartIdentity(
            "openhood", ran.agent_role, ran.provider, ran.model, ran.effort, own=False
        )

    def _role_launch(self, harness: str, role: str = "worker") -> Launch:
        """The role decision for a freshly launched sub-agent. A model the user pinned in
        `subagent_args` (`-m x`, `--model x`, `--model=x`) is left alone: no decision at all."""
        if harness == "openhood" and self.pinned_model():
            pinned = self.pinned_model().strip()
            body, _, effort = pinned.partition("#")
            head, sep, rest = body.partition("/")
            if sep and head.casefold() in PROVIDERS and rest:
                provider, model = head.casefold(), rest
            elif "/" not in body and body and not body.startswith("-"):
                provider, model = self.provider.name, body
            else:
                provider, model = "", ""
            token = Unrouted(role, harness, "model_pinned", provider or None, model or None)
            return Launch([], token, provider or None, model or None, effort.strip() or None)
        return self.roles.subagent_launch(harness, role)

    def pinned_model(self) -> str:
        """The model `subagent_args` forces on every openhood child; empty when there is none."""
        given = list((self._subagent_args or {}).get("openhood", ()))
        for index, flag in enumerate(given):
            if flag in ("-m", "--model"):
                return given[index + 1] if index + 1 < len(given) else flag
            if flag.startswith(("--model=", "-m")):
                return flag.removeprefix("--model=").removeprefix("-m").removeprefix("=")
        return ""

    def _role_model_info(self, target: Target) -> ModelInfo | None:
        """Model list entry for a target from lists already loaded (no network)."""
        return next(
            (m for m in self._models.get(target.provider, ()) if m.slug == target.model), None
        )

    def _role_window(self, target: Target) -> int | None:
        """Context window of a model from loaded model lists, else the catalog cache."""
        known = self._role_model_info(target)
        if known is not None and known.context_window:
            return known.context_window
        return pricing.context_window(target.provider, target.model)

    def _role_efforts(self, target: Target) -> tuple[str, ...] | None:
        """Model-level effort levels from a loaded model list, if it reports any."""
        known = self._role_model_info(target)
        if known is None or not known.efforts:
            return None
        return tuple(e.name for e in known.efforts)

    def _role_capability(self, target: Target) -> capability.CapabilityFacts | None:
        """Verified capability facts from the local caches, loaded once per session."""
        if self._capabilities is None:
            with contextlib.suppress(Exception):
                self._capabilities = capability.load_capabilities()
        if self._capabilities is None:
            return None
        with contextlib.suppress(Exception):
            return self._capabilities.lookup(target.provider, target.model)
        return None

    def _known_limits(self) -> list[LimitWindow]:
        """The plan windows last reported for the main provider, without a network call: the
        adapter's own snapshot, else the fetched limits while they are not stale."""
        agent = getattr(self, "agent", None)
        seen = adapter_limits(getattr(agent, "llm", None))
        if seen:
            return seen
        cached = self._limits
        fresh = cached and cached[0] == self.provider.name
        if fresh and time.monotonic() - cached[1] < LIMIT_STALE_SECONDS:
            return cached[2]
        return []

    def _known_limits_of(self, name: str) -> list[LimitWindow]:
        """Plan windows of a provider other than the main one, while they are not stale."""
        cached = self._other_limits.get(name)
        if cached and time.monotonic() - cached[0] < LIMIT_STALE_SECONDS:
            return cached[1]
        return []

    async def _limits_of(self, provider: Provider) -> list[LimitWindow]:
        """Windows of any provider (one request a minute at most); empty when unknown."""
        if provider.name == self.provider.name:
            return await self.limits()
        cached = self._other_limits.get(provider.name)
        now = time.monotonic()
        if cached and now - cached[0] < LIMIT_REFRESH_SECONDS:
            return cached[1]
        found: list[LimitWindow] = []
        if self._load_limits is not None:
            with contextlib.suppress(Exception):  # network or account: the quota stays unknown
                found = await self._load_limits(provider)
        self._other_limits[provider.name] = (now, found)
        return found

    async def _refresh_limits(self) -> None:
        """Loads the main provider's limits when the adapter reports none (OpenCode Go...), and
        those of every other provider an explicit role points at."""
        if not adapter_limits(self.agent.llm):
            await self.limits()
        others = {
            role.provider
            for role in self.roles.config.roles.values()
            if isinstance(role, Target) and role.provider != self.provider.name
        }
        for name in sorted(others):
            if name in PROVIDERS and self.roles.ready(name)[0]:
                await self._limits_of(PROVIDERS[name])

    def _new_checkpoints(self) -> Checkpoints | None:
        if not self._use_checkpoints:
            return None
        return Checkpoints(self.root, session=self.log.path.stem)

    @property
    def label(self) -> str:
        return copy.session_label(self.model, self.effort, self.provider.name)

    @property
    def instructions(self) -> Instructions:
        loaded = self._load_prompt(self.anatomy)
        built = loaded if isinstance(loaded, Instructions) else Instructions.plain(loaded)
        styled = style_section(self.style)
        return built if styled is None else built.add(styled)

    def _build_agent(self, history: list[Message], environment: str | None = None) -> Agent:
        return Agent(
            llm=self._make_llm(self.provider, self.model, self.effort),
            roles=self.roles,
            handover=self._main_handover,
            tools=self.tools,
            system_prompt=self.instructions,
            permissions=self.permissions,
            model_label=self.model,
            provider=self.provider.name,
            effort=self.effort,
            anatomy=self.anatomy,
            root=self.root,
            history=history,
            max_steps=self.max_steps,
            # The id follows the session log: stable across model/layer changes, renewed by /new,
            # back to the old id on /resume (ctx knows which notes it already gave).
            memory_session_id=self.log.path.stem,
            checkpoints=self.checkpoints,
            window_loader=self._context_window,
            environment=environment,
            design_texts=copy.DESIGN_TEXTS,
            agent_role=self._role_policy.role if self._role_policy else None,
        )

    async def _context_window(self) -> ContextBudget | None:
        info = await self.model_info()
        if info is None or not info.context_window:
            return None
        return ContextBudget(info.context_window, info.max_output)

    def _rebuild(self) -> None:
        notes = self.agent.notes
        old = self.agent.llm
        # The environment section (git snapshot, date) is carried over: it is a session-start
        # snapshot, and rebuilding it would rewrite the system prompt after every switch.
        self.agent = self._build_agent(self.agent.history[1:], self.agent.environment)
        self.agent.notes = notes  # a pending note still reaches the model after a change
        if old is not self.agent.llm:
            self._retire(old)

    def _retire(self, llm: object) -> None:
        """Closes a replaced client in the background (a no-op when it holds nothing to close).
        Only clients that own their HTTP client have `aclose`; the shared one stays open."""
        if getattr(llm, "aclose", None) is None:
            return
        try:
            task = asyncio.get_running_loop().create_task(close_client(llm))
        except RuntimeError:  # no loop (sync caller): nothing to await on
            return
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    def allow(self, names: list[str]) -> None:
        """`--allow`: these tools run without asking for this whole run (path checks stay)."""
        self.allowed = (*self.allowed, *names)
        self._apply_allowed(self.permissions)

    def grant(self, tool: str) -> None:
        """Session-long grant from the chat ("always"); a permission reset drops it."""
        self.permissions.grant(tool)
        self.session_grants.add(tool)

    def drop_unanswered(self, text: str) -> bool:
        """A retried message must not enter the history twice: the failed attempt left it last."""
        history = self.agent.history
        if history and isinstance(history[-1], UserMessage) and history[-1].text == text:
            history.pop()
            return True
        return False

    def take_dropped_grants(self) -> list[str]:
        """Grants the last reset (new session, resume, layer change) removed; read once."""
        dropped, self.dropped_grants = self.dropped_grants, []
        return dropped

    def _new_permissions(self) -> PermissionManager:
        permissions = PermissionManager(
            self.root, self.tools, self.permission_mode, self._role_policy
        )
        self._apply_allowed(permissions)
        kept = {n for n in self._tool_names() if permissions.policy(n) is Decision.ALLOW}
        lost = sorted(self.session_grants - kept)
        if lost:
            self.dropped_grants = lost
        self.session_grants = set()
        return permissions

    def _apply_allowed(self, permissions: PermissionManager) -> None:
        names = self._tool_names()
        for name in self.allowed:
            for granted in names if name == "all" else [name]:
                if granted in names:
                    permissions.grant(granted)

    def isolate(self) -> None:
        """A throw-away session (a comparison arm): its model, effort and layer choices are never
        written to the user's saved settings."""
        self._save_choice = None
        self._save_roles = None
        self._close_layers = None
        self._save_plan = None

    def _save(self) -> None:
        if self._save_choice is not None:
            self._save_choice(self)

    async def run(
        self, text: str, on_progress: Callable[[str], None] | None = None
    ) -> CommandReply:
        """on_progress: step text of slow commands (called from the event loop only)."""
        name, _, argument = text.strip().partition(" ")
        name = ALIASES.get(name.lower(), name.lower())
        reply = await self._dispatch(name, argument.strip(), on_progress)
        if name in PANEL_COMMANDS and reply.view == "note" and reply.text and not reply.picker:
            reply = replace(reply, view="panel", title=reply.title or PANEL_COMMANDS[name])
        return reply

    async def _dispatch(
        self, name: str, argument: str, on_progress: Callable[[str], None] | None = None
    ) -> CommandReply:
        match name:
            case "/":
                return CommandReply(picker=self._command_palette())
            case "/help":
                return CommandReply(HELP)
            case "/sessions":
                return self._sessions(argument)
            case "/diff":
                return CommandReply(await self._diff())
            case "/deps":
                return CommandReply(await self._deps(argument, on_progress))
            case "/copy":
                return self._copy()
            case "/export":
                return self._export(argument)
            case "/memory":
                return self._memory()
            case "/exit":
                return CommandReply(exit=True)
            case "/inspect":
                return CommandReply(inspect=True)
            case "/watch":
                return CommandReply(self._watch_panel(argument))
            case "/theme":
                return self._theme(argument)
            case "/panel":
                return self._panel(argument)
            case "/thinking":
                return self._thinking(argument)
            case "/style":
                return self._style(argument)
            case "/status":
                return CommandReply(self._status())
            case "/context":
                return CommandReply(await self._context())
            case "/model":
                return await self._model(argument, on_progress)
            case "/effort":
                return await self._effort(argument)
            case "/connect":
                return await self._connect(argument)
            case "/disconnect":
                return self._disconnect(argument)
            case "/anatomy":
                return self._anatomy(argument)
            case "/tools":
                return CommandReply(self._tools_table())
            case "/permissions":
                return self._permissions(argument)
            case "/skills":
                return CommandReply(self._skills_table(), view="panel", title=copy.WINDOW_SKILLS)
            case "/design":
                return self._design(argument)
            case "/usage":
                return CommandReply(self._usage())
            case "/new":
                self.log.release()
                self.log = new_session_log(self.sessions_dir)
                stopped = self._forget_parts()
                self.permissions = self._new_permissions()
                # Undo covers only the new session's tasks.
                self.checkpoints = self._new_checkpoints()
                self.roles.clear_fallback()
                self.agent = self._build_agent([])
                text = copy.new_session(self.label)
                if stopped:
                    text = f"{text}\n\n{copy.parts_left(stopped)}"
                return CommandReply(text, reset=True)
            case "/resume":
                return self._resume(argument)
            case "/undo":
                return CommandReply(await self._undo(), view="chat")
            case "/compact":
                return CommandReply(await self._compact(argument, on_progress))
            case _:
                return self._skill_command(name, argument)

    async def choose(self, kind: PickerKind, value: str) -> CommandReply:
        """A row chosen from a list. A model chosen from the list also opens the effort list."""
        if kind == "model":
            return await self._select_model(value, ask_effort=True)
        if kind == "command":  # from the palette: the command itself runs (no argument)
            return await self.run(value)
        if kind == "session":  # action chosen in the session browser: "resume 3", "watch 3"
            return await self.run(f"/{value}")
        return await self.run(f"/{kind} {value}")

    def _command_palette(self) -> Picker:
        choices = tuple(
            Choice(c.name, c.name, c.summary, group=copy.GROUP_TITLES[c.group]) for c in COMMANDS
        )
        return Picker("command", copy.PICK_COMMANDS, choices)

    # ------------------------------------------------------------------ status

    def _status(self) -> str:
        rows = [
            (
                copy.STATUS_MODEL,
                f"`{self.model}` · {self.provider.name}",
            ),
            (copy.STATUS_EFFORT, self.effort or copy.EFFORT_DEFAULT),
            (copy.STATUS_PERMISSION, copy.label_of(copy.PERM_LABELS, self.permission_mode.value)),
            (copy.STATUS_FOLDER, f"`{safe_display(self.root.name)}`"),
        ]
        ready, how = readiness(self.provider)
        rows.insert(1, (copy.STATUS_CONNECTION, copy.connection_text(ready, how)))
        rows.append((copy.STATUS_LAYERS, status_text(self.anatomy)))
        open_layers = [row.title for row in build_menu(self.anatomy).rows if row.on]
        rows.append((copy.STATUS_OPEN_LAYERS, ", ".join(open_layers) or copy.STATUS_NONE))
        rows.append((copy.STATUS_LOG, f"`{self.log.path}`"))
        if self.style != "default":
            rows.append((copy.STATUS_STYLE, copy.STYLE_LABELS[self.style]))
        text = "\n".join(f"- **{a}:** {b}" for a, b in rows)
        return text + self._roles_status() if self.anatomy.model_roles else text

    async def _context(self) -> str:
        """`/context`: the next call's items (instructions, tool schemas, messages) with shares."""
        info = await self.model_info()
        return context_text(
            self.agent.instructions.sections,
            self.agent.history,
            self.tools.specs(),
            info.context_window if info else None,
        )

    def _roles_status(self) -> str:
        """The `Roller` group of /status: quota state, then role -> tier -> model per role."""
        quota = self.roles.quota()
        lines = [copy.status_quota(quota.used, quota.source, quota.window, self.roles.session_cost)]
        lines += [self._role_line(item) for item in self.roles.describe()]
        lines += [copy.status_role_problem(p) for p in self.roles.config.problems]
        return "\n- **" + copy.STATUS_ROLES + ":**\n" + "\n".join(f"  - {x}" for x in lines)

    @staticmethod
    def _role_line(item: RoleStatus) -> str:
        route = item.route
        budget = item.budget
        return copy.status_role(
            copy.label_of(copy.ROLE_LABELS, item.role),
            route.model.label if route.target else None,
            route.effective_tier or route.tier,
            route.upgrade,
            route.fallback or route.reason,
            route.price_known or not route.target,
            item.spent.cost_usd,
            budget.max_cost_usd if budget else None,
            _role_numbers(route),
        )

    def skills(self) -> SkillSet | None:
        """Skills of the open layers; None when the `skills` layer is off."""
        tool = self.tools.get(SkillTool.name)
        return tool.skills if isinstance(tool, SkillTool) else None

    def _skill_command(self, name: str, argument: str) -> CommandReply:
        skills = self.skills()
        skill = skills.get(name.removeprefix("/")) if skills is not None else None
        if skill is None:
            return CommandReply(copy.unknown_command(name, skills_off=skills is None))
        return CommandReply(task=invocation_text(skill, argument, self.root))

    def _design(self, argument: str) -> CommandReply:
        """`/design [request]`: start the guided document process without the trigger match."""
        if not self.anatomy.design_guide:
            return CommandReply(copy.DESIGN_OFF)
        self.agent.design_next = True
        flag, _, rest = argument.partition(" ")
        if flag == "--ask":  # interview before the document
            self.agent.design_ask_next = True
            argument = rest.strip()
        return CommandReply(task=argument or copy.DESIGN_TASK)

    def _skills_table(self) -> str:
        skills = self.skills()
        if skills is None:
            return copy.SKILLS_OFF
        if not skills.skills and not skills.problems:
            return copy.SKILLS_NONE
        rows = [
            f"| `/{s.name}` | {copy.label_of(copy.SOURCE_LABELS, s.source)} "
            f"| {short(s.description, 90)} |"
            for s in skills.skills
        ]
        text = copy.SKILLS_HEADER + "\n".join(rows)
        if skills.problems:
            text += f"\n\n{copy.SKILLS_PROBLEMS}\n" + "\n".join(
                f"- `{p.path}`: {p.reason}" for p in skills.problems
            )
        return text

    def _tool_names(self) -> list[str]:
        return [spec.name for spec in self.tools.specs()]

    def _tools_table(self) -> str:
        specs = self.tools.specs()
        if not specs:
            return copy.TOOLS_NONE_SAVES_CODE if self.anatomy.save_code_blocks else copy.TOOLS_NONE
        rule = {
            Decision.ALLOW: copy.TOOLS_ALLOWED,
            Decision.ASK: copy.TOOLS_ASKS,
            Decision.DENY: copy.TOOLS_DENIED,
        }
        name_width = max(len(s.name) for s in specs)
        rule_width = max(len(r) for r in rule.values())
        rows = [
            f"{s.name:<{name_width}}  {rule[self.permissions.policy(s.name)]:<{rule_width}}  "
            f"{copy.TOOL_DESCRIPTIONS.get(s.name, copy.TOOL_DESCRIPTION_FALLBACK)}"
            for s in specs
        ]
        return "```\n" + "\n".join(rows) + "\n```"

    def _usage(self) -> str:
        try:
            events = read_session(self.log.path) if self.log.path.exists() else []
        except (OSError, ValueError) as exc:
            return f"{copy.USAGE_UNREADABLE} · {copy.error_text(exc)}"
        return usage_text(events)

    # ------------------------------------------------------------------ model

    async def _models_of(self, provider: Provider) -> list[ModelInfo]:
        # A successful list is kept for the session; a failure is not (the server may start later).
        if provider.name not in self._models:
            self._models[provider.name] = await self._load_models(provider)
        return self._models[provider.name]

    async def limits(self) -> list[LimitWindow]:
        """Usage limits: first what the adapter read from the last reply (ChatGPT plan), else the
        provider's limits endpoint (one request a minute at most). Empty when unknown."""
        snapshot = adapter_limits(self.agent.llm)
        if snapshot:
            return snapshot
        if self._load_limits is None:
            return []
        now = time.monotonic()
        cached = self._limits
        if cached and cached[0] == self.provider.name and now - cached[1] < LIMIT_REFRESH_SECONDS:
            return cached[2]
        try:
            found = await self._load_limits(self.provider)
        except Exception:  # network or account: the gauge stays empty, the chat goes on
            found = []
        self._limits = (self.provider.name, now, found)
        return found

    async def model_info(self) -> ModelInfo | None:
        """Info of the current model (context window included); None when the list is missing."""
        try:
            models = await self._models_of(self.provider)
        except Exception:  # no network or login: the gauge is unknown, the chat goes on
            return None
        return next((m for m in models if m.slug == self.model), None)

    async def image_support(self) -> bool | None:
        """Whether the current model accepts images; None when the provider does not say or the
        list is missing (the image is sent; a rejection shows in the log)."""
        try:
            models = await self._models_of(self.provider)
        except Exception:  # list unavailable: unknown, do not block sending
            return None
        found = next((m for m in models if m.slug == self.model), None)
        return found.images if found is not None else None

    def _forget_models(self, provider: Provider) -> None:
        for other in PROVIDERS.values():
            if other.api_key_env == provider.api_key_env or other.name == provider.name:
                self._models.pop(other.name, None)

    async def _model(
        self, argument: str, on_progress: Callable[[str], None] | None = None
    ) -> CommandReply:
        if not argument:
            return CommandReply(picker=await self._model_picker())
        word, *rest = argument.split()
        if word.casefold() == "advise":
            return await self._advise(rest, on_progress)
        return await self._select_model(argument, ask_effort=False)

    async def _model_picker(self, only: Provider | None = None) -> Picker:
        """Models of connected providers (lists are requested together), then the others."""
        offered = [self.provider] + [p for p in PROVIDERS.values() if p.name != self.provider.name]
        if only is not None:
            offered = [only]
        ready = [p for p in offered if p is self.provider or p is only or readiness(p)[0]]
        waiting = [p for p in offered if p not in ready]
        results = await asyncio.gather(*(self._models_of(p) for p in ready), return_exceptions=True)
        choices: list[Choice] = []
        held = self._limited()
        for provider, result in zip(ready, results, strict=True):
            group = f"{provider.name} · {provider.label}"
            if isinstance(result, BaseException):
                # Not selectable (dim); a remote provider's detail says how to reconnect.
                hint = "" if provider.local else f" · {copy.model_reconnect(provider.name)}"
                choices.append(
                    Choice(
                        value=provider.name,
                        label=copy.MODEL_UNREACHABLE,
                        detail=copy.error_text(result) + hint,
                        group=group,
                        enabled=False,
                        kind="connect",
                    )
                )
                continue
            for info in result:
                current = provider.name == self.provider.name and info.slug == self.model
                notes = [info.display_name] if info.display_name != info.slug else []
                notes += [info.description] if info.description else []
                notes += self._billing_notes(provider, info.slug, held)
                choices.append(
                    Choice(
                        value=f"{provider.name}/{info.slug}",
                        label=info.slug,
                        detail=" · ".join(notes),
                        group=group,
                        current=current,
                    )
                )
        for provider in waiting:
            choices.append(
                Choice(
                    value=provider.name,
                    label=provider.name,
                    detail=provider.label,
                    group=copy.MODEL_GROUP_OFFLINE,
                    kind="connect",
                )
            )
        title = copy.pick_provider_models(only.name) if only else copy.PICK_MODEL
        return Picker("model", title, tuple(choices))

    def _billing_notes(
        self, provider: Provider, slug: str, held: Mapping[str, ProviderLimit]
    ) -> list[str]:
        """Picker notes: OpenCode Zen bills the balance (Go does not), and a provider that
        refused for a used-up allowance says so."""
        refused = held.get(provider.name)
        if provider.name != "opencode":
            return [copy.model_limited(refused)] if refused else []
        notes = [
            copy.MODEL_BALANCE_EMPTY
            if refused and refused.kind == "balance"
            else copy.MODEL_BILLED_BALANCE
        ]
        go = PROVIDERS.get("opencode-go")
        if (
            go is not None
            and readiness(go)[0]
            and slug in {m.slug for m in self._models.get(go.name, ())}
        ):
            notes.append(copy.model_in_go(slug))
        return notes

    async def _advice(self) -> Advice:
        """Reads the connected plans and their windows, then asks the pure advisor."""
        if self._refresh_catalog is not None:  # prices and context: cache, else a GET, else backup
            with contextlib.suppress(Exception):
                await self._refresh_catalog()
        loaded = plan_table.load(self._plans_file) if self._plans_file else plan_table.active()
        activate_plan_table(loaded)  # also re-derives tiers from the (possibly new) catalog
        ready = [p for p in PROVIDERS.values() if self.roles.ready(p.name)[0]]
        remote = [p for p in ready if not p.local]
        local = [p for p in ready if p.local and await self._local_present(p, loaded)]
        windows = await asyncio.gather(*(self._limits_of(p) for p in remote))
        every = [*remote, *local]
        lists = await asyncio.gather(*(self._models_of(p) for p in every), return_exceptions=True)
        return advise(
            AdvisorInputs(
                connected=tuple(p.name for p in remote),
                windows={p.name: tuple(w) for p, w in zip(remote, windows, strict=True)},
                history=self.roles.all_history("main"),
                side_history=self.roles.all_history("side"),
                learned={p.name: self.roles.learned_rates(p.name) for p in remote},
                chatgpt_plan=self._plan_of_chatgpt(),
                plan=self.roles.config.plan,
                now=self.roles.now(),
                served={
                    p.name: tuple(m.slug for m in found)
                    for p, found in zip(every, lists, strict=True)
                    if not isinstance(found, BaseException)
                },
                local=tuple(p.name for p in local),
                config=self._advisor_config,
                limited=self._limited(),
            )
        )

    def _limited(self) -> dict[str, ProviderLimit]:
        """Providers that refused for a used-up allowance or balance and are not open yet."""
        return self._limit_store.active() if self._limit_store is not None else {}

    def limited_providers(self) -> Mapping[str, ProviderLimit]:
        """Providers that refused for a used-up allowance and are not open yet."""
        return self._limited()

    def limit_of_current(self) -> ProviderLimit | None:
        """The refusal still in force for the main provider (footer note)."""
        return self._limited().get(self.provider.name)

    async def _local_present(self, provider: Provider, loaded: plan_table.Loaded) -> bool:
        """A local provider counts as connected when the user set it up (current model, a role
        target, a provider in their plans.toml) or it answers on loopback right now."""
        roles = self.roles.config.roles.values()
        chosen = provider.name == self.provider.name or any(
            isinstance(r, Target) and r.provider == provider.name for r in roles
        )
        if chosen or provider.name in loaded.user_providers:
            return True
        return await self._probe_local(provider)

    def _plan_name(self, provider: str) -> str:
        found = self._plan_of_chatgpt() if provider == "chatgpt" else None
        return found[0] if found else ""

    def _plan_of_chatgpt(self) -> tuple[str, str] | None:
        """The ChatGPT plan type: the user's setting first, else the login token's claim."""
        declared = self.roles.config.plan.chatgpt
        if declared:
            return declared, "settings"
        found = self._chatgpt_plan() if self._chatgpt_plan is not None else None
        return (found, "token") if found else None

    async def _scorecard(self, on_progress: Callable[[str], None] | None) -> CommandReply:
        """`/model advise --yenile`: reads the benchmark pages again and rebuilds the scorecard
        on the cheap `refine` role model (the main model when the role stays home)."""
        advice = await self._advice()
        candidates = scorecard.candidates_for(advice)
        if not candidates:
            return CommandReply(copy.SCORECARD_NO_CANDIDATES)
        acquired = self.roles.acquire("refine")
        for event in self.roles.take_events():
            self.log.write(event)
        target = acquired.route.model
        steps = {
            "fetch": copy.SCORECARD_FETCHING,
            "extract": copy.SCORECARD_EXTRACTING,
            "verify": copy.SCORECARD_VERIFYING,
        }
        if on_progress is not None:
            on_progress(copy.SCORECARD_FETCHING)
        self.agent._check_handover_budget()  # no capped fallback call after exhaustion
        done = await scorecard.refresh(
            acquired.llm or self.agent.llm,
            candidates,
            extractor=target.label,
            price_of=(target.provider, target.model),
            now=datetime.now(UTC),
            on_progress=(lambda code: on_progress(steps[code])) if on_progress else None,
        )
        with contextlib.suppress(Exception):
            await capability.refresh_openrouter()  # best effort; the scorecard still shows
        if done.usage is not None:
            self.roles.record(acquired, done.usage)
        if done.usage is None or done.usage_missing:
            # Missing usage on an active fallback must still mark its spend unmeasurable.
            self.roles.record_call(None, target)
        self.agent._check_handover_budget()
        if done.card is None:
            return CommandReply(copy.scorecard_failure(done))
        if done.event:
            self.log.write(
                HarnessIntervened(
                    step=0,
                    layer="model_roles",
                    action="scorecard",
                    summary=copy.scorecard_summary(done.event),
                    data=dict(done.event),
                    timestamp=datetime.now(UTC),
                )
            )
        text = copy.scorecard_panel(done.card, copy.scorecard_notice(done))
        if done.usage is not None:
            text += f"\n{copy.scorecard_cost(done)}"
        return CommandReply(text, view="panel", title=copy.SCORECARD_TITLE)

    # ------------------------------------------------------------ deterministic advice

    @staticmethod
    def _advise_label(target: Target) -> str:
        return f"{target.provider}/{target.model}" + (f"#{target.effort}" if target.effort else "")

    def _advise_current(self) -> advise_evidence.CurrentCrew:
        configured = self.roles.config.roles
        crew_roles = (*CREW_ROLES, SHARED_ROLE)
        has_crew = any(role in configured for role in crew_roles)
        roles: dict[str, str] = {
            "main": self._advise_label(Target(self.provider.name, self.model, self.effort))
        }
        if has_crew:
            for role in CREW_ROLES:
                if role not in configured and SHARED_ROLE not in configured:
                    continue
                explicit = configured.get(role)
                if isinstance(explicit, Target):
                    target = explicit
                else:
                    target = self.roles.resolve(role).target
                if target is not None:
                    roles[role] = self._advise_label(target)
        fallbacks = {
            role: self._advise_label(target)
            for role, target in self.roles.config.fallbacks.items()
            if role in ("main", *CREW_ROLES)
        }
        layers = {layer: bool(getattr(self.anatomy, layer, False)) for layer in LAYERS}
        return advise_evidence.CurrentCrew(roles, fallbacks, layers, has_crew)

    def _advise_metadata(self) -> advise_evidence.SnapshotMetadata:
        card = scorecard.load_cache()
        cap_sources: list[str] = []
        dates: list[str] = []
        if card is not None:
            cap_sources.append("scorecard")
            dates.append(card.generated_at.astimezone(UTC).isoformat(timespec="seconds"))
        try:
            raw: Any = json.loads(capability.CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw_map = cast(dict[str, Any], raw)
                if raw_map.get("models"):
                    cap_sources.append("openrouter")
                    fetched = raw_map.get("fetched")
                    if isinstance(fetched, str):
                        dates.append(fetched)
        except (OSError, ValueError):
            pass
        table = plan_table.active().table
        return advise_evidence.SnapshotMetadata(
            capability_source="+".join(cap_sources) or "none",
            capability_version=f"{capability.VERSION}/{scorecard.VERSION}",
            capability_date=max(dates) if dates else "",
            price_source="models.dev/plan table",
            price_date=table.updated,
            plan_source="plan table + live model lists"
            if any(self.served(p) for p in PROVIDERS)
            else "plan table",
            notes=() if cap_sources else ("no cached capability benchmark",),
        )

    @staticmethod
    def _advise_inputs(row: Any, info: ModelInfo | None) -> tuple[str, ...] | None:
        inputs = row.inputs
        if inputs is not None or info is None or info.images is None:
            return inputs
        return ("text", "image") if info.images else ("text",)

    @staticmethod
    def _advise_served_chat(provider: str, slug: str) -> bool:
        """Whether a served-only slug can take a chat role, like candidate_rows' filter."""
        if plans.is_specialized(slug) or pricing.tool_call(provider, slug) is False:
            return False
        facts = live_plans.models(provider).get(slug)
        return facts is None or facts.kind == "chat"

    @staticmethod
    def _advise_served_candidate(provider: str, slug: str, info: ModelInfo | None) -> Candidate:
        """Candidate facts for a served model the cached plan rows did not include."""
        facts = pricing.live_facts(provider, slug) or live_plans.PlanFacts(slug)
        cost = plans.reference_cost(provider, slug)
        unlimited = plans.unlimited(provider, slug)
        share = None if cost is None else plans.month_share_pct(provider, slug, cost)
        name = facts.name or (info.display_name if info is not None else "") or slug
        return Candidate(
            provider,
            slug,
            name,
            facts.family,
            pricing.release_date(provider, slug) or "",
            facts.description,
            pricing.context_window(provider, slug),
            facts.efforts,
            cost,
            0.0 if unlimited else share,
            unlimited,
            facts.training,
            facts.zdr,
            facts.limited_regions,
            facts.featured,
            pricing.input_types(provider, slug),
        )

    async def _advise_snapshot(self) -> advise_evidence.AdviceSnapshot:
        """Build the pure evidence snapshot from local caches and the current session.

        No LLM call and no provider request: model lists/limits already loaded are used, the
        plan table and capability caches provide the rest. `--yenile` is the explicit refresh.
        """
        loaded = plan_table.load(self._plans_file) if self._plans_file else plan_table.active()
        activate_plan_table(loaded)
        ready: list[Provider] = [p for p in PROVIDERS.values() if self.roles.ready(p.name)[0]]
        local_roles = {
            value.provider
            for value in self.roles.config.roles.values()
            if isinstance(value, Target)
        }
        local_roles |= {value.provider for value in self.roles.config.fallbacks.values()}
        connected: list[Provider] = []
        for provider in ready:
            if not provider.local or (
                provider.name == self.provider.name
                or provider.name in local_roles
                or bool(self.served(provider.name))
            ):
                connected.append(provider)
        capabilities = capability.load_capabilities()
        held = self._limited()
        web = researcher_has_web(self.anatomy)
        table = plan_table.active().table
        models: list[advise_evidence.ModelEvidence] = []
        providers: dict[str, str] = {}
        served_lists: dict[str, tuple[str, ...]] = {}
        for provider in connected:
            name = provider.name
            kind = table.kind_of(name) or ("local" if provider.local else "unknown")
            plan_label = (
                self._plan_name(name)
                if name == "chatgpt"
                else self.roles.config.plan.opencode_go
                if name == "opencode-go"
                else kind
            )
            providers[name] = plan_label
            served = self.served(name)
            list_known = name in self._models
            if list_known:
                served_lists[name] = tuple(
                    slug for slug in served if self._advise_served_chat(name, slug)
                )
            rows = candidate_rows(name, served)
            row_names = {row.model for row in rows}
            extras = [
                self._advise_served_candidate(
                    name,
                    slug,
                    next((m for m in self._models.get(name, ()) if m.slug == slug), None),
                )
                for slug in served
                if slug not in row_names and self._advise_served_chat(name, slug)
            ]
            if extras:
                rows = (*rows, *extras)
            bands = effort_policy.cost_band(name, rows)
            windows = self.roles.windows(name)
            window_evidence = tuple(
                advise_evidence.LimitWindowEvidence(
                    w.label,
                    w.percent,
                    w.resets_at.astimezone(UTC).isoformat(timespec="seconds")
                    if w.resets_at is not None
                    else None,
                    w.percent is not None,
                )
                for w in windows
            )
            any_readable = any(w.percent is not None for w in windows)
            provider_unreadable = (
                crew_proposal._subscription(name)  # pyright: ignore[reportPrivateUsage]
                and not any_readable
            )
            refusal = held.get(name)
            for row in rows:
                info = next((m for m in self._models.get(name, ()) if m.slug == row.model), None)
                inputs = self._advise_inputs(row, info)
                candidate = replace(row, inputs=inputs)
                info_efforts = [e.name for e in info.efforts] if info else None
                efforts = effort_policy.supported_efforts(name, candidate.efforts, info_efforts)
                target = Target(name, candidate.model)
                capacity = self.roles.verdict(target).capacity
                left = crew_proposal.tasks_left(capacity, windows)
                role_refusals: dict[str, str] = {}
                for role in advise_evidence.ROLE_ORDER:
                    code = crew_proposal.fact_against(role, candidate, left)
                    if not code and role == "researcher" and not web:
                        code = "no_web"
                    if code:
                        role_refusals[role] = code
                if refusal is not None:
                    availability = "unavailable"
                    availability_code = refusal.kind
                    # Verifier vocabulary only: an unavailable provider cannot take a role.
                    role_refusals = dict.fromkeys(advise_evidence.ROLE_ORDER, "exhausted")
                elif not list_known:
                    availability = "unknown"
                    availability_code = "list_not_loaded"
                elif candidate.model in served:
                    availability = "available"
                    availability_code = ""
                else:
                    availability = "unavailable"
                    availability_code = "not_listed"
                cap = capabilities.lookup(name, candidate.model)
                role_scores = {
                    role: (cap.role_score(role) if cap is not None else None)
                    for role in advise_evidence.ROLE_ORDER
                }
                core = cap.core_score() if cap is not None else None
                coverage = {
                    role: (cap.role_coverage(role) if cap is not None else None)
                    for role in advise_evidence.ROLE_ORDER
                }
                benchmarks: dict[str, float | None] = {}
                if cap is not None:
                    for key, value in (
                        ("aa_intelligence", cap.aa_intelligence),
                        ("aa_coding_agent", cap.aa_coding_agent),
                        ("terminal_bench", cap.terminal_bench),
                        ("design_arena_elo", cap.design_arena_elo),
                    ):
                        if value is not None:
                            benchmarks[key] = value
                cost_row = bands.get(candidate.model)
                band = cost_row.band if cost_row is not None else "unknown"
                if provider.local:
                    cost = advise_evidence.CostEvidence("known", 0.0, "free", 0.0, plan_label)
                    quota = advise_evidence.QuotaEvidence(
                        "readable", window_evidence, left, True, None, plan_label
                    )
                    quota_unreadable = False
                else:
                    known_cost = candidate.task_usd is not None and band != "unknown"
                    cost = advise_evidence.CostEvidence(
                        "known" if known_cost else "unknown",
                        candidate.task_usd if known_cost else None,
                        band if known_cost else "unknown",
                        candidate.task_usd if known_cost else None,
                        plan_label,
                    )
                    q_status = (
                        "readable"
                        if any_readable
                        else "unreadable"
                        if provider_unreadable
                        else "unknown"
                    )
                    quota = advise_evidence.QuotaEvidence(
                        q_status,
                        window_evidence,
                        left,
                        True if candidate.unlimited and q_status != "unreadable" else None,
                        None if candidate.unlimited else candidate.month_pct,
                        plan_label,
                    )
                    quota_unreadable = q_status == "unreadable"
                models.append(
                    advise_evidence.ModelEvidence(
                        provider=name,
                        model=candidate.model,
                        name=candidate.name,
                        family=candidate.family,
                        efforts=efforts,
                        inputs=inputs,
                        context=candidate.context,
                        training=candidate.training,
                        limited_regions=candidate.limited_regions,
                        release_date=candidate.release_date,
                        availability=availability,  # pyright: ignore[reportArgumentType]
                        availability_code=availability_code,
                        local=provider.local,
                        plan=plan_label,
                        plan_included=None,
                        role_scores=role_scores,
                        core_score=core,
                        role_coverage=coverage,
                        benchmarks=benchmarks,
                        effort_role_scores={},
                        effort_core_scores={},
                        role_refusals=role_refusals,
                        quota_unreadable=quota_unreadable,
                        cost=cost,
                        quota=quota,
                    )
                )
        current = self._advise_current()
        known = {(m.provider, m.model) for m in models}
        for _role, label in {**current.roles, **current.fallbacks}.items():
            spec = advise_draft.parse_target_label(label)
            if spec is None or (spec.provider, spec.model) in known:
                continue
            if spec.provider not in providers:
                continue
            info = next(
                (m for m in self._models.get(spec.provider, ()) if m.slug == spec.model),
                None,
            )
            kinds = pricing.input_types(spec.provider, spec.model)
            if kinds is None and info is not None and info.images is not None:
                kinds = ("text", "image") if info.images else ("text",)
            inputs = kinds
            info_efforts = [e.name for e in info.efforts] if info else None
            facts = pricing.live_facts(spec.provider, spec.model)
            efforts = effort_policy.supported_efforts(
                spec.provider,
                facts.efforts if facts else (),
                info_efforts,
            )
            provider_known = spec.provider in self._models
            provider_served = self.served(spec.provider) if provider_known else ()
            if not provider_known:
                model_availability = "unknown"
                model_availability_code = "list_not_loaded"
            elif spec.model in provider_served:
                model_availability = "available"
                model_availability_code = ""
            else:
                model_availability = "unavailable"
                model_availability_code = "not_listed"
            models.append(
                advise_evidence.ModelEvidence(
                    provider=spec.provider,
                    model=spec.model,
                    efforts=efforts,
                    inputs=inputs,
                    release_date=pricing.release_date(spec.provider, spec.model) or "",
                    availability=model_availability,  # pyright: ignore[reportArgumentType]
                    availability_code=model_availability_code,
                    plan=providers.get(spec.provider, ""),
                    cost=advise_evidence.CostEvidence(
                        "unknown", plan=providers.get(spec.provider, "")
                    ),
                    quota=advise_evidence.QuotaEvidence(
                        "unknown", plan_band=providers.get(spec.provider, "")
                    ),
                )
            )
            known.add((spec.provider, spec.model))
        return advise_evidence.AdviceSnapshot(
            models=tuple(models),
            metadata=self._advise_metadata(),
            current=current,
            web_tools=web,
            providers=providers,
            served=served_lists,
        )

    def _advise_display_draft(
        self, snapshot: advise_evidence.AdviceSnapshot
    ) -> advise_draft.AdviceDraft:
        if self._advise_draft is not None:
            return self._advise_draft
        return advise_draft.AdviceDraft.from_current(snapshot.current)

    async def _advise_state(
        self, *, include_main: bool = False
    ) -> tuple[
        advise_evidence.AdviceSnapshot,
        advise_evidence.AdviceReport,
        advise_draft.AdviceDraft,
        advise_draft.DraftEvaluation,
    ]:
        snapshot = await self._advise_snapshot()
        report = advise_evidence.inspect(snapshot, snapshot.current)
        draft = self._advise_display_draft(snapshot)
        selected = self._advise_draft is not None
        evaluation = advise_draft.evaluate(
            snapshot, draft, include_main=include_main, selected=selected
        )
        return snapshot, report, draft, evaluation

    @staticmethod
    def _advise_bundle(
        report: advise_evidence.AdviceReport,
        draft: advise_draft.AdviceDraft,
        evaluation: advise_draft.DraftEvaluation,
        *,
        selected: bool,
        error: str = "",
    ) -> dict[str, Any]:
        return {
            "report": report.as_dict(),
            "roles": {role: evidence.as_dict() for role, evidence in report.roles.items()},
            "current_check": report.current_check.as_dict(),
            "draft": draft.as_dict(),
            "draft_selected": selected,
            "evaluation": evaluation.as_dict(),
            "check": evaluation.check.as_dict(),
            "diff": evaluation.diff.as_dict(),
            "tradeoffs": [t.as_dict() for t in evaluation.tradeoffs],
            "apply_preview": {
                **evaluation.preview.as_dict(),
                "selected_roles": dict(evaluation.preview.selected_roles),
            },
            "fingerprint": evaluation.fingerprint,
            "error": error,
        }

    async def advise_bundle(self, *, include_main: bool = False) -> dict[str, Any]:
        """Structured report shared by the CLI panel and desktop endpoints."""
        _, report, draft, evaluation = await self._advise_state(include_main=include_main)
        return self._advise_bundle(
            report, draft, evaluation, selected=self._advise_draft is not None
        )

    def advise_draft_has_main(self) -> bool:
        """Whether the selected draft names a leader for `apply main`."""
        return self._advise_draft is not None and "main" in self._advise_draft.roles

    def _advise_reply(
        self,
        report: advise_evidence.AdviceReport,
        draft: advise_draft.AdviceDraft,
        evaluation: advise_draft.DraftEvaluation,
        *,
        selected: bool,
        error: str = "",
        failed: bool = False,
        title: str | None = None,
        llm_attempted: bool = False,
    ) -> CommandReply:
        text = copy.advise_evidence_panel(
            report,
            draft,
            evaluation,
            selected=selected,
            error=error,
            llm_attempted=llm_attempted,
        )
        return CommandReply(
            text,
            view="panel",
            title=title or copy.ADVISE_TITLE,
            failed=failed,
            data=self._advise_bundle(report, draft, evaluation, selected=selected, error=error),
        )

    def _advise_seen(self, evaluation: advise_draft.DraftEvaluation) -> None:
        self._advise_seen_fingerprint = evaluation.fingerprint

    async def _show_advise(
        self,
        *,
        select_draft: bool = False,
        error: str = "",
        failed: bool = False,
        llm_attempted: bool = False,
    ) -> CommandReply:
        _, report, draft, evaluation = await self._advise_state()
        selected = self._advise_draft is not None
        if select_draft:
            self._advise_seen(evaluation)
        return self._advise_reply(
            report,
            draft,
            evaluation,
            selected=selected,
            error=error,
            failed=failed,
            llm_attempted=llm_attempted,
        )

    async def _advise_draft_command(self, words: list[str], raw: list[str]) -> CommandReply:
        if not words:
            return CommandReply(copy.ADVISE_USAGE, failed=True)
        action = words[0].casefold()
        snapshot = await self._advise_snapshot()
        base = self._advise_display_draft(snapshot)
        try:
            if action == "clear" and len(words) == 1:
                self._advise_draft = advise_draft.AdviceDraft.empty()
            elif action == "clear" and len(words) == 2:
                if words[1] not in advise_evidence.ROLE_ORDER:
                    return CommandReply(copy.ADVISE_USAGE, failed=True)
                self._advise_draft = base.clear_role(words[1])
            elif action == "reset" and len(words) == 1:
                self._advise_draft = advise_draft.AdviceDraft.from_current(snapshot.current)
            elif action == "fallback":
                if len(words) == 3 and words[1] == "clear":
                    if words[2] not in advise_evidence.ROLE_ORDER:
                        return CommandReply(copy.ADVISE_USAGE, failed=True)
                    self._advise_draft = base.clear_fallback(words[2])
                elif len(words) == 3:
                    self._advise_draft = base.set_fallback(words[1], raw[2])
                else:
                    return CommandReply(copy.ADVISE_USAGE, failed=True)
            elif len(words) == 2 and action in advise_evidence.ROLE_ORDER:
                self._advise_draft = base.set_role(action, raw[1])
            else:
                return CommandReply(copy.ADVISE_USAGE, failed=True)
        except (ValueError, IndexError):
            return CommandReply(copy.ADVISE_USAGE, failed=True)
        return await self._show_advise(select_draft=True)

    async def _apply_advise(self, wants_main: bool) -> CommandReply:
        if self._advise_draft is None:
            return CommandReply(copy.ADVISE_NO_DRAFT, failed=True)
        if not self._advise_draft.roles:
            return CommandReply(copy.ADVISE_EMPTY_DRAFT, failed=True)
        if wants_main and "main" not in self._advise_draft.roles:
            return CommandReply(copy.ADVISE_MAIN_NOT_SELECTED, failed=True)
        if not wants_main and not any(role != "main" for role in self._advise_draft.roles):
            return CommandReply(copy.ADVISE_ONLY_MAIN, failed=True)
        _, report, draft, evaluation = await self._advise_state(include_main=wants_main)
        if self._advise_seen_fingerprint != evaluation.fingerprint:
            self._advise_seen(evaluation)
            return self._advise_reply(
                report,
                draft,
                evaluation,
                selected=True,
                error=copy.ADVISE_STALE_PREVIEW,
                failed=True,
            )
        if not evaluation.preview.can_apply:
            return self._advise_reply(
                report,
                draft,
                evaluation,
                selected=True,
                error=copy.advise_blocked(evaluation.check.status, evaluation.preview.blockers),
                failed=True,
            )
        preview = evaluation.preview
        main = (
            advise_draft.parse_target_label(preview.main)
            if wants_main and preview.main is not None
            else None
        )
        main_target = Target(main.provider, main.model, main.effort) if main is not None else None
        problem, opened, switched = await self._apply_roles(
            dict(preview.roles),
            main_target,
            with_effort=True,
            fallbacks=dict(preview.fallbacks),
        )
        if problem:
            return CommandReply(problem, failed=True)
        self._log_advice_draft(draft, preview, "apply main" if wants_main else "apply")
        self._advise_draft = None
        self._advise_seen_fingerprint = None
        note = self._with_opened(
            copy.advise_applied(dict(preview.roles), preview.main if wants_main else None),
            opened,
        )
        unchanged_main = ""
        if (
            not wants_main
            and preview.draft_main
            and preview.draft_main != evaluation.current.roles.get("main")
        ):
            unchanged_main = copy.ADVISE_MAIN_NOT_SWITCHED
        return CommandReply("\n".join(x for x in (note, unchanged_main, switched) if x))

    def _log_advice_draft(
        self,
        draft: advise_draft.AdviceDraft,
        preview: advise_draft.ApplyPreview,
        choice: str,
    ) -> None:
        self.log.write(
            HarnessIntervened(
                step=0,
                layer="model_roles",
                action="advise",
                summary=copy.advise_summary(
                    choice,
                    preview.main or "-",
                    dict(preview.selected_roles),
                ),
                data={
                    "choice": choice,
                    "source": draft.source,
                    "roles": dict(preview.selected_roles),
                    "main": preview.main,
                    "fallbacks": dict(preview.fallbacks),
                    "layers": list(preview.layers_to_open),
                    "fingerprint": preview.fingerprint,
                    "evidence": "deterministic",
                },
                timestamp=datetime.now(UTC),
            )
        )

    async def _advise(
        self, args: list[str], on_progress: Callable[[str], None] | None = None
    ) -> CommandReply:
        """`/model advise`: deterministic evidence panel; a user-selected draft is applied
        only by `apply`. `--rules` is an alias. `--propose` explicitly asks a model for a
        draft. `--yenile` refreshes the benchmark scorecard."""
        words = [a.casefold() for a in args]
        raw = list(args)
        if words in (["--yenile"], ["--refresh"]):
            try:
                return await self._scorecard(on_progress)
            except HandoverBudgetExceeded as exc:
                return CommandReply(copy.handover_budget_stopped(exc), failed=True)
        rules = words[:1] == ["--rules"]
        if rules:
            words = words[1:]
            raw = raw[1:]
        if words[:1] == ["--propose"]:
            if len(words) != 1:
                return CommandReply(copy.ADVISE_USAGE, failed=True)
            return await self._advise_propose()
        if not words:
            return await self._show_advise()
        action = words[0].casefold()
        if action == "draft":
            return await self._advise_draft_command(words[1:], raw[1:])
        if action == "compare":
            if len(words) != 1:
                return CommandReply(copy.ADVISE_USAGE, failed=True)
            return await self._show_advise()
        if action == "apply":
            if words == ["apply"]:
                return await self._apply_advise(False)
            if words == ["apply", "main"]:
                return await self._apply_advise(True)
        return CommandReply(copy.ADVISE_USAGE, failed=True)

    async def _advise_propose(self) -> CommandReply:
        """Explicit opt-in: ask a model for a draft, then evaluate it like any other draft."""
        ticket = self.begin_proposal()
        if ticket is None:
            return CommandReply(copy.CREW_ALREADY_THINKING, failed=True)
        await self.run_proposal(ticket)
        setup = self.crew_setup
        error = setup.error or ("" if setup.proposal is not None else copy.CREW_DISMISSED)
        if setup.proposal is not None:
            proposal = setup.proposal
            roles: dict[str, str] = {}
            for role, pick in proposal.picks.items():
                if role in advise_evidence.ROLE_ORDER:
                    roles[role] = self._advise_label(pick.target)
            fallbacks = {
                role: self._advise_label(pick.fallback)
                for role, pick in proposal.picks.items()
                if role in advise_evidence.ROLE_ORDER and pick.fallback is not None
            }
            self._advise_draft = advise_draft.AdviceDraft(roles, fallbacks, "llm")
        return await self._show_advise(
            select_draft=setup.proposal is not None,
            error=error,
            failed=bool(error),
            llm_attempted=True,
        )

    # ------------------------------------------------------------ old advisor (module consumers)

    async def _apply_roles(
        self,
        roles: dict[str, str],
        main: Target | None,
        *,
        with_effort: bool = False,
        fallbacks: dict[str, str] | None = None,
    ) -> tuple[str, list[str], str]:
        """Writes roles, the leader and the layers in one save: (problem, layers opened, what
        the model switch said). On a problem nothing changes. `with_effort`: the leader's
        effort is part of the choice."""
        if self.children_running:
            return copy.CREW_PARTS_RUNNING, [], ""
        switched_note, label = "", None
        before = (self.provider, self.model, self.effort, self.model_chosen, self.effort_chosen)
        before_fallback = self.roles.fallback_snapshot()

        def switch_back() -> None:
            self.provider, self.model, self.effort, self.model_chosen, self.effort_chosen = before
            self.roles.restore_fallback(before_fallback)
            self._rebuild()

        if main is not None:
            label = main.label
            # Switch first, unsaved: `save_roles` below is the one write.
            switched = await self._select_model(label, ask_effort=False, save=False)
            if (self.provider.name, self.model) != (main.provider, main.model):
                return f"{copy.ADVISE_SWITCH_FAILED}: {switched.text}".rstrip(": "), [], ""
            switched_note = switched.text
            if with_effort:
                if main.effort != self.effort:
                    self.effort = main.effort
                    self._rebuild()
                switched_note = copy.model_set(self.label)  # the rule gate has no say here
                self.effort_chosen = True
                if main.effort:
                    label = f"{label}#{main.effort}"
        opened, problem = self._write_roles(roles, label, switch_back if main else None, fallbacks)
        return problem, opened, switched_note

    # ------------------------------------------------------------ crew proposal

    def crew_status(self) -> str:
        """none, thinking, proposed or on."""
        setup = self.crew_setup
        if setup.thinking:
            return "thinking"
        if setup.proposal is not None:
            return "proposed"
        saved = any(role in self.roles.config.roles for role in (*CREW_ROLES, SHARED_ROLE))
        on = self.anatomy.model_roles and self.anatomy.subagents
        return "on" if on and saved else "none"

    def begin_proposal(self) -> int | None:
        """Marks a proposal as being made; None when one already is."""
        return None if self.crew_setup.thinking else self.crew_setup.start()

    async def run_proposal(self, ticket: int) -> None:
        """Asks a model for a crew and keeps the answer; a dismissed one is thrown away."""
        setup = self.crew_setup
        proposal: crew_proposal.Proposal | None = None
        error = ""
        try:
            proposal, error = await self._propose()
        except asyncio.CancelledError:
            if ticket == setup.ticket:
                setup.thinking = False
            raise
        except HandoverBudgetExceeded as exc:
            error = copy.crew_proposal_failed("model", copy.error_text(exc))
        except Exception as exc:  # reading lists and quotas: the chat goes on
            error = copy.crew_proposal_failed("model", copy.error_text(exc))
        if ticket != setup.ticket:
            return
        setup.thinking, setup.proposal, setup.error = False, proposal, error

    async def _propose(self) -> tuple[crew_proposal.Proposal | None, str]:
        advice = await self._advice()
        if not advice.inputs["connected"]:
            return None, copy.ADVISE_NOTHING
        await self.roles.refresh_quota()
        held = self._limited()
        connected = [p for p in advice.inputs["connected"] if p not in held]
        # One key opens Go and Zen: with a Go plan, Zen would bill a balance nobody asked for.
        if "opencode-go" in connected and self.provider.name != "opencode":
            connected = [p for p in connected if p != "opencode"]
        main = Target(self.provider.name, self.model, self.effort)
        windows = {name: self.roles.windows(name) for name in connected}
        capabilities = capability.load_capabilities()
        web = researcher_has_web(self.anatomy)
        listed = crew_proposal.listing(
            {name: candidate_rows(name, self.served(name)) for name in connected},
            {name: self._models.get(name, []) for name in connected},
            lambda target, leader: self.roles.verdict(target, leader=leader),
            windows,
            main,
            capabilities=capabilities,
            web=web,
        )
        if not any("main" not in m.refused for m in listed):
            return None, copy.CREW_NO_ELIGIBLE
        by = main  # the session's own main model proposes
        found = next((m for m in listed if m.id == by.label), None)
        if found is not None and "high" in found.efforts:
            by = by._replace(effort="high")
        plans_now = {row["provider"]: row["plan"] for row in self.plans()}
        llm = None
        try:
            self.agent._check_handover_budget()
            llm = self._make_llm(PROVIDERS[by.provider], by.model, by.effort)
            picks, usages = await crew_proposal.ask(
                llm, listed, plans_now, windows, self.roles.now()
            )
        except crew_proposal.ProposalFailed as exc:
            self._log_proposal(by, {}, self._book_proposal(by, exc.usages), exc)
            return None, copy.crew_proposal_failed(exc.code, exc.detail)
        except LLMError as exc:  # the client could not be built
            return None, copy.crew_proposal_failed("model", copy.error_text(exc))
        finally:
            if llm is not None:
                await close_client(llm)
        cost = self._book_proposal(by, usages)
        proposal = crew_proposal.Proposal(
            picks,
            by,
            cost,
            sum(u.input_tokens or 0 for u in usages if u),
            sum(u.output_tokens or 0 for u in usages if u),
        )
        self._log_proposal(by, picks, cost, None)
        return proposal, ""

    def _book_proposal(self, by: Target, usages: Sequence[TokenUsage | None]) -> float | None:
        provider = pricing.price_provider(by.provider)
        cost = pricing.total_cost(
            pricing.cost_usd(provider, by.model, usage, self.roles.now()) for usage in usages
        )
        self.roles.record_call(cost, by)
        if any(usage is None for usage in usages):
            # Partial missing usage means the aggregate undershoots the true spend.
            self.roles.record_call(None, by)
        self.agent._check_handover_budget()
        return cost

    def _log_proposal(
        self,
        by: Target,
        picks: Mapping[str, crew_proposal.Pick],
        cost: float | None,
        failure: crew_proposal.ProposalFailed | None,
    ) -> None:
        models = {role: pick.target.label for role, pick in picks.items()}
        data: dict[str, Any] = {"by": by.label, "picks": models, "cost_usd": cost}
        if failure is not None:
            data |= {"error": failure.code, "detail": failure.detail}
        self.log.write(
            HarnessIntervened(
                step=0,
                layer="model_roles",
                action="propose",
                summary=copy.crew_proposal_summary(by.label, models),
                data=data,
                timestamp=datetime.now(UTC),
            )
        )

    def _proposal_quotas(self, proposal: crew_proposal.Proposal) -> dict[str, str]:
        """Each proposed role's quota words for the terminal."""
        out: dict[str, str] = {}
        for role, pick in proposal.picks.items():
            target = pick.target
            capacity = self.roles.verdict(target, leader=role == "main").capacity
            out[role] = copy.crew_quota(
                target.provider,
                capacity.month_pct if capacity else None,
                plans.unlimited(target.provider, target.model),
                plans.has_allowances(target.provider),
            )
        return out

    def plans(self) -> list[dict[str, Any]]:
        """The plan of each connected subscription that has tiers; None: not known."""
        out: list[dict[str, Any]] = []
        for name, options in PLAN_OPTIONS.items():
            if not self.roles.ready(name)[0]:
                continue
            if name == "chatgpt":
                found = self._plan_of_chatgpt()
                plan = found[0] if found else None
            else:
                plan = self.roles.config.plan.opencode_go
            out.append({"provider": name, "plan": plan, "options": list(options)})
        return out

    def set_plan(self, provider: str, plan: str | None) -> CommandReply:
        """The `plan` setting: what the sign-in does not tell."""
        options = PLAN_OPTIONS.get(provider)
        if options is None or (plan is not None and plan not in options):
            return CommandReply(copy.crew_bad_plan(provider, plan or ""), failed=True)
        try:
            if self._save_plan is not None:
                self._save_plan(provider, plan)
        except OSError as exc:
            return CommandReply(f"{copy.ADVISE_SAVE_FAILED}: {copy.error_text(exc)}", failed=True)
        current = self.roles.config.plan
        if provider == "chatgpt":
            current = replace(current, chatgpt=plan or "")
        else:
            current = replace(current, opencode_go=plan or live_plans.TIERS[0])
            live_plans.set_tier(current.opencode_go)
        self.roles.config = replace(self.roles.config, plan=current)
        return CommandReply(copy.crew_plan_set(provider, plan))

    def edit_proposal(self, role: str, target: Target) -> None:
        """The user changes one role of the proposal; nothing is written."""
        proposal = self.crew_setup.proposal
        if proposal is not None:
            old = proposal.picks.get(role)
            pick = crew_proposal.Pick(target)
            if old is not None and old.fallback and old.fallback.provider != target.provider:
                pick = replace(pick, fallback=old.fallback, fallback_reason=old.fallback_reason)
            picks = {**proposal.picks, role: pick}
            self.crew_setup.proposal = replace(proposal, picks=picks)

    def dismiss_crew(self) -> CommandReply:
        self.crew_setup.drop()
        return CommandReply(copy.CREW_DISMISSED)

    async def accept_crew(self) -> CommandReply:
        """Writes the proposal: every role, the leader and the layers, in one save."""
        setup = self.crew_setup
        proposal = setup.proposal
        if proposal is None:
            return CommandReply(copy.CREW_NO_PROPOSAL, failed=True)
        roles = {r: label for r in CREW_ROLES if (label := proposal.label_of(r))}
        leader = proposal.picks.get("main")
        spares = {
            r: label
            for r in crew_proposal.PROPOSAL_ROLES
            if (label := proposal.fallback_label_of(r))
        }
        problem, opened, switched = await self._apply_roles(
            roles, leader.target if leader else None, with_effort=True, fallbacks=spares
        )
        if problem:
            return CommandReply(problem, failed=True)
        setup.drop()
        setup.accepted = proposal
        self.log.write(
            HarnessIntervened(
                step=0,
                layer="model_roles",
                action="accept",
                summary=copy.crew_proposal_summary(proposal.by.label, roles),
                data={"picks": {r: p.target.label for r, p in proposal.picks.items()}},
                timestamp=datetime.now(UTC),
            )
        )
        main = proposal.label_of("main")
        note = self._with_opened(copy.advise_applied(roles, main), opened)
        return CommandReply("\n".join(x for x in (note, switched) if x))

    def crew_off(self) -> CommandReply:
        """Closes the two crew layers, here and in the settings; other layers stay."""
        if self.children_running:
            return CommandReply(copy.CREW_PARTS_RUNNING, failed=True)
        before = (self.anatomy, self.anatomy_chosen, self.tools, self.permissions)
        grants = (self.session_grants, self.dropped_grants)
        try:
            self.close_crew_layers()
            if self._close_layers is not None:
                self._close_layers(ADVISE_LAYERS)
        except Exception as exc:  # tools or the settings file: everything stays as it was
            self.anatomy, self.anatomy_chosen, self.tools, self.permissions = before
            self.session_grants, self.dropped_grants = grants
            self._rebuild()
            return CommandReply(f"{copy.ADVISE_SAVE_FAILED}: {copy.error_text(exc)}", failed=True)
        self.crew_setup.drop()
        return CommandReply(copy.CREW_OFF_DONE)

    def close_crew_layers(self) -> None:
        """This chat only; `anatomy_chosen` keeps meaning what the user chose as before."""
        wanted = set(self.anatomy_layers())
        if wanted.isdisjoint(ADVISE_LAYERS):
            return
        chosen = self.anatomy_chosen
        base = build_menu(self.anatomy).base
        self._use_anatomy(get_preset(compose(base, wanted - set(ADVISE_LAYERS))))
        self.anatomy_chosen = chosen

    def _write_roles(
        self,
        roles: dict[str, str],
        main: str | None,
        switch_back: Callable[[], None] | None = None,
        fallbacks: dict[str, str] | None = None,
    ) -> tuple[list[str], str]:
        """Opens the layers roles need and saves the entries: (layers opened, problem). On a
        problem everything goes back as it was, the main model too (`switch_back`)."""
        layers = (self.anatomy, self.anatomy_chosen, self.tools, self.permissions)
        grants = (self.session_grants, self.dropped_grants)

        def undo() -> None:
            """Keeps the state consistent: layers and main model go back where they were."""
            rebuild = self.anatomy != layers[0]
            self.anatomy, self.anatomy_chosen, self.tools, self.permissions = layers
            self.session_grants, self.dropped_grants = grants
            if switch_back is not None:
                switch_back()
            elif rebuild:
                self._rebuild()

        try:
            opened = self._open_layers(ADVISE_LAYERS)
        except Exception as exc:  # building the tools: the chat goes on as it was
            undo()
            return [], f"{copy.ADVISE_LAYERS_FAILED}: {copy.error_text(exc)}"
        try:
            if self._save_roles is not None:
                if fallbacks is None:
                    self._save_roles(roles, main, ADVISE_LAYERS)
                else:  # a whole new crew: its stand-ins replace the stored ones
                    self._save_roles(roles, main, ADVISE_LAYERS, fallbacks)
        except OSError as exc:
            undo()
            return [], f"{copy.ADVISE_SAVE_FAILED}: {copy.error_text(exc)}"
        # The layers are in the saved choice now; a later save must not add this run's others.
        self.anatomy_chosen = layers[1]
        entries = {**self.roles.config.roles, **parse_config(roles).roles}  # as saved: merged
        if fallbacks is not None:  # a whole crew: roles the proposal left out are removed
            entries = {
                name: value
                for name, value in entries.items()
                if name not in CREW_ROLES or name in roles
            }
        self.roles.config = replace(self.roles.config, roles=entries)
        if fallbacks is not None:
            spares = parse_config(fallbacks=fallbacks).fallbacks
            self.roles.config = replace(self.roles.config, fallbacks=spares)
        return opened, ""

    @staticmethod
    def _with_opened(note: str, opened: Sequence[str]) -> str:
        if not opened:
            return note
        titles = [copy.label_of(copy.LAYER_TITLES, layer) for layer in opened]
        return f"{note}\n{copy.advise_layers_opened(titles)}"

    def _log_advice(self, advice: Advice, choice: str) -> None:
        leader = advice.leader.label if advice.leader else "-"
        self.log.write(
            HarnessIntervened(
                step=0,
                layer="model_roles",
                action="advise",
                summary=copy.advise_summary(choice, leader, advice.role_map()),
                data=advice.event_data(choice),
                timestamp=datetime.now(UTC),
            )
        )

    async def _select_model(
        self, value: str, *, ask_effort: bool, save: bool = True
    ) -> CommandReply:
        """`provider/model` or a model name of this provider.

        On providers like OpenRouter the model name itself contains `/` (`openai/gpt-oss-120b`);
        when the prefix is a provider name but the model is not there, the whole name is looked
        up on the current provider.
        """
        candidates: list[tuple[Provider, str]] = []
        head, separator, rest = value.partition("/")
        if separator and head.casefold() in PROVIDERS:
            candidates.append((PROVIDERS[head.casefold()], rest))
        candidates.append((self.provider, value))
        problem = ""
        for provider, name in candidates:
            try:
                models = await self._models_of(provider)
            except Exception as exc:  # network, login or demo: a command must not kill the chat
                problem = copy.model_list_failed(provider.name, copy.error_text(exc))
                continue
            picked = _named(models, name, lambda m: (m.slug, m.display_name))
            if picked is not None:
                warning = await self._choice_warning(provider, picked.slug)
                reply = self._switch(provider, picked, ask_effort=ask_effort, save=save)
                if warning:
                    reply = replace(reply, text=f"{reply.text}\n{warning}")
                return reply
        return CommandReply(problem or copy.not_found(copy.KIND_MODEL, value, "/model"))

    async def _choice_warning(self, provider: Provider, slug: str) -> str:
        """One line for an explicit choice the advisor would not make: the provider refused for
        a used-up allowance, or the plan windows say a task would not fit."""
        label = f"{provider.name}/{slug}"
        refused = self._limited().get(provider.name)
        if refused is not None:
            return copy.select_limit_warning(label, refused)
        with contextlib.suppress(Exception):  # windows unknown: no warning, the choice stands
            await self._limits_of(provider)
            verdict = self.roles.verdict(Target(provider.name, slug))
            if verdict.reasons:
                return copy.select_gate_warning(label, verdict)
        return ""

    def _switch(
        self, provider: Provider, picked: ModelInfo, *, ask_effort: bool, save: bool = True
    ) -> CommandReply:
        if provider.name != self.provider.name:
            try:
                # Build first: without a key the current provider must stay intact.
                self._retire(self._make_llm(provider, picked.slug, None))
            except LLMError as exc:
                return CommandReply(copy.provider_unavailable(provider.name, copy.error_text(exc)))
        # The effort is kept if the new model has it; otherwise back to the model's default.
        effort = self.effort if self.effort in {e.name for e in picked.efforts} else None
        if (provider.name, picked.slug, effort) != (self.provider.name, self.model, self.effort):
            self.provider, self.model, self.effort = provider, picked.slug, effort
            self._rebuild()
        self.roles.clear_fallback()  # an explicit model choice ends automatic fallback
        self.model_chosen = True
        self.handover_choice = None  # an explicit model choice can be saved again
        if save:
            self._save()
        text = copy.model_set(self.label)
        if ask_effort and picked.efforts:
            return CommandReply(text, picker=self._effort_picker(picked))
        return CommandReply(text)

    async def _current_info(self) -> ModelInfo | str:
        try:
            models = await self._models_of(self.provider)
        except Exception as exc:
            return copy.model_list_failed(self.provider.name, copy.error_text(exc))
        info = next((m for m in models if m.slug == self.model), None)
        if info is None or not info.efforts:
            return copy.effort_unknown(self.model)
        return info

    def _effort_picker(self, info: ModelInfo) -> Picker:
        choices = [
            Choice(
                "default",
                copy.EFFORT_DEFAULT_LABEL,
                copy.effort_default_detail(info.default_effort),
                current=self.effort is None,
            )
        ]
        choices += [
            Choice(
                e.name,
                e.name,
                e.description
                + (f" · {copy.EFFORT_RECOMMENDED}" if e.name == info.default_effort else ""),
                current=e.name == self.effort,
            )
            for e in info.efforts
        ]
        return Picker("effort", copy.PICK_EFFORT, tuple(choices))

    async def _effort(self, argument: str) -> CommandReply:
        if argument.casefold() in DEFAULT_EFFORT_WORDS:
            if self.effort is not None:
                self.effort = None
                self._rebuild()
            self.effort_chosen = True
            self.handover_choice = None
            self._save()
            return CommandReply(copy.effort_set(None))
        info = await self._current_info()
        if isinstance(info, str):
            return CommandReply(info)
        if not argument:
            return CommandReply(picker=self._effort_picker(info))
        picked = _named(info.efforts, argument, lambda e: (e.name,))
        if picked is None:
            return CommandReply(copy.not_found(copy.KIND_EFFORT, argument, "/effort"))
        if picked.name != self.effort:
            self.effort = picked.name
            self._rebuild()
        self.effort_chosen = True
        self.handover_choice = None
        self._save()
        return CommandReply(copy.effort_set(picked.name))

    # ------------------------------------------------------------ connections

    def _connect_picker(self) -> Picker:
        choices: list[Choice] = []
        for provider in PROVIDERS.values():
            ready, detail = readiness(provider)
            if provider.local:
                status = detail
            elif provider.api_key_env:
                source = key_source(provider.api_key_env)
                status = {
                    "env": copy.connect_env_status(provider.api_key_env),
                    "file": copy.CONNECT_LOGGED_IN,
                    None: copy.CONNECT_LOGGED_OUT_KEY,
                }[source]
            else:
                status = copy.CONNECT_LOGGED_IN if ready else copy.CONNECT_LOGGED_OUT_LOGIN
            choices.append(
                Choice(
                    provider.name,
                    provider.name,
                    f"{provider.label} · {status}",
                    current=provider.name == self.provider.name,
                )
            )
        return Picker("connect", copy.PICK_CONNECT, tuple(choices))

    async def _connect(self, argument: str) -> CommandReply:
        if not argument:
            return CommandReply(picker=self._connect_picker())
        provider = PROVIDERS.get(argument.casefold())
        if provider is None:
            return CommandReply(copy.not_found(copy.KIND_PROVIDER, argument, "/connect"))
        if provider.local:
            self._forget_models(provider)
            try:
                await self._models_of(provider)
            except Exception:
                return CommandReply(copy.connect_local_down(provider.name, readiness(provider)[1]))
            return CommandReply(
                copy.connect_local_running(provider.name),
                picker=await self._model_picker(only=provider),
            )
        if provider.api == "chatgpt":
            if self._login is None:
                return CommandReply(copy.LOGIN_UNAVAILABLE)
            return CommandReply(copy.LOGIN_OPENING, login=True)
        return CommandReply(
            key=KeyRequest(
                provider.name, copy.key_prompt(provider.label, provider.api_key_env or "")
            )
        )

    async def save_key(self, provider_name: str, key: str) -> CommandReply:
        """Saves the entered key and opens that provider's models for choosing."""
        provider = PROVIDERS[provider_name]
        key = key.strip()
        env_name = provider.api_key_env
        if not key or env_name is None:
            return CommandReply(copy.KEY_EMPTY)
        if any(ch.isspace() for ch in key):
            # The clipboard may hold other text instead of the key (e.g. copied terminal output).
            return CommandReply(copy.key_has_space(provider.name))
        previous = load_keys().get(env_name)
        try:
            save_key(env_name, key)
        except CredentialsError:  # a broken auth.json is never overwritten
            return CommandReply(copy.AUTH_FILE_BROKEN)
        self._forget_models(provider)
        if key_source(env_name) == "env":
            return CommandReply(
                copy.key_env_wins(env_name), picker=await self._model_picker(only=provider)
            )
        # The model list is requested with the key: if the provider rejects it, nothing is kept.
        try:
            await self._models_of(provider)
        except LLMError as exc:
            if exc.rejects_key:
                if previous is None:
                    remove_key(env_name)
                else:
                    save_key(env_name, previous)
                self._forget_models(provider)
                return CommandReply(copy.key_rejected(provider.name, short(str(exc), 120)))
        except Exception:
            pass  # a network problem is not the key's fault: the key stays, the list shows it
        return CommandReply(
            copy.key_saved(provider.name), picker=await self._model_picker(only=provider)
        )

    async def login(self, on_url: Callable[[str], None]) -> CommandReply:
        """ChatGPT browser login; on success the ChatGPT models open for choosing."""
        if self._login is None:
            return CommandReply(copy.LOGIN_UNAVAILABLE)
        try:
            email = await self._login(on_url)
        except Exception as exc:  # timeout, cancel, network: the chat goes on
            return CommandReply(copy.login_failed(copy.error_text(exc)))
        chatgpt = PROVIDERS["chatgpt"]
        self._forget_models(chatgpt)
        return CommandReply(copy.login_done(email), picker=await self._model_picker(only=chatgpt))

    def _disconnect(self, argument: str) -> CommandReply:
        provider = PROVIDERS.get(argument.casefold()) if argument else None
        if provider is None:
            return CommandReply(copy.DISCONNECT_USAGE)
        self._forget_models(provider)
        if provider.api == "chatgpt":
            if not CHATGPT_CREDENTIALS.exists():
                return CommandReply(copy.DISCONNECT_CHATGPT_NONE)
            CHATGPT_CREDENTIALS.unlink()
            return CommandReply(copy.DISCONNECT_CHATGPT_DONE)
        if provider.api_key_env is None:
            return CommandReply(copy.disconnect_local(provider.name))
        try:
            removed = remove_key(provider.api_key_env)
        except CredentialsError:
            return CommandReply(copy.AUTH_FILE_BROKEN)
        text = copy.DISCONNECT_KEY_DONE if removed else copy.DISCONNECT_KEY_NONE
        if os.environ.get(provider.api_key_env):
            text += copy.disconnect_env_still_set(provider.api_key_env)
        return CommandReply(text)

    # ------------------------------------------------------------------ layers

    def _is_default_anatomy(self, anatomy: Anatomy) -> bool:
        """Same layers and tools as the product default, whatever the name spelling."""
        return is_product_default(anatomy)

    def _anatomy_label(self) -> str:
        return (
            copy.ANATOMY_DEFAULT_LABEL
            if self._is_default_anatomy(self.anatomy)
            else self.anatomy.name
        )

    def _anatomy(self, argument: str) -> CommandReply:
        base = self.anatomy.name.split("+")[0].split("-")[0]
        layers_on = [layer for layer in LAYERS if getattr(self.anatomy, layer)]
        # A pack change carries over the layers the user changed; the pack's own defaults
        # (e.g. persistent_cwd of bash) come from the new pack.
        default = PRESETS.get(base, self.anatomy)
        changed = {
            layer for layer in LAYERS if getattr(self.anatomy, layer) != getattr(default, layer)
        }

        def carried(preset: Anatomy) -> set[str]:
            return {layer for layer in LAYERS if getattr(preset, layer) != (layer in changed)}

        if not argument:
            is_default = self._is_default_anatomy(self.anatomy)
            default = get_preset(DEFAULT_PRESET)
            daily_on = [
                copy.label_of(copy.LAYER_TITLES, layer)
                for layer in DAILY_LAYERS
                if getattr(default, layer) and layer not in ("output_limit", "persistent_cwd")
            ]
            recommended = Choice(
                DEFAULT_PRESET,
                copy.ANATOMY_RECOMMENDED,
                "bash + " + ", ".join(daily_on),
                group=copy.GROUP_RECOMMENDED,
                current=is_default,
            )

            def toggle(layer: str, group: str) -> Choice:
                return Choice(
                    compose(base, set(layers_on) ^ {layer}),
                    copy.label_of(copy.LAYER_TITLES, layer),
                    copy.label_of(copy.LAYER_DETAILS, layer),
                    group=group,
                    current=layer in layers_on,
                )

            open_layers = tuple(
                toggle(layer, copy.GROUP_OPEN_LAYERS) for layer in LAYERS if layer in layers_on
            )
            daily = tuple(
                toggle(layer, copy.GROUP_DAILY_LAYERS)
                for layer in DAILY_LAYERS
                if layer not in layers_on
            )
            presets = tuple(
                Choice(
                    compose(a.name, carried(a)),
                    a.name,
                    copy.PRESET_DETAILS.get(a.name, copy.PRESET_DETAIL_FALLBACK),
                    group=copy.GROUP_EXPERIMENT,
                    current=a.name == base and not is_default,
                )
                for a in PRESETS.values()
            )
            experiment = tuple(
                toggle(layer, copy.GROUP_EXPERIMENT)
                for layer in LAYERS
                if layer not in DAILY_LAYERS and layer not in layers_on
            )
            title = copy.PICK_ANATOMY
            if self.anatomy.name in PRESETS and not is_default:
                title += f" · {copy.ANATOMY_EXPERIMENT_OPEN}"
            return CommandReply(
                picker=Picker(
                    "anatomy", title, (recommended, *open_layers, *daily, *presets, *experiment)
                ),
                layers=build_menu(self.anatomy),
            )
        if argument[0] in "+-":
            # `+layer` / `-layer` edits the current anatomy, like `--anatomy bash+loop_guard`.
            wanted = set(self.anatomy_layers())
            for change in re.split(r"(?=[+-])", argument.casefold().replace(" ", "")):
                if not change:
                    continue
                if len(change) < 2:
                    return CommandReply(copy.ANATOMY_LAYER_USAGE)
                if change[1:] not in LAYERS:
                    return CommandReply(copy.not_found(copy.KIND_LAYER, change[1:], "/anatomy"))
                (wanted.add if change[0] == "+" else wanted.discard)(change[1:])
            argument = compose(base, wanted)
        try:
            picked = get_preset(argument.casefold())
        except ValueError:
            return CommandReply(copy.not_found(copy.KIND_ANATOMY, argument, "/anatomy"))
        if picked.name != self.anatomy.name:
            if self.children_running:
                return CommandReply(copy.CREW_PARTS_RUNNING, failed=True)
            self._use_anatomy(picked)
        self._save()
        return CommandReply(copy.anatomy_set(self._anatomy_label(), len(self._tool_names())))

    def _use_anatomy(self, picked: Anatomy) -> None:
        """Switches the running chat to other layers; saving is the caller's job."""
        tools = self._build_tools(picked)  # first: a failure leaves the chat as it was
        self.anatomy, self.anatomy_chosen, self.tools = picked, True, tools
        # The tool list changed: session grants do not carry over; `--allow` is re-applied.
        self.permissions = self._new_permissions()
        self._rebuild()

    @property
    def children_running(self) -> bool:
        """A sub-agent works right now: it may write files, and new tools would lose it."""
        return self.tools.subagents is not None and bool(self.tools.subagents.running)

    async def stop_children(self) -> int:
        """Stops every running sub-agent of this chat; returns how many there were."""
        table = self.tools.subagents
        return await asyncio.to_thread(table.stop_running) if table is not None else 0

    def adopt_crew(self, source: "ChatSession", *, main: bool, off: bool = False) -> None:
        """Takes over the crew another chat of this window just saved: the role map, the layers
        it needs and, with `main`, the leader; `off`: it was turned off there. Nothing is
        written to the settings here."""
        if source is self:
            return
        self.roles.config = source.roles.config
        chosen = self.anatomy_chosen
        if source.anatomy.model_roles and source.anatomy.subagents and not self.children_running:
            self._open_layers(ADVISE_LAYERS)
        elif off and not self.children_running:
            self.close_crew_layers()
        self.anatomy_chosen = chosen
        leader = (source.provider, source.model, source.effort)
        if main and leader != (self.provider, self.model, self.effort):
            self.provider, self.model, self.effort = leader
            self.model_chosen = source.model_chosen
            self.roles.clear_fallback()
            self._rebuild()

    def adopt_layers(self, source: "ChatSession") -> None:
        """Takes over the layers another chat of this window just saved; writes no settings."""
        if source is self or source.anatomy == self.anatomy or self.children_running:
            return
        chosen = self.anatomy_chosen
        self._use_anatomy(source.anatomy)
        self.anatomy_chosen = chosen

    def _open_layers(self, wanted: tuple[str, ...]) -> list[str]:
        """Opens the layers that are closed, keeping the others; returns the ones it opened."""
        closed = [layer for layer in wanted if not getattr(self.anatomy, layer)]
        if closed:
            base = build_menu(self.anatomy).base
            self._use_anatomy(get_preset(compose(base, {*self.anatomy_layers(), *closed})))
        return closed

    def apply_layers(self, on: frozenset[str], pack: str | None = None) -> CommandReply:
        """The layer menu closed with this set open: switch to it and say what changed. `pack`
        puts the layers on another tool pack."""
        menu = build_menu(self.anatomy)
        added, removed, resets = layer_changes(menu.on, on)
        base = pack or menu.base
        if not added and not removed and base == menu.base:
            return CommandReply()
        wanted = set(on) | (set(self.anatomy_layers()) - layer_names())
        reply = self._anatomy(compose(base, wanted))
        if reply.failed or base != menu.base:
            return reply
        return CommandReply(copy.layers_applied(added, removed, resets))

    def anatomy_layers(self) -> list[str]:
        """Names of every open layer, hidden old names included."""
        return [layer for layer in LAYERS if getattr(self.anatomy, layer)]

    def _permissions(self, argument: str) -> CommandReply:
        """Session-only: bypass is never persisted by a command."""
        if not argument:
            choices = tuple(
                Choice(
                    mode.value,
                    copy.label_of(copy.PERM_LABELS, mode.value),
                    copy.label_of(copy.PERM_DETAILS, mode.value),
                    current=mode is self.permission_mode,
                )
                for mode in PermissionMode
            )
            return CommandReply(picker=Picker("permissions", copy.PICK_PERMISSIONS, choices))
        typed = argument.casefold()
        names = {m.value.casefold(): m for m in PermissionMode}
        names |= {label.casefold(): PermissionMode(v) for v, label in copy.PERM_LABELS.items()}
        names[copy.PERM_BYPASS_ALIAS] = PermissionMode.BYPASS
        wanted = names.get(typed)
        if wanted is None:
            return CommandReply(copy.not_found(copy.KIND_PERMISSION, argument, "/permissions"))
        self.permission_mode = wanted
        self.permissions.mode = wanted  # the agent holds this same manager
        return CommandReply(copy.permission_set(copy.label_of(copy.PERM_LABELS, wanted.value)))

    def cycle_permissions(self) -> PermissionMode:
        """Shift+Tab: next permission mode (default <-> bypass), for this session only."""
        modes = list(PermissionMode)
        wanted = modes[(modes.index(self.permission_mode) + 1) % len(modes)]
        self.permission_mode = wanted
        self.permissions.mode = wanted  # the agent holds this same manager
        return wanted

    def _theme(self, argument: str) -> CommandReply:
        themes = available()
        if not argument:
            choices = tuple(
                Choice(name, copy.label_of(copy.THEME_LABELS, name), current=name == self.theme)
                for name in themes
            )
            home = str(Path.home())
            where = str(THEME_FILE)
            where = "~" + where[len(home) :] if where.startswith(home) else where
            return CommandReply(picker=Picker("theme", copy.pick_theme(where), choices))
        by_label = {label.casefold(): name for name, label in copy.THEME_LABELS.items()}
        typed = argument.strip().replace(" ", "-")
        name = theme_name(typed) or ""
        if name not in themes:
            name = by_label.get(argument.strip().casefold(), "")
        if name not in themes:
            return CommandReply(copy.not_found(copy.KIND_THEME, argument, "/theme"))
        self.theme = name
        self._save()
        return CommandReply(copy.theme_set(copy.label_of(copy.THEME_LABELS, name)), theme=name)

    def _panel(self, argument: str) -> CommandReply:
        if not argument:
            choices = tuple(
                Choice(
                    name,
                    copy.label_of(copy.PANEL_LABELS, name),
                    detail,
                    current=name == self.panel,
                )
                for name, detail in PANEL_MODES.items()
            )
            return CommandReply(picker=Picker("panel", copy.PICK_PANEL, choices))
        name = view_name(argument, PANEL_MODES, "")
        if not name:
            return CommandReply(copy.not_found(copy.KIND_PANEL, argument, "/panel"))
        self.panel = name
        self._save()
        return CommandReply(copy.panel_set(copy.label_of(copy.PANEL_LABELS, name)), display=True)

    def cycle_panel(self) -> str:
        """Next panel view (Ctrl+B in full screen); the choice is saved."""
        names = list(PANEL_MODES)
        self.panel = names[(names.index(self.panel) + 1) % len(names)]
        self._save()
        return self.panel

    def _thinking(self, argument: str) -> CommandReply:
        if not argument:
            choices = tuple(
                Choice(
                    name,
                    copy.label_of(copy.THINKING_LABELS, name),
                    detail,
                    current=name == self.thinking,
                )
                for name, detail in THINKING_MODES.items()
            )
            return CommandReply(picker=Picker("thinking", copy.PICK_THINKING, choices))
        name = view_name(argument, THINKING_MODES, "")
        if not name:
            return CommandReply(copy.not_found(copy.KIND_THINKING, argument, "/thinking"))
        self.thinking = name
        self._save()
        return CommandReply(
            copy.thinking_set(copy.label_of(copy.THINKING_LABELS, name)), display=True
        )

    def _style(self, argument: str) -> CommandReply:
        if not argument:
            choices = tuple(
                Choice(name, STYLE_LABELS[name], detail, current=name == self.style)
                for name, detail in STYLE_MODES.items()
            )
            return CommandReply(picker=Picker("style", copy.PICK_STYLE, choices))
        wanted = argument.strip().casefold()
        names = {n: n for n in STYLE_MODES} | {v.casefold(): k for k, v in STYLE_LABELS.items()}
        name = names.get(wanted, "")
        if not name:
            return CommandReply(copy.not_found(copy.KIND_STYLE, argument, "/style"))
        if name != self.style:
            self.style = name
            self._rebuild()  # the instructions changed; the history stays
        self._save()
        return CommandReply(copy.style_set(STYLE_LABELS[name]))

    def cycle_theme(self) -> str:
        """Next theme (full-screen shortcut); the choice is saved."""
        names = list(available())
        self.theme = (
            names[(names.index(self.theme) + 1) % len(names)] if self.theme in names else names[0]
        )
        self._save()
        return self.theme

    def _watch_panel(self, argument: str = "") -> str:
        """The live panel watches this project's logs; the newest one (this chat) opens itself.

        `/watch <no>`: that entry of the session list opens in the panel (to look at history).
        """
        log: Path | None = None
        if argument:
            sessions = self._recent_sessions()
            if not argument.isdigit() or not 1 <= int(argument) <= len(sessions):
                return copy.not_found(copy.KIND_SESSION, argument, "/sessions")
            log = sessions[int(argument) - 1].path
        if self._watch is None:
            self._watch = WatchServer(self.sessions_dir)
        try:
            url = self._watch.start()
        except OSError as exc:
            return copy.watch_failed(copy.error_text(exc))
        if log is not None:
            url = self._watch.url_for(log)
        if self._open_url is not None:
            self._open_url(url)
        return copy.watch_open(url)

    # ----------------------------------------------------------------- more commands

    def _events(self) -> list[Event]:
        try:
            return read_session(self.log.path) if self.log.path.exists() else []
        except (OSError, ValueError):
            return []

    def _copy(self) -> CommandReply:
        answers = [e.text for e in self._events() if isinstance(e, ModelReplied) and e.text.strip()]
        if not answers:
            return CommandReply(copy.COPY_NONE)
        return CommandReply(copy.copy_done(len(answers[-1])), clipboard=answers[-1])

    def _export(self, argument: str) -> CommandReply:
        """`/export` this session, `/export <no>` a listed one, `/export <file>` writes there."""
        source = self.log.path
        if argument.isdigit():
            sessions = self._recent_sessions()
            if not 1 <= int(argument) <= len(sessions):
                return CommandReply(copy.not_found(copy.KIND_SESSION, argument, "/sessions"))
            source, argument = sessions[int(argument) - 1].path, ""
        try:
            events = read_session(source) if source.exists() else []
        except (OSError, ValueError) as exc:
            return CommandReply(f"{copy.USAGE_UNREADABLE} · {copy.error_text(exc)}")
        if not any(isinstance(e, TaskStarted) for e in events):
            return CommandReply(copy.EXPORT_NONE)
        markdown = transcript_markdown(events)
        if argument:
            target = Path(argument).expanduser()
            if not target.is_absolute():
                target = self.root / target
            try:
                same_as_log = target.resolve() == source.resolve()
            except OSError:
                same_as_log = False
            if same_as_log:
                return CommandReply(copy.export_same_as_log())
            if target.is_symlink() or target.exists():
                return CommandReply(copy.export_target_exists(target))
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                written = _write_new_file(target, markdown)
            except OSError as exc:
                return CommandReply(copy.write_failed(copy.error_text(exc)))
            if not written:
                return CommandReply(copy.export_target_exists(target))
            return CommandReply(copy.export_done(target))
        base = source.with_suffix(".md")
        index = 1
        while True:
            target = base if index == 1 else source.with_name(f"{source.stem}-{index}.md")
            index += 1
            try:
                same_as_log = target.resolve() == source.resolve()
            except OSError:
                same_as_log = False
            if same_as_log or target.is_symlink() or target.exists():
                continue
            try:
                written = _write_new_file(target, markdown)
            except OSError as exc:
                return CommandReply(copy.write_failed(copy.error_text(exc)))
            if not written:
                continue
            return CommandReply(copy.export_done(target))

    def _memory(self) -> CommandReply:
        base = self.anatomy.name.split("+")[0].split("-")[0]
        layers_on = {layer for layer in LAYERS if getattr(self.anatomy, layer)}
        turning_on = "memory" not in layers_on
        reply = self._anatomy(compose(base, layers_on ^ {"memory"}))
        if reply.failed:
            return reply
        if not turning_on:
            return replace(reply, text=copy.MEMORY_OFF)
        problems: list[str] = []
        if ctx_command() is None:
            problems.append(copy.MEMORY_NO_CTX)
        if not (self.root / "context.yaml").is_file():
            problems.append(copy.MEMORY_NO_CONFIG)
        return replace(reply, text=copy.memory_on(problems))

    async def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Runs git in a worker thread (a slow repo must not freeze the UI).

        `core.quotepath=off`: non-ASCII and spaced file names come back unquoted, as they are."""
        return await asyncio.to_thread(
            subprocess.run,
            [
                git_program(),
                *safe_git_args(self.root),
                "-c",
                "core.quotepath=off",
                "-C",
                str(self.root),
                *args,
            ],
            env=git_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )

    # ------------------------------------------------------------------ crew

    async def advice(self) -> Advice:
        """What `/model advise` would say now."""
        return await self._advice()

    def served(self, provider: str) -> tuple[str, ...]:
        """Model ids of a provider's list, if it was loaded (no network)."""
        return tuple(m.slug for m in self._models.get(provider, ()))

    def assign_role(self, role: str, model: str) -> CommandReply:
        """Sets one role's model (`provider/model`), opening the layers it needs to run."""
        if self.children_running:
            return CommandReply(copy.CREW_PARTS_RUNNING, failed=True)
        if role == "researcher" and not researcher_has_web(self.anatomy):
            return CommandReply(copy.CREW_NO_WEB, failed=True)
        opened, problem = self._write_roles({role: model}, None)
        if problem:
            return CommandReply(problem, failed=True)
        self.log.write(
            HarnessIntervened(
                step=0,
                layer="model_roles",
                action="assign",
                summary=f"{role} → {model}",
                data={"role": role, "model": model},
                timestamp=datetime.now(UTC),
            )
        )
        return CommandReply(self._with_opened(copy.crew_assigned(role, model), opened))

    def _forget_parts(self) -> int:
        """The conversation is left: its parts have nobody to work for and are stopped. Returns
        how many were still running."""
        if self.tools.parts is not None:
            self.tools.parts.forget()
        table = self.tools.subagents
        if table is None:
            return 0
        table.forget()
        running = len(table.running)
        if running:  # may take seconds: not on the caller's loop
            threading.Thread(target=table.stop_running, daemon=True).start()
        return running

    def flush_parts(self) -> list[SubagentPart]:
        """Sub-agent progress that arrived while no turn was running: logged and returned."""
        feed = self.tools.parts
        if feed is None:
            return []
        events = [part_event(0, update) for update in feed.drain()]
        for event in events:
            self.log.write(event)
        return events

    @property
    def parts_busy(self) -> bool:
        return self.tools.parts is not None and self.tools.parts.busy

    async def _compact(
        self, focus: str = "", on_progress: Callable[[str], None] | None = None
    ) -> str:
        """Summarizing compaction (`compaction` layer); without it, only prunes old results."""
        if not self.anatomy.compaction:
            return self._prune_context()
        if self.agent.running:
            return copy.COMPACT_BUSY
        if not any(isinstance(m, UserMessage) for m in self.agent.history):
            return copy.COMPACT_NO_CHAT
        if on_progress is not None:
            on_progress(copy.COMPACT_PROGRESS)
        outcome = await self.agent.compact(focus)
        if self.anatomy.model_roles:
            for decision in self.roles.take_events():  # the role's decision comes first
                self.log.write(decision)
        self.log.write(outcome)  # shown in the log; a resumed session continues from the summary
        if isinstance(outcome, ContextCompacted):
            return f"{compaction_summary(outcome)}\n\n{copy.COMPACT_CACHE_NOTE}"
        return outcome.summary

    def _prune_context(self) -> str:
        """Manual compaction without the layer: does what the pruning layer does, once, now."""
        history = self.agent.history
        before = estimate_tokens(history)
        pruned, results, chars = prune(history, PRUNE_KEEP_STEPS)
        if not results:
            return copy.COMPACT_NONE
        history[:] = pruned
        after = estimate_tokens(pruned)
        summary = copy.compact_log(results, chars, before, after)
        # Logged, so it shows in the review. A resumed session still opens with the full history.
        self.log.write(
            HarnessIntervened(step=0, layer="context_prune", action="prune", summary=summary)
        )
        return copy.compact_done(results, before, after)

    async def _undo(self) -> str:
        """Undoes the last task that changed files and tells the model on the next message."""
        if self.checkpoints is None:
            return copy.UNDO_CHAT_ONLY
        if self.checkpoints.broken is not None:
            return copy.undo_disabled(self.checkpoints.broken)
        if self.children_running:
            return copy.UNDO_PARTS_RUNNING
        try:
            restored = await asyncio.to_thread(self.checkpoints.undo)
        except CheckpointUnavailable as exc:
            return copy.undo_failed(copy.error_text(exc))
        linked = self.checkpoints.uncovered
        extra = [copy.undo_uncovered(linked)] if linked else []
        if restored is None:
            return "\n\n".join([copy.UNDO_NONE, *extra])
        skipped = [(s.path, s.reason) for s in restored.skipped]
        if restored.dropped:
            extra.insert(0, copy.undo_dropped(skipped))
        elif skipped:
            extra.insert(0, copy.undo_skipped(skipped))
        files = [*restored.rewritten, *restored.removed]
        if not files:
            return "\n\n".join(extra)
        shown = ", ".join(f"`{p}`" for p in files[:20]) + (
            f" … (+{len(files) - 20})" if len(files) > 20 else ""
        )
        left = copy.not_restored_note([path for path, _ in skipped]) if skipped else ""
        self.agent.notes.append(copy.undo_note(restored.label, shown) + left)
        # At most this many more; tasks that touched no file are skipped.
        remaining = 0 if skipped else len(self.checkpoints)
        return "\n\n".join([copy.undo_done(files, remaining), *extra])

    async def _deps(self, argument: str, on_progress: Callable[[str], None] | None = None) -> str:
        words = argument.split()
        flags = {w.lower() for w in words} & {"refresh", "offline", "all"}
        names = [w for w in words if w.lower() not in {"refresh", "offline", "all"}]
        if on_progress is not None:
            on_progress(copy.DEPS_SCANNING)
        found = await asyncio.to_thread(scan_dependencies, self.root)
        linked = f"\n\n{copy.deps_linked(found.linked)}" if found.linked else ""
        if not found.dependencies:
            return copy.deps_none(found.unparsed) + linked
        reports, error = await check_dependencies(
            found,
            refresh="refresh" in flags,
            offline="offline" in flags,
            on_progress=on_progress,
        )
        if names:
            return deps_detail(reports, names[0]) + linked
        view = deps_table if "all" in flags else deps_summary
        return view(reports, found.unparsed, found.errors, error) + linked

    async def deps_notice(self) -> str | None:
        """Startup status line: from the cache only (no network); None when nothing needs care."""
        found = await asyncio.to_thread(scan_dependencies, self.root)
        if not found.dependencies:
            return None
        reports, _ = await check_dependencies(found, offline=True)
        return deps_notice(reports)

    async def _diff(self) -> str:
        try:
            stat = await self._git("diff", "--no-ext-diff", "--no-textconv", "--stat", "HEAD")
            if stat.returncode != 0:
                return copy.DIFF_NO_REPO
            body = (await self._git("diff", "--no-ext-diff", "--no-textconv", "HEAD")).stdout
            listing = await self._git("ls-files", "-z", "--others", "--exclude-standard")
            untracked = [p for p in listing.stdout.split("\0") if p]
        except (OSError, subprocess.TimeoutExpired) as exc:
            return copy.diff_failed(copy.error_text(exc))
        if not stat.stdout.strip() and not untracked:
            return copy.DIFF_CLEAN
        parts: list[str] = []
        if stat.stdout.strip():
            parts.append(f"```\n{stat.stdout.rstrip()}\n```")
        if untracked:
            parts.append(copy.DIFF_NEW_FILES + ", ".join(f"`{p}`" for p in untracked[:30]))
        if body.strip():
            limit = 20_000
            shown = body if len(body) <= limit else body[:limit] + copy.DIFF_CUT
            parts.append(f"```diff\n{shown.rstrip()}\n```")
        return "\n\n".join(parts)

    def close(self, *, own_only: bool = False) -> None:
        """On front-end exit: the live panel server stops, running commands and jobs are killed.

        `own_only`: only this chat's commands and jobs (a front end with several chats in one
        process closes one of them); the default kills those of every chat in the process."""
        if self._watch is not None:
            self._watch.close()
        if own_only:
            self.tools.shutdown()
        else:
            shutdown_all()

    async def aclose(self, *, own_only: bool = False) -> None:
        """`close` plus the model client: the active one and any replaced one still closing."""
        self.close(own_only=own_only)
        self.flush_parts()  # how the parts stopped here ended
        self.log.release()
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)
        await close_client(self.agent.llm)
        await self.roles.aclose()

    # ---------------------------------------------------------------- sessions

    def _recent_sessions(self) -> list[SessionSummary]:
        if not self.sessions_dir.is_dir():
            return []
        return list_sessions(self.sessions_dir, keep_failed=True)[:SESSION_LIMIT]

    def _sessions_picker(
        self, kind: PickerKind, title: str, only: list[int] | None = None
    ) -> Picker | None:
        """Sessions in day groups; row = first task (searchable), detail = time, tasks, model."""
        sessions = self._recent_sessions()
        if not sessions:
            return None
        today = datetime.now().date()
        groups = copy.SESSION_GROUPS
        choices: list[Choice] = []
        for i, s in enumerate(sessions, start=1):
            if only is not None and i not in only:
                continue
            days = (today - s.updated.date()).days
            group = (
                groups["today"]
                if days == 0
                else groups["yesterday"]
                if days == 1
                else groups["week"]
                if days < 7
                else groups["older"]
            )
            # The group names the day: for today/yesterday the time is enough.
            when = f"{s.updated:%H:%M}" if days < 2 else f"{s.updated:%d.%m %H:%M}"
            last = (
                short(s.last_task.replace("\n", " "), 30)
                if s.turns > 1 and s.last_task != s.first_task
                else None
            )
            model = s.model if s.model and s.model != self.model else None
            choices.append(
                Choice(
                    str(i),
                    short(s.first_task.replace("\n", " "), 55),
                    copy.session_detail(when, s.turns, model, last, s.failed),
                    group=group,
                    current=s.path == self.log.path,
                )
            )
        return Picker(kind, title, tuple(choices))

    def _sessions(self, argument: str) -> CommandReply:
        """Session browser: choosing a session asks what to do with it."""
        if argument:  # "/sessions 3": that session's actions
            sessions = self._recent_sessions()
            if not argument.isdigit() or not 1 <= int(argument) <= len(sessions):
                return CommandReply(copy.not_found(copy.KIND_SESSION, argument, "/sessions"))
            s = sessions[int(argument) - 1]
            title = f"{short(s.first_task.replace(chr(10), ' '), 60)} · {s.updated:%d.%m %H:%M}"
            actions = (
                Choice(f"resume {argument}", copy.SESSION_ACTION_RESUME),
                Choice(f"watch {argument}", copy.SESSION_ACTION_WATCH),
                Choice(
                    f"export {argument}",
                    copy.SESSION_ACTION_EXPORT,
                    s.path.with_suffix(".md").name,
                ),
            )
            return CommandReply(picker=Picker("session", title, actions))
        picker = self._sessions_picker("sessions", copy.PICK_SESSIONS)
        if picker is None:
            return CommandReply(copy.SESSION_NONE)
        return CommandReply(picker=picker)

    def resume_latest(self) -> CommandReply:
        """`harness -c`: continue this project's latest session."""
        if not self._recent_sessions():
            return CommandReply(copy.RESUME_NONE)
        return self._resume("1")

    def resume_session(self, session_id: str) -> CommandReply | None:
        """`-p --session`: the session id is the log file name (no suffix); None when missing."""
        path = self.log_of(session_id)
        return self._resume_path(path) if path.is_file() else None

    def log_of(self, session_id: str) -> Path:
        """The log file of a session id; the folder itself for an id that is not a plain name."""
        plain = bool(session_id) and Path(session_id).name == session_id and ":" not in session_id
        return self.sessions_dir / (f"{session_id}.jsonl" if plain else "")

    def _resume(self, argument: str) -> CommandReply:
        sessions = self._recent_sessions()
        if not argument or not argument.isdigit():
            only = None
            if argument:  # "/resume discount": sessions whose tasks contain the words
                words = argument.casefold().split()
                only = [
                    i
                    for i, s in enumerate(sessions, start=1)
                    if all(w in f"{s.first_task} {s.last_task}".casefold() for w in words)
                ]
                if len(only) == 1:
                    return self._resume(str(only[0]))
                if not only:
                    return CommandReply(copy.not_found(copy.KIND_SESSION, argument, "/resume"))
            picker = self._sessions_picker("resume", copy.PICK_RESUME, only)
            if picker is None:
                return CommandReply(copy.SESSION_NONE)
            return CommandReply(picker=picker)
        if not 1 <= int(argument) <= len(sessions):
            return CommandReply(copy.not_found(copy.KIND_SESSION, argument, "/resume"))
        return self._resume_path(sessions[int(argument) - 1].path)

    def _resume_path(self, path: Path) -> CommandReply:
        try:
            events = read_session(path)
        except (OSError, ValueError) as exc:
            return CommandReply(copy.resume_unreadable(copy.error_text(exc)))

        previous = self.log
        current = previous if previous.path == path else None  # the open log: no rival
        if current is None:
            self._forget_parts()
        if current is None:
            previous.release()
        self.log = current or SessionLogger(path)
        forked = not self.log.lock()
        if forked:  # another window writes this log: continue on a copy
            try:
                self.log = SessionLogger(fork_session(path))
            except OSError as exc:
                self.log = previous
                previous.lock()
                return CommandReply(copy.resume_unreadable(copy.error_text(exc)))
            self.log.lock()
        self.permissions = self._new_permissions()
        self.checkpoints = self._new_checkpoints()
        if self.checkpoints is not None:  # the timeline of the earlier run comes back
            ran = any(isinstance(event, TaskStarted) for event in events)
            self.checkpoints.load(expected=ran)
        self.agent = self._build_agent(history_from_events(events))
        self.roles.clear_fallback()  # /resume starts another session without an active fallback cap
        transcript: list[tuple[str, str]] = []
        anatomies: set[str] = set()
        for event in events:
            if isinstance(event, TaskStarted):
                transcript.append((copy.ROLE_USER, event.request or event.task))
                if event.anatomy is not None:
                    anatomies.add(event.anatomy.name)
            elif isinstance(event, ModelReplied) and not event.tool_calls and event.text:
                transcript.append((copy.ROLE_AGENT, event.text))
        first = short(transcript[0][1].replace("\n", " "), 50) if transcript else ""
        text = copy.resumed(first, self.label)
        if anatomies - {self.anatomy.name}:
            text += copy.anatomy_mismatch(sorted(anatomies), self.anatomy.name)
        if forked:
            text += copy.RESUME_FORKED
        return CommandReply(text, reset=True, transcript=tuple(transcript))


def _write_new_file(target: Path, text: str) -> bool:
    """Atomically publishes `text` at `target` without replacing an existing file or symlink.

    Writes to a unique temporary file in the same folder, flushes and fsyncs it, then publishes
    it with a hard link (no-clobber on POSIX and NTFS). Folders that do not support links fall
    back to an exclusive create. Returns False when `target` already exists; the temporary file
    is always removed."""
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        try:
            stream = os.fdopen(descriptor, "w", encoding="utf-8")
        except BaseException:
            os.close(descriptor)
            raise
        with stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError:
            return False
        except OSError:
            return _publish_exclusive(temporary, target)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _publish_exclusive(source: Path, target: Path) -> bool:
    """No-clobber fallback when hard links are unavailable: exclusive create, then copy."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(target, flags, 0o666)
    except FileExistsError:
        return False
    try:
        writer = os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        target.unlink(missing_ok=True)
        raise
    try:
        with writer, source.open("rb") as reader:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return True


def transcript_markdown(events: list[Event]) -> str:
    """A readable dump of the session: tasks, the agent's words and tool calls in one line."""
    lines: list[str] = []
    for event in events:
        if isinstance(event, TaskStarted):
            stamp = f"{event.timestamp.astimezone():%d.%m.%Y %H:%M}" if event.timestamp else ""
            meta = " · ".join(
                x for x in (stamp, event.model, event.anatomy and event.anatomy.name) if x
            )
            lines += [f"## {copy.ROLE_USER}{f' · {meta}' if meta else ''}", "", event.task, ""]
        elif isinstance(event, ModelReplied) and event.text.strip():
            lines += [
                f"## {copy.ROLE_AGENT}" if not event.tool_calls else f"**{copy.ROLE_AGENT}:**",
                "",
                event.text.strip(),
                "",
            ]
        elif isinstance(event, ToolFinished):
            mark = g.FAIL if event.result.is_error else g.OK
            what = f"{event.call.name} · {event.summary}" if event.summary else event.call.name
            lines.append(f"- {mark} `{what}`" + (f" → {event.outcome}" if event.outcome else ""))
        elif isinstance(event, HarnessIntervened):
            layer = copy.label_of(copy.LAYER_TITLES, event.layer)
            text = copy.intervention_text(event.layer, event.summary, event.data)
            lines.append(f"- {g.INTERVENTION} {layer}: {text}")
    return "\n".join(lines).strip() + "\n"


def _blank(value: str) -> bool:
    """A usage value that carries no information: unknown, empty or zero."""
    zero_time = {f"{zero} {copy.UNIT_SECONDS}" for zero in ("0.0", "0.00", "0.000")}
    return value.strip() in {"", copy.USAGE_UNKNOWN, "0", "%0", *zero_time}


def usage_text(events: list[Event]) -> str:
    """Session totals; a field the provider did not count is left out, never shown as zero."""
    turns = sum(isinstance(e, TaskStarted) for e in events)
    if not turns:
        return copy.USAGE_NO_TASKS
    replies = [e for e in events if isinstance(e, ModelReplied)]
    tools = [e for e in events if isinstance(e, ToolFinished)]

    def total(field: str) -> str:
        values = [getattr(e.usage, field) if e.usage else None for e in replies]
        known = [v for v in values if v is not None]
        if not known:
            return copy.USAGE_UNKNOWN
        text = copy.thousands(sum(known))
        return text if len(known) == len(values) else f"{copy.USAGE_AT_LEAST} {text}"

    def cache_share() -> str:
        pairs = [
            (e.usage.input_tokens, e.usage.cached_tokens) if e.usage else (None, None)
            for e in replies
        ]
        if not pairs or any(i is None or c is None for i, c in pairs):
            return total("cached_tokens")
        inputs = sum(i or 0 for i, _ in pairs)
        cached = sum(c or 0 for _, c in pairs)
        share = f" (%{100 * cached / inputs:.0f})" if inputs else ""
        return total("cached_tokens") + share

    seconds = sum(e.duration_seconds or 0 for e in replies)
    by_tool = Counter(e.call.name for e in tools)
    interventions = Counter(
        e.layer for e in events if isinstance(e, HarnessIntervened) and e.is_intervention
    )
    errors = sum(e.result.is_error and not is_blocked(e) for e in tools)
    rows = [
        (copy.USAGE_TASKS, str(turns), False),
        (copy.USAGE_MODEL_CALLS, str(len(replies)), False),
        (copy.USAGE_INPUT, total("input_tokens"), False),
        (copy.USAGE_CACHED, cache_share(), True),
        (copy.USAGE_OUTPUT, total("output_tokens"), False),
        (copy.USAGE_REASONING, total("reasoning_tokens"), True),
        (
            copy.USAGE_MODEL_TIME,
            f"{copy.decimal(seconds)} {copy.UNIT_SECONDS}" if seconds else "",
            False,
        ),
        (
            copy.USAGE_TOOL_CALLS,
            f"{len(tools)}"
            + (
                f" ({', '.join(f'{copy.tool_verb(n)} ×{c}' for n, c in by_tool.most_common())})"
                if tools
                else ""
            )
            + (f" · {copy.usage_errors(errors)}" if errors else ""),
            False,
        ),
    ]
    if interventions:
        listed = ", ".join(
            f"{copy.label_of(copy.LAYER_TITLES, n)} ×{c}" for n, c in interventions.most_common()
        )
        rows.append((copy.USAGE_INTERVENTIONS, f"{interventions.total()} ({listed})", False))
    lines: list[str] = []
    for label, value, nested in rows:
        if _blank(value):
            continue
        # A nested row belongs to the line above (cache under input, reasoning under output).
        lines.append(f"  - {label}: {value}" if nested else f"- **{label}:** {value}")
    measures = [(a, b) for a, b in _measure_rows(events) if not _blank(b)]
    if measures:
        lines += ["", f"**{copy.USAGE_MEASURES}**", "", copy.USAGE_MEASURES_NOTE, ""]
        lines += [f"- **{a}:** {b}" for a, b in measures]
    return "\n".join(lines)


def _measure_rows(events: list[Event]) -> list[tuple[str, str]]:
    """Research measures: re-reads, first edit, verification tail, peak context."""
    rows: list[tuple[str, str]] = []
    reading = read_stats(events)
    if reading.lines_read:
        rows.append((copy.ITEM_REREAD, reread_text(reading)))
    work = work_stats(events)
    if work.steps:
        rows.extend(work_rows(work))
    return rows


def _named[T](items: list[T], argument: str, names: Callable[[T], tuple[str, ...]]) -> T | None:
    """Picks by name, case-insensitive."""
    wanted = argument.casefold()
    return next((i for i in items if wanted in (n.casefold() for n in names(i))), None)
