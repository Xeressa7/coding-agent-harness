"""Giriş noktası: komut satırı (Typer).

Alışılmış kodlama ajanı CLI'larının biçimi:

    harness                  etkileşimli sohbet (terminalde tam ekran, boruda sade)
    harness -p "soru"        tek seferlik görev; yalnız cevap yazılır (betiklerde kullanılır)
    harness -c               bu projenin son oturumuna devam
    harness -m sağlayıcı/model   bu koşu için başka model (ör. opencode-go/glm-5.3)
    harness models [sağlayıcı]   modeller ve effort seviyeleri
    harness sessions | login | logout | inspect | replay | demo

Sağlayıcı bağlama, model/effort/anatomi seçimi sohbetin içindedir (`/connect`,
`/model`, `/effort`, `/anatomy`) ve kalıcıdır. `ask` ve `chat` eski adlarıyla da çalışır.
"""

import asyncio
import json
import queue
import secrets
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table
from rich.text import Text
from rich.theme import ThemeStackError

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
    is_command,
    refine_choice,
    refine_picker,
)
from openhood.cli.complexity import ANATOMY_BY_COMPLEXITY, classify_complexity, effort_for
from openhood.cli.eval_report import result_line, summary_table, task_table
from openhood.cli.headless import OUTPUT_FORMATS, result_object
from openhood.cli.inspector import (
    code_blocks_summary,
    compaction_summary,
    intervention_summary,
    summary_items,
    write_report,
)
from openhood.cli.live import Incoming, LiveServer, agent_task, turn_result
from openhood.cli.render import ask_message, ask_permission, live_outcome, render
from openhood.cli.themes import palette_for, rich_theme
from openhood.cli.watch import WatchServer
from openhood.core.agent import Agent
from openhood.core.anatomy import (
    DEFAULT_PRESET,
    PRESETS,
    Anatomy,
    get_preset,
    is_product_default,
)
from openhood.core.config import (
    DEFAULT_SESSIONS_HOME,
    OPENHOOD_HOME,
    Settings,
    find_project_root,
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
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.instructions import (
    Instructions,
    build_instructions,
    style_section,
    user_section,
)
from openhood.core.permissions import PermissionMode
from openhood.core.session_log import SessionLogger, list_sessions, read_session
from openhood.environments.live_client import (
    LiveError,
    LiveReply,
    find_live,
    live_sessions,
    run_dir,
    send_message,
)
from openhood.llm.base import LLMClient, LLMError, ModelInfo
from openhood.llm.chatgpt_auth import DEFAULT_PATH as CHATGPT_CREDENTIALS
from openhood.llm.chatgpt_auth import AuthError, login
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
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ImageAttachment, ToolCall
from openhood.tools.ask_user import pick_answer
from openhood.tools.base import short

app = typer.Typer(
    help="Openhood: kaputu açık kodlama ajanı — içi görünen, katmanları açılıp kapanan, ölçülen.",
    no_args_is_help=False,
)
console = Console(theme=rich_theme(palette_for(None)))
errors = Console(stderr=True, theme=rich_theme(palette_for(None)))


def use_theme(name: str | None) -> None:
    """Sade akışın renkleri; NO_COLOR tanımlıysa Rich zaten renksiz yazar."""
    for out in (console, errors):
        with suppress(ThemeStackError):
            out.pop_theme()  # önceki seçim; temel tema yerinde kalır
        out.push_theme(rich_theme(palette_for(name)))


SESSIONS_HOME = DEFAULT_SESSIONS_HOME
EVALS_HOME = OPENHOOD_HOME / "evals"
# Kullanıcının bütün projelerdeki talimatı (Claude Code'un ~/.claude/CLAUDE.md'si gibi).
USER_INSTRUCTIONS = OPENHOOD_HOME / "AGENTS.md"
# Ağ, giriş ya da sağlayıcı hatası: kullanıcıya gösterilir, yığın dökümü basılmaz.
FAILURES = (AuthError, LLMError, httpx.HTTPError)

DEMO_TASK = "Bu proje hangi Python sürümünü istiyor, bağımlılıkları neler?"
DEMO_PROVIDER = Provider(
    name="demo", label="Sahte model (hazır senaryo)", api="chat_completions", default_model="sahte"
)

# Sahte modelin senaryosu: önce yanlış dosya adı ister, hatayı görüp düzeltir,
# sonra okuduğu dosyaya dayanarak cevap verir.
DEMO_SCRIPT = [
    AssistantMessage(
        text="Önce proje ayarlarına bakayım.",
        tool_calls=(ToolCall(id="c1", name="read_file", arguments='{"path": "pyproject.yaml"}'),),
    ),
    AssistantMessage(
        text="Dosya yokmuş; Python projelerinde bu dosya .toml uzantılıdır.",
        tool_calls=(
            ToolCall(
                id="c2",
                name="read_file",
                arguments='{"path": "pyproject.toml", "start_line": 1, "end_line": 17}',
            ),
        ),
    ),
    AssistantMessage(
        text=(
            'Proje Python 3.12 veya üstünü istiyor (requires-python = ">=3.12"). '
            "Çalışma bağımlılıkları: httpx (HTTP), pydantic (veri doğrulama), "
            "rich (terminal çıktısı) ve typer (komut satırı)."
        )
    ),
]


# ---------------------------------------------------------------- ortak seçenekler

ModelOption = Annotated[
    str | None,
    typer.Option(
        "--model",
        "-m",
        help="Bu koşunun modeli: sağlayıcı/model (ör. opencode-go/glm-5.3) ya da yalnız model",
    ),
]
EffortOption = Annotated[str | None, typer.Option("--effort", help="Bu koşunun düşünme seviyesi")]
AnatomyOption = Annotated[
    str | None, typer.Option("--anatomy", help=f"Açık katmanlar: {', '.join(PRESETS)}")
]
PlainOption = Annotated[bool, typer.Option("--plain", help="Tam ekran yerine sade çıktı")]
ContinueOption = Annotated[
    bool, typer.Option("--continue", "-c", help="Bu projenin son oturumuna devam et")
]
PickSessionOption = Annotated[
    bool, typer.Option("--resume", "-r", help="Açılışta geçmiş oturumlardan birini seç")
]
AllowOption = Annotated[
    list[str] | None,
    typer.Option("--allow", help="Sormadan çalışacak araç (tekrarlanabilir); 'all' hepsini açar"),
]
PermissionModeOption = Annotated[
    str | None,
    typer.Option(
        "--permission-mode",
        help=f"İzin kipi: {', '.join(PermissionMode)}; bypassPermissions hiçbir şey sormaz",
    ),
]
SkipPermissionsOption = Annotated[
    bool,
    typer.Option(
        "--dangerously-skip-permissions", help="--permission-mode bypassPermissions ile aynı"
    ),
]


@dataclass(frozen=True)
class RunConfig:
    """Bu koşunun seçimleri: kayıtlı ayarlar + komut satırı bayrakları."""

    provider: Provider
    model: str
    effort: str | None
    anatomy: Anatomy
    max_steps: int = CHAT_STEP_LIMIT
    permission_mode: PermissionMode = PermissionMode.DEFAULT

    @property
    def label(self) -> str:
        return f"{self.provider.name} · {self.model} · effort: {self.effort or 'varsayılan'}"


def resolve_config(
    model: str | None,
    effort: str | None,
    anatomy: str | None,
    permission_mode: str | None = None,
) -> RunConfig:
    """Bayrak verilmeyen her seçim kayıttan gelir; bayraklar yalnız bu koşu içindir.

    `-m` sağlayıcı adıyla başlıyorsa (`opencode-go/glm-5.3`) sağlayıcı da değişir;
    OpenRouter'ın kendi `/`'lu adları için tam yol yazılır: `openrouter/openai/gpt-oss-120b`.
    """
    settings = load_settings()
    provider_name, model_name = settings.provider, settings.model
    if model:
        head, separator, rest = model.partition("/")
        if separator and head in PROVIDERS and rest:
            provider_name, model_name = head, rest
        else:
            model_name = model
    try:
        picked_provider = get_provider(provider_name)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc), param_hint="--model") from exc
    if effort:
        picked_effort = None if effort.casefold() in DEFAULT_EFFORT_WORDS else effort
    elif (provider_name, model_name) == (settings.provider, settings.model):
        picked_effort = settings.effort
    else:
        picked_effort = None  # başka model: kayıtlı effort onda olmayabilir
    return RunConfig(
        provider=picked_provider,
        model=model_name,
        effort=picked_effort,
        anatomy=pick_anatomy(anatomy or settings.anatomy or DEFAULT_PRESET),
        permission_mode=pick_permission_mode(permission_mode or settings.permission_mode),
    )


