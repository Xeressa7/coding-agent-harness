"""Entry point: the command line (Typer). All user-visible text lives in copy.py.

    openhood                       interactive chat (full screen on a terminal, plain on a pipe)
    openhood -p "task"             one task; only the answer is written (for scripts)
    openhood -c                    continue the latest session of this project
    openhood -m provider/model     another model for this run (e.g. opencode-go/glm-5.3)
    openhood models | sessions | send | login | logout | inspect | replay | demo | eval | watch

Provider, model, effort and layer choices are made inside the chat (`/connect`, `/model`,
`/effort`, `/anatomy`) and persist. `ask` and `chat` still work as old names.
"""

import asyncio
import contextlib
import json
import os
import queue
import re
import secrets
import shutil
import socket
import sys
import threading
import time
from collections.abc import Callable, Coroutine, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from click import ClickException
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from rich.theme import ThemeStackError

from openhood.cli import copy, localize
from openhood.cli import glyphs as g
from openhood.cli.attachments import AttachmentError, from_file
from openhood.cli.clipboard import copy_text
from openhood.cli.commands import (
    BYPASS_WARNING,
    CHAT_STEP_LIMIT,
    DEFAULT_EFFORT_WORDS,
    STEP_LIMIT_HINT,
    ChatSession,
    Choice,
    CommandReply,
    Picker,
    close_client,
    is_command,
    known_command,
    refine_choice,
    refine_picker,
)
from openhood.cli.complexity import ANATOMY_BY_COMPLEXITY, classify_complexity, effort_for
from openhood.cli.eval_report import (
    headroom_table,
    model_cost_table,
    result_line,
    summary_table,
    task_table,
)
from openhood.cli.headless import (
    OUTPUT_FORMATS,
    STOP_REASONS,
    error_kind_of,
    exit_code,
    result_object,
)
from openhood.cli.inspector import (
    code_blocks_summary,
    compaction_summary,
    intervention_summary,
    visible_items,
    write_report,
)
from openhood.cli.live import Incoming, LiveServer, agent_task, turn_result
from openhood.cli.netguard import is_loopback, new_token
from openhood.cli.render import ask_message, ask_permission, live_outcome, render
from openhood.cli.safe_text import safe_display
from openhood.cli.themes import palette_for, rich_theme
from openhood.cli.tool_rows import call_target
from openhood.cli.watch import WatchServer
from openhood.core import capability, model_scorecard
from openhood.core.advisor import parse_advisor_config
from openhood.core.agent import Agent
from openhood.core.anatomy import (
    DEFAULT_PRESET,
    LAYERS,
    PRESETS,
    Anatomy,
    compose,
    crew_anatomy,
    get_preset,
    is_product_default,
)
from openhood.core.budget_store import BudgetStore
from openhood.core.config import (
    CATALOG_FILE,
    DEFAULT_SESSIONS_HOME,
    LEARNED_BUDGETS_FILE,
    LIVE_PLANS_FILE,
    OPENHOOD_HOME,
    PLANS_FILE,
    PROVIDER_LIMITS_FILE,
    HomeFolderError,
    Settings,
    find_project_root,
    is_unsafe_root,
    load_settings,
    migrate_home,
    project_sessions_dir,
    save_settings,
)
from openhood.core.evaluation import (
    TaskResult,
    Variant,
    find_tasks,
    read_results,
    run_matrix,
    summarize,
)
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
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.headroom import MixedArms, check_arms, headroom
from openhood.core.hooks import trust_project_hooks
from openhood.core.instructions import (
    Instructions,
    build_instructions,
    style_section,
    user_section,
)
from openhood.core.permissions import PermissionMode, RolePolicy
from openhood.core.private_files import private_dir
from openhood.core.provider_limits import LimitStore
from openhood.core.roles import (
    CREW_ROLES,
    RoleRouter,
    Target,
    activate_plan_table,
    parse_config,
    parse_target,
)
from openhood.core.session_log import SessionLogger, list_sessions, part_identity, read_session
from openhood.environments.hardening import make_undumpable
from openhood.environments.live_client import (
    LiveError,
    LiveReply,
    find_live,
    live_sessions,
    run_dir,
    send_message,
)
from openhood.llm import live_plans, plan_table
from openhood.llm.base import LLMClient, LLMError, ModelInfo
from openhood.llm.catalog import refresh as refresh_catalog
from openhood.llm.catalog import use_cache as use_catalog_cache
from openhood.llm.chatgpt_auth import DEFAULT_PATH as CHATGPT_CREDENTIALS
from openhood.llm.chatgpt_auth import AuthError, login
from openhood.llm.chatgpt_auth import plan_type as chatgpt_plan_type
from openhood.llm.limits import fetch_limits
from openhood.llm.providers import (
    PROVIDERS,
    Provider,
    ProviderError,
    get_provider,
    list_models,
    make_llm,
    readiness,
)
from openhood.llm.retry import RetryingLLM
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ImageAttachment, ToolCall
from openhood.scenario.cli import app as scenario_app
from openhood.tools.ask_user import pick_answer
from openhood.tools.base import short
from openhood.tools.subagent import AGENT_ROLE_ENV, CREW, agent_depth

app = typer.Typer(help=copy.HELP_APP, no_args_is_help=False)
app.add_typer(scenario_app, name="scenario")
localize.install()
console = Console(theme=rich_theme(palette_for(None)))
errors = Console(stderr=True, theme=rich_theme(palette_for(None)))


def use_theme(name: str | None) -> None:
    """Plain-flow colors; Rich is colorless by itself when NO_COLOR is set."""
    for out in (console, errors):
        with suppress(ThemeStackError):
            out.pop_theme()  # the previous choice; the base theme stays
        out.push_theme(rich_theme(palette_for(name)))


SESSIONS_HOME = DEFAULT_SESSIONS_HOME
EVALS_HOME = OPENHOOD_HOME / "evals"
# The user's instructions for every project (like ~/.claude/CLAUDE.md).
USER_INSTRUCTIONS = OPENHOOD_HOME / "AGENTS.md"
# Network, login or provider failure: shown to the user, no traceback.
FAILURES = (AuthError, LLMError, httpx.HTTPError)

DEMO_TASK = copy.DEMO_TASK
DEMO_PROVIDER = Provider(
    name="demo",
    label=copy.DEMO_PROVIDER_LABEL,
    api="chat_completions",
    default_model="scripted",
    local=True,  # nothing to connect: the scripted model is always ready
)

# The demo reads this file from a throwaway project, so it works the same in any folder.
# Fixed root: one folder keeps demo sessions and checkpoints from piling up.
DEMO_ROOT = OPENHOOD_HOME / "demo-project"
DEMO_PYPROJECT = """\
[project]
name = "example-project"
version = "0.1.0"
description = "Example project for the demo"
requires-python = ">=3.12"
dependencies = [
    "httpx>=0.28",
    "pydantic>=2.13",
    "rich>=15.0",
    "typer>=0.15",
]

[build-system]
requires = ["uv-build>=0.12"]
build-backend = "uv_build"
"""

# Scripted scenario: asks for a wrong file name, sees the error, fixes it, then answers
# from the file it read.
DEMO_SCRIPT = [
    AssistantMessage(
        text=copy.DEMO_REPLY_FIRST,
        tool_calls=(ToolCall(id="c1", name="read_file", arguments='{"path": "pyproject.yaml"}'),),
    ),
    AssistantMessage(
        text=copy.DEMO_REPLY_RETRY,
        tool_calls=(
            ToolCall(
                id="c2",
                name="read_file",
                arguments='{"path": "pyproject.toml", "start_line": 1, "end_line": 15}',
            ),
        ),
    ),
    AssistantMessage(text=copy.DEMO_REPLY_FINAL),
]


# ---------------------------------------------------------------- shared options

ModelOption = Annotated[
    str | None,
    typer.Option(
        "--model",
        "-m",
        help=copy.HELP_OPT_MODEL,
    ),
]
EffortOption = Annotated[str | None, typer.Option("--effort", help=copy.HELP_OPT_EFFORT)]
AnatomyOption = Annotated[
    str | None, typer.Option("--anatomy", help=copy.help_opt_anatomy(PRESETS))
]
PlainOption = Annotated[bool, typer.Option("--plain", help=copy.HELP_OPT_PLAIN)]
ContinueOption = Annotated[bool, typer.Option("--continue", "-c", help=copy.HELP_OPT_CONTINUE)]
PickSessionOption = Annotated[bool, typer.Option("--resume", "-r", help=copy.HELP_OPT_RESUME)]
AllowOption = Annotated[list[str] | None, typer.Option("--allow", help=copy.HELP_OPT_ALLOW)]
PermissionModeOption = Annotated[
    str | None,
    typer.Option(
        "--permission-mode",
        help=copy.help_opt_permission_mode(
            {str(mode): copy.label_of(copy.PERM_LABELS, str(mode)) for mode in PermissionMode}
        ),
    ),
]
SkipPermissionsOption = Annotated[
    bool,
    typer.Option(
        "--dangerously-skip-permissions",
        help=copy.help_opt_skip_permissions(PermissionMode.BYPASS),
    ),
]


@dataclass(frozen=True)
class RunConfig:
    """Choices of this run: saved settings plus command-line flags."""

    provider: Provider
    model: str
    effort: str | None
    anatomy: Anatomy
    max_steps: int = CHAT_STEP_LIMIT
    permission_mode: PermissionMode = PermissionMode.DEFAULT

    @property
    def label(self) -> str:
        return copy.run_label(self.provider.name, self.model, self.effort)