def pick_permission_mode(name: str | None) -> PermissionMode:
    try:
        return PermissionMode(name or PermissionMode.DEFAULT)
    except ValueError as exc:
        raise typer.BadParameter(
            f"'{name}' geçersiz; {', '.join(PermissionMode)} değerlerinden biri olmalı",
            param_hint="--permission-mode",
        ) from exc


def permission_flag(permission_mode: str | None, skip_permissions: bool) -> str | None:
    """`--dangerously-skip-permissions` is `--permission-mode bypassPermissions`."""
    if not skip_permissions:
        return permission_mode
    if permission_mode not in (None, PermissionMode.BYPASS):
        raise typer.BadParameter(
            "--dangerously-skip-permissions ile birlikte verilemez",
            param_hint="--permission-mode",
        )
    return PermissionMode.BYPASS


def pick_anatomy(name: str) -> Anatomy:
    try:
        return get_preset(name)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--anatomy") from exc


def start_session(label: str) -> Path:
    """Çalışma dizinini bulur; neyle ve nerede çalışıldığını yazar."""
    root = find_project_root(Path.cwd())
    console.print(Text(f"{label} · Çalışma dizini: {root}", style="h.muted"))
    return root


def sessions_dir(root: Path) -> Path:
    return project_sessions_dir(root, SESSIONS_HOME)


def chat_session(
    root: Path,
    config: RunConfig,
    http: httpx.AsyncClient,
    *,
    checkpoints: bool = True,
    personal: bool = True,
) -> ChatSession:
    """Gerçek modelle sohbet; model listesi ve istemci aynı HTTP bağlantısını paylaşır.

    `personal=False` (-p): cevap dili ve üslup kişisel ayardan okunmaz (dil kullanıcının
    mesajını izler); deney koşusunun talimatı makineden makineye değişmesin."""
    settings = load_settings()
    return ChatSession(
        root=root,
        anatomy=config.anatomy,
        provider=config.provider,
        model=config.model,
        effort=config.effort,
        make_llm=lambda provider, model, effort: make_llm(provider, model, effort, http),
        load_models=lambda provider: list_models(provider, http),
        load_limits=lambda provider: fetch_limits(provider, http),
        load_prompt=personal_instructions(settings) if personal else build_instructions,
        sessions_dir=sessions_dir(root),
        save_choice=remember,
        login=chatgpt_login,
        open_url=open_in_browser,
        theme=settings.theme,
        panel=settings.panel,
        thinking=settings.thinking,
        style=settings.style if personal else None,
        permission_mode=config.permission_mode,
        max_steps=config.max_steps,
        checkpoints=checkpoints,
        subagent_args=settings.subagent_args,
    )


def personal_instructions(settings: Settings) -> Callable[[Anatomy], Instructions]:
    """Kişisel ayarlı talimat: cevap dili, kendi taban dosyası, ~/.openhood/AGENTS.md.

    Kullanıcı dosyası oturum başında bir kez okunur (proje AGENTS.md'si gibi)."""
    base = Path(settings.system_prompt_file).expanduser() if settings.system_prompt_file else None
    if base is not None and not base.is_file():
        raise typer.BadParameter(f"system_prompt_file bulunamadı: {base}", param_hint="settings")
    user = user_section(USER_INSTRUCTIONS)

    def load(anatomy: Anatomy) -> Instructions:
        built = build_instructions(anatomy, settings.language, base_file=base)
        return built if user is None else built.add(user)

    return load


def open_in_browser(url: str) -> None:
    typer.launch(url)


def remember(session: ChatSession) -> None:
    """Sohbette yapılan seçim kalıcıdır: bir sonraki `harness` aynı seçimlerle açılır."""
    save_settings(
        load_settings().model_copy(
            update={
                "provider": session.provider.name,
                "model": session.model,
                "effort": session.effort,
                # Only a deliberate difference is stored: the product default follows releases.
                "anatomy": None if is_product_default(session.anatomy) else session.anatomy.name,
                "theme": session.theme,
                "panel": session.panel,
                "thinking": session.thinking,
                "style": session.style,
            }
        )
    )


async def chatgpt_login(on_url: Callable[[str], None]) -> str | None:
    """Tarayıcı girişi yerel sunucuda bekler; sohbet donmasın diye ayrı iş parçacığında."""
    credentials = await asyncio.to_thread(login, on_url=on_url)
    return credentials.email


def grant(session: ChatSession, allow: list[str] | None) -> None:
    """`--allow`: verilen araçlar bu çalıştırmada sormadan çalışır (yol denetimi yine geçerli).

    Oturum kaydı devam (`-c`, `/resume`) ya da anatomi değişse de izin korunur."""
    names = [spec.name for spec in session.tools.specs()]
    for name in allow or []:
        if name != "all" and name not in names:
            raise typer.BadParameter(
                f"'{name}' bu anatomide yok. Var olanlar: {', '.join(names) or '—'}",
                param_hint="--allow",
            )
    session.allow(list(allow or []))