def resolve_config(
    model: str | None,
    effort: str | None,
    anatomy: str | None,
    permission_mode: str | None = None,
    *,
    personal_arm: bool = True,
) -> RunConfig:
    """Every choice without a flag comes from the saved settings; flags last for this run only.
    With `personal_arm=False` (experiments) anatomy and effort are never read from the saved
    settings: a flag, else the product default, so a run does not depend on who ran it.

    `-m` starting with a provider name (`opencode-go/glm-5.3`) also switches the provider;
    OpenRouter's own `/` names take the full path: `openrouter/openai/gpt-oss-120b`.
    """
    settings = load_settings()
    provider_name, model_name = settings.provider, settings.model
    if model:
        head, separator, rest = model.partition("/")
        if separator and head in PROVIDERS and rest:
            provider_name, model_name = head, rest
        else:
            if separator and not getattr(PROVIDERS.get(provider_name), "slash_models", True):
                try:  # `nope/model`: say which provider is unknown instead of a login error
                    get_provider(head)
                except ProviderError as exc:
                    raise typer.BadParameter(str(exc), param_hint="--model") from exc
            model_name = model
    try:
        picked_provider = get_provider(provider_name)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc), param_hint="--model") from exc
    if effort:
        picked_effort = None if effort.casefold() in DEFAULT_EFFORT_WORDS else effort
    elif not personal_arm:
        picked_effort = None
    elif (provider_name, model_name) == (settings.provider, settings.model):
        picked_effort = settings.effort
    else:
        picked_effort = None  # another model: the saved effort may not exist there
    return RunConfig(
        provider=picked_provider,
        model=model_name,
        effort=picked_effort,
        anatomy=pick_anatomy(
            anatomy or (settings.anatomy if personal_arm else None) or DEFAULT_PRESET
        ),
        permission_mode=pick_permission_mode(permission_mode or settings.permission_mode),
    )


def pick_permission_mode(name: str | None) -> PermissionMode:
    try:
        return PermissionMode(name or PermissionMode.DEFAULT)
    except ValueError as exc:
        raise typer.BadParameter(
            copy.invalid_choice(str(name), PermissionMode), param_hint="--permission-mode"
        ) from exc


def permission_flag(permission_mode: str | None, skip_permissions: bool) -> str | None:
    """`--dangerously-skip-permissions` is `--permission-mode bypassPermissions`."""
    if not skip_permissions:
        return permission_mode
    if permission_mode not in (None, PermissionMode.BYPASS):
        raise typer.BadParameter(
            copy.conflicts_with("--dangerously-skip-permissions"),
            param_hint="--permission-mode",
        )
    return PermissionMode.BYPASS


def pick_anatomy(name: str) -> Anatomy:
    try:
        return get_preset(name)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--anatomy") from exc


def project_root() -> Path:
    """The project folder of the current directory; the home folder itself is refused."""
    try:
        return find_project_root(Path.cwd())
    except HomeFolderError as exc:
        errors.print(Text(copy.HOME_FOLDER_REFUSED, style="h.warn"))  # stdout may carry JSON
        raise typer.Exit(2) from exc


def start_session(label: str) -> Path:
    """Finds the project root and prints what runs where."""
    root = project_root()
    console.print(Text(copy.start_line(label, root), style="h.muted"))
    return root


def sessions_dir(root: Path) -> Path:
    return project_sessions_dir(root, SESSIONS_HOME)


def observed(llm: LLMClient, limits: LimitStore) -> LLMClient:
    """Reports the model's used-up allowance (and its recovery) into the stored refusals."""
    if isinstance(llm, RetryingLLM):
        llm.observer = limits
    return llm


def chat_session(
    root: Path,
    config: RunConfig,
    http: httpx.AsyncClient,
    *,
    checkpoints: bool = True,
    personal: bool = True,
    policy: RolePolicy | None = None,
) -> ChatSession:
    """Chat with the real model; model list and client share one HTTP connection.

    `personal=False` (-p): reply language and style are not read from personal settings (the
    language follows the user's message), so a run's instructions do not vary per machine.
    `policy`: this process is a crew part; layers and permissions follow its role."""
    settings = load_settings()
    use_catalog_cache(CATALOG_FILE)  # last fetched prices, no network at startup
    role_config = parse_config(
        settings.roles,
        settings.role_budgets,
        settings.plan,
        settings.role_fallbacks,
        settings.fallback_policy,
    )
    live_plans.load_cache(LIVE_PLANS_FILE)
    live_plans.set_tier(role_config.plan.opencode_go)
    activate_plan_table(plan_table.load(PLANS_FILE))
    limits = LimitStore(PROVIDER_LIMITS_FILE)
    return ChatSession(
        root=root,
        anatomy=config.anatomy if policy is None else crew_anatomy(config.anatomy, policy),
        provider=config.provider,
        model=config.model,
        effort=config.effort,
        make_llm=lambda provider, model, effort: observed(
            make_llm(provider, model, effort, http), limits
        ),
        limit_store=limits,
        load_models=lambda provider: list_models(provider, http),
        load_limits=lambda provider: fetch_limits(provider, http),
        load_prompt=personal_instructions(settings) if personal else build_instructions,
        sessions_dir=sessions_dir(root),
        save_choice=remember,
        save_roles=remember_roles,
        close_layers=forget_layers,
        save_plan=remember_plan,
        chatgpt_plan=chatgpt_plan_type,
        login=chatgpt_login,
        open_url=open_in_browser,
        theme=settings.theme,
        panel=settings.panel,
        thinking=settings.thinking,
        style=settings.style if personal else None,
        permission_mode=config.permission_mode if policy is None else PermissionMode.DEFAULT,
        role_policy=policy,
        max_steps=config.max_steps,
        checkpoints=checkpoints,
        subagent_args=settings.subagent_args,
        role_config=role_config,
        advisor_config=parse_advisor_config(settings.advisor),
        plans_file=PLANS_FILE,
        refresh_catalog=lambda: refresh_catalog(http, CATALOG_FILE),
        budget_store=BudgetStore(LEARNED_BUDGETS_FILE),
    )


def personal_instructions(settings: Settings) -> Callable[[Anatomy], Instructions]:
    """Instructions with personal settings: reply language, own base file, ~/.openhood/AGENTS.md.

    The user file is read once per session (like the project AGENTS.md)."""
    base = Path(settings.system_prompt_file).expanduser() if settings.system_prompt_file else None
    if base is not None and not base.is_file():
        raise typer.BadParameter(copy.settings_file_missing(base), param_hint="settings")
    user = user_section(USER_INSTRUCTIONS)

    def load(anatomy: Anatomy) -> Instructions:
        built = build_instructions(anatomy, settings.language, base_file=base)
        return built if user is None else built.add(user)

    return load


def crew_policy(role: str | None, writes: str | None) -> RolePolicy | None:
    """The role this process was delegated, from the flags its leader put last. A part whose
    flags went missing (an extra flag of the user swallowed them) does not start."""
    expected = os.environ.get(AGENT_ROLE_ENV) if agent_depth() >= 1 else None
    if role is None and writes is None and expected is None:
        return None
    if role not in CREW or (expected is not None and role != expected):
        raise typer.BadParameter(copy.CREW_FLAGS_BROKEN, param_hint="--agent-role")
    return RolePolicy(role, frozenset(name for name in (writes or "").split(",") if name))


def crew_root() -> Path:
    """A part works in the folder its leader works in, never in a wider repository around it."""
    root = Path.cwd().resolve()
    if is_unsafe_root(root):
        errors.print(Text(copy.HOME_FOLDER_REFUSED, style="h.warn"))
        raise typer.Exit(2)
    return root


def open_in_browser(url: str) -> None:
    typer.launch(url)


def remember_roles(
    roles: dict[str, str],
    main: str | None,
    layers: Sequence[str],
    fallbacks: dict[str, str] | None = None,
) -> None:
    """`/model advise apply`: the accepted role map, the main model and the layers the roles
    need become saved settings, in one write."""
    saved = load_settings()
    merged = {**(saved.roles if isinstance(saved.roles, dict) else {}), **roles}
    if fallbacks is not None:  # a whole crew: roles the proposal left out are removed
        merged = {
            name: value for name, value in merged.items() if name not in CREW_ROLES or name in roles
        }
    update: dict[str, Any] = {"roles": merged}
    if fallbacks is not None:
        update["role_fallbacks"] = fallbacks
    if main is not None:
        label, _, effort = main.partition("#")
        provider, _, model = label.partition("/")
        update |= {"provider": provider, "model": model, "effort": effort or None}
    if layers:
        update["anatomy"] = with_layers(saved.anatomy, layers)
    save_settings(saved.model_copy(update=update))


def remember_plan(provider: str, plan: str | None) -> None:
    saved = load_settings()
    merged = {**(saved.plan if isinstance(saved.plan, dict) else {}), provider: plan}
    if plan is None:
        del merged[provider]
    save_settings(saved.model_copy(update={"plan": merged}))


def forget_layers(layers: Sequence[str]) -> None:
    """The saved settings without `layers`; the user's other layers stay."""
    saved = load_settings()
    update = {"anatomy": with_layers(saved.anatomy, (), closed=layers)}
    save_settings(saved.model_copy(update=update))


def saved_anatomy(anatomy: Anatomy) -> str | None:
    """The settings value of a chosen anatomy: the product default is not stored."""
    return None if is_product_default(anatomy) else anatomy.name


def with_layers(name: str | None, layers: Sequence[str], closed: Sequence[str] = ()) -> str | None:
    """The saved anatomy with `layers` open too. The running one is not read: it may come from a
    one-run `--anatomy` flag."""
    try:
        anatomy = get_preset(name or DEFAULT_PRESET)
    except ValueError:  # an unknown name in the file
        anatomy = get_preset(DEFAULT_PRESET)
    base = re.split(r"[+-]", anatomy.name)[0]
    on = {layer for layer in LAYERS if getattr(anatomy, layer)}
    return saved_anatomy(get_preset(compose(base, (on | set(layers)) - set(closed))))


def remember(session: ChatSession) -> None:
    """Choices made in the chat persist: the next run opens with the same ones."""
    saved = load_settings()
    # Only a deliberate difference is stored: the product default follows releases. An
    # anatomy, model or effort that came from a flag stays this run's: the saved one is kept.
    provider, model, effort = saved.provider, saved.model, saved.effort
    choice = getattr(session, "handover_choice", None)
    if choice is not None:
        # An automatic leader handover is not a user preference: save what the user had before it
        # until they pick a model/effort again.
        old_provider, old_model, old_effort, was_model, was_effort = choice
        if was_model:
            provider, model, effort = old_provider, old_model, old_effort
        elif was_effort and (provider, model) == (old_provider, old_model):
            effort = old_effort
    elif session.model_chosen:
        provider, model, effort = session.provider.name, session.model, session.effort
    elif session.effort_chosen and (session.provider.name, session.model) == (provider, model):
        effort = session.effort  # the effort of the saved model, picked in the chat
    anatomy = saved.anatomy
    if session.anatomy_chosen:
        anatomy = saved_anatomy(session.anatomy)
    save_settings(
        saved.model_copy(
            update={
                "provider": provider,
                "model": model,
                "effort": effort,
                "anatomy": anatomy,
                "theme": session.theme,
                "panel": session.panel,
                "thinking": session.thinking,
                "style": session.style,
            }
        )
    )


async def chatgpt_login(on_url: Callable[[str], None]) -> str | None:
    """The browser login waits on a local server; a thread keeps the chat from freezing."""
    credentials = await asyncio.to_thread(login, on_url=on_url)
    return credentials.email


def grant(session: ChatSession, allow: list[str] | None) -> None:
    """`--allow`: the given tools run without asking in this run (path checks still apply).

    The grant survives resume (`-c`, `/resume`) and layer changes."""
    names = [spec.name for spec in session.tools.specs()]
    for name in allow or []:
        if name != "all" and name not in names:
            raise typer.BadParameter(copy.tool_unknown(name, names), param_hint="--allow")
    session.allow(list(allow or []))