def run_async[T](make: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Async işi çalıştırır; bilinen hatayı tek satırla yazıp çıkış koduyla bitirir."""
    try:
        return asyncio.run(make())
    except FAILURES as exc:
        errors.print(Text(f"Hata: {exc}", style="h.error"))
        raise typer.Exit(1) from exc
    except KeyboardInterrupt as exc:
        errors.print("Durduruldu.")
        raise typer.Exit(130) from exc


def version_callback(value: bool) -> None:
    if value:
        try:
            console.print(f"openhood {version('openhood')}")
        except PackageNotFoundError:
            console.print("openhood (kurulu sürüm bilinmiyor)")
        raise typer.Exit()


# ---------------------------------------------------------------- kök: sohbet / -p


@app.callback(invoke_without_command=True)
def root_command(
    ctx: typer.Context,
    prompt: Annotated[
        str | None,
        typer.Option("--print", "-p", help="Tek görev çalıştır, yalnız cevabı yaz ve çık"),
    ] = None,
    continue_: ContinueOption = False,
    pick_session: PickSessionOption = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    auto: Annotated[
        bool,
        typer.Option(
            "--auto", help="Görev karmaşıklığına göre effort+anatomiyi otomatik seç (yalnız -p)"
        ),
    ] = False,
    allow: AllowOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    plain: PlainOption = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--output-format",
            help="-p çıktı biçimi: text, json (tek nesne) ya da stream-json (olay satırları)",
        ),
    ] = "text",
    session_id: Annotated[
        str | None,
        typer.Option(
            "--session", help="-p ile bu kimlikli oturuma devam et (json çıktısındaki session_id)"
        ),
    ] = None,
    image: Annotated[
        list[Path] | None,
        typer.Option(
            "--image",
            "-i",
            help="-p görevine görsel ekle (tekrarlanabilir; PNG, JPEG, GIF, WebP)",
        ),
    ] = None,
    max_steps: Annotated[
        int,
        typer.Option(
            "--max-steps", min=1, help=f"Tur başı adım sınırı (varsayılan {CHAT_STEP_LIMIT})"
        ),
    ] = CHAT_STEP_LIMIT,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version", "-V", callback=version_callback, is_eager=True, help="Sürümü yaz"
        ),
    ] = False,
) -> None:
    """Komutsuz çağrı sohbet açar; -p ile tek seferlik görev çalıştırır."""
    use_theme(load_settings().theme)
    if ctx.invoked_subcommand is not None:
        return
    if auto and prompt is None:
        raise typer.BadParameter("--auto yalnız -p ile kullanılır", param_hint="--auto")
    if output_format not in OUTPUT_FORMATS:
        raise typer.BadParameter(
            f"{', '.join(OUTPUT_FORMATS)} değerlerinden biri olmalı", param_hint="--output-format"
        )
    if prompt is None and (output_format != "text" or session_id is not None):
        hint = "--output-format" if output_format != "text" else "--session"
        raise typer.BadParameter("yalnız -p ile verilir", param_hint=hint)
    if session_id is not None and continue_:
        raise typer.BadParameter("--continue ile birlikte verilemez", param_hint="--session")
    config = replace(
        resolve_config(
            model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
        ),
        max_steps=max_steps,
    )
    if prompt is not None:
        run_once(
            prompt,
            config,
            quiet=True,
            resume=continue_,
            allow=allow,
            images=load_images(image),
            output_format=output_format,
            session_id=session_id,
            auto=auto,
        )
    else:
        if image:
            raise typer.BadParameter("görsel yalnız -p ile verilir", param_hint="--image")
        run_chat(config, plain=plain, resume=continue_, allow=allow, pick=pick_session)


def load_images(paths: list[Path] | None) -> tuple[ImageAttachment, ...]:
    """`--image` dosyaları ek deposuna; okunamayan ya da görsel olmayan dosya hatadır."""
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
) -> None:
    """Tek görev. `quiet` (-p): cevap stdout'a, geri kalan her şey stderr'e.

    `output_format` json/stream-json: stdout'a yalnız JSON (bkz. headless.py)."""
    root = find_project_root(Path.cwd()) if quiet else start_session(config.label)
    if not quiet and config.permission_mode is PermissionMode.BYPASS:
        console.print(Text(BYPASS_WARNING, style="h.warn.strong"))
    if not quiet:
        console.rule("[h.user]Sen", align="left")
        console.print(Text(question))

    machine = output_format != "text"
    events: list[Event] = []
    log_path: Path | None = None
    failure: str | None = None

    def sink(event: Event) -> None:
        events.append(event)
        if output_format == "stream-json" and not isinstance(event, ContextAssembled):
            print(event.model_dump_json(), flush=True)

    async def run() -> TurnOutcome | None:
        nonlocal log_path, failure, config
        async with httpx.AsyncClient(timeout=120) as http:
            if auto:
                classify_llm = make_llm(
                    config.provider, config.model, effort_for(config.provider, "basit"), http
                )
                complexity = await classify_complexity(question, classify_llm)
                config = replace(
                    config,
                    effort=effort_for(config.provider, complexity),
                    anatomy=get_preset(ANATOMY_BY_COMPLEXITY[complexity]),
                )
                errors.print(
                    Text(
                        f"otomatik: karmaşıklık={complexity} · "
                        f"effort={config.effort or 'varsayılan'} · anatomi={config.anatomy.name}",
                        style="h.muted",
                    )
                )
            # tek tur: /undo yok; cevap dili kişisel ayara bağlı değil (deney koşusu)
            session = chat_session(root, config, http, checkpoints=False, personal=False)
            reply = session.resume_session(session_id) if session_id is not None else None
            if session_id is not None and (reply is None or not reply.reset):
                failure = reply.text if reply else f"'{session_id}' kimlikli oturum yok"
                errors.print(Text(f"Hata: {failure}", style="h.error"))
                return None
            if resume:
                session.resume_latest()
            log_path = session.log.path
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
                if not machine:
                    raise
                failure = str(exc)
                errors.print(Text(f"Hata: {exc}", style="h.error"))
                return None

    started = time.perf_counter()
    outcome = run_async(run)
    if machine:
        result = result_object(
            events,
            session_id=log_path.stem if log_path else session_id,
            log_path=str(log_path) if log_path else None,
            duration_ms=round((time.perf_counter() - started) * 1000),
            failure=failure,
        )
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result["is_error"]:
            raise typer.Exit(1)
        return
    finish = outcome.finish if outcome else None
    if failure is not None or (finish is not None and finish.reason in {"error", "cancelled"}):
        raise typer.Exit(1)


# ---------------------------------------------------------------- tur


@dataclass(frozen=True)
class TurnOutcome:
    finish: TaskFinished | None  # None: tur bitiş olayı yazılmadan kesildi
    report: Path | None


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
    """Bir turu çalıştırır, olayları kaydeder. Sade akışta konuşma, -p'de yalnız cevap yazar.

    `with_report=False`: HTML inceleme tur sonunda üretilmez (sohbette `/inspect` üretir).
    `sink`: her olay buraya da verilir; verilirse -p cevabı yazılmaz (çıktıyı sink'in sahibi yazar).
    """
    events: list[Event] = []
    report: Path | None = None
    streamed_text = ""
    stream_open = False
    thought_open = False  # düşünce özeti akıyor; sonraki çıktı yeni satırdan başlar
    thought_seen = False
    finish: TaskFinished | None = None

    def close_thought() -> None:
        nonlocal thought_open
        if thought_open:
            console.print()
            thought_open = False

    try:
        with console.status("Model bekleniyor…") as status:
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
                    # -p ve bypass: cevap yok, model varsayım yapar
                    send = None if quiet or agent.permissions.bypass else _question(event)
                elif isinstance(event, PromptRefined):
                    status.stop()
                    # -p ve bypass: İngilizce sürüm (listedeki ilk satır)
                    send = None if quiet or agent.permissions.bypass else _refine(event)
                elif quiet:
                    if (
                        sink is None
                        and isinstance(event, ModelReplied)
                        and not event.tool_calls
                        and event.text
                    ):
                        console.print(event.text, markup=False, highlight=False, soft_wrap=True)
                elif isinstance(event, ModelStarted):
                    streamed_text = ""
                    thought_seen = False
                    status.start()
                    status.update("Model bekleniyor…")
                elif isinstance(event, ToolStarted):
                    status.start()
                    status.update(f"{event.call.name} çalışıyor…")
                elif isinstance(event, ToolFinished):
                    # Araç çıktısı gizli kalır; ne yapıldığı ve sonucu tek satırda görünür.
                    status.stop()
                    console.print(tool_trace(event), soft_wrap=True)
                elif isinstance(event, ModelReasoningDelta) and event.text:
                    status.stop()
                    if not thought_open:
                        console.print(Text("düşünce · ", style="h.muted"), end="")
                        thought_open = thought_seen = True
                    console.print(Text(event.text, style="h.thought"), end="", soft_wrap=True)
                elif isinstance(event, ModelTextDelta) and event.text:
                    status.stop()
                    if not stream_open:
                        console.rule("[h.agent]Ajan", align="left")
                        stream_open = True
                    console.print(Text(event.text), end="", soft_wrap=True)
                    streamed_text += event.text
                elif isinstance(event, CodeBlocksSaved):
                    status.stop()
                    console.print(Text(code_blocks_summary(event), style="h.muted"))
                elif isinstance(event, ContextCompacted):
                    status.stop()
                    console.print(
                        Text(f"openhood · {compaction_summary(event)}", style="h.harness")
                    )
                elif isinstance(event, HarnessIntervened):
                    if event.layer == "checkpoint" and event.action == "save":
                        continue  # her turda olur; kayıtta ve panelde görünür
                    status.stop()
                    console.print(
                        Text(f"openhood · {intervention_summary(event)}", style="h.harness")
                    )
                elif isinstance(event, ModelReplied):
                    if event.reasoning and not thought_seen:
                        # Akış vermeyen adaptör: özet tamamlanmış yanıtla gelir.
                        status.stop()
                        console.print(Text("düşünce · ", style="h.muted"), end="")
                        console.print(Text(event.reasoning, style="h.thought"), soft_wrap=True)
                    if stream_open:
                        # Bazı sağlayıcılar son parçayı yalnız tamamlanmış mesajda verir.
                        if event.text.startswith(streamed_text):
                            console.print(
                                Text(event.text[len(streamed_text) :]), end="", soft_wrap=True
                            )
                        elif event.text:
                            console.print()
                            console.print("[dim]Tamamlanmış yanıt:[/]")
                            console.print(Markdown(event.text))
                        console.print()
                        stream_open = False
                    elif not event.tool_calls and event.text:
                        status.stop()
                        console.rule("[h.agent]Ajan", align="left")
                        console.print(Markdown(event.text))
    finally:
        if stream_open:
            console.print()
            console.print("[yellow]Yanıt tamamlanmadı.[/]")
        if events:
            report = _after_turn(events, log, quiet, with_report)
    return TurnOutcome(finish, report)


def tool_trace(event: ToolFinished) -> Text:
    line = live_outcome(event, find_project_root(Path.cwd()))
    return Text(f"  {line}", style="h.warn" if event.result.is_error else "h.muted")


def _question(event: QuestionAsked) -> str | None:
    """Modelin sorusu; numara seçeneği seçer, başka metin kendi cevabıdır, boş cevap yok."""
    console.print(Text(f"Ajan soruyor: {event.question}", style="h.agent"))
    for number, option in enumerate(event.options, 1):
        console.print(Text(f"  {number}. {option}", style="h.muted"))
    hint = "numara ya da kendi cevabın; boş: cevap yok" if event.options else "boş: cevap yok"
    try:
        typed = console.input(f"[h.muted]({hint})[/] › ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return pick_answer(typed, event.options)


def _refine(event: PromptRefined) -> str:
    """`prompt_refine` seçimi: numara ya da Enter (ilk satır); boş girdi kapanırsa yazılan metin."""
    picker = refine_picker(event)
    console.print(Text(picker.title, style="h.harness"))
    for number, choice in enumerate(picker.choices, 1):
        console.print(Text(f"  {number}. {choice.label}: ", style="h.muted"), Text(choice.detail))
    try:
        typed = console.input("[h.muted](numara; Enter: 1)[/] › ").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        return event.original
    index = int(typed) - 1 if typed.isdigit() else -1
    value = picker.choices[index].value if 0 <= index < len(picker.choices) else None
    return refine_choice(event, value)


def _permission(agent: Agent, event: PermissionRequested, *, interactive: bool) -> bool:
    """İzin sorusu. Soru sorulamayan modda (-p) güvenli taraf seçilir: reddedilir."""
    if not interactive:
        errors.print(
            Text(
                f"İzin gerekiyor, reddedildi: {event.call.name} "
                f"(önceden izin için: --allow {event.call.name})",
                style="h.warn",
            )
        )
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
        items = summary_items(events)
        console.print(Text(" · ".join(f"{label}: {value}" for label, value in items)))
        if any(isinstance(e, TaskFinished) and e.reason == "step_limit" for e in events):
            console.print(Text(STEP_LIMIT_HINT, style="h.warn"))
    if not with_report:
        return None
    try:
        report = write_report(log.path)
    except (OSError, ValueError) as exc:
        errors.print(Text(f"Rapor oluşturulamadı: {exc}", style="h.warn"))
        return None
    if not quiet:
        console.print(Text(f"İnceleme: {report}"))
        console.print(Text(f"Oturum kaydı: {log.path}"))
    return report


# ---------------------------------------------------------------- sohbet


def run_chat(
    config: RunConfig,
    *,
    plain: bool,
    resume: bool,
    allow: list[str] | None = None,
    pick: bool = False,
) -> None:
    """Terminal etkileşimliyse tam ekran; değilse (boru, --plain) sade akış."""
    if not plain and sys.stdin.isatty() and sys.stdout.isatty():
        from openhood.cli.tui import run_tui

        root = find_project_root(Path.cwd())

        def make(http: httpx.AsyncClient) -> ChatSession:
            session = chat_session(root, config, http)
            grant(session, allow)
            return session

        try:
            log_path = run_tui(make, resume=resume, pick=pick)
        except FAILURES as exc:
            errors.print(Text(f"Hata: {exc}", style="h.error"))
            raise typer.Exit(1) from exc
        if log_path.exists():
            console.print(Text(f"Oturum kaydı: {log_path}"))
        return
    root = start_session(config.label)
    if config.permission_mode is PermissionMode.BYPASS:
        console.print(Text(BYPASS_WARNING, style="h.warn.strong"))
    console.print("/model: model seç · /connect: sağlayıcı bağla · /help: komutlar · /exit: çıkış")
    console.print("Kayıt ve rapor, istemler ve dosya içerikleri gibi hassas veri içerebilir.")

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
                session.close()

    run_async(run)


async def plain_loop(session: ChatSession, live_folder: Path | None = None) -> None:
    """Plain chat loop. live_folder: registry folder of the live channel; None: no channel.

    Outside messages that arrive at the prompt are only announced; they are asked about
    once the user presses Enter."""
    has_turns = False  # rapor ancak bir tur kaydedildiyse üretilebilir
    running = False  # reported as "busy" on the live channel
    inbox: queue.SimpleQueue[Incoming] = queue.SimpleQueue()

    def on_message(incoming: Incoming) -> None:  # runs in the server thread
        inbox.put(incoming)
        console.print(
            Text(
                f"Dışarıdan mesaj bekliyor ({incoming.sender}) · sormak için Enter'a bas",
                style="h.warn",
            )
        )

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
            console.print(Text(f"Canlı kanal: {live.live_id}", style="h.muted"))
        except OSError:
            live = None

    async def user_turn(task: str) -> None:
        nonlocal running, has_turns
        running = True
        try:
            await run_turn(session.agent, task, session.log, with_report=False)
        finally:
            running = False
        has_turns = True  # rapor /inspect deyince üretilir

    async def external_turn(incoming: Incoming) -> None:
        nonlocal running, has_turns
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
        has_turns = True

    async def serve_inbox() -> None:
        """Pending outside messages in order: ask, then run the accepted ones as turns."""
        while live is not None:
            try:
                incoming = inbox.get_nowait()
            except queue.Empty:
                return
            if incoming.withdrawn:
                continue
            console.rule(f"[h.user]Dışarıdan ({incoming.sender})", align="left")
            console.print(Text(incoming.text))
            if not live.trusted and not session.permissions.bypass:
                try:
                    choice = ask_message(console, incoming.sender)
                except EOFError:
                    choice = "deny"
                if choice == "deny":
                    incoming.decide(False, "Kullanıcı reddetti")
                    continue
                if choice == "always":
                    live.trusted = True
            incoming.decide(True)
            console.print()
            await external_turn(incoming)

    try:
        try:
            notice = await session.deps_notice()
        except Exception:  # not gösterilemezse sohbet etkilenmesin
            notice = None
        if notice:
            console.print(Text(notice, style="h.warn"))
        while True:
            await serve_inbox()
            try:
                console.rule("[h.user]Sen", align="left")
                question = console.input("[h.user]> [/]").strip()
            except EOFError:
                break
            await serve_inbox()
            if not question:
                continue
            if is_command(question):
                with console.status("Komut çalışıyor…") as busy:
                    reply = await session.run(
                        question, on_progress=lambda step: busy.update(f"{step}…")
                    )
                if reply.exit:
                    break
                if reply.task is not None:  # `/<skill>`: komut görev olarak koşar
                    console.print()
                    await user_turn(reply.task)
                    continue
                if reply.inspect:
                    report = _inspect_now(session.log) if has_turns else None
                    if report:
                        typer.launch(report.resolve().as_uri())
                    else:
                        console.print("Henüz rapor yok.")
                step: CommandReply | None = reply
                while step is not None:  # liste seçimi bir sonrakini açabilir (model → effort)
                    if step.reset:
                        has_turns = False
                    show_reply(step)
                    step = await next_step(session, step)
                continue
            console.print()
            await user_turn(question)
    finally:
        if live is not None:
            while not inbox.empty():
                inbox.get_nowait().decide(False, "Oturum kapandı")
            live.close()


def _inspect_now(log: SessionLogger) -> Path | None:
    try:
        return write_report(log.path)
    except (OSError, ValueError) as exc:
        errors.print(Text(f"Rapor oluşturulamadı: {exc}", style="h.warn"))
        return None


async def next_step(session: ChatSession, reply: CommandReply) -> CommandReply | None:
    """Sade akışta komutun sıradaki adımı: liste numarayla seçilir, anahtar gizli girilir."""
    try:
        if reply.picker is not None:
            choice = pick(reply.picker)
            if choice is None:
                return None
            return await session.choose(choice.kind or reply.picker.kind, choice.value)
        if reply.key is not None:
            console.print(Text(reply.key.prompt, style="h.muted"))
            # Terminalde yazılan görünmez; boruda (test, betik) zaten yankı yoktur.
            key = console.input("Anahtar (boş: vazgeç): ", password=sys.stdin.isatty())
            return await session.save_key(reply.key.provider, key) if key.strip() else None
        if reply.login:
            return await session.login(
                on_url=lambda url: console.print(
                    f"Tarayıcı açılamadı; bu adresi tarayıcıya yapıştır:\n{url}"
                )
            )
    except EOFError:
        return None
    return None


def pick(picker: Picker) -> Choice | None:
    """Listeyi numaralı tablo olarak gösterir; seçilemeyen satırlar numarasızdır."""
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
        answer = console.input("Numara (boş: vazgeç): ").strip()
        if not answer:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(numbered):
            return numbered[int(answer) - 1]
        console.print("Listede böyle bir numara yok.")


def show_reply(reply: CommandReply) -> None:
    if reply.theme is not None:
        use_theme(reply.theme)
    if reply.clipboard is not None and not copy_text(reply.clipboard):
        console.print(Text("Panoya kopyalanamadı; metin aşağıda:", style="h.warn"))
        console.print(Text(reply.clipboard))
    for role, text in reply.transcript:
        console.rule(f"[{'h.user' if role == 'Sen' else 'h.agent'}]{role}", align="left")
        console.print(Markdown(text) if role == "Ajan" else Text(text))
    if reply.text:
        if reply.transcript:
            console.rule(style="h.muted")
        console.print(Markdown(reply.text))


@app.command(hidden=True)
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
    """Eski ad: `harness` ile aynı (etkileşimli sohbet)."""
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    run_chat(config, plain=plain, resume=continue_, allow=allow)


@app.command(hidden=True)
def ask(
    question: Annotated[str, typer.Argument(help="Modele sorulacak soru")],
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    allow: AllowOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
) -> None:
    """Eski ad: tek görev, konuşma biçiminde (-p'nin süslü hâli)."""
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    run_once(question, config, quiet=False, allow=allow)


# ---------------------------------------------------------------- bilgi


def fetch_models(provider: Provider) -> list[ModelInfo]:
    async def run() -> list[ModelInfo]:
        async with httpx.AsyncClient(timeout=30) as http:
            return await list_models(provider, http)

    return run_async(run)


@app.command()
def models(
    provider_name: Annotated[
        str | None, typer.Argument(help="Sağlayıcı (verilmezse kayıtlı olan)")
    ] = None,
) -> None:
    """Sağlayıcının sunduğu modeller ve effort seviyeleri (betikler için; sohbette /model)."""
    settings = load_settings()
    try:
        current = get_provider(provider_name or settings.provider)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc), param_hint="sağlayıcı") from exc
    table = Table(title=f"{current.name} modelleri", title_justify="left")
    table.add_column("Model")
    table.add_column("Ad")
    table.add_column("Effort")
    found = fetch_models(current)
    notes = any(m.description for m in found)
    if notes:
        table.add_column("Not")  # ör. OpenCode'da modelin API biçimi, "ücretsiz"
    for m in found:
        chosen = m.slug == settings.model and current.name == settings.provider
        mark = f"{g.SELECTED} " if chosen else ""
        row = [f"{mark}{current.name}/{m.slug}", m.display_name]
        row.append(", ".join(e.name for e in m.efforts) or "—")
        table.add_row(*row, *([short(m.description, 40)] if notes else []))
    console.print(table)


def show_live_sessions() -> None:
    found = asyncio.run(live_sessions())
    if not found:
        console.print("Açık (canlı) oturum yok.")
        return
    table = Table(title="Canlı oturumlar", title_justify="left")
    for column in ("Kimlik", "Durum", "Proje", "Model", "Oturum"):
        table.add_column(column)
    for entry, status in found:
        waiting = int(status.get("queued") or 0)
        state = ("meşgul" if status.get("busy") else "boşta") + (
            f" · {waiting} sırada" if waiting else ""
        )
        table.add_row(
            entry.live_id,
            state,
            entry.root,
            str(status.get("label") or ""),
            str(status.get("session_id") or ""),
        )
    console.print(table)
    console.print(Text('Mesaj göndermek için: openhood send <kimlik> "mesaj"'))


@app.command()
def sessions(
    live: Annotated[
        bool, typer.Option("--live", help="Açık sohbetleri (mesaj alabilenleri) listele")
    ] = False,
) -> None:
    """Bu projenin oturumları; son oturuma devam: harness -c."""
    if live:
        show_live_sessions()
        return
    root = find_project_root(Path.cwd())
    folder = sessions_dir(root)
    found = list_sessions(folder) if folder.is_dir() else []
    if not found:
        console.print("Bu projede kayıtlı oturum yok.")
        return
    table = Table(title=f"Oturumlar · {root}", title_justify="left")
    table.add_column("No")
    table.add_column("Son kullanım")
    table.add_column("Tur")
    table.add_column("İlk görev")
    for i, s in enumerate(found[:20], start=1):
        task = s.first_task.replace("\n", " ")
        table.add_row(str(i), f"{s.updated:%d.%m %H:%M}", str(s.turns), task[:70])
    console.print(table)
    console.print(Text("Son oturuma devam: openhood -c · ayrıntı: openhood inspect <kayıt>"))