def run_async[T](make: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Runs the async job; a known failure prints one line and exits with a status code."""
    try:
        return asyncio.run(make())
    except FAILURES as exc:
        errors.print(Text(copy.failure_line(exc), style="h.error"))
        raise typer.Exit(1) from exc
    except KeyboardInterrupt as exc:
        errors.print(copy.STOPPED)
        raise typer.Exit(130) from exc


def version_callback(value: bool) -> None:
    if value:
        try:
            console.print(f"openhood {version('openhood')}")
        except PackageNotFoundError:
            console.print(copy.VERSION_UNKNOWN)
        raise typer.Exit()


# ---------------------------------------------------------------- root: chat / -p


@app.callback(invoke_without_command=True)
def root_command(
    ctx: typer.Context,
    prompt: Annotated[
        str | None,
        typer.Option("--print", "-p", help=copy.HELP_OPT_PRINT),
    ] = None,
    continue_: ContinueOption = False,
    pick_session: PickSessionOption = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    auto: Annotated[
        bool,
        typer.Option("--auto", help=copy.HELP_OPT_AUTO),
    ] = False,
    allow: AllowOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    plain: PlainOption = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--output-format",
            help=copy.HELP_OPT_OUTPUT_FORMAT_PRINT,
        ),
    ] = "text",
    session_id: Annotated[
        str | None,
        typer.Option("--session", help=copy.HELP_OPT_SESSION),
    ] = None,
    image: Annotated[
        list[Path] | None,
        typer.Option(
            "--image",
            "-i",
            help=copy.HELP_OPT_IMAGE,
        ),
    ] = None,
    max_steps: Annotated[
        int,
        typer.Option("--max-steps", min=1, help=copy.HELP_OPT_MAX_STEPS),
    ] = CHAT_STEP_LIMIT,
    agent_role: Annotated[str | None, typer.Option("--agent-role", hidden=True)] = None,
    agent_writes: Annotated[str | None, typer.Option("--agent-writes", hidden=True)] = None,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=version_callback,
            is_eager=True,
            help=copy.HELP_OPT_VERSION,
        ),
    ] = False,
) -> None:
    """No subcommand opens the chat; -p runs one task."""
    use_theme(load_settings().theme)
    if ctx.invoked_subcommand is not None:
        return
    if auto and prompt is None:
        raise typer.BadParameter(copy.ONLY_WITH_PRINT, param_hint="--auto")
    if output_format not in OUTPUT_FORMATS:
        raise typer.BadParameter(copy.choose_one(OUTPUT_FORMATS), param_hint="--output-format")
    if prompt is None and (output_format != "text" or session_id is not None):
        hint = "--output-format" if output_format != "text" else "--session"
        raise typer.BadParameter(copy.ONLY_WITH_PRINT, param_hint=hint)
    if session_id is not None and continue_:
        raise typer.BadParameter(copy.conflicts_with("--continue"), param_hint="--session")
    policy = crew_policy(agent_role, agent_writes)
    if policy is not None and (prompt is None or continue_):
        raise typer.BadParameter(copy.CREW_FLAGS_BROKEN, param_hint="--agent-role")
    config = replace(
        resolve_config(
            model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
        ),
        max_steps=max_steps,
    )
    if policy is not None and model and not effort:
        config = replace(config, effort=None)  # the role's effort, not the user's saved one
    if prompt is not None:
        command = known_command(prompt)
        if command is not None:  # commands change the chat session; -p runs one task
            raise typer.BadParameter(copy.print_mode_command(command), param_hint="--print")
        run_once(
            prompt,
            config,
            quiet=True,
            resume=continue_,
            allow=allow,
            images=load_images(image),
            output_format=output_format,
            session_id=session_id,
            auto=auto and policy is None,
            policy=policy,
        )
    else:
        if image:
            raise typer.BadParameter(copy.ONLY_WITH_PRINT, param_hint="--image")
        run_chat(config, plain=plain, resume=continue_, allow=allow, pick=pick_session)


def load_images(paths: list[Path] | None) -> tuple[ImageAttachment, ...]:
    """`--image` files into attachments; an unreadable or non-image file is an error."""
    try:
        return tuple(from_file(path) for path in paths or [])
    except AttachmentError as exc:
        raise typer.BadParameter(str(exc), param_hint="--image") from exc


def run_once(
    question: str,
    config: RunConfig,
    *,
    quiet: bool,
    resume: bool = False,
    allow: list[str] | None = None,
    images: tuple[ImageAttachment, ...] = (),
    output_format: str = "text",
    session_id: str | None = None,
    auto: bool = False,
    policy: RolePolicy | None = None,
) -> None:
    """One task. `quiet` (-p): the answer goes to stdout, everything else to stderr.

    `output_format` json/stream-json: stdout gets JSON only (see headless.py)."""
    if policy is not None:
        root = crew_root()
    else:
        root = project_root() if quiet else start_session(config.label)
    if not quiet and config.permission_mode is PermissionMode.BYPASS:
        console.print(Text(BYPASS_WARNING, style="h.warn.strong"))
    if not quiet:
        console.print(Text.assemble((f"{g.PROMPT} ", "h.user"), question))

    machine = output_format != "text"
    events: list[Event] = []
    log_path: Path | None = None
    failure: str | None = None
    failure_kind: str | None = None

    def sink(event: Event) -> None:
        events.append(event)
        if output_format == "stream-json" and not isinstance(event, ContextAssembled):
            print(event.model_dump_json(), flush=True)

    async def run() -> TurnOutcome | None:
        nonlocal log_path, failure, failure_kind, config
        async with httpx.AsyncClient(timeout=120) as http:
            if auto:
                classify_llm = make_llm(
                    config.provider, config.model, effort_for(config.provider, "simple"), http
                )
                try:
                    complexity = await classify_complexity(question, classify_llm)
                finally:
                    await close_client(classify_llm)
                config = replace(
                    config,
                    effort=effort_for(config.provider, complexity),
                    anatomy=get_preset(ANATOMY_BY_COMPLEXITY[complexity]),
                )
                errors.print(
                    Text(
                        copy.auto_choice(
                            copy.COMPLEXITY_LABELS[complexity], config.effort, config.anatomy.name
                        ),
                        style="h.muted",
                    )
                )
            # single task: no /undo; reply language does not depend on personal settings
            session = chat_session(
                root, config, http, checkpoints=False, personal=False, policy=policy
            )
            if policy is not None and session_id is not None:
                before = part_identity(session.log_of(session_id))
                if before is None or before.agent_role != policy.role:
                    failure = copy.crew_not_a_part(session_id)
                    errors.print(Text(copy.failure_line(failure), style="h.error"))
                    return None
            reply = session.resume_session(session_id) if session_id is not None else None
            if session_id is not None and (reply is None or not reply.reset):
                failure = reply.text if reply else copy.session_missing(session_id)
                errors.print(Text(copy.failure_line(failure), style="h.error"))
                return None
            if resume:
                session.resume_latest()
            log_path = session.log.path
            if policy is None:  # a part's rights come from its role alone
                grant(session, allow)
            try:
                return await run_turn(
                    session.agent,
                    question,
                    session.log,
                    quiet=quiet,
                    images=images,
                    sink=sink if machine else None,
                )
            except FAILURES as exc:
                failure, failure_kind = str(exc), error_kind_of(exc)
                errors.print(Text(copy.failure_line(exc), style="h.error"))
                return None
            finally:
                try:
                    # Finish background parts before result_object reads the events.
                    await session.stop_children()
                    for event in session.flush_parts():
                        if sink is not None:
                            sink(event)
                finally:
                    await session.aclose()

    started = time.perf_counter()
    outcome: TurnOutcome | None = None
    interrupted = False
    try:
        outcome = asyncio.run(run())
    except (typer.Exit, ClickException):
        raise
    except KeyboardInterrupt:
        interrupted = True
        errors.print(copy.STOPPED)
    except FAILURES as exc:
        failure, failure_kind = str(exc), error_kind_of(exc)
        errors.print(Text(copy.failure_line(exc), style="h.error"))
    except Exception as exc:  # whatever happens, a machine reader still gets its result object
        failure = f"{type(exc).__name__}: {exc}"
        errors.print(Text(copy.failure_line(failure), style="h.error"))
    finish = outcome.finish if outcome else None
    if machine:
        result = result_object(
            events,
            session_id=log_path.stem if log_path else session_id,
            log_path=str(log_path) if log_path else None,
            duration_ms=round((time.perf_counter() - started) * 1000),
            failure=failure,
            interrupted=interrupted,
            error_kind=failure_kind,
        )
        print(json.dumps(result, ensure_ascii=False), flush=True)
        code = exit_code(result["stop_reason"], result["permission_denied"])
    else:
        if interrupted:
            stop = "cancelled"
        elif failure is not None or finish is None:
            stop = "error"
        else:
            stop = STOP_REASONS[finish.reason]
        code = exit_code(stop, bool(outcome and outcome.denied))
    if code:
        raise typer.Exit(code)


# ---------------------------------------------------------------- task


@dataclass(frozen=True)
class TurnOutcome:
    finish: TaskFinished | None  # None: cut off before the finish event was written
    report: Path | None
    denied: tuple[str, ...] = ()  # tools -p had to refuse (it cannot ask)


async def run_turn(
    agent: Agent,
    question: str,
    log: SessionLogger,
    *,
    quiet: bool = False,
    with_report: bool = True,
    images: tuple[ImageAttachment, ...] = (),
    sink: Callable[[Event], None] | None = None,
) -> TurnOutcome:
    """Runs one task and logs its events. Plain flow prints the conversation, -p only the answer.

    `with_report=False`: no HTML report after the task (the chat's `/inspect` makes it).
    `sink`: every event is handed to it too; when set, the -p answer is not printed.
    """
    events: list[Event] = []
    agent.unattended = quiet  # -p: nobody to ask, the design guide starts without its offer
    report: Path | None = None
    streamed_text = ""
    stream_open = False
    thought_open = False  # a reasoning summary is streaming; the next output starts a new line
    thought_seen = False
    finish: TaskFinished | None = None

    def close_thought() -> None:
        nonlocal thought_open
        if thought_open:
            console.print()
            thought_open = False

    try:
        with console.status(copy.ACTIVITY_THINKING) as status:
            if quiet:
                status.stop()
            stream = agent.run(question, images)
            send: bool | str | None = None
            while True:
                try:
                    event = await stream.asend(send)
                except StopAsyncIteration:
                    break
                send = None
                log.write(event)
                events.append(event)
                if sink is not None:
                    sink(event)
                if isinstance(event, TaskFinished):
                    finish = event
                if not quiet and not isinstance(event, ModelReasoningDelta):
                    close_thought()
                if isinstance(event, PermissionRequested):
                    status.stop()
                    send = _permission(agent, event, interactive=not quiet)
                elif isinstance(event, QuestionAsked):
                    status.stop()
                    # -p and bypass: no answer, the model assumes
                    guided = bool(event.guided)  # a guided process asks even in bypass mode
                    skip = quiet or (agent.permissions.bypass and not guided)
                    send = None if skip else _question(event)
                elif isinstance(event, PromptRefined):
                    status.stop()
                    # -p and bypass: the English version (first row of the list)
                    send = None if quiet or agent.permissions.bypass else _refine(event)
                elif quiet:
                    if (
                        sink is None
                        and isinstance(event, ModelReplied)
                        and not event.tool_calls
                        and event.text
                    ):
                        console.print(
                            safe_display(event.text), markup=False, highlight=False, soft_wrap=True
                        )
                elif isinstance(event, ModelStarted):
                    streamed_text = ""
                    thought_seen = False
                    status.start()
                    status.update(Text(copy.ACTIVITY_THINKING))
                elif isinstance(event, ToolStarted):
                    status.start()
                    status.update(Text(copy.activity_tool(call_target(event.call))))
                elif isinstance(event, ToolFinished):
                    # Tool output stays hidden; one line shows what was done and the outcome.
                    status.stop()
                    console.print(tool_trace(event), soft_wrap=True)
                elif isinstance(event, ModelReasoningDelta) and event.text:
                    status.stop()
                    if not thought_open:
                        console.print(Text(copy.THOUGHT_PREFIX, style="h.muted"), end="")
                        thought_open = thought_seen = True
                    console.print(
                        Text(safe_display(event.text), style="h.thought"), end="", soft_wrap=True
                    )
                elif isinstance(event, ModelTextDelta) and event.text:
                    status.stop()
                    if not stream_open:
                        console.rule(f"[h.agent]{copy.plain_reply_label(event.step)}", align="left")
                        stream_open = True
                    console.print(Text(safe_display(event.text)), end="", soft_wrap=True)
                    streamed_text += event.text
                elif isinstance(event, CodeBlocksSaved):
                    status.stop()
                    console.print(Text(code_blocks_summary(event), style="h.muted"))
                elif isinstance(event, SubagentPart):
                    if event.phase != "progress":
                        status.stop()
                        render(console, event)
                elif isinstance(event, ContextCompacted):
                    status.stop()
                    console.print(
                        Text(f"openhood · {compaction_summary(event)}", style="h.harness")
                    )
                elif isinstance(event, HarnessIntervened):
                    if event.layer == "checkpoint" and event.action == "save":
                        continue  # happens every task; visible in the log and the panel
                    status.stop()
                    console.print(
                        Text(f"{g.INTERVENTION} {intervention_summary(event)}", style="h.harness")
                    )
                elif isinstance(event, ModelReplied):
                    if event.reasoning and not thought_seen:
                        # Adapter without streaming: the summary arrives with the full reply.
                        status.stop()
                        console.print(Text(copy.THOUGHT_PREFIX, style="h.muted"), end="")
                        console.print(
                            Text(safe_display(event.reasoning), style="h.thought"), soft_wrap=True
                        )
                    if stream_open:
                        # Some providers send the last chunk only in the completed message.
                        if event.text.startswith(streamed_text):
                            console.print(
                                Text(safe_display(event.text[len(streamed_text) :])),
                                end="",
                                soft_wrap=True,
                            )
                        elif event.text:
                            console.print()
                            console.print(Text(copy.PLAIN_FINAL_REPLY, style="h.muted"))
                            console.print(Markdown(safe_display(event.text)))
                        console.print()
                        stream_open = False
                    elif not event.tool_calls and event.text:
                        status.stop()
                        console.rule(f"[h.agent]{copy.plain_reply_label(event.step)}", align="left")
                        console.print(Markdown(safe_display(event.text)))
    finally:
        if stream_open:
            console.print()
            console.print(Text(copy.PLAIN_PARTIAL_NOTE, style="h.warn"))
        if events:
            report = _after_turn(events, log, quiet, with_report)
    refused = (
        tuple(e.call.name for e in events if isinstance(e, PermissionRequested)) if quiet else ()
    )
    return TurnOutcome(finish, report, refused)


def tool_trace(event: ToolFinished) -> Text:
    line = live_outcome(event, project_root())
    return Text(f"  {line}", style="h.warn" if event.result.is_error else "h.muted")


def show_parts(session: ChatSession) -> None:
    """Background parts that started or ended since the last turn (also written to the log)."""
    for event in session.flush_parts():
        render(console, event)


def _question(event: QuestionAsked) -> str | None:
    """The model's question; a number picks an option, other text is the answer, empty skips."""
    console.print(Text(f"{copy.AGENT_ASKS} {event.question}", style="h.agent"))
    if event.why:
        console.print(Text(f"  {event.why}", style="h.muted"))
    for number, option in enumerate(event.options, 1):
        console.print(Text(f"  {number}. {option}", style="h.muted"))
    hint = copy.plain_ask_hint(bool(event.options))
    try:
        typed = console.input(
            Text.assemble((f"({hint}) ", "h.muted"), (f"{g.PROMPT} ", "h.user"))
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return pick_answer(typed, event.options)


def _refine(event: PromptRefined) -> str:
    """`prompt_refine` choice: a number or Enter (first row); a closed input keeps the text."""
    picker = refine_picker(event)
    console.print(Text(picker.title, style="h.harness"))
    for number, choice in enumerate(picker.choices, 1):
        console.print(Text(f"  {number}. {choice.label}: ", style="h.muted"), Text(choice.detail))
    try:
        hint = Text.assemble(
            (f"({copy.PLAIN_REFINE_HINT}) ", "h.muted"), (f"{g.PROMPT} ", "h.user")
        )
        typed = console.input(hint).strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return event.original
    index = int(typed) - 1 if typed.isdigit() else -1
    value = picker.choices[index].value if 0 <= index < len(picker.choices) else None
    return refine_choice(event, value)


def _permission(agent: Agent, event: PermissionRequested, *, interactive: bool) -> bool:
    """Permission question. Where none can be asked (-p) the safe side wins: deny."""
    if not interactive:
        errors.print(Text(copy.plain_permission_denied(event.call.name), style="h.warn"))
        return False
    try:
        choice = ask_permission(console, event.call)
    except EOFError:
        return False
    if choice == "always":
        agent.permissions.grant(event.call.name)
    return choice != "deny"


def _after_turn(
    events: list[Event], log: SessionLogger, quiet: bool, with_report: bool = True
) -> Path | None:
    if not quiet:
        items = visible_items(events)
        console.print(Text(" · ".join(f"{label}: {value}" for label, value in items)))
        if any(isinstance(e, TaskFinished) and e.reason == "step_limit" for e in events):
            console.print(Text(STEP_LIMIT_HINT, style="h.warn"))
    if not with_report:
        return None
    try:
        report = write_report(log.path)
    except (OSError, ValueError) as exc:
        errors.print(Text(copy.report_failed(exc), style="h.warn"))
        return None
    if not quiet:
        console.print(Text(copy.report_line(report)))
        console.print(Text(copy.session_log_line(log.path)))
    return report


# ---------------------------------------------------------------- chat


def run_chat(
    config: RunConfig,
    *,
    plain: bool,
    resume: bool,
    allow: list[str] | None = None,
    pick: bool = False,
) -> None:
    """Full screen when the terminal is interactive, plain flow otherwise (pipe, --plain)."""
    if not plain and sys.stdin.isatty() and sys.stdout.isatty():
        from openhood.cli.tui import run_tui

        root = project_root()

        def make(http: httpx.AsyncClient) -> ChatSession:
            session = chat_session(root, config, http)
            grant(session, allow)
            return session

        try:
            log_path = run_tui(make, resume=resume, pick=pick)
        except FAILURES as exc:
            errors.print(Text(copy.failure_line(exc), style="h.error"))
            raise typer.Exit(1) from exc
        if log_path.exists():
            console.print(Text(copy.session_log_line(log_path)))
        return
    root = start_session(config.label)
    if config.permission_mode is PermissionMode.BYPASS:
        console.print(Text(BYPASS_WARNING, style="h.warn.strong"))
    console.print(copy.PLAIN_INTRO)
    console.print(copy.PLAIN_SENSITIVE)

    async def run() -> None:
        async with httpx.AsyncClient(timeout=120) as http:
            session = chat_session(root, config, http)
            grant(session, allow)
            if resume:
                show_reply(session.resume_latest())
            elif pick:
                step: CommandReply | None = await session.run("/resume")
                while step is not None:
                    show_reply(step)
                    step = await next_step(session, step)
            try:
                await plain_loop(session, run_dir())
            finally:
                await session.aclose()

    run_async(run)


async def plain_loop(session: ChatSession, live_folder: Path | None = None) -> None:
    """Plain chat loop. live_folder: registry folder of the live channel; None: no channel.

    Outside messages that arrive at the prompt are only announced; they are asked about
    once the user presses Enter."""
    has_tasks = False  # a report needs at least one recorded task
    running = False  # reported as "busy" on the live channel
    inbox: queue.SimpleQueue[Incoming] = queue.SimpleQueue()

    def on_message(incoming: Incoming) -> None:  # runs in the server thread
        inbox.put(incoming)
        console.print(Text(copy.plain_outside_waiting(incoming.sender), style="h.warn"))

    live: LiveServer | None = None
    if live_folder is not None:
        live = LiveServer(
            root=session.root,
            label=lambda: session.label,
            session_id=lambda: session.log.path.stem,
            state=lambda: (running, inbox.qsize()),
            on_message=on_message,
            folder=live_folder,
        )
        try:
            live.start()
            console.print(Text(copy.plain_live_channel(live.live_id), style="h.muted"))
        except OSError:
            live = None

    async def user_turn(task: str) -> None:
        nonlocal running, has_tasks
        running = True
        try:
            await run_turn(session.agent, task, session.log, with_report=False)
        except FAILURES as exc:  # one failed task ends the task, not the chat
            errors.print(Text(copy.failure_line(exc), style="h.error"))
        except (asyncio.CancelledError, KeyboardInterrupt):
            # Ctrl+C stops the task and returns to the prompt (a second one quits).
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
            await session.stop_children()  # its background parts too
            errors.print(copy.STOPPED)
        finally:
            running = False
        has_tasks = True  # the report is built on /inspect

    async def external_turn(incoming: Incoming) -> None:
        nonlocal running, has_tasks
        events: list[Event] = []
        started = time.monotonic()
        failure: str | None = None
        cancelled = False
        running = True
        try:
            await run_turn(
                session.agent,
                agent_task(incoming),
                session.log,
                with_report=False,
                sink=events.append,
            )
        except FAILURES as exc:
            failure = str(exc)
            raise
        except (asyncio.CancelledError, KeyboardInterrupt):
            cancelled = True
            raise
        finally:
            running = False
            result = turn_result(
                events, session.log.path, started, failure=failure, cancelled=cancelled
            )
            incoming.finish(result)
        has_tasks = True

    async def serve_inbox() -> None:
        """Pending outside messages in order: ask, then run the accepted ones as turns."""
        while live is not None:
            try:
                incoming = inbox.get_nowait()
            except queue.Empty:
                return
            if incoming.withdrawn:
                continue
            console.rule(
                f"[h.user]{escape(copy.plain_outside_role(incoming.sender))}", align="left"
            )
            console.print(Text(safe_display(incoming.text)))
            if not live.trusted and not session.permissions.bypass:
                try:
                    choice = ask_message(console, incoming.sender)
                except EOFError:
                    choice = "deny"
                if choice == "deny":
                    incoming.decide(False, copy.PLAIN_OUTSIDE_DENIED)
                    continue
                if choice == "always":
                    live.trusted = True
            incoming.decide(True)
            console.print()
            await external_turn(incoming)

    try:
        try:
            notice = await session.deps_notice()
        except Exception:  # a failing notice must not break the chat
            notice = None
        if notice:
            console.print(Text(notice, style="h.warn"))
        while True:
            await serve_inbox()
            show_parts(session)
            try:
                question = console.input(Text(f"{g.PROMPT} ", style="h.user")).strip()
            except EOFError:
                break
            show_parts(session)  # what ended while the prompt waited
            await serve_inbox()
            if not question:
                continue
            if is_command(question):
                with console.status(copy.PLAIN_COMMAND_RUNNING) as busy:
                    reply = await session.run(
                        question, on_progress=lambda step: busy.update(Text(f"{step}…"))
                    )
                if reply.exit:
                    break
                if reply.task is not None:  # `/<skill>`: the command runs as a task
                    console.print()
                    await user_turn(reply.task)
                    continue
                if reply.inspect:
                    report = _inspect_now(session.log) if has_tasks else None
                    if report:
                        typer.launch(report.resolve().as_uri())
                    else:
                        console.print(copy.PLAIN_NO_REPORT)
                step: CommandReply | None = reply
                while step is not None:  # a choice can open the next one (model → effort)
                    if step.reset:
                        has_tasks = False
                    show_reply(step)
                    step = await next_step(session, step)
                continue
            console.print()
            await user_turn(question)
    finally:
        if live is not None:
            while not inbox.empty():
                inbox.get_nowait().decide(False, copy.PLAIN_SESSION_CLOSED)
            live.close()


def _inspect_now(log: SessionLogger) -> Path | None:
    try:
        return write_report(log.path)
    except (OSError, ValueError) as exc:
        errors.print(Text(copy.report_failed(exc), style="h.warn"))
        return None


async def next_step(session: ChatSession, reply: CommandReply) -> CommandReply | None:
    """Next step of a command in plain flow: pick from a numbered list, type a key hidden."""
    try:
        if reply.picker is not None:
            choice = pick(reply.picker)
            if choice is None:
                return None
            return await session.choose(choice.kind or reply.picker.kind, choice.value)
        if reply.key is not None:
            console.print(Text(reply.key.prompt, style="h.muted"))
            # Hidden on a terminal; a pipe (test, script) has no echo anyway.
            key = console.input(copy.PLAIN_KEY_PROMPT, password=sys.stdin.isatty())
            return await session.save_key(reply.key.provider, key) if key.strip() else None
        if reply.login:
            return await session.login(
                on_url=lambda url: console.print(copy.open_browser_failed(url))
            )
    except EOFError:
        return None
    return None


def pick(picker: Picker) -> Choice | None:
    """Shows the list as a numbered table; rows that cannot be picked have no number."""
    table = Table(title=picker.title, title_justify="left", show_header=False, box=None)
    numbered: list[Choice] = []
    group = ""
    for choice in picker.choices:
        if choice.group and choice.group != group:
            group = choice.group
            table.add_row("", Text(group, style="bold"), "")
        number = ""
        if choice.enabled:
            numbered.append(choice)
            number = str(len(numbered))
        mark = g.SELECTED if choice.current else " "
        table.add_row(f"{mark} {number}", Text(choice.label), Text(choice.detail, style="h.muted"))
    console.print(table)
    while True:
        answer = console.input(copy.PLAIN_PICK_PROMPT).strip()
        if not answer:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(numbered):
            return numbered[int(answer) - 1]
        console.print(copy.PLAIN_PICK_UNKNOWN)


def show_reply(reply: CommandReply) -> None:
    if reply.theme is not None:
        use_theme(reply.theme)
    if reply.clipboard is not None and not copy_text(reply.clipboard):
        console.print(Text(copy.PLAIN_CLIPBOARD_FAILED, style="h.warn"))
        console.print(Text(reply.clipboard))
    for role, text in reply.transcript:
        if role == copy.PLAIN_ROLE_USER:
            console.print(Text.assemble((f"{g.PROMPT} ", "h.user"), safe_display(text)))
        else:
            console.rule(f"[h.agent]{role}", align="left")
            console.print(Markdown(safe_display(text)))
    if reply.text:
        if reply.transcript:
            console.rule(style="h.muted")
        console.print(Markdown(safe_display(reply.text)))


@app.command(hidden=True, help=copy.HELP_CMD_CHAT)
def chat(
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    allow: AllowOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    plain: PlainOption = False,
    continue_: ContinueOption = False,
) -> None:
    """Old name for the bare command."""
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    run_chat(config, plain=plain, resume=continue_, allow=allow)


@app.command(hidden=True, help=copy.HELP_CMD_ASK)
def ask(
    question: Annotated[
        str, typer.Argument(metavar=copy.META_QUESTION, help=copy.HELP_ARG_QUESTION)
    ],
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    allow: AllowOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
) -> None:
    """Old name: one task in conversation form."""
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    run_once(question, config, quiet=False, allow=allow)


# ---------------------------------------------------------------- info


def fetch_models(provider: Provider) -> list[ModelInfo]:
    async def run() -> list[ModelInfo]:
        async with httpx.AsyncClient(timeout=30) as http:
            return await list_models(provider, http)

    return run_async(run)


@app.command(help=copy.HELP_CMD_MODELS)
def models(
    provider_name: Annotated[
        str | None, typer.Argument(metavar=copy.META_PROVIDER, help=copy.HELP_ARG_PROVIDER)
    ] = None,
) -> None:
    """Models and effort levels of a provider."""
    settings = load_settings()
    try:
        current = get_provider(provider_name or settings.provider)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc), param_hint=copy.HINT_PROVIDER) from exc
    table = Table(title=copy.models_title(current.name), title_justify="left")
    for column in copy.MODELS_COLUMNS:
        table.add_column(column)
    found = fetch_models(current)
    notes = any(m.description for m in found)
    if notes:
        table.add_column(copy.MODELS_NOTE_COLUMN)  # e.g. an OpenCode model's API format, "free"
    for m in found:
        chosen = m.slug == settings.model and current.name == settings.provider
        mark = f"{g.SELECTED} " if chosen else ""
        row = [f"{mark}{current.name}/{m.slug}", m.display_name]
        row.append(", ".join(e.name for e in m.efforts) or copy.EMPTY_VALUE)
        table.add_row(*row, *([short(m.description, 40)] if notes else []))
    console.print(table)


@app.command(help=copy.HELP_CMD_SCORECARD)
def scorecard(
    refresh: Annotated[
        bool, typer.Option("--refresh", help=copy.HELP_OPT_SCORECARD_REFRESH)
    ] = False,
) -> None:
    """Model scorecard: shows the stored one; `--refresh` rebuilds it (the only path that
    reads the web and calls a model, on the `refine` role model when one is set)."""
    if not refresh:
        stored = model_scorecard.load_cache()
        if stored is None:
            console.print(copy.SCORECARD_NONE)
            return
        notice = "" if stored.fresh() else copy.SCORECARD_STALE
        console.print(Markdown(safe_display(copy.scorecard_panel(stored, notice))))
        return
    settings = load_settings()
    target = refine_target(settings)
    current = get_provider(target.provider)
    ready = [p for p in PROVIDERS.values() if not p.local and readiness(p)[0]]

    async def build() -> model_scorecard.Refresh | None:
        async with httpx.AsyncClient(timeout=120) as http:
            lists = await asyncio.gather(
                *(list_models(p, http) for p in ready), return_exceptions=True
            )
            served = {
                p.name: [m.slug for m in found]
                for p, found in zip(ready, lists, strict=True)
                if not isinstance(found, BaseException)
            }
            candidates = model_scorecard.candidates_from([p.name for p in ready], served)
            if not candidates:
                return None
            llm = make_llm(current, target.model, target.effort, http)
            with console.status(copy.SCORECARD_FETCHING) as busy:
                steps = {
                    "fetch": copy.SCORECARD_FETCHING,
                    "extract": copy.SCORECARD_EXTRACTING,
                    "verify": copy.SCORECARD_VERIFYING,
                }
                done = await model_scorecard.refresh(
                    llm,
                    candidates,
                    extractor=target.label,
                    price_of=(target.provider, target.model),
                    on_progress=lambda code: busy.update(Text(f"{steps[code]}…")),
                )
                with contextlib.suppress(Exception):
                    await capability.refresh_openrouter()  # best effort; the card still shows
                return done

    done = run_async(build)
    if done is None:
        console.print(copy.SCORECARD_NO_CANDIDATES)
        return
    if done.card is None:
        errors.print(Text(copy.scorecard_failure(done), style="h.error"))
        raise typer.Exit(1)
    console.print(
        Markdown(safe_display(copy.scorecard_panel(done.card, copy.scorecard_notice(done))))
    )
    if done.usage is not None:
        console.print(copy.scorecard_cost(done))


def refine_target(settings: Settings) -> Target:
    """The model of the `refine` role when the user named one, else the saved main model."""
    named = settings.roles.get("refine") if isinstance(settings.roles, dict) else None
    if isinstance(named, str):
        with contextlib.suppress(ValueError):
            return parse_target(named)
    return Target(settings.provider, settings.model, settings.effort)


def show_live_sessions() -> None:
    found = asyncio.run(live_sessions())
    if not found:
        console.print(copy.SESSIONS_LIVE_NONE)
        return
    table = Table(title=copy.SESSIONS_LIVE_TITLE, title_justify="left")
    for column in copy.SESSIONS_LIVE_COLUMNS:
        table.add_column(column)
    for entry, status in found:
        state = copy.sessions_live_state(bool(status.get("busy")), int(status.get("queued") or 0))
        table.add_row(
            entry.live_id,
            state,
            entry.root,
            str(status.get("label") or ""),
            str(status.get("session_id") or ""),
        )
    console.print(table)
    console.print(Text(copy.SESSIONS_LIVE_SEND_HINT))


@app.command(help=copy.HELP_CMD_SESSIONS)
def sessions(
    live: Annotated[bool, typer.Option("--live", help=copy.HELP_OPT_ONLY_LIVE)] = False,
) -> None:
    """Sessions of this project."""
    if live:
        show_live_sessions()
        return
    root = project_root()
    folder = sessions_dir(root)
    found = list_sessions(folder) if folder.is_dir() else []
    if not found:
        console.print(copy.SESSIONS_NONE)
        return
    table = Table(title=copy.sessions_title(root), title_justify="left")
    for column in copy.SESSIONS_COLUMNS:
        table.add_column(column)
    for i, s in enumerate(found[:20], start=1):
        task = s.first_task.replace("\n", " ")
        table.add_row(str(i), f"{s.updated:%d.%m %H:%M}", str(s.turns), task[:70])
    console.print(table)
    console.print(Text(copy.SESSIONS_HINT))


@app.command(help=copy.HELP_CMD_SEND)
def send(
    live_id: Annotated[str, typer.Argument(metavar=copy.META_LIVE_ID, help=copy.HELP_ARG_LIVE_ID)],
    message: Annotated[str, typer.Argument(metavar=copy.META_MESSAGE, help=copy.HELP_ARG_MESSAGE)],
    no_wait: Annotated[bool, typer.Option("--no-wait", help=copy.HELP_OPT_NO_WAIT)] = False,
    output_format: Annotated[
        str, typer.Option("--output-format", help=copy.HELP_OPT_OUTPUT_FORMAT_SEND)
    ] = "text",
    sender: Annotated[str, typer.Option("--from", help=copy.HELP_OPT_SENDER)] = "cli",
) -> None:
    """Sends a message to an open chat; it runs as a task if the user accepts."""
    if output_format not in ("text", "json"):
        raise typer.BadParameter(copy.choose_one(("text", "json")), param_hint="--output-format")

    async def go() -> LiveReply:
        entry = await find_live(live_id)
        return await send_message(entry, message, sender=sender, wait=not no_wait)

    try:
        reply = asyncio.run(go())
    except LiveError as exc:
        errors.print(Text(copy.failure_line(exc), style="h.error"))
        raise typer.Exit(1) from exc
    failed = reply.kind in {"rejected", "error"} or bool(reply.result and reply.result["is_error"])
    if output_format == "json":
        payload = reply.result or {"type": reply.kind, "reason": reply.reason}
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    elif reply.result is not None:
        print(reply.result.get("result") or "", flush=True)
        if failed:
            detail = str(reply.result.get("error") or "")
            errors.print(Text(copy.send_failed(copy.FAILED, detail), style="h.error"))
    elif failed:
        label = copy.DENIED if reply.kind == "rejected" else copy.FAILED
        errors.print(Text(copy.send_failed(label, reply.reason or ""), style="h.error"))
    else:
        console.print(copy.SEND_QUEUED if reply.kind == "queued" else copy.SEND_ACCEPTED)
    if failed:
        raise typer.Exit(1)


# ---------------------------------------------------------------- login


@app.command(name="trust-hooks", help=copy.HELP_CMD_TRUST_HOOKS)
def trust_hooks_command() -> None:
    """Approves this project's hooks (path + content digest); a change needs a new grant."""
    root = project_root()
    commands = trust_project_hooks(root)
    if commands:
        console.print(copy.TRUST_HOOKS_DONE)
        for command in commands:
            console.print(Text(f"  {safe_display(command)}"))
        console.print(Text(copy.TRUST_HOOKS_SCRIPTS, style="h.muted"))
    else:
        console.print(copy.TRUST_HOOKS_NONE)


@app.command(name="login", help=copy.HELP_CMD_LOGIN)
def login_command() -> None:
    """ChatGPT login: opens the browser, saves the token once allowed."""
    console.print(copy.LOGIN_BROWSER_OPENING)
    try:
        credentials = login(on_url=lambda url: console.print(copy.open_browser_failed(url)))
    except AuthError as e:
        console.print(Text(copy.login_error(e), style="h.error"))
        raise typer.Exit(1) from e
    console.print(Text(copy.login_succeeded(credentials.email), style="h.ok"))


@app.command(help=copy.HELP_CMD_LOGOUT)
def logout() -> None:
    """Deletes the ChatGPT login from this machine."""
    if CHATGPT_CREDENTIALS.exists():
        CHATGPT_CREDENTIALS.unlink()
        console.print(copy.LOGOUT_DONE)
    else:
        console.print(copy.LOGOUT_NONE)


# ---------------------------------------------------------------- demo and replay


@app.command(help=copy.HELP_CMD_DEMO)
def demo(
    delay: Annotated[float, typer.Option(help=copy.HELP_OPT_DEMO_DELAY)] = 0.8,
    tui: Annotated[bool, typer.Option("--tui", help=copy.HELP_OPT_DEMO_TUI)] = False,
) -> None:
    """Runs the scripted scenario on the fake model: loop, tool, error and log together."""
    root = DEMO_ROOT
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text(DEMO_PYPROJECT, encoding="utf-8")
    console.print(Text(copy.start_line(DEMO_PROVIDER.label, root), style="h.muted"))
    _run_demo(root, delay, tui)


def _run_demo(root: Path, delay: float, tui: bool) -> None:
    async def no_models(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError(copy.PLAIN_NO_MODELS)

    session = ChatSession(
        root=root,
        anatomy=get_preset("files"),  # the scenario calls read_file
        provider=DEMO_PROVIDER,
        model=DEMO_PROVIDER.label,
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(DEMO_SCRIPT),
        load_models=no_models,
        load_prompt=build_instructions,
        sessions_dir=sessions_dir(root),
    )
    if tui:
        from openhood.cli.tui import HarnessApp

        HarnessApp(session, initial_task=DEMO_TASK).run()
        return
    agent, log = session.agent, session.log

    async def run() -> None:
        stream = agent.run(DEMO_TASK)
        send: bool | str | None = None
        try:
            while True:
                event = await stream.asend(send)
                log.write(event)
                render(console, event)
                send = None
                if isinstance(event, PermissionRequested):
                    send = _permission(agent, event, interactive=True)
                await asyncio.sleep(delay)
        except StopAsyncIteration:
            pass

    asyncio.run(run())
    console.print()
    console.print(Text(copy.session_log_line(log.path)))
    console.print(Text(copy.report_line(write_report(log.path))))


@app.command(help=copy.HELP_CMD_REPLAY)
def replay(
    path: Annotated[Path, typer.Argument(metavar=copy.META_LOG, help=copy.HELP_ARG_LOG)],
) -> None:
    """Replays a recorded session on the same screen as live."""
    try:
        events = read_session(path)
    except (OSError, ValueError) as exc:
        console.print(Text(copy.replay_failed(exc), style="h.error"))
        raise typer.Exit(1) from exc
    if not events:
        broken = path.stat().st_size > 0 and bool(path.read_text(encoding="utf-8").strip())
        console.print(Text(copy.LOG_BROKEN if broken else copy.REPLAY_EMPTY, style="h.error"))
        raise typer.Exit(1)
    completed_steps: set[tuple[int, int]] = set()
    turn_index = 0
    for event in events:
        if isinstance(event, TaskStarted):
            turn_index += 1
        elif isinstance(event, ModelReplied):
            completed_steps.add((turn_index, event.step))

    turn_index = 0
    partial_step: tuple[int, int] | None = None

    def close_partial() -> None:
        nonlocal partial_step
        if partial_step is not None:
            console.print()
            partial_step = None

    for event in events:
        if isinstance(event, TaskStarted):
            close_partial()
            turn_index += 1
        if isinstance(event, ModelReasoningDelta):
            continue  # the whole reasoning is drawn with ModelReplied
        if isinstance(event, ModelTextDelta):
            key = (turn_index, event.step)
            if partial_step is not None and partial_step != key:
                close_partial()
            if key in completed_steps or not event.text:
                continue
            if partial_step is None:
                console.rule(
                    f"[h.warn.strong]{copy.plain_replay_partial(event.step)}[/]", align="left"
                )
                partial_step = key
            console.print(Text(event.text), end="", soft_wrap=True)
            continue
        close_partial()
        render(console, event)
    close_partial()


# ---------------------------------------------------------------- eval


def show_eval(results: list[TaskResult]) -> None:
    console.print()
    summaries = summarize(results)
    console.print(summary_table(summaries))
    if (costs := model_cost_table(summaries)) is not None:
        console.print(costs)
    if len({r.task_id for r in results}) > 1 or len({r.variant for r in results}) > 1:
        console.print(task_table(results))


def locate_tasks_dir(path: Path) -> Path:
    """A relative task folder that is not under the cwd is looked up next to the source tree,
    so `openhood eval` works from any folder of a checkout."""
    if path.is_dir() or path.is_absolute():
        return path
    beside = Path(__file__).resolve().parents[3] / path
    return beside if beside.is_dir() else path


def arm_label(config: RunConfig) -> str:
    """Name of an experiment arm: model, anatomy and (when set) effort."""
    effort = f" #{config.effort}" if config.effort else ""
    return f"{config.provider.name}/{config.model} · {config.anatomy.name}{effort}"


def role_factory(config: RunConfig, http: httpx.AsyncClient) -> Callable[[], RoleRouter]:
    """A fresh role router per eval run: its own ledger and spending. Roles come from the product
    defaults, never the personal settings, so an arm does not depend on who ran it."""
    parsed = parse_config({}, {}, {})
    main = Target(config.provider.name, config.model, config.effort)
    return lambda: RoleRouter(
        parsed,
        main=lambda: main,
        client=lambda t: make_llm(get_provider(t.provider), t.model, t.effort, http),
        ready=lambda name: readiness(get_provider(name)),
    )


def show_headroom(files: list[Path]) -> None:
    """`eval --headroom`: oracle routing gain from existing results; no model calls."""
    results: list[TaskResult] = []
    for path in files:
        try:
            results += read_results(path)
        except (OSError, ValueError, TypeError) as exc:
            console.print(Text(copy.headroom_unreadable(path, exc), style="h.error"))
            raise typer.Exit(1) from exc
    try:
        check_arms(results)
    except MixedArms as exc:
        console.print(Text(copy.headroom_mixed_arms(str(exc)), style="h.error"))
        raise typer.Exit(1) from exc
    found = headroom(results)
    if found is None:
        console.print(Text(copy.HEADROOM_NOTHING, style="h.warn"))
        raise typer.Exit(1)
    if found.insufficient:
        console.print(Text(copy.headroom_insufficient(found.repeats), style="h.warn"))
        raise typer.Exit(1)
    console.print(headroom_table(found))
    if found.cost_saving is None:
        console.print(Text(copy.HEADROOM_COST_UNKNOWN, style="h.muted"))
    verdict = copy.HEADROOM_JUSTIFIED if found.justified else copy.HEADROOM_NOT_JUSTIFIED
    console.print(Text(verdict, style="h.ok" if found.justified else "h.warn"))


@app.command(name="eval", help=copy.HELP_CMD_EVAL, epilog=copy.HELP_CMD_EVAL_EPILOG)
def eval_command(
    tasks_dir: Annotated[
        Path, typer.Argument(metavar=copy.META_TASKS_DIR, help=copy.HELP_ARG_TASKS_DIR)
    ] = Path("tasks"),
    models: Annotated[
        list[str] | None,
        typer.Option("--model", "-m", help=copy.HELP_OPT_EVAL_MODEL),
    ] = None,
    anatomies: Annotated[
        list[str] | None,
        typer.Option("--anatomy", help=copy.help_opt_eval_anatomy(PRESETS)),
    ] = None,
    effort: EffortOption = None,
    repeat: Annotated[
        int, typer.Option("--repeat", "-n", min=1, help=copy.HELP_OPT_EVAL_REPEAT)
    ] = 1,
    max_steps: Annotated[
        int, typer.Option("--max-steps", min=1, help=copy.HELP_OPT_EVAL_MAX_STEPS)
    ] = 20,
    only: Annotated[list[str] | None, typer.Option("--only", help=copy.HELP_OPT_EVAL_ONLY)] = None,
    report: Annotated[Path | None, typer.Option("--report", help=copy.HELP_OPT_EVAL_REPORT)] = None,
    watch_live: Annotated[bool, typer.Option("--watch", help=copy.HELP_OPT_EVAL_WATCH)] = False,
    headroom_files: Annotated[
        list[Path] | None, typer.Option("--headroom", help=copy.HELP_OPT_EVAL_HEADROOM)
    ] = None,
) -> None:
    """Experiment: tasks × (model × layers) × repeats, scored by hidden tests."""
    if headroom_files:
        show_headroom(headroom_files)
        return
    if report is not None:
        try:
            show_eval(read_results(report))
        except (OSError, ValueError, TypeError) as exc:
            console.print(Text(copy.eval_unreadable(exc), style="h.error"))
            raise typer.Exit(1) from exc
        return
    tasks_dir = locate_tasks_dir(tasks_dir)
    if not tasks_dir.is_dir():
        raise typer.BadParameter(copy.not_a_folder(tasks_dir), param_hint=copy.HINT_TASKS_DIR)
    tasks = find_tasks(tasks_dir, only or ())
    if not tasks:
        raise typer.BadParameter(copy.no_tasks(tasks_dir))
    configs = [
        resolve_config(model, effort, anatomy, personal_arm=False)
        for model in (models or [None])
        for anatomy in (anatomies or [None])
    ]
    for config in configs:
        ready, why = readiness(config.provider)
        if not ready:
            console.print(Text(copy.provider_not_ready(config.provider.name, why), style="h.error"))
            raise typer.Exit(1)
    out_dir = EVALS_HOME / f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    total = len(tasks) * len(configs) * repeat
    console.print(Text(copy.eval_plan(len(tasks), len(configs), repeat, total), style="h.muted"))

    panel = WatchServer(out_dir) if watch_live else None
    if panel is not None:
        url = panel.start()
        console.print(Text(copy.panel_open_line(url), style="h.muted"))
        open_in_browser(url)

    async def run() -> list[TaskResult]:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as http:
            variants = [
                Variant(
                    label=arm_label(c),
                    anatomy=c.anatomy,
                    make_llm=lambda c=c: make_llm(c.provider, c.model, c.effort, http),
                    system_prompt=build_instructions(c.anatomy),
                    provider=c.provider.name,
                    model=c.model,
                    effort=c.effort,
                    roles=role_factory(c, http) if c.anatomy.model_roles else None,
                )
                for c in configs
            ]
            return await run_matrix(
                tasks,
                variants,
                out_dir,
                repeats=repeat,
                max_steps=max_steps,
                on_result=lambda r: console.print(result_line(r)),
            )

    try:
        results = run_async(run)
    except KeyboardInterrupt:
        console.print(Text(copy.EVAL_INTERRUPTED, style="h.warn"))
        try:
            results = read_results(out_dir) if (out_dir / "results.jsonl").exists() else []
        except (OSError, ValueError, TypeError):
            results = []
    if results:
        show_eval(results)
    console.print(Text(copy.eval_results(out_dir), style="h.muted"))


@app.command(name="watch", help=copy.HELP_CMD_WATCH)
def watch_command(
    folder: Annotated[
        Path | None, typer.Argument(metavar=copy.META_FOLDER, help=copy.HELP_ARG_WATCH_FOLDER)
    ] = None,
    evals: Annotated[bool, typer.Option("--evals", help=copy.HELP_OPT_WATCH_EVALS)] = False,
    port: Annotated[int, typer.Option(help=copy.HELP_OPT_WATCH_PORT)] = 0,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help=copy.HELP_OPT_WATCH_OPEN)
    ] = True,
) -> None:
    """Live panel: shows logs in the browser as they stream; follows the newest log.

    A single log opens that log (flow ledger, files table).
    """
    log = folder if folder is not None and folder.is_file() else None
    if log is not None and log.suffix != ".jsonl":
        raise typer.BadParameter(copy.not_a_log(log), param_hint=copy.HINT_LOG)
    target = (
        log.parent
        if log is not None
        else folder or (EVALS_HOME if evals else sessions_dir(project_root()))
    )
    panel = WatchServer(target)
    try:
        panel.start(port)
    except OSError as exc:
        console.print(Text(copy.panel_open_failed(exc), style="h.error"))
        raise typer.Exit(1) from exc
    url = panel.url_for(log) if log is not None else panel.url_for(None)
    console.print(copy.panel_open_line(url))
    console.print(Text(copy.watch_following(target), style="h.muted"))
    if open_browser:
        open_in_browser(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        panel.close()


def _resolve_web_session(
    model: str | None,
    effort: str | None,
    anatomy_name: str | None,
    permission_mode: str | None,
    skip_permissions: bool,
    demo: bool,
    ollama: bool,
    label: str,
) -> tuple[RunConfig, Path, Instructions]:
    """Setup shared by `serve` and `desktop`: config, readiness check, session, instructions."""
    if ollama and not (model or "").startswith("ollama/"):
        model = f"ollama/{model or 'llama3.2'}"
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    if not demo:
        ready, why = readiness(config.provider)
        if not ready:
            console.print(Text(copy.provider_not_ready(config.provider.name, why), style="h.error"))
            raise typer.Exit(1)
    root = start_session(
        copy.start_label_demo(label) if demo else copy.start_line(label, config.label)
    )
    settings = load_settings()
    prompt = personal_instructions(settings)(config.anatomy)
    styled = style_section(settings.style)
    prompt = prompt if styled is None else prompt.add(styled)
    return config, root, prompt


def _web_app_runner(
    config: RunConfig,
    root: Path,
    prompt: Instructions,
    demo: bool,
    host: str,
    port: int,
    server_box: list[Any] | None = None,
    token: str | None = None,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """Shared by `serve` and `desktop`: httpx + llm_factory + create_app + uvicorn.

    When `server_box` is given the built `uvicorn.Server` is appended to it; the caller can stop
    it (e.g. when the window closes) with `server.should_exit = True`.
    """

    async def run() -> None:
        import uvicorn

        from openhood.cli.web import create_app

        limits = LimitStore(PROVIDER_LIMITS_FILE)
        async with httpx.AsyncClient(timeout=120) as http:

            def llm_factory() -> LLMClient:
                if demo:
                    return ScriptedLLM(DEMO_SCRIPT)
                return observed(
                    make_llm(config.provider, config.model, config.effort, http), limits
                )

            web_app = create_app(
                config.anatomy,
                root,
                prompt,
                llm_factory,
                log_dir=sessions_dir(root),
                provider=DEMO_PROVIDER.name if demo else config.provider.name,
                model=None if demo else config.model,
                effort=None if demo else config.effort,
                permission_mode=config.permission_mode,
                token=token,
                port=port,
                loopback_only=is_loopback(host),
            )
            uvicorn_config = uvicorn.Config(web_app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(uvicorn_config)
            if server_box is not None:
                server_box.append(server)
            await server.serve()

    return run


@app.command(help=copy.HELP_CMD_SERVE)
def serve(
    host: Annotated[str, typer.Option(help=copy.HELP_OPT_HOST)] = "127.0.0.1",
    port: Annotated[int, typer.Option(help=copy.HELP_OPT_PORT)] = 8765,
    demo: Annotated[bool, typer.Option("--demo", help=copy.HELP_OPT_WEB_DEMO)] = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    ollama: Annotated[
        bool, typer.Option("--ollama", hidden=True, help=copy.HELP_OPT_OLLAMA)
    ] = False,
    token: Annotated[
        str | None, typer.Option("--token", hidden=True, envvar="OPENHOOD_SERVE_TOKEN")
    ] = None,
    watch_parent: Annotated[bool, typer.Option("--watch-parent", hidden=True)] = False,
) -> None:
    """Chat in the browser: one page + WebSocket over the same core loop.

    Provider and model are chosen as in the chat (-m provider/model, else the saved choice).
    Every connection is written to this project's session log, so the live panel and the map
    show browser chats too.
    """
    config, root, prompt = _resolve_web_session(
        model,
        effort,
        anatomy_name,
        permission_mode,
        skip_permissions,
        demo,
        ollama,
        copy.LABEL_WEB,
    )
    token = token or new_token()
    if not is_loopback(host):
        console.print(Text(copy.serve_open_network(host), style="h.warn"))
    console.print(Text(copy.serve_open(f"http://{host}:{port}/#token={token}"), style="h.ok"))
    box: list[Any] = []
    run = _web_app_runner(config, root, prompt, demo, host, port, box, token)
    if watch_parent:
        _stop_when_stdin_closes(box)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.print(copy.STOPPED)


def _stop_when_stdin_closes(server_box: list[Any]) -> None:
    """The desktop shell holds this process's stdin open. When the shell goes away (closed or
    crashed) the pipe closes, and the server stops cleanly instead of being left behind with the
    agent's background jobs."""

    # The watching thread blocks in a read on the pipe. On Windows, a child process that inherits
    # that same handle (every `git` call does) then blocks on it too. So the thread reads from its
    # own copy and the process's own stdin becomes the null device.
    pipe = os.dup(0)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)

    def watch() -> None:
        with os.fdopen(pipe, "rb") as source:
            source.read()  # returns only at end of input
        for server in server_box:
            server.should_exit = True

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def _demo_chat_session(http: httpx.AsyncClient, project: Path) -> ChatSession:
    """A session with the scripted model: what the demo runs and the shell's tests start."""

    async def no_models(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError(copy.PLAIN_NO_MODELS)

    return ChatSession(
        root=project,
        anatomy=get_preset("files"),  # the scenario calls read_file
        provider=DEMO_PROVIDER,
        model=DEMO_PROVIDER.label,
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(DEMO_SCRIPT),
        load_models=no_models,
        load_prompt=build_instructions,
        sessions_dir=sessions_dir(project),
    )


@app.command(hidden=True)
def sidecar(
    host: str = "127.0.0.1",
    port: int = 8765,
    token: Annotated[str | None, typer.Option(envvar="OPENHOOD_SIDECAR_TOKEN")] = None,
    demo: bool = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    project: Annotated[Path | None, typer.Option()] = None,
) -> None:
    """The Python side of the Electron desktop: `DesktopService` behind a token-guarded loopback
    API. The shell starts it, keeps its stdin open and closes it to stop it (so a crashed shell
    never leaves this process, or the agent's background jobs, behind). The token comes from
    `OPENHOOD_SIDECAR_TOKEN` (not argv, which `ps` shows) and is required. With `--port 0` the
    port is chosen here and printed as `OPENHOOD_SIDECAR_PORT=<n>` on stdout."""
    from openhood.cli.desktop.projects import PROJECTS_FILE, load_projects
    from openhood.cli.desktop.service import DesktopService
    from openhood.cli.desktop.sidebar import PINS_FILE

    if project is not None and not project.is_dir():
        raise typer.BadParameter(copy.DESKTOP_PROJECT_MISSING, param_hint="--project")
    if project is not None and is_unsafe_root(project):
        raise typer.BadParameter(copy.HOME_FOLDER_REFUSED, param_hint="--project")
    if not token:
        raise typer.BadParameter(copy.DESKTOP_TOKEN_MISSING, param_hint="OPENHOOD_SIDECAR_TOKEN")
    listener = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    try:
        listener.bind((host, port))
    except OSError as exc:
        raise typer.BadParameter(copy.error_text(exc), param_hint="--port") from exc
    port = listener.getsockname()[1]
    print(f"OPENHOOD_SIDECAR_PORT={port}", flush=True)
    if demo:
        root = project or start_session(copy.start_label_demo(copy.LABEL_DESKTOP))
        config = None
    else:
        config, found, _ = _resolve_web_session(
            model, effort, anatomy_name, permission_mode, skip_permissions, False, False,
            copy.LABEL_DESKTOP,
        )  # fmt: skip
        recent = next((p.path for p in load_projects(PROJECTS_FILE) if p.exists), None)
        root = project or recent or found

    box: list[Any] = []
    _stop_when_stdin_closes(box)

    async def run() -> None:
        import uvicorn

        from openhood.cli.desktop.api import create_desktop_app

        async with httpx.AsyncClient(timeout=120) as http:

            def build(folder: Path) -> ChatSession:
                if config is None:
                    return _demo_chat_session(http, folder)
                return chat_session(folder, config, http)

            service = DesktopService(
                build(root),
                lambda: build(root),
                make_session_in=build,
                projects_file=None if demo else PROJECTS_FILE,
                pins_file=None if demo else PINS_FILE,
            )
            server = uvicorn.Server(
                uvicorn.Config(
                    create_desktop_app(service, token, port),
                    host=host,
                    port=port,
                    log_level="warning",
                )
            )
            box.append(server)
            await service.reload()
            try:
                await server.serve(sockets=[listener])
            finally:
                await service.aclose()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.print(copy.STOPPED)


@app.command(name="inspect", help=copy.HELP_CMD_INSPECT)
def inspect_session(
    path: Annotated[Path, typer.Argument(metavar=copy.META_LOG, help=copy.HELP_ARG_LOG)],
    output: Annotated[Path | None, typer.Option(help=copy.HELP_OPT_INSPECT_OUTPUT)] = None,
    open_browser: Annotated[bool, typer.Option("--open", help=copy.HELP_OPT_INSPECT_OPEN)] = False,
) -> None:
    """Builds the offline inspection page from a JSONL session log."""
    try:
        report = write_report(path, output)
    except (OSError, ValueError) as exc:
        console.print(Text(copy.report_failed(exc), style="h.error"))
        raise typer.Exit(1) from exc
    console.print(Text(copy.report_line(report)))
    if open_browser:
        typer.launch(report.resolve().as_uri())


def main() -> None:
    make_undumpable()  # child commands must not read this process's environment via /proc
    # On Windows, keep Turkish letters intact when output goes to a pipe or file.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        moved = migrate_home()
    except OSError as exc:  # when it cannot move, the old folder stays and the new one starts empty
        moved = copy.home_move_failed(exc)
    if moved:
        errors.print(Text(moved, style="h.muted"))
    with contextlib.suppress(OSError):  # a read-only home must not stop even `--help`
        private_dir(OPENHOOD_HOME)  # chats and prompts are for the owner only
    app()