@app.command()
def send(
    live_id: Annotated[
        str, typer.Argument(help="Canlı oturum kimliği ya da benzersiz öneki (sessions --live)")
    ],
    message: Annotated[str, typer.Argument(help="Açık sohbete gönderilecek mesaj")],
    no_wait: Annotated[
        bool, typer.Option("--no-wait", help="Cevabı bekleme; sıraya alınınca ya da kabulde dön")
    ] = False,
    output_format: Annotated[
        str, typer.Option("--output-format", help="text (yalnız cevap) ya da json (sonuç nesnesi)")
    ] = "text",
    sender: Annotated[
        str, typer.Option("--from", help="Mesajı alan kullanıcıya görünen gönderen adı")
    ] = "cli",
) -> None:
    """Açık bir openhood sohbetine mesaj yollar; kullanıcı onaylarsa tur olarak koşar."""
    if output_format not in ("text", "json"):
        raise typer.BadParameter("text ya da json olmalı", param_hint="--output-format")

    async def go() -> LiveReply:
        entry = await find_live(live_id)
        return await send_message(entry, message, sender=sender, wait=not no_wait)

    try:
        reply = asyncio.run(go())
    except LiveError as exc:
        errors.print(Text(f"Hata: {exc}", style="h.error"))
        raise typer.Exit(1) from exc
    failed = reply.kind in {"rejected", "error"} or bool(reply.result and reply.result["is_error"])
    if output_format == "json":
        payload = reply.result or {"type": reply.kind, "reason": reply.reason}
        print(json.dumps(payload, ensure_ascii=False), flush=True)
    elif reply.result is not None:
        print(reply.result.get("result") or "", flush=True)
        if failed:
            errors.print(Text(f"Hata: {reply.result.get('error') or '—'}", style="h.error"))
    elif failed:
        label = "Reddedildi" if reply.kind == "rejected" else "Hata"
        errors.print(Text(f"{label}: {reply.reason or '—'}", style="h.error"))
    else:
        console.print("Sıraya alındı." if reply.kind == "queued" else "Kabul edildi.")
    if failed:
        raise typer.Exit(1)


# ---------------------------------------------------------------- giriş


@app.command(name="login")
def login_command() -> None:
    """ChatGPT hesabıyla giriş: tarayıcı açılır, izin verilince belirteç kaydedilir."""
    console.print("Tarayıcıda ChatGPT girişi açılıyor…")
    try:
        credentials = login(
            on_url=lambda url: console.print(
                f"Tarayıcı açılamadı; bu adresi tarayıcıya yapıştırın:\n{url}\n"
            )
        )
    except AuthError as e:
        console.print(f"[red]Giriş başarısız:[/] {e}")
        raise typer.Exit(1) from e
    console.print(f"[green]Giriş tamam.[/] Hesap: {credentials.email or '(e-posta yok)'}")


@app.command()
def logout() -> None:
    """ChatGPT girişini bu bilgisayardan siler."""
    if CHATGPT_CREDENTIALS.exists():
        CHATGPT_CREDENTIALS.unlink()
        console.print("Çıkış yapıldı; giriş bilgisi silindi.")
    else:
        console.print("Zaten giriş yok.")


# ---------------------------------------------------------------- inceleme ve eğitim


@app.command()
def demo(
    delay: Annotated[float, typer.Option(help="Olaylar arası bekleme (saniye)")] = 0.8,
    tui: Annotated[bool, typer.Option("--tui", help="Hazır senaryoyu tam ekran göster")] = False,
) -> None:
    """Sahte modelle hazır bir görevi çalıştırır: döngü, araç, hata ve kayıt bir arada."""
    root = start_session(DEMO_PROVIDER.label)

    async def no_models(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError("demo sahte modelle çalışır")

    session = ChatSession(
        root=root,
        anatomy=get_preset("files"),  # senaryo read_file çağırır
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
    console.print(Text(f"\nOturum kaydı: {log.path}"))
    console.print(Text(f"İnceleme: {write_report(log.path)}"))


@app.command()
def replay(path: Annotated[Path, typer.Argument(help="Oturum kaydı (.jsonl)")]) -> None:
    """Kaydedilmiş bir oturumu, canlıdaki aynı ekranla yeniden oynatır."""
    events = read_session(path)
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
            console.print(Text("Yanıt tamamlanmadı.", style="h.warn"))
            partial_step = None

    for event in events:
        if isinstance(event, TaskStarted):
            close_partial()
            turn_index += 1
        if isinstance(event, ModelReasoningDelta):
            continue  # düşüncenin tamamı ModelReplied ile çizilir
        if isinstance(event, ModelTextDelta):
            key = (turn_index, event.step)
            if partial_step is not None and partial_step != key:
                close_partial()
            if key in completed_steps or not event.text:
                continue
            if partial_step is None:
                console.rule(
                    f"[h.warn.strong]Ajan · adım {event.step} · kısmi yanıt[/]", align="left"
                )
                partial_step = key
            console.print(Text(event.text), end="", soft_wrap=True)
            continue
        close_partial()
        render(console, event)
    close_partial()


# ---------------------------------------------------------------- deney


def show_eval(results: list[TaskResult]) -> None:
    console.print()
    console.print(summary_table(summarize(results)))
    if len({r.task_id for r in results}) > 1 or len({r.variant for r in results}) > 1:
        console.print(task_table(results))


@app.command(name="eval")
def eval_command(
    tasks_dir: Annotated[
        Path, typer.Argument(help="Görev klasörü (her alt klasör: task.md, repo/, tests/)")
    ] = Path("tasks"),
    models: Annotated[
        list[str] | None,
        typer.Option("--model", "-m", help="Varyant modeli: sağlayıcı/model (tekrarlanabilir)"),
    ] = None,
    anatomies: Annotated[
        list[str] | None,
        typer.Option(
            "--anatomy", help=f"Varyant anatomisi (tekrarlanabilir): {', '.join(PRESETS)}"
        ),
    ] = None,
    effort: EffortOption = None,
    repeat: Annotated[int, typer.Option("--repeat", "-n", min=1, help="Her koşu kaç kez")] = 1,
    max_steps: Annotated[
        int, typer.Option("--max-steps", min=1, help="Koşu başı adım sınırı")
    ] = 20,
    only: Annotated[
        list[str] | None, typer.Option("--only", help="Yalnız adı bununla başlayan görevler")
    ] = None,
    report: Annotated[
        Path | None, typer.Option("--report", help="Koşmadan, var olan deneyin özetini göster")
    ] = None,
    watch_live: Annotated[
        bool, typer.Option("--watch", help="Koşuları canlı panelde (tarayıcı) izle")
    ] = False,
) -> None:
    """Deney: görevler × (model × anatomi) × tekrar; gizli testlerle puanlanır.

    Örnek: harness eval -m opencode-go/glm-5.3 --anatomy files --anatomy bash -n 3
    """
    if report is not None:
        try:
            show_eval(read_results(report))
        except (OSError, ValueError, TypeError) as exc:
            console.print(Text(f"Deney okunamadı: {exc}", style="h.error"))
            raise typer.Exit(1) from exc
        return
    if not tasks_dir.is_dir():
        raise typer.BadParameter(f"{tasks_dir} klasör değil.", param_hint="görev klasörü")
    tasks = find_tasks(tasks_dir, only or ())
    if not tasks:
        raise typer.BadParameter(f"{tasks_dir} altında task.md içeren görev yok.")
    configs = [
        resolve_config(model, effort, anatomy)
        for model in (models or [None])
        for anatomy in (anatomies or [None])
    ]
    for config in configs:
        ready, why = readiness(config.provider)
        if not ready:
            console.print(Text(f"{config.provider.name} hazır değil: {why}", style="h.error"))
            raise typer.Exit(1)
    out_dir = EVALS_HOME / f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    total = len(tasks) * len(configs) * repeat
    console.print(
        Text(
            f"{len(tasks)} görev × {len(configs)} varyant × {repeat} tekrar = {total} koşu · "
            f"kayıt: {out_dir}",
            style="h.muted",
        )
    )

    panel = WatchServer(out_dir) if watch_live else None
    if panel is not None:
        url = panel.start()
        console.print(Text(f"Canlı panel: {url}", style="h.muted"))
        open_in_browser(url)

    async def run() -> list[TaskResult]:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15)) as http:
            variants = [
                Variant(
                    label=f"{c.provider.name}/{c.model} · {c.anatomy.name}",
                    anatomy=c.anatomy,
                    make_llm=lambda c=c: make_llm(c.provider, c.model, c.effort, http),
                    system_prompt=build_instructions(c.anatomy),
                    provider=c.provider.name,
                    model=c.model,
                    effort=c.effort,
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
        console.print(Text("Deney yarıda kesildi; biten koşular kayıtlı.", style="h.warn"))
        results = read_results(out_dir) if (out_dir / "results.jsonl").exists() else []
    if results:
        show_eval(results)
    console.print(
        Text(
            f"Sonuçlar: {out_dir} · yeniden özet: openhood eval --report <klasör>", style="h.muted"
        )
    )


@app.command(name="watch")
def watch_command(
    folder: Annotated[
        Path | None,
        typer.Argument(
            help="Kayıt klasörü ya da tek kayıt (.jsonl: o kayıt açılır); "
            "verilmezse bu projenin oturumları"
        ),
    ] = None,
    evals: Annotated[bool, typer.Option("--evals", help="Deney kayıtlarını izle")] = False,
    port: Annotated[int, typer.Option(help="Yerel port (0: boş bir port seçilir)")] = 0,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Tarayıcıda aç")] = True,
) -> None:
    """Canlı panel: kayıtları tarayıcıda akarken gösterir; en yeni kayda kendiliğinden geçer.

    Tek bir kayıt verilirse o kayıt açılır (Akış defteri, Dosyalar tablosu).
    """
    log = folder if folder is not None and folder.is_file() else None
    if log is not None and log.suffix != ".jsonl":
        raise typer.BadParameter(f"{log} bir oturum kaydı (.jsonl) değil.", param_hint="kayıt")
    target = (
        log.parent
        if log is not None
        else folder or (EVALS_HOME if evals else sessions_dir(find_project_root(Path.cwd())))
    )
    panel = WatchServer(target)
    try:
        panel.start(port)
    except OSError as exc:
        console.print(Text(f"Canlı panel açılamadı: {exc}", style="h.error"))
        raise typer.Exit(1) from exc
    url = panel.url_for(log) if log is not None else panel.url_for(None)
    console.print(f"Canlı panel: {url} · izlenen: {target} · kapatmak için Ctrl+C")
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
    """`serve`/`desktop`'ın paylaştığı kurulum: config, hazırlık kontrolü, oturum, talimat."""
    if ollama and not (model or "").startswith("ollama/"):
        model = f"ollama/{model or 'llama3.2'}"
    config = resolve_config(
        model, effort, anatomy_name, permission_flag(permission_mode, skip_permissions)
    )
    if not demo:
        ready, why = readiness(config.provider)
        if not ready:
            console.print(Text(f"{config.provider.name} hazır değil: {why}", style="h.error"))
            raise typer.Exit(1)
    root = start_session(f"{label} · sahte model" if demo else f"{label} · {config.label}")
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
) -> Callable[[], Coroutine[Any, Any, None]]:
    """`serve`/`desktop`'ın paylaştığı: httpx + llm_factory + create_app + uvicorn.

    `server_box` verilirse kurulan `uvicorn.Server` oraya eklenir; çağıran onu
    (ör. pencere kapanınca) `server.should_exit = True` ile durdurabilir.
    """

    async def run() -> None:
        import uvicorn

        from openhood.cli.web import create_app

        async with httpx.AsyncClient(timeout=120) as http:

            def llm_factory() -> LLMClient:
                if demo:
                    return ScriptedLLM(DEMO_SCRIPT)
                return make_llm(config.provider, config.model, config.effort, http)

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
            )
            uvicorn_config = uvicorn.Config(web_app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(uvicorn_config)
            if server_box is not None:
                server_box.append(server)
            await server.serve()

    return run


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Dinlenecek adres")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Dinlenecek port")] = 8765,
    demo: Annotated[
        bool, typer.Option("--demo", help="Sahte modelle, giriş gerektirmeden dener")
    ] = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    ollama: Annotated[
        bool, typer.Option("--ollama", hidden=True, help="Eski ad: -m ollama/<model> ile aynı")
    ] = False,
) -> None:
    """Tarayıcıda sohbet: tek sayfa + WebSocket, aynı çekirdek döngüsü üzerinden.

    Sağlayıcı ve model sohbetteki gibi seçilir (-m sağlayıcı/model, verilmezse kayıtlı
    seçim). Her bağlantı bu projenin oturum kaydına yazılır: canlı panel ve harita
    tarayıcı sohbetlerini de gösterir.
    """
    config, root, prompt = _resolve_web_session(
        model, effort, anatomy_name, permission_mode, skip_permissions, demo, ollama, "web"
    )
    console.print(Text.assemble(("Tarayıcıda aç: ", "h.ok"), f"http://{host}:{port}"))
    run = _web_app_runner(config, root, prompt, demo, host, port)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        console.print("Durduruldu.")


@app.command()
def desktop(
    demo: Annotated[
        bool, typer.Option("--demo", help="Sahte modelle, giriş gerektirmeden dener")
    ] = False,
    model: ModelOption = None,
    effort: EffortOption = None,
    anatomy_name: AnatomyOption = None,
    permission_mode: PermissionModeOption = None,
    skip_permissions: SkipPermissionsOption = False,
    ollama: Annotated[
        bool, typer.Option("--ollama", hidden=True, help="Eski ad: -m ollama/<model> ile aynı")
    ] = False,
    title: Annotated[str, typer.Option(help="Pencere başlığı")] = "Openhood",
) -> None:
    """Aynı sohbeti bağımsız, native bir masaüstü penceresinde açar (sunucu/port yok).

    `chat`'le aynı çekirdek döngü ve aynı seçenekler; PySide6+qasync isteğe bağlı
    bir bağımlılıktır (`uv sync --extra desktop`). Kurulu değilse anlaşılır bir
    uyarı verip `serve` ile tarayıcıda açmaya döner.
    """
    from openhood.cli import native

    if not native.available():
        console.print(Text(native.MISSING, style="h.warn"))
        serve(
            demo=demo,
            model=model,
            effort=effort,
            anatomy_name=anatomy_name,
            permission_mode=permission_mode,
            skip_permissions=skip_permissions,
            ollama=ollama,
        )
        return

    if demo:
        root = start_session("masaüstü · sahte model")

        async def no_models(provider: Provider) -> list[ModelInfo]:
            raise RuntimeError("demo sahte modelle çalışır")

        def make_demo_session(http: httpx.AsyncClient) -> ChatSession:
            return ChatSession(
                root=root,
                anatomy=get_preset("files"),  # senaryo read_file çağırır
                provider=DEMO_PROVIDER,
                model=DEMO_PROVIDER.label,
                effort=None,
                make_llm=lambda provider, model, effort: ScriptedLLM(DEMO_SCRIPT),
                load_models=no_models,
                load_prompt=build_instructions,
                sessions_dir=sessions_dir(root),
            )

        native.run_native(make_demo_session, title=title, initial_task=DEMO_TASK)
        return

    config, root, _ = _resolve_web_session(
        model, effort, anatomy_name, permission_mode, skip_permissions, False, ollama, "masaüstü"
    )
    native.run_native(lambda http: chat_session(root, config, http), title=title)


@app.command(name="inspect")
def inspect_session(
    path: Annotated[Path, typer.Argument(help="İncelenecek oturum kaydı (.jsonl)")],
    output: Annotated[Path | None, typer.Option(help="Yeni HTML dosyası (var olanı ezmez)")] = None,
    open_browser: Annotated[bool, typer.Option("--open", help="Tarayıcıda da aç")] = False,
) -> None:
    """Eski veya yeni bir JSONL kaydından çevrimdışı inceleme ekranı üretir."""
    try:
        report = write_report(path, output)
    except (OSError, ValueError) as exc:
        console.print(Text(f"İnceleme açılamadı: {exc}", style="h.error"))
        raise typer.Exit(1) from exc
    console.print(Text(f"İnceleme: {report}"))
    if open_browser:
        typer.launch(report.resolve().as_uri())


def main() -> None:
    # Windows'ta çıktı boruya/dosyaya giderken Türkçe harfler bozulmasın.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        moved = migrate_home()
    except OSError as exc:  # taşınamazsa eski klasör yerinde kalır, yeni boş başlar
        moved = f"Eski ayar klasörü taşınamadı: {exc}"
    if moved:
        errors.print(Text(moved, style="h.muted"))
    app()
