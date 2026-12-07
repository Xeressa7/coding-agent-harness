"""Tam ekran terminal ön yüzü: sohbet, bağımsız akış, sabit editör ve seçim pencereleri."""

import asyncio
import json
import os
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping
from contextlib import aclosing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.markup import escape
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Button, Collapsible, Input, Markdown, OptionList, Static, TextArea
from textual.widgets.markdown import MarkdownStream
from textual.widgets.option_list import Option
from textual.worker import Worker, WorkerCancelled

from openhood.cli import glyphs as g
from openhood.cli.attachments import human_size
from openhood.cli.clipboard import copy_text
from openhood.cli.commands import (
    PANEL_MODES,
    STEP_LIMIT_HINT,
    THINKING_MODES,
    ChatSession,
    Choice,
    CommandReply,
    KeyRequest,
    Picker,
    is_command,
    matching_commands,
    refine_choice,
    refine_picker,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.diff_view import diff_markup, edit_diff, stat_text
from openhood.cli.external_editor import edit_text
from openhood.cli.history import PromptHistory, history_file
from openhood.cli.inspector import (
    code_blocks_summary,
    compaction_summary,
    intervention_summary,
    seconds,
    summary_items,
    write_report,
)
from openhood.cli.live import Incoming, LiveServer, agent_task, turn_result
from openhood.cli.mentions import match_files, mention_at, project_files
from openhood.cli.render import PermissionChoice, plan_lines
from openhood.cli.statusline import (
    Segment,
    context_segment,
    cost_segment,
    fit,
    git_branch,
    limit_segment,
    segments,
)
from openhood.cli.summary import WorkSummary, elapsed
from openhood.cli.themes import available, textarea_theme, textual_theme
from openhood.cli.tool_rows import (
    error_summary,
    exploration_kind,
    group_title,
    output_excerpt,
    row_glyph,
    row_text,
    running_text,
    shorten,
)
from openhood.core.agent import Agent
from openhood.core.config import OPENHOOD_HOME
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
    Steered,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.session_log import SessionLogger
from openhood.environments.live_client import run_dir
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.messages import ImageAttachment, ToolCall
from openhood.tools.ask_user import pick_answer

STOPPED_NOTE = f"{g.WARN} Durduruldu · yeni mesajla devam edebilirsin"
DETAIL_DIFF_LINES = 80  # diff rows kept in an expanded transcript row
NARROW_WIDTH = 100  # bundan dar terminalde sağ panel gizlenir (sohbet okunur kalsın)
KEYMAP_FILE = OPENHOOD_HOME / "keybindings.json"


def load_keymap(path: Path = KEYMAP_FILE) -> dict[str, str]:
    """Kişisel kısayollar: {"panel": "f2", "quit": "ctrl+q,ctrl+d"}; bozuk dosya yok sayılır.

    Anahtarlar HarnessApp.BINDINGS kimlikleridir; değer Textual tuş adıdır (virgül: birden çok).
    """
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    items = cast(dict[object, object], data).items()
    return {str(k): v for k, v in items if isinstance(v, str) and v.strip()}


# İş sürerken de çalışabilen, yalnız bilgi veren komutlar.
READ_ONLY_COMMANDS = {
    "/help",
    "/inspect",
    "/exit",
    "/quit",
    "/q",
    "/status",
    "/tools",
    "/usage",
    "/cost",
    "/diff",  # git diff okur; çalışan turun dosyalarını görmek için
    "/skills",  # listeyi okur
    "/copy",  # son cevabı panoya yazar
    "/export",  # kaydı Markdown'a yazar
    "/watch",  # panel kaydı okur; koşu sürerken açmak asıl kullanımıdır
    "/theme",
    "/panel",  # görünüm değişir, koşu etkilenmez
    "/thinking",
}
# Ağa çıkan ya da dosya tarayan komutlar: worker'da koşar, arayüz donmaz.
SLOW_COMMANDS = {"/deps", "/compact"}


@dataclass
class PendingInput:
    """Sırada bekleyen giriş: tur sürerken yazılan mesaj ya da tur bitince çalışacak komut.

    steered: mesaj ajana araya giriş olarak verildi; ajan alınca (Steered) sohbete düşer, tur
    onu almadan biterse aynı metin sıradaki tur olur. note: sohbet kartının ek listesi.
    attached: etiketiyle ekler, geri alınınca editöre yeniden konur.
    """

    text: str
    images: tuple[ImageAttachment, ...] = ()
    steered: bool = False
    note: str = ""
    attached: tuple[tuple[str, ImageAttachment], ...] = ()


USER_FOLD_LINES = 8  # longer user messages start folded


class ChatMessage(Vertical):
    def __init__(self, role: str, source: str = "", *, kind: str = "agent") -> None:
        """kind: user (kullanıcı), agent (model) ya da command (/komut cevabı)."""
        super().__init__(classes=f"message {kind}-message")
        self.role = role
        self.source = source
        self._foldable = kind == "user" and len(source.splitlines()) > USER_FOLD_LINES
        self._folded = self._foldable
        self.markdown = Markdown(self._shown(), open_links=False)
        self._more = Static(self._more_hint(), classes="message-more")
        self._stream: MarkdownStream | None = None
        self.set_class(self._foldable, "foldable")

    def _shown(self) -> str:
        if not self._folded:
            return self.source
        return "\n".join(self.source.splitlines()[:USER_FOLD_LINES])

    def _more_hint(self) -> Text:
        if not self._folded:
            return Text("(daralt: tıkla)")
        return Text(f"… +{len(self.source.splitlines()) - USER_FOLD_LINES} satır (tıkla)")

    def compose(self) -> ComposeResult:
        if self.role:  # boş rol: aynı turda ajanın devam cevabı, başlık tekrarlanmaz
            yield Static(Text(self.role), classes="message-role")
        yield self.markdown
        if self._foldable:
            yield self._more

    async def on_click(self) -> None:
        if not self._foldable:
            return
        self._folded = not self._folded
        self._more.update(self._more_hint())
        await self.markdown.update(self._shown())

    async def append_delta(self, text: str) -> None:
        self.source += text
        if self._stream is None:
            self._stream = Markdown.get_stream(self.markdown)
        await self._stream.write(text)

    async def finish(self, source: str) -> None:
        await self.close_stream()
        self.source = source
        await self.markdown.update(source)

    async def close_stream(self) -> None:
        if self._stream is not None:
            stream, self._stream = self._stream, None
            await stream.stop()

    async def on_unmount(self) -> None:
        await self.close_stream()


class SuggestList(OptionList, can_focus=False):
    """Slash-command and `@` file suggestions above the editor (the editor keeps focus)."""


class ErrorCard(Vertical):
    """A turn ended with an error: the (short) message as plain text and the way to retry."""

    def __init__(self, body: str) -> None:
        super().__init__(classes="message error-message")
        self.body = body

    def compose(self) -> ComposeResult:
        yield Static(Text("Hata"), classes="message-role")
        yield Static(Text(self.body), classes="error-body")
        yield Static(Text("Tekrar denemek için Enter · ya da yeni mesaj yaz"), classes="error-hint")


class ThoughtBlock(Collapsible):
    """Sağlayıcının gösterdiği düşünce (özet ya da açık düşünce); cevabın üstünde, soluk.

    Görünüm `/thinking` ile seçilir: katlı (tek satır başlık, tıklayınca açılır), açık
    (akarken tamamen görünür) ya da gizli (hiç çizilmez; kayıtta kalır). Başlık akarken
    "Düşünüyor…", bitince "Düşünce" der ve kaç kelime olduğunu gösterir.
    """

    def __init__(self, text: str = "", *, collapsed: bool = False, done: bool = False) -> None:
        self.source = text
        self.done = done
        self._body = Static(Text(text), classes="thought-text")
        super().__init__(self._body, title=self._heading(), collapsed=collapsed, classes="thought")

    def _heading(self) -> str:
        words = len(self.source.split())
        label = "Düşünce" if self.done else "Düşünüyor…"
        return f"{label} · {words} kelime" if words else label

    def append(self, text: str) -> None:
        self.source += text
        self._body.update(Text(self.source))
        self.title = self._heading()

    def finish(self) -> None:
        self.done = True
        self.title = self._heading()


class ToolLine(Static):
    """One-line tool row; `text` keeps what is shown so a row can move into a group."""

    def __init__(self, text: Text) -> None:
        super().__init__(text, classes="tool-line tool-plain")
        self.text = text

    def set_text(self, text: Text) -> None:
        self.text = text
        self.update(text)


class ToolRow(Collapsible):
    """Tool row: expanding it shows the step's thinking and the tool's output (a diff for edits).

    Ctrl+O toggles the last one. Without anything to show the row looks like a plain line.
    """

    def __init__(self, text: Text, thought: str, detail: str = "") -> None:
        self.text = text
        self.thought = thought
        self.has_detail = False
        self._detail = Static("", classes="tool-detail")
        body: list[Widget] = []
        if thought:
            body.append(Static(Text(thought), classes="thought-text thought"))
        body.append(self._detail)
        super().__init__(
            *body,
            title=escape(text.plain),
            collapsed=True,
            collapsed_symbol=g.CURRENT if thought else " ",
            expanded_symbol="▾",
            classes="tool-line tool-thought" + ("" if thought else " tool-plain"),
        )
        if detail:
            self.set_detail(detail)

    def set_text(self, text: Text) -> None:
        self.text = text
        self.title = escape(text.plain)

    def set_detail(self, markup: str) -> None:
        """Output shown when expanded (Textual markup); the row gains an expand marker."""
        self._detail.update(markup)
        self.has_detail = bool(markup)
        self.collapsed_symbol = g.CURRENT if self.thought or self.has_detail else " "


@dataclass
class LoneRow:
    call_id: str
    row: ToolLine | ToolRow
    kind: str
    started: float


class ToolGroup(Collapsible):
    """Consecutive read-only steps in one collapsed row: `Keşif · 9 okuma, 6 arama · 41 sn`."""

    def __init__(self, started: float) -> None:
        super().__init__(
            title="Keşif",
            collapsed=True,
            collapsed_symbol=g.CURRENT,
            expanded_symbol="▾",
            classes="tool-group",
        )
        self.counts: Counter[str] = Counter()
        self.errors = 0
        self.started = started
        self.last = started

    async def add(self, widget: Widget) -> None:
        await self.query_one(Collapsible.Contents).mount(widget)

    def refresh_title(self) -> None:
        took = elapsed(self.last - self.started)
        self.title = escape(group_title(dict(self.counts), self.errors, took))


OSC9_TERMINALS = {"iTerm.app", "WezTerm", "ghostty"}


def alert_sequence(text: str, env: Mapping[str, str] | None = None) -> str:
    """OSC 9 desktop notification for terminals known to show it; the bell for the rest."""
    env = os.environ if env is None else env
    if env.get("TERM_PROGRAM") in OSC9_TERMINALS:
        clean = "".join(c for c in text if c.isprintable())
        return f"\x1b]9;{clean}\x07"
    return "\a"


def permission_text(arguments: str) -> str:
    """Argümanı okunur kıl: JSON nesnesiyse "anahtar: değer", metinler gerçek satırlarıyla."""
    try:
        data: object = json.loads(arguments)
    except ValueError:
        return arguments
    if not isinstance(data, dict):
        return arguments
    parts: list[str] = []
    fields = cast(dict[str, object], data)
    for key, value in fields.items():
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        parts.append(f"{key}:\n{shown}" if "\n" in shown else f"{key}: {shown}")
    return "\n".join(parts)


class PermissionDialog(ModalScreen[PermissionChoice]):
    """İzin katmanının "sor" dediği araç çağrısını gösterir; sonuç izin ver/reddet/oturum boyu.

    Uzun argüman kendi kutusunda kayar, düğmeler hep görünür kalır; klavye: Enter/e izin ver,
    o oturum boyu, Esc/r reddet.
    """

    BINDINGS = [
        Binding("e", "choose('allow')", "İzin ver"),
        Binding("o", "choose('always')", "Oturum boyu"),
        Binding("r", "choose('deny')", "Reddet"),
    ]

    def __init__(
        self,
        call: ToolCall,
        summary: str = "",
        *,
        title: str | None = None,
        body: str | None = None,
        diff: str | None = None,
    ) -> None:
        """title/body: shown instead of the ones derived from the call (outside messages).

        diff: Textual markup of the edit's unified diff; it replaces the raw arguments."""
        super().__init__()
        self._call = call
        self._summary = summary
        self._title = title
        self._body = body
        self._diff = diff

    def compose(self) -> ComposeResult:
        title = self._title or f"İzin isteniyor: {self._call.name}" + (
            f" · {self._summary}" if self._summary else ""
        )
        body = self._body if self._body is not None else permission_text(self._call.arguments)
        with Vertical(id="permission-dialog"):
            yield Static(Text(title), id="permission-title")
            with Horizontal(id="permission-actions"):
                yield Button("Reddet (r)", id="deny")
                yield Button("Oturum boyu izin ver (o)", id="always")
                yield Button("İzin ver (e)", id="allow", variant="primary")
            yield Static(
                "Enter: odaktaki düğme · ↑↓ / PgUp PgDn: içeriği kaydır · Esc: reddet",
                id="permission-keys",
            )
            with VerticalScroll(id="permission-scroll"):
                if self._diff is not None:
                    yield Static(self._diff, id="permission-args", classes="diff")
                else:
                    yield Static(Text(body), id="permission-args")

    def on_mount(self) -> None:
        self.query_one("#allow", Button).focus()
        self.call_after_refresh(self.fit_content)

    def on_resize(self) -> None:
        self.call_after_refresh(self.fit_content)

    def fit_content(self) -> None:
        """İçerik kutusu, pencere ekranın %90'ını aşmayacak kadar yükseklik alır."""
        title = self.query_one("#permission-title", Static).outer_size.height
        rest = sum(
            self.query_one(f"#{name}").outer_size.height
            for name in ("permission-actions", "permission-keys")
        )
        room = int(self.size.height * 0.9) - 2 - title - rest  # 2: pencere çerçevesi
        self.query_one("#permission-scroll", VerticalScroll).styles.max_height = max(1, room)

    def on_key(self, event: events.Key) -> None:
        # Odak düğmedeyken de oklar içeriği kaydırır (PgUp/PgDn ve Esc uygulama bağlarından gelir).
        scroll = self.query_one("#permission-scroll", VerticalScroll)
        moves = {"up": scroll.scroll_up, "down": scroll.scroll_down}
        if event.key in moves:
            moves[event.key](animate=False)
            event.stop()

    def action_choose(self, choice: PermissionChoice) -> None:
        self.dismiss(choice)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "allow":
                self.dismiss("allow")
            case "always":
                self.dismiss("always")
            case _:
                self.dismiss("deny")


class PickerScreen(ModalScreen[Choice | None]):
    """Aranabilir seçim listesi: yazdıkça süzülür, ↑/↓ gezer, Enter seçer, Esc vazgeçer."""

    def __init__(self, picker: Picker) -> None:
        super().__init__()
        self.picker = picker
        self.shown: list[Choice | None] = []  # listedeki sıraya göre satır; None = grup başlığı

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(self.picker.title), classes="dialog-title")
            yield Input(placeholder="Ara…", id="picker-search")
            yield OptionList(id="picker-options")
            yield Static("↑↓ gez · Enter seç · Esc vazgeç", classes="dialog-keys")

    def on_mount(self) -> None:
        self.refill("")
        self.query_one(Input).focus()

    def refill(self, query: str) -> None:
        words = query.casefold().split()
        options: list[Option] = []
        self.shown = []
        group = ""
        current: int | None = None
        label_width = max((len(c.label) for c in self.picker.choices), default=0)
        width = max(self.query_one(OptionList).size.width - 4, 40)  # one line per row
        for choice in self.picker.choices:
            haystack = f"{choice.group} {choice.label} {choice.detail}".casefold()
            if not all(word in haystack for word in words):
                continue
            if choice.group and choice.group != group:
                group = choice.group
                options.append(Option(Text(group, style="bold"), disabled=True))
                self.shown.append(None)
            line = Text(
                (f"{g.SELECTED} " if choice.current else "  ") + choice.label.ljust(label_width)
            )
            if choice.detail:
                line.append(f"  {choice.detail}", style="dim")
            line.truncate(width, overflow="ellipsis")
            if choice.current and current is None:
                current = len(options)
            options.append(Option(line, disabled=not choice.enabled))
            self.shown.append(choice)
        listing = self.query_one(OptionList)
        listing.clear_options()
        listing.add_options(options)
        selectable = [i for i, c in enumerate(self.shown) if c is not None and c.enabled]
        if selectable:
            # Arama yokken imleç şu anki seçimde; arama varsa ilk eşleşmede.
            listing.highlighted = current if current in selectable and not words else selectable[0]

    def on_input_changed(self, event: Input.Changed) -> None:
        self.refill(event.value)

    def on_resize(self) -> None:
        self.refill(self.query_one(Input).value)

    def on_key(self, event: events.Key) -> None:
        # Odak arama kutusundayken de ok tuşları listeyi gezer.
        listing = self.query_one(OptionList)
        if event.key == "down":
            listing.action_cursor_down()
            event.stop()
        elif event.key == "up":
            listing.action_cursor_up()
            event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.select(self.query_one(OptionList).highlighted)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.select(event.option_index)

    def select(self, index: int | None) -> None:
        choice = self.shown[index] if index is not None and index < len(self.shown) else None
        if choice is not None and choice.enabled:
            self.dismiss(choice)


class InfoScreen(ModalScreen[None]):
    """Bilgi komutlarının (/help, /status, /usage, /diff…) penceresi: sohbete yazılmaz."""

    BINDINGS = [Binding("escape", "dismiss", "Kapat"), Binding("q", "dismiss", show=False)]

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self.title_text = title
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog info-dialog"):
            yield Static(Text(self.title_text), classes="dialog-title")
            with VerticalScroll(id="info-body"):
                yield Markdown(self.text, open_links=False)
            yield Static("Esc: kapat · ↑↓ / PgUp PgDn: kaydır", classes="dialog-keys")

    def on_mount(self) -> None:
        self.query_one("#info-body", VerticalScroll).focus()

    async def action_dismiss(self, result: None = None) -> None:
        self.dismiss(result)


def attachment_note(attached: list[tuple[str, ImageAttachment]]) -> str:
    """Sohbetteki kullanıcı mesajının altına eklerin listesi (Markdown)."""
    if not attached:
        return ""
    lines = [f"- {label} {image.name} · {human_size(image.size)}" for label, image in attached]
    return "\n\n" + "\n".join(lines)


def note_text(markdown: str) -> str:
    """Bildirim için düz metin: Markdown işaretleri atılır (bildirim Markdown çizmez)."""
    return markdown.replace("**", "").replace("`", "")


class KeyScreen(ModalScreen[str | None]):
    """API anahtarı için gizli alan; yazılan ekranda görünmez."""

    def __init__(self, request: KeyRequest) -> None:
        super().__init__()
        self.request = request

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(f"{self.request.provider} bağla"), classes="dialog-title")
            yield Static(Text(self.request.prompt), classes="dialog-text")
            yield Input(placeholder="API anahtarı", password=True, id="key-input")
            yield Static("Enter kaydet · Esc vazgeç", classes="dialog-keys")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)


class HarnessApp(App[None]):
    TITLE = "Openhood"
    CSS_PATH = "tui.tcss"
    # Kimlikler (`id`) ~/.openhood/keybindings.json'daki adlardır: {"panel": "f2"} gibi.
    BINDINGS = [
        Binding("ctrl+q", "quit", "Çıkış", priority=True, id="quit"),
        Binding("escape", "stop", "Durdur", priority=True, id="stop"),
        Binding("ctrl+c", "interrupt", "Durdur/kopyala", priority=True, id="interrupt"),
        Binding("ctrl+b", "cycle_panel", "Panel", priority=True, id="panel"),
        Binding("ctrl+end", "latest", "En alta", priority=True, id="latest"),
        Binding("pageup", "page_up", show=False, priority=True, id="page_up"),
        Binding("pagedown", "page_down", show=False, priority=True, id="page_down"),
        Binding("ctrl+t", "toggle_theme", "Tema", priority=True, id="theme"),
        Binding("shift+tab", "cycle_permissions", "İzin kipi", priority=True, id="permissions"),
        Binding("ctrl+o", "toggle_output", "Çıktı", id="output"),
        Binding("ctrl+r", "history_search", "Geçmiş", id="history"),
        Binding("ctrl+g", "external_edit", "Düzenleyici", id="editor"),
    ]
    QUIT_WINDOW_SECONDS = 2.0  # boştayken iki Ctrl+C arasındaki süre: çıkış

    def __init__(
        self,
        session: ChatSession,
        *,
        initial_task: str | None = None,
        initial_reply: CommandReply | None = None,
        keymap: dict[str, str] | None = None,
        live_folder: Path | None = None,
    ) -> None:
        """keymap: kısayol kimliği -> tuş (`load_keymap`; testlerde boş, varsayılan tuşlar).

        live_folder: registry folder of the live channel (cli/live.py); None: no channel."""
        super().__init__()
        self.session = session
        self.initial_task = initial_task
        self.initial_reply = initial_reply
        self._busy = False
        self.turn_failed = False  # the last turn was stopped or errored; nothing is blocked by it
        self._last_result = ""  # outcome of the last turn, the status line baseline until the next
        self._retry: tuple[str, str | None, tuple[ImageAttachment, ...]] | None = None
        self._turn_input: tuple[str, str | None, tuple[ImageAttachment, ...]] | None = None
        self._turn_error: str | None = None  # error text of the running turn, shown as a card
        self._hold_pending = False  # queued inputs wait after a stop until the user sends again
        self._files: list[str] = []  # project files for `@` mentions (loaded in a worker)
        self._suggest_kind = ""  # "command" or "file" while the suggestion list is open
        self._suggest_items: list[str] = []
        self._suggest_moved = False
        self._suggest_dismissed: str | None = None  # text whose suggestions Esc closed
        self.report: Path | None = None
        self._title_pushed = False
        self._replied_this_turn = False
        self._model_info: ModelInfo | None = None
        self._limit_windows: list[LimitWindow] = []
        self._activity = ""  # tur sürerken durum satırının konusu ("Yanıt geliyor"…)
        self._turn_started = 0.0
        self.job: Worker[None] | None = None  # running slow command (/deps)
        self._job_step = ""
        self._job_started = 0.0
        self._turn: Worker[None] | None = None
        self._reply: ChatMessage | None = None
        self._thought: ThoughtBlock | None = None
        self._turn_number = 0
        self._active_question: str | None = None
        self._active_events: list[Event] = []
        self._ask_options: tuple[str, ...] = ()  # bekleyen ask_user sorusunun seçenekleri
        self._ask_answer: asyncio.Future[str | None] | None = None
        self.summary = WorkSummary()
        # çağrı -> (akış, sohbet satırı, keşif grubu)
        self._tool_entries: dict[str, tuple[Static, ToolLine | ToolRow, ToolGroup | None]] = {}
        self._group: ToolGroup | None = None  # açık keşif grubu; başka bir olay kapatır
        self._lone: LoneRow | None = None  # grup olmayı bekleyen tek salt okuma satırı
        # bu adımın düşüncesi; araç satırına ya da gruba geçebilir
        self._last_thought: ThoughtBlock | None = None
        self._model_entry: Static | None = None
        self._last_interrupt = 0.0
        self._keymap = dict(keymap or {})
        self._live_queue: deque[Incoming] = deque()  # outside messages waiting for approval
        self._live_current: Incoming | None = None  # message being approved, not started yet
        self._pending: deque[PendingInput] = deque()  # tur sürerken yazılan mesaj/komutlar
        self._idle_pumping = False  # boşta bekleme kuyruğunu işleyen tek worker
        self._external: Incoming | None = None  # outside message that owns the running turn
        self._external_started = 0.0
        self._ui_loop: asyncio.AbstractEventLoop | None = None
        self.live: LiveServer | None = (
            LiveServer(
                root=session.root,
                label=lambda: session.label,
                session_id=lambda: session.log.path.stem,
                state=self.live_state,
                on_message=self.on_live_message,
                folder=live_folder,
            )
            if live_folder is not None
            else None
        )
        for palette in available().values():
            self.register_theme(textual_theme(palette))
        self.theme = f"harness-{session.theme}"

    @property
    def busy(self) -> bool:
        return self._busy

    @busy.setter
    def busy(self, value: bool) -> None:
        self._busy = value
        self.update_window_title()

    # ---- terminal pencere başlığı: "Openhood · proje", çalışırken başında ●. OSC 2 ile yazılır;
    # açılışta eski başlık terminalin yığınına itilir (XTWINOPS 22), çıkışta geri alınır (23).
    # Desteklemeyen terminal dizileri yok sayar. OPENHOOD_NO_TITLE tanımlıysa hiç dokunulmaz.

    def _write_terminal(self, sequence: str) -> None:
        if os.environ.get("OPENHOOD_NO_TITLE") or self.is_headless:
            return
        driver = getattr(self, "_driver", None)
        if driver is not None:
            driver.write(sequence)

    def window_title(self) -> str:
        mark = f"{g.RUNNING} " if self._busy else ""
        return f"{mark}Openhood · {self.session.root.name}"

    def update_window_title(self) -> None:
        if not self._title_pushed:
            return
        self._write_terminal(f"\x1b]2;{self.window_title()}\x07")

    def push_window_title(self) -> None:
        self._write_terminal("\x1b[22;0t")
        self._title_pushed = True
        self.update_window_title()

    def pop_window_title(self) -> None:
        if self._title_pushed:
            self._write_terminal("\x1b[23;0t")
            self._title_pushed = False

    # Model, ajan ve kayıt /komutlarla değişebilir; her seferinde oturumdan okunur.
    @property
    def agent(self) -> Agent:
        return self.session.agent

    @property
    def session_log(self) -> SessionLogger:
        return self.session.log

    @property
    def model_label(self) -> str:
        return self.session.label

    @property
    def workdir(self) -> Path:
        """Komutların başladığı klasör: kök + bash'in kalıcı `cd`'si (kökteyse kökün kendisi).

        Proje kökü sabittir (dosya araçları, oturum kaydı oraya göredir); bash'in `cd`'si
        yalnız komutların nerede koştuğunu değiştirir. Üst bar ikisini tek yolda gösterir.
        Araç yeniden kurulunca (anatomi/model değişimi) bash kökten başlar, yol da köke döner.
        """
        bash = self.session.tools.get("bash")
        cwd = getattr(bash, "cwd", ".")
        return self.session.root if cwd in ("", ".") else self.session.root / cwd

    def footer_segments(self) -> list[Segment]:
        """Alt bilgi satırının bölümleri (cli/statusline.py): model, bağlam, maliyet, proje."""
        folder = self.session.root.name
        work = self.workdir
        if work != self.session.root:
            folder = f"{folder}/{work.relative_to(self.session.root).as_posix()}"
        window = self._model_info.context_window if self._model_info else None
        return segments(
            model=self.session.model,
            effort=self.session.effort,
            folder=folder,
            branch=git_branch(self.session.root),
            context=context_segment(self.summary.context_used, window),
            limits=limit_segment(self._limit_windows, datetime.now().astimezone()),
            cost=cost_segment(self.summary.cost),
            bypass=self.session.permissions.bypass,
        )

    def key_label(self, binding_id: str, default: str) -> str:
        """A shortcut's name as shown to the user; keybindings.json changes are reflected."""
        chosen = self._keymap.get(binding_id, default).split(",")[0].strip()
        names = {"escape": "Esc", "pageup": "PgUp", "pagedown": "PgDn", "ctrl+end": "Ctrl+End"}
        return names.get(chosen) or "+".join(p.capitalize() for p in chosen.split("+"))

    def keys_hint(self) -> str:
        """Alt satırdaki kısa ipucu; tamamı `?` penceresinde."""
        return f"{self.key_label('stop', 'escape')} durdur · ? kısayollar "

    def shortcuts_text(self) -> str:
        """The `?` overlay: every key, with the user's own bindings in place of the defaults."""
        k = self.key_label
        rows = [
            ("Mesaj", ""),
            ("Enter", "gönder (tur sürerken: araya gir)"),
            ("Ctrl+J · Shift+Enter", "yeni satır (satır sonunda ters bölü + Enter de olur)"),
            ("↑ · ↓", "önceki mesajlar; boş editörde ↑ sıradakini geri alır"),
            (k("history", "ctrl+r"), "geçmişte ara"),
            (k("editor", "ctrl+g"), "mesajı düzenleyicide yaz ($VISUAL, $EDITOR)"),
            ("/", "komutlar (yazdıkça süzülür; Tab ya da Enter seçer)"),
            ("@", "proje dosyası ekle"),
            ("Ctrl+V", "yapıştır; panoda görsel varsa ek olur"),
            ("Ctrl+Z", "geri al"),
            ("Ekran", ""),
            (k("stop", "escape"), "turu durdur; pencereyi kapat"),
            (k("interrupt", "ctrl+c"), "seçiliyi kopyala, işi durdur, taslağı sil; iki kez: çık"),
            (k("output", "ctrl+o"), "son aracın çıktısını aç/kapat"),
            (k("permissions", "shift+tab"), "izin kipi: varsayılan ↔ izinsiz"),
            (k("panel", "ctrl+b"), "sağ panel: özet, akış, kapalı"),
            (k("theme", "ctrl+t"), "tema değiştir"),
            ("PgUp · PgDn", "sohbeti kaydır"),
            (k("latest", "ctrl+end"), "en alta git"),
            (k("quit", "ctrl+q"), "çık"),
            ("?", "bu liste (boş editörde)"),
            ("Komutlar", ""),
            ("/inspect", "HTML incelemeyi aç"),
            ("/help", "bütün komutlar"),
        ]
        lines: list[str] = []
        for key, what in rows:
            if what:
                lines.append(f"- `{key}` — {what}")
            else:
                lines += ["", f"**{key}**", ""] if lines else [f"**{key}**", ""]
        return "\n".join(lines)

    def apply_display(self) -> None:
        """Panel ve düşünce görünümü sınıf olarak uygulanır; CSS neyin görüneceğine karar verir.

        Araç satırları hem akışa hem sohbete yazılır; hangisinin görüneceği yalnız CSS'tir,
        böylece görünüm değişince geçmiş turlar da yeni görünüme uyar.
        """
        for mode in PANEL_MODES:
            self.set_class(self.session.panel == mode, f"panel-{mode}")
        for mode in THINKING_MODES:
            self.set_class(self.session.thinking == mode, f"thinking-{mode}")
        title = {"ozet": "Özet", "akis": "Akış"}.get(self.session.panel, "")
        self.query_one("#flow-pane").border_title = title
        collapsed = self.session.thinking == "katli"
        for thought in self.query(ThoughtBlock):
            thought.collapsed = collapsed
        self.refresh_summary()

    def refresh_summary(self) -> None:
        width = max(self.query_one("#flow-pane").size.width - 3, 16)
        summary = self.query_one("#summary", Static)
        if self.summary.turn:
            summary.update(self.summary.render(width))
            return
        # Before the first turn the panel says what this session is.
        session = self.session
        window = self._model_info.context_window if self._model_info else None
        items = [
            ("Model", session.model),
            ("Düşünme", session.effort or "varsayılan"),
            ("Proje", session.root.name),
            ("Bağlam", f"{window // 1000}k" if window else "—"),
            ("İzin kipi", "varsayılan" if not session.permissions.bypass else "izinsiz"),
        ]
        text = Text("Bu oturum\n", style="bold")
        for label, value in items:
            text.append(f"{label:<10}", style="dim")
            text.append(f"{value}\n")
        text.append("\nİlk görevden sonra burada özet çıkar.", style="dim")
        summary.update(text)

    def welcome_text(self) -> str:
        """Açılış: sessiz karşılama, üç örnek istek ve birkaç tuş ipucu."""
        return (
            "[b $primary]Openhood[/]\n"
            f"[$text-muted]{escape(self.session.root.name)}  ·  {escape(self.session.model)}[/]\n\n"
            "Bir şey sor ya da bir iş ver. Örneğin:\n"
            "[$text-muted]› Bu projenin yapısını kısaca özetle\n"
            "› README'deki kurulum adımlarını doğrula\n"
            "› src/ altındaki TODO'ları listele[/]\n\n"
            "[$text-muted][b]/[/] komutlar  ·  [b]@[/] dosya ekle  ·  [b]?[/] kısayollar  ·  "
            "[b]Ctrl+G[/] düzenleyicide yaz[/]"
        )

    def compose(self) -> ComposeResult:
        with Horizontal(id="body"):
            with (
                Vertical(id="chat-pane"),
                VerticalScroll(id="conversation", can_focus=True),
            ):
                yield Static(self.welcome_text(), id="welcome")
            with Vertical(id="flow-pane"):
                with VerticalScroll(id="flow", can_focus=True):
                    yield Static(Text("Hazır.\nAkış ilk görevle başlar."), id="flow-empty")
                with VerticalScroll(id="summary-scroll", can_focus=True):
                    yield Static(id="summary")
        with Vertical(id="composer"):
            yield Static(id="queue")
            yield SuggestList(id="suggest")
            yield Static(id="attachments")
            yield ComposeInput(
                history=PromptHistory(history_file(self.session.root)),
                id="message-input",
                placeholder="Mesajını yaz…   Enter gönder · Ctrl+J yeni satır",
                soft_wrap=True,
                show_line_numbers=False,
                highlight_cursor_line=False,
            )
            with Horizontal(id="actions"):
                yield Static("Hazır", id="status")
                # Yalnız sohbet yukarı kaydırılmışken görünür (`show_latest`); yer kaplamaz.
                yield Button("↓ En alta", id="latest", compact=True)
        with Horizontal(id="footer"):
            yield Static("", id="infobar")
            yield Static(self.keys_hint(), id="keys")

    async def on_mount(self) -> None:
        self.query_one("#chat-pane").border_title = "Sohbet"
        self.push_window_title()
        self.set_interval(1.0, self.tick)
        if self._keymap:
            self.set_keymap(self._keymap)
        editor = self.query_one(ComposeInput)
        for palette in available().values():
            editor.register_theme(textarea_theme(palette))
        editor.theme = self.theme
        self.theme_changed_signal.subscribe(self, self.sync_editor_theme)
        self.apply_display()
        conversation = self.query_one("#conversation", VerticalScroll)
        conversation.anchor()
        self.query_one("#latest", Button).display = False
        self.watch(conversation, "scroll_y", self.show_latest, init=False)
        self.watch(conversation, "max_scroll_y", self.show_latest, init=False)
        self.query_one("#flow", VerticalScroll).anchor()
        self.query_one(ComposeInput).focus()
        if self.initial_reply is not None:  # harness -c / -r: önceki oturum ya da seçim listesi
            await self.handle_reply(self.initial_reply)
        if self.initial_task:
            await self.submit(self.initial_task)
        self.run_worker(self.load_files(), group="files", exit_on_error=False)
        self.run_worker(self.show_deps_notice(), group="deps", exit_on_error=False)
        self.run_worker(self.refresh_status_info(), group="status-info", exit_on_error=False)
        self.open_live()

    async def load_files(self) -> None:
        self._files = await asyncio.to_thread(project_files, self.session.root)

    async def show_deps_notice(self) -> None:
        """Önbellekteki bağımlılık bilgisinde açık ya da büyük güncelleme varsa tek satır not."""
        try:
            notice = await self.session.deps_notice()
        except Exception:  # not gösterilemezse sohbet etkilenmesin
            return
        if notice and not self.busy:
            self.notice(notice, timeout=8)

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.height < 25, "compact")
        # Dar terminalde panel sohbeti ezer: görünüm ayarı korunur, panel yalnız gizlenir.
        self.set_class(event.size.width < NARROW_WIDTH, "narrow")
        self.refresh_infobar()
        self.call_after_refresh(self.fit_editor)
        self.call_after_refresh(self.refresh_summary)

    def set_activity(self, text: str) -> None:
        """Tur sürerken durum satırı: çalışıyor simgesi, konu, adım, süre (tick yeniler)."""
        self._activity = text
        self.render_activity()

    def render_activity(self) -> None:
        took = elapsed(time.monotonic() - self._turn_started) if self._turn_started else ""
        parts = [f"{g.RUNNING} {self._activity}", f"adım {self.summary.step}"]
        self.set_status(" · ".join([*parts, took] if took else parts))

    def set_job(self, step: str) -> None:
        """Slow command progress in the status line: step text and elapsed time."""
        self._job_step = step
        self.render_job()

    def render_job(self) -> None:
        if not self._job_started or self.busy:
            return  # an agent turn owns the status line
        took = elapsed(time.monotonic() - self._job_started)
        self.set_status(f"{g.RUNNING} {self._job_step} · {took}")

    def set_status(self, text: str) -> None:
        """Persistent state only (running, waiting, last result); passing remarks use `notice`."""
        self.query_one("#status", Static).update(Text(text))

    def notice(
        self, text: str, *, severity: SeverityLevel = "information", timeout: float = 4
    ) -> None:
        """Transient remark as a toast: it never overwrites the status line."""
        self.notify(text, severity=severity, timeout=timeout, markup=False)

    def idle_status(self) -> str:
        """The status line when nothing transient owns it."""
        if self.busy:
            return "Görev sürüyor…"
        return self._last_result or "Hazır · Enter gönder"

    async def add_flow(self, text: str) -> Static:
        entry = Static(Text(text), classes="flow-entry")
        await self.query_one("#flow", VerticalScroll).mount(entry)
        return entry

    def show_latest(self, _: float = 0) -> None:
        """ "En alta" düğmesi yalnız okuyucu sohbetin sonunda değilken görünür."""
        chat = self.query_one("#conversation", VerticalScroll)
        self.query_one("#latest", Button).display = chat.scroll_y < chat.max_scroll_y - 1

    def refresh_infobar(self) -> None:
        """Bölümler genişliğe sığdırılır; kısayollar ancak her şey sığdıktan sonra yer kalırsa."""
        keys = self.keys_hint()
        markup, used = fit(self.footer_segments(), self.size.width)
        self.query_one("#infobar", Static).update(markup)
        self.query_one("#keys", Static).display = self.size.width - used - 2 >= len(keys)

    def fit_footer(self) -> None:
        self.refresh_infobar()

    async def refresh_status_info(self) -> None:
        """Modelin bağlam penceresi ve hesabın limitleri (ağ isteği olabilir; arka planda)."""
        try:
            self._model_info = await self.session.model_info()
            self._limit_windows = await self.session.limits()
        except Exception:  # bilgi gelmezse bölüm görünmez; sohbet etkilenmez
            return
        self.refresh_infobar()

    def new_reply(self) -> ChatMessage:
        """Turun ilk cevabı "Ajan" başlığıyla; araçlardan sonra gelen devamı başlıksız."""
        message = ChatMessage("" if self._replied_this_turn else "Ajan")
        if self._replied_this_turn:
            message.add_class("continued")
        self._replied_this_turn = True
        return message

    def pairs_text(self, items: list[tuple[str, str]]) -> Text:
        """Etiket: değer listesi panel genişliğine göre: sığarsa yan yana hizalı, sığmazsa
        etiket bir satırda, değer altında girintili. Etiketler soluk."""
        # çerçeve (2) + iç boşluk (2) + kaydırma çubuğu (1)
        width = max(self.query_one("#flow-pane").size.width - 5, 16)
        fitting = [len(label) for label, value in items if len(label) + 2 + len(value) <= width]
        column = max(fitting, default=0) + 2
        text = Text()
        for label, value in items:
            if len(label) + 2 <= column and column + len(value) <= width:
                text.append(f"{label:<{column}}", style="dim")
                text.append(f"{value}\n")
            elif len(label) + 1 + len(value) <= width:
                text.append(f"{label} ", style="dim")
                text.append(f"{value}\n")
            else:
                text.append(f"{label}\n", style="dim")
                text.append(f"  {value}\n")
        text.rstrip()
        return text

    async def add_tool_line(self, text: str) -> ToolLine:
        """Sohbette tek satırlık araç izi (akış paneli görünmüyorken ne olduğunu söyler)."""
        line = ToolLine(Text(text, no_wrap=True, overflow="ellipsis"))
        await self.query_one("#conversation", VerticalScroll).mount(line)
        return line

    def close_group(self) -> None:
        """Salt okuma serisi bitti: sonraki okuma yeni bir seri başlatır."""
        self._group = None
        self._lone = None

    async def add_tool_row(
        self, call: ToolCall, summary: str
    ) -> tuple[ToolLine | ToolRow, ToolGroup | None]:
        """Sohbette çağrının satırı. Art arda ikinci salt okuma çağrısı bir "Keşif" grubu açar.

        Katlı düşünce kipinde adımın düşüncesi (cevap metni yoksa) satırın içine ya da grubun
        içine taşınır; ayrı satır olarak kalmaz.
        """
        text = Text(
            running_text(call, summary, self.session.root), no_wrap=True, overflow="ellipsis"
        )
        kind = exploration_kind(call, summary)
        thought, self._last_thought = self._last_thought, None
        if self._reply is not None or self.session.thinking != "katli":
            thought = None
        source = thought.source if thought is not None else ""
        if thought is not None:
            await thought.remove()
        conversation = self.query_one("#conversation", VerticalScroll)
        now = time.monotonic()
        if kind is None or (self._group is None and self._lone is None):
            if kind is None:
                self.close_group()
            if kind is None:
                row: ToolLine | ToolRow = ToolRow(text, source, self.edit_detail(call))
            else:
                row = ToolRow(text, source) if source else ToolLine(text)
            await conversation.mount(row)
            if kind is not None:
                self._lone = LoneRow(call.id, row, kind, now)
            return row, None
        group = self._group
        if group is None:
            group = await self.promote_lone()
        if source:
            await group.add(ThoughtBlock(source, collapsed=True, done=True))
        group.counts[kind] += 1
        group.last = now
        group.refresh_title()
        line = ToolLine(text)
        await group.add(line)
        return line, group

    def edit_detail(self, call: ToolCall) -> str:
        """Expanded body of an edit/write row: its diff (read before the tool runs)."""
        rows = edit_diff(call, self.session.root)
        if not rows:
            return ""
        return f"[$text-muted]{stat_text(rows)}[/]\n" + diff_markup(rows, limit=DETAIL_DIFF_LINES)

    async def promote_lone(self) -> ToolGroup:
        """İkinci salt okuma geldi: bekleyen tek satır yeni bir grubun ilk üyesi olur."""
        lone = self._lone
        assert lone is not None
        group = self._group = ToolGroup(lone.started)
        await self.query_one("#conversation", VerticalScroll).mount(group, before=lone.row)
        if isinstance(lone.row, ToolRow) and lone.row.thought:
            await group.add(ThoughtBlock(lone.row.thought, collapsed=True, done=True))
        moved = ToolLine(lone.row.text)
        moved.set_class("tool-error" in lone.row.classes, "tool-error")
        moved.set_class("tool-warn" in lone.row.classes, "tool-warn")
        await lone.row.remove()
        await group.add(moved)
        group.counts[lone.kind] += 1
        group.errors += "tool-error" in lone.row.classes
        group.refresh_title()
        self._lone = None
        entry = self._tool_entries.get(lone.call_id)
        if entry is not None:
            self._tool_entries[lone.call_id] = (entry[0], moved, group)
        return group

    @on(ComposeInput.Submitted)
    async def input_submitted(self, event: ComposeInput.Submitted) -> None:
        await self.submit(event.text)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "latest":
                self.action_latest()
            case _:
                pass

    def answer_question(self, typed: str) -> None:
        """Bekleyen ask_user sorusunu çözer: boş cevap yok, seçenek numarası o seçenek."""
        future = self._ask_answer
        if future is None or future.done():
            return
        self.query_one(ComposeInput).clear()
        future.set_result(pick_answer(typed, self._ask_options))

    async def ask_inline(self, question: str, options: tuple[str, ...]) -> str | None:
        """Soru konuşmaya mesaj olarak düşer; cevap alt editörden gelir (ayrı pencere yok).

        Soru beklenirken Enter/Gönder cevabı yollar, bilgi komutları çalışır, Esc turu
        durdurur. Cevap soru mesajının altına işlenir; sohbet bütünsel kalır.
        """
        hint = (
            "Numara ya da kendi cevabın · boş Enter: cevap yok"
            if options
            else "Cevabın · boş Enter: cevap yok"
        )
        body = question
        if options:
            body += "\n\n" + "\n".join(f"{i}. {option}" for i, option in enumerate(options, 1))
        body += f"\n\n*{hint}*"
        message = ChatMessage("Ajan soruyor", body, kind="agent")
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(message)
        answer_future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._ask_options = options
        self._ask_answer = answer_future
        self.query_one(ComposeInput).focus()
        # Durum ancak cevap yolu hazırken "bekleniyor" der; önce yazılırsa erken Enter boşa gider.
        self.set_status("Cevabın bekleniyor… · boş Enter: cevap yok")
        try:
            answer = await answer_future
        finally:
            self._ask_answer = None
            self._ask_options = ()
        suffix = f"\n\n**Cevap:** {answer}" if answer is not None else "\n\n*Cevap yok*"
        await message.finish(body + suffix)
        return answer

    async def submit(self, text: str) -> None:
        if self._ask_answer is not None:
            typed = text.strip()
            if is_command(typed):
                # Soru beklerken de bilgi komutları çalışır; öbürleri busy korumasına takılır.
                await self.run_command(typed)
                return
            self.answer_question(text)
            return
        question = text.strip()
        if not question:
            await self.retry_last()
            return
        self.release_pending()
        editor = self.query_one(ComposeInput)
        editor.prompts.add(question)
        editor.reset_browsing()
        if is_command(question):
            await self.run_command(question)
            return
        if self.busy:
            await self.steer(question)
            return
        await self.start_turn(question)

    async def retry_last(self) -> None:
        """Empty Enter after an error card sends the failed message again (card stays)."""
        if self._retry is None or self.busy:
            return
        question, task, images = self._retry
        await self.start_turn(question, task, images=images, show=False)

    def release_pending(self) -> None:
        """The user sent something after a stop: held inputs may run again after it."""
        self._hold_pending = False

    async def steer(self, text: str) -> None:
        """Tur sürerken araya giren mesaj: editörün üstünde "Sırada" olarak durur, ajan bir
        sonraki adımda alınca sohbete düşer (Steered).

        Tur mesajı almadan biterse aynı metin sıradaki tur olur; kullanıcı hiçbir şeyi
        yeniden yazmaz. Görseller de mesajla birlikte sıraya girer. Boş editörde ↑ mesajı
        ajan almadan geri alır.
        """
        editor = self.query_one(ComposeInput)
        attached = editor.attachments()
        images = tuple(image for _, image in attached)
        if images and await self.session.image_support() is False:
            self.notice(
                f"{self.session.model} görsel kabul etmiyor · mesaj taslakta kaldı · "
                "/model ile görsel destekli bir model seç",
                severity="warning",
            )
            return
        if not self.busy:  # görsel desteği sorulurken tur bitti: normal tur olsun
            await self.start_turn(text)
            return
        editor.clear()
        editor.clear_attachments()
        editor.focus()
        self._pending.append(
            PendingInput(text, images, True, attachment_note(attached), tuple(attached))
        )
        self.agent.steer(text, images)
        self.refresh_queue()

    async def acknowledge_steer(self, text: str) -> None:
        """Ajan araya giren mesajı aldı: sırada olmaktan çıkar, sohbete düşer."""
        note = ""
        for index, item in enumerate(self._pending):
            if item.steered and item.text == text:
                note = item.note
                del self._pending[index]
                break
        self.refresh_queue()
        message = ChatMessage("Sen", text + note, kind="user")
        await self.query_one("#conversation", VerticalScroll).mount(message)

    def refresh_queue(self) -> None:
        """Editörün üstündeki gri "Sırada" önizlemesi; ↑ son mesajı geri alır."""
        bar = self.query_one("#queue", Static)
        editor = self.query_one(ComposeInput)
        items = list(self._pending)
        editor.queue_waiting = bool(items)
        bar.display = bool(items)
        if not items:
            return
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(f"Sırada · {len(items)} giriş · ↑ ile geri al")
        for item in items[-3:]:
            first = " ".join(item.text.split())
            text.append(f"\n  {g.STEER if item.steered else g.PENDING} {first}")
        if len(items) > 3:
            text.append(f"\n  … +{len(items) - 3}")
        bar.update(text)

    @on(ComposeInput.PullQueued)
    def pull_queued(self) -> None:
        if not self._pending:
            return
        item = self._pending[-1]
        if item.steered and not self.agent.unsteer(item.text, item.images):
            self.notice("Mesaj ajana iletildi, geri alınamaz", severity="warning", timeout=3)
            return
        self._pending.pop()
        editor = self.query_one(ComposeInput)
        editor.load_value(item.text)
        editor.restore_attachments(item.attached)
        self.refresh_queue()

    async def start_turn(
        self,
        question: str,
        task: str | None = None,
        *,
        images: tuple[ImageAttachment, ...] | None = None,
        note: str | None = None,
        show: bool = True,
        incoming: Incoming | None = None,
    ) -> bool:
        """Görevi başlatır; ekranda `question`, ajana `task` (verilmezse aynısı) gider.

        incoming: turn of an outside message; the draft is left alone and the sender gets the
        result when the turn ends. It is approved here once the turn can start, else rejected.

        images/note: sıradaki tura dönüşen araya giriş için (note: kartın ek listesi); taslak ve
        ekler korunur, editöre dokunulmaz. Hata sonrası yeniden denemede kart zaten sohbettedir
        (`retry_last`): yeniden yazılmaz."""
        editor = self.query_one(ComposeInput)
        if self.busy:
            if incoming is not None:
                incoming.decide(False, "Oturum meşgul")
            self.notice("Görev sürüyor.", timeout=2)
            return False
        queued = note is not None
        attached = editor.attachments() if incoming is None and show and not queued else []
        if images is None:
            images = tuple(image for _, image in attached)
        if images and await self.session.image_support() is False:
            self.notice(
                f"{self.session.model} görsel kabul etmiyor · taslak korundu · "
                "/model ile görsel destekli bir model seç ya da etiketi sil",
                severity="warning",
            )
            return False
        if incoming is not None:
            incoming.decide(True)
        self.busy = True
        self.turn_failed = False
        self._last_result = ""
        self._retry = None
        self._turn_input = (question, task, images)
        self._turn_error = None
        self._active_question = question
        self._active_events = []
        self._turn_number += 1
        if show and incoming is None and not queued:
            editor.clear()
            editor.clear_attachments()
            editor.focus()
        if incoming is not None:
            self._external = incoming
            self._external_started = time.monotonic()
        self.query_one("#welcome").display = False
        self.query_one("#flow-empty").display = False
        # Çizimi beklemeden worker'ı kaydet; durdurma önceki turu hedeflemesin.
        role = "Sen" if incoming is None else f"Dışarıdan ({incoming.sender})"
        user_mounted = (
            self.query_one("#conversation", VerticalScroll).mount(
                ChatMessage(role, question + (note or attachment_note(attached)), kind="user")
            )
            if show
            else None
        )

        async def turn() -> None:
            if user_mounted is not None:
                await user_mounted
            await self.consume(task if task is not None else question, images)

        self._turn = self.run_worker(
            turn,
            name="agent-turn",
            group="agent",
            exit_on_error=False,
        )
        return True

    async def run_command(self, text: str, *, clear_editor: bool = True) -> None:
        name = text.split()[0].lower()
        if self.busy and name not in READ_ONLY_COMMANDS:
            # Ayarları değiştiren komut çalışan ajanı altından çekemez: tur bitince çalışır.
            self._pending.append(PendingInput(text))
            self.refresh_queue()
            if clear_editor:
                self.query_one(ComposeInput).clear()
            self.notice(f"{g.PENDING} Komut sıraya alındı · tur bitince çalışacak", timeout=3)
            return
        if name in SLOW_COMMANDS:
            if self.job is not None and self.job.is_running:
                if not clear_editor:  # sıradan gelen komut kaybolmasın
                    self._pending.appendleft(PendingInput(text))
                    self.refresh_queue()
                self.notify("Bir komut zaten çalışıyor · Esc: durdur", timeout=3)
                return
            if clear_editor:
                self.query_one(ComposeInput).clear()
            self._job_started = time.monotonic()
            self.set_job("Komut çalışıyor")
            self.job = self.run_worker(
                self.run_slow_command(text), name="command", group="command", exit_on_error=False
            )
            return
        if clear_editor:
            self.query_one(ComposeInput).clear()
        self.set_status("Komut çalışıyor…")
        await self.finish_command(text, await self.session.run(text))

    async def run_slow_command(self, text: str) -> None:
        try:
            reply = await self.session.run(text, on_progress=self.set_job)
        except Exception as exc:
            self.notice(f"Komut hatası: {type(exc).__name__}", severity="error")
            return
        finally:
            self._job_started = 0.0
        await self.finish_command(text, reply)

    async def finish_command(self, text: str, reply: CommandReply) -> None:
        if reply.exit:
            await self.action_quit()
            return
        if reply.inspect:
            await self.action_inspect()
            return
        if reply.task is not None:  # `/<skill>`: ekranda yazılan komut, ajana skill'li görev
            self.set_status("")
            await self.start_turn(text, task=reply.task)
            return
        await self.handle_reply(reply)

    async def handle_reply(self, reply: CommandReply) -> None:
        """Cevabı gösterir; sıradaki adım varsa (liste, anahtar, giriş) onu açar."""
        if reply.theme is not None:
            self.theme = f"harness-{reply.theme}"
        if reply.display:
            self.apply_display()
        await self.show_reply(reply)
        if reply.picker is not None:
            picker = reply.picker

            async def picked(choice: Choice | None) -> None:
                if choice is not None:
                    kind = choice.kind or picker.kind
                    await self.handle_reply(await self.session.choose(kind, choice.value))

            await self.push_screen(PickerScreen(picker), picked)
        elif reply.key is not None:
            request = reply.key

            async def entered(key: str | None) -> None:
                if key is None:
                    self.notice("Vazgeçildi · anahtar kaydedilmedi", timeout=3)
                else:
                    await self.handle_reply(await self.session.save_key(request.provider, key))

            await self.push_screen(KeyScreen(request), entered)
        elif reply.login:
            self.notice("Tarayıcıda ChatGPT girişi bekleniyor…", timeout=8)
            self.run_worker(self.login(), group="login", exclusive=True, exit_on_error=False)

    async def login(self) -> None:
        def show_url(url: str) -> None:
            text = f"Tarayıcı açılamadı; bu adresi tarayıcıya yapıştır:\n\n{url}"
            message = ChatMessage("Openhood", text, kind="command")
            try:  # giriş ayrı iş parçacığında bekler
                self.call_from_thread(self.query_one("#conversation").mount, message)
            except RuntimeError:
                self.query_one("#conversation").mount(message)

        await self.handle_reply(await self.session.login(show_url))

    async def show_reply(self, reply: CommandReply) -> None:
        """Komut cevabı sohbeti kirletmez: bilgi pencerede, onay kısa bildirimde çıkar."""
        if reply.reset:
            await self.reset_conversation(reply.transcript)
        if reply.clipboard is not None:
            self.copy_to_clipboard(reply.clipboard)
        if reply.text:
            if reply.view == "chat":
                self.query_one("#welcome").display = False
                await self.query_one("#conversation", VerticalScroll).mount(
                    ChatMessage("Openhood", reply.text, kind="command")
                )
            elif reply.view == "panel":
                await self.push_screen(InfoScreen(reply.title or "Openhood", reply.text))
            else:
                self.notify(note_text(reply.text), title="Openhood", timeout=8, markup=False)
        self.refresh_infobar()
        self.set_status(self.idle_status())
        self.pump_idle()

    @on(ComposeInput.AttachmentsChanged)
    @on(TextArea.Changed, "#message-input")
    def show_attachments(self) -> None:
        """Mesaj kutusunun üstünde ekli görseller; etiketi silinen görsel listeden düşer."""
        attached = self.query_one(ComposeInput).attachments()
        bar = self.query_one("#attachments", Static)
        bar.display = bool(attached)
        if attached:
            shown = "   ".join(
                f"▣ {label} {image.name} · {human_size(image.size)}" for label, image in attached
            )
            bar.update(Text(f"{shown}   (etiketi silince ek düşer)", no_wrap=True))

    @on(TextArea.Changed, "#message-input")
    def update_suggestions(self, event: TextArea.Changed) -> None:
        """`/xx` komut, `@xx` dosya önerileri editörün üstünde; Tab/Enter kabul eder."""
        self.fit_editor()
        editor = event.text_area
        text = editor.text
        if text == self._suggest_dismissed or self._ask_answer is not None or editor.browsing:
            self.hide_suggestions()
            return
        self._suggest_dismissed = None
        if text.startswith("/") and " " not in text and "\n" not in text:
            found = matching_commands(text)
            items = [(c.name, f"{c.name}  {c.summary.split(';')[0]}") for c in found]
            self.show_suggestions("command", items)
            return
        row, column = editor.cursor_location
        mention = mention_at(editor.document.get_line(row)[:column])
        if mention is not None and self._files:
            paths = match_files(mention[1], self._files)
            self.show_suggestions("file", [(p, p) for p in paths])
            return
        self.hide_suggestions()

    def show_suggestions(self, kind: str, items: list[tuple[str, str]]) -> None:
        if not items:
            self.hide_suggestions()
            return
        popup = self.query_one("#suggest", SuggestList)
        self._suggest_kind = kind
        self._suggest_items = [value for value, _ in items]
        self._suggest_moved = False
        popup.clear_options()
        options: list[Option] = []
        for value, label in items:
            line = Text(no_wrap=True, overflow="ellipsis")
            if kind == "command":
                name, _, summary = label.partition("  ")
                line.append(name)
                line.append(f"  {summary}", style="dim")
            else:
                folder, slash, name = value.rpartition("/")
                line.append(f"{folder}{slash}", style="dim")
                line.append(name)
            options.append(Option(line))
        popup.add_options(options)
        popup.highlighted = 0
        popup.display = True
        self.query_one(ComposeInput).popup_open = True

    def hide_suggestions(self) -> None:
        self._suggest_kind = ""
        self._suggest_items = []
        self.query_one("#suggest", SuggestList).display = False
        self.query_one(ComposeInput).popup_open = False

    @on(ComposeInput.SuggestMove)
    def move_suggestion(self, event: ComposeInput.SuggestMove) -> None:
        popup = self.query_one("#suggest", SuggestList)
        self._suggest_moved = True
        popup.action_cursor_down() if event.delta > 0 else popup.action_cursor_up()

    @on(ComposeInput.SuggestAccept)
    async def accept_suggestion(self, event: ComposeInput.SuggestAccept) -> None:
        editor = self.query_one(ComposeInput)
        popup = self.query_one("#suggest", SuggestList)
        index = popup.highlighted or 0
        if not self._suggest_items:
            return
        value = self._suggest_items[min(index, len(self._suggest_items) - 1)]
        kind = self._suggest_kind
        moved = self._suggest_moved
        self.hide_suggestions()
        if kind == "file":
            row, column = editor.cursor_location
            start = mention_at(editor.document.get_line(row)[:column])
            if start is not None:
                result = editor.replace(f"{value} ", (row, start[0]), (row, column))
                editor.move_cursor(result.end_location)
            return
        text = editor.text
        if event.enter and (text == value or (text == "/" and not moved)):
            await self.submit(editor.value)  # typed in full (or a bare `/`): run as written
            return
        command = next((c for c in matching_commands(value) if c.name == value), None)
        if event.enter and command is not None and not command.usage:
            await self.submit(value)
            return
        editor.load_value(value + " ")

    async def reset_conversation(self, transcript: tuple[tuple[str, str], ...]) -> None:
        """Yeni ya da devam edilen oturum: ekran o oturumun konuşmasını gösterir."""
        await self.query(ChatMessage).remove()
        await self.query(".flow-entry").remove()
        await self.query(".tool-line").remove()
        await self.query(ToolGroup).remove()
        await self.query(ThoughtBlock).remove()
        self._tool_entries.clear()
        self.close_group()
        self.summary.reset()
        self.refresh_summary()
        conversation = self.query_one("#conversation", VerticalScroll)
        for role, text in transcript:
            kind = "user" if role == "Sen" else "agent"
            await conversation.mount(ChatMessage(role, text, kind=kind))
        self.query_one("#welcome").display = not transcript
        self.query_one("#flow-empty").display = True
        self._turn_number = sum(role == "Sen" for role, _ in transcript)
        self.turn_failed = False
        self._last_result = ""
        self._retry = None
        self.report = None

    async def consume(self, question: str, images: tuple[ImageAttachment, ...] = ()) -> None:
        events_seen = self._active_events
        finished = False
        self._reply = None
        try:
            async with aclosing(self.agent.run(question, images)) as stream:
                send: bool | str | None = None
                while True:
                    try:
                        event = await stream.asend(send)
                    except StopAsyncIteration:
                        break
                    send = None
                    self.session_log.write(event)
                    events_seen.append(event)
                    self.summary.update(event)
                    self.refresh_summary()
                    match event:
                        case TaskStarted():
                            self.close_group()
                            self._replied_this_turn = False
                            self._turn_started = time.monotonic()
                            await self.add_flow(f"Tur {self._turn_number}")
                        case ModelStarted(step=step):
                            self._reply = None
                            self._thought = None
                            self._last_thought = None
                            self.set_activity("Model bekleniyor")
                            running = f"{g.RUNNING} Model · adım {step}"
                            self._model_entry = await self.add_flow(running)
                        case ModelTextDelta(text=text):
                            if self._reply is None:
                                self.close_group()
                                self._reply = self.new_reply()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._reply
                                )
                            self.set_activity("Yanıt geliyor")
                            await self._reply.append_delta(text)
                        case ModelReasoningDelta(text=text):
                            if self._thought is None:
                                if self.session.thinking == "acik":
                                    self.close_group()  # open thinking reads inline, in order
                                self._thought = self.new_thought()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._thought, before=self._reply
                                )
                            self.set_activity("Düşünüyor")
                            self._thought.append(text)
                        case ModelReplied(
                            step=step, text=text, duration_seconds=duration, reasoning=reasoning
                        ):
                            if self._thought is None and reasoning:
                                # Akış vermeyen adaptör: özet tamamlanmış yanıtla gelir.
                                self._thought = self.new_thought(reasoning, done=True)
                                if self.session.thinking == "acik":
                                    self.close_group()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._thought, before=self._reply
                                )
                            elif self._thought is not None:
                                self._thought.finish()
                            self._last_thought = self._thought
                            self._thought = None
                            if self._reply is None and text:
                                self.close_group()
                                self._reply = self.new_reply()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._reply
                                )
                            if self._reply is not None:
                                await self._reply.finish(text)
                            done = f"{g.OK} Model · adım {step} · {seconds(duration)}"
                            self.refresh_infobar()  # cost grows with every reply
                            if self._model_entry is not None:
                                self._model_entry.update(Text(done))
                                self._model_entry = None
                            else:
                                await self.add_flow(done)
                        case PermissionRequested(call=call, summary=summary):
                            self.set_status(f"{g.ASK} İzin bekleniyor")
                            await self.add_flow(f"? izin isteniyor · {call.name}")
                            self.alert(f"İzin bekleniyor: {call.name}")
                            # Karar argümana göre verilir; ayrıntı yalnız pencerede görünür.
                            rows = edit_diff(call, self.session.root)
                            diff = (
                                f"[$text-muted]{stat_text(rows)}[/]\n" + diff_markup(rows)
                                if rows
                                else None
                            )
                            choice = await self.push_screen_wait(
                                PermissionDialog(call, summary, diff=diff)
                            )
                            if choice == "always":
                                self.agent.permissions.grant(call.name)
                            send = choice != "deny"
                        case PromptRefined() if self.session.permissions.bypass:
                            send = None  # no picker: the English version, the first choice
                        case PromptRefined():
                            self.set_status(f"{g.ASK} Mesaj netleştirildi · seçim bekleniyor")
                            picked = await self.push_screen_wait(PickerScreen(refine_picker(event)))
                            send = refine_choice(event, picked.value if picked else None)
                        case QuestionAsked() if self.session.permissions.bypass:
                            send = None  # no answer: the model states its own assumption
                        case QuestionAsked(question=question, options=options):
                            await self.add_flow(f"? ajan soruyor · {question}")
                            self.alert("Ajan bir soru sordu")
                            send = await self.ask_inline(question, options)
                        case ToolStarted(call=call, summary=summary):
                            self.set_activity(f"{call.name} çalışıyor")
                            line, group = await self.add_tool_row(call, summary)
                            self._tool_entries[call.id] = (
                                await self.add_flow(f"{g.RUNNING} {call.name}"),
                                line,
                                group,
                            )
                        case ToolFinished(
                            call=call,
                            result=result,
                            duration_seconds=duration,
                            details=details,
                        ):
                            root = self.session.root
                            entry, line, group = self._tool_entries.pop(call.id, (None, None, None))
                            # Akış paneli dar: komut/yol yalnız sohbet satırında, orada göreli.
                            flow_text = Text(
                                f"{row_text(event, root, with_action=False)}\n  {seconds(duration)}"
                            )
                            # Kısa sürenin sohbette anlamı yok; yarım saniyeyi aşınca yazılır.
                            took = (
                                f" · {elapsed(duration)}"
                                if duration is not None and duration >= 0.5
                                else ""
                            )
                            line_text = Text(
                                f"{row_text(event, root)}{took}", no_wrap=True, overflow="ellipsis"
                            )
                            if entry is None or line is None:
                                entry = await self.add_flow("")
                                line = await self.add_tool_line("")
                            entry.update(flow_text)
                            line.set_text(line_text)
                            if (
                                isinstance(line, ToolRow)
                                and group is None
                                and (result.is_error or not line.has_detail)
                            ):
                                line.set_detail(escape(output_excerpt(result.content, root)))
                            line.set_class(result.is_error, "tool-error")
                            line.set_class(row_glyph(event) == g.WARN, "tool-warn")
                            if group is not None:
                                group.errors += result.is_error
                                group.last = time.monotonic()
                                group.refresh_title()
                            if call.name == "bash":
                                # Kalıcı `cd` komutun bittiği klasörü değiştirir; üst barı tazele.
                                self.refresh_infobar()
                            if call.name == "update_plan" and not result.is_error:
                                await self.add_flow("Plan\n" + "\n".join(plan_lines(details)))
                        case Steered(step=step, text=text):
                            self.close_group()
                            await self.acknowledge_steer(text)
                            await self.add_flow(f"{g.STEER} araya girildi · adım {step}")
                        case CodeBlocksSaved():
                            await self.add_flow(f"{g.OK} {code_blocks_summary(event)}")
                        case HarnessIntervened():
                            note = intervention_summary(event)
                            await self.add_flow(f"{g.INTERVENTION} openhood · {note}")
                        case ContextCompacted():
                            await self.add_flow(
                                f"{g.INTERVENTION} openhood · {compaction_summary(event)}"
                            )
                        case TaskFinished(reason=reason):
                            finished = True
                            self._activity = ""
                            self.alert(
                                "Görev bitti" if reason == "done" else f"Görev sona erdi · {reason}"
                            )
                            self.run_worker(
                                self.refresh_status_info(), group="status-info", exit_on_error=False
                            )
                            if reason in {"cancelled", "error"}:
                                self.turn_failed = True
                            if reason == "error":
                                self._turn_error = event.error or ""
                            entry = Static(
                                self.pairs_text(
                                    [(str(k), str(v)) for k, v in summary_items(events_seen)]
                                ),
                                classes="flow-entry",
                            )
                            await self.query_one("#flow", VerticalScroll).mount(entry)
                            self._last_result = {
                                "done": f"{g.OK} Tamamlandı · {self.summary.step} adım · "
                                f"{elapsed(time.monotonic() - self._turn_started)}",
                                "step_limit": STEP_LIMIT_HINT,
                                "cancelled": STOPPED_NOTE,
                                "error": f"{g.FAIL} Hata · Enter: tekrar dene",
                            }[reason]
                            self.set_status(self._last_result)
                        case ContextAssembled():
                            pass  # Bağlam terminale sığmaz; kayıtta ve HTML incelemede durur.
        except asyncio.CancelledError:
            if not finished:
                self._record_cancelled_turn(question, events_seen)
                self.turn_failed = True
                self._last_result = STOPPED_NOTE
                self.set_status(self._last_result)
            raise
        except Exception as exc:
            self.turn_failed = True
            if not finished:
                self._turn_error = str(exc) or type(exc).__name__
                self._last_result = f"{g.FAIL} Hata · Enter: tekrar dene"
                self.set_status(self._last_result)
        finally:
            await self.end_turn(question)

    async def end_turn(self, question: str) -> None:
        """Turn is over (done, stopped or errored): the session stays usable either way."""
        if self._reply is not None:
            await self._reply.close_stream()
            if self.turn_failed:
                self._reply.query_one(".message-role", Static).update(
                    Text("Ajan · yanıt tamamlanmadı")
                )
        if self._turn_error is not None:
            self._retry = self._turn_input
            await self.show_turn_error(self._turn_error)
        elif self.turn_failed:
            await self.show_turn_note(STOPPED_NOTE)
        self.busy = False
        self.finish_external()
        if self._active_question == question:
            self._active_question = None
            self._active_events = []
        if self.turn_failed and self._pending:
            self._hold_pending = True
            self.notice(
                f"{len(self._pending)} giriş sırada · yeni bir mesaj gönderince devam eder",
                severity="warning",
            )
        self.pump_idle()

    async def show_turn_error(self, error: str) -> None:
        """Error card in the chat: the message (short, paths relative) and how to go on."""
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(
            ErrorCard(error_summary(error, self.session.root))
        )

    async def show_turn_note(self, text: str) -> None:
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(
            Static(Text(text), classes="turn-note")
        )

    def _record_cancelled_turn(self, question: str, events_seen: list[Event]) -> None:
        if not any(isinstance(event, TaskStarted) for event in events_seen):
            started = TaskStarted(
                task=question,
                model=self.model_label,
                timestamp=datetime.now(UTC),
            )
            self.session_log.write(started)
            events_seen.append(started)
        if any(isinstance(event, TaskFinished) for event in events_seen):
            return
        steps = max(
            (event.step for event in events_seen if isinstance(event, ModelStarted)),
            default=0,
        )
        finished = TaskFinished(
            reason="cancelled",
            steps=steps,
            timestamp=datetime.now(UTC),
        )
        self.session_log.write(finished)
        events_seen.append(finished)

    # ---- live channel (cli/live.py): the server runs in its own thread; each message is moved
    # into the UI loop, then approval and the turn go the normal way.

    def open_live(self) -> None:
        if self.live is None:
            return
        self._ui_loop = asyncio.get_running_loop()
        try:
            self.live.start()
        except OSError:
            self.live = None
            return
        self.notify(
            f"Canlı kanal açık: {self.live.live_id}",
            timeout=5,
        )

    def close_live(self) -> None:
        if self.live is None:
            return
        for incoming in [*self._live_queue, *([self._live_current] if self._live_current else [])]:
            incoming.decide(False, "Oturum kapandı")
        self.live.close()

    def live_state(self) -> tuple[bool, int]:
        """Read from the server thread: (turn running, messages waiting)."""
        return self._busy, len(self._live_queue) + (self._live_current is not None)

    def on_live_message(self, incoming: Incoming) -> None:
        """Called in the server thread; hands the message to the UI loop."""
        if self._ui_loop is not None:
            with suppress(RuntimeError):  # app is closing
                self._ui_loop.call_soon_threadsafe(self.enqueue_live, incoming)

    def enqueue_live(self, incoming: Incoming) -> None:
        self._live_queue.append(incoming)
        if self.busy:
            self.notice(f"{g.ASK} Dışarıdan mesaj sırada · {incoming.sender}", timeout=3)
        self.pump_idle()

    # ---- boşta bekleme kuyruğu: tur bitince önce yerel sıra (araya giren mesaj, komut),
    # sonra dışarıdan gelen mesajlar. Tek worker, tek sıra.

    def pump_idle(self) -> None:
        """Boştayken bekleyen ilk girişi başlatır; her tur/komut bitince yeniden çağrılır."""
        if self._idle_pumping or self.busy:
            return
        first = self._pending[0] if self._pending and not self._hold_pending else None
        if (
            first is not None
            and is_command(first.text)
            and self.job is not None
            and self.job.is_running
        ):
            return  # yavaş komut bitince finish_command yeniden çağırır
        if first is None and not self._live_queue:
            return
        self._idle_pumping = True
        self.run_worker(self.drain_idle(), name="idle-queue", group="idle", exit_on_error=False)

    async def drain_idle(self) -> None:
        """Sıradaki tek girişi başlatır: araya giren mesaj tur, komut komut, dışarıdan onay."""
        try:
            if self._pending and not self._hold_pending:
                item = self._pending.popleft()
                self.refresh_queue()
                if is_command(item.text):
                    await self.run_command(item.text, clear_editor=False)
                else:
                    started = await self.start_turn(item.text, images=item.images, note=item.note)
                    if not started and self.busy:
                        self._pending.appendleft(item)  # yer kapılmış: kaybetme, sonra dene
                        self.refresh_queue()
                return
            await self.drain_live()
        finally:
            self._idle_pumping = False
            held = self._hold_pending or not self._pending
            if not self.busy and not (held and not self._live_queue):
                self.call_later(self.pump_idle)

    async def drain_live(self) -> None:
        """Approves the next message (no question once trusted) and starts its turn."""
        try:
            while self._live_queue and not self.busy:
                incoming = self._live_current = self._live_queue.popleft()
                if incoming.withdrawn:
                    continue
                assert self.live is not None
                if not self.live.trusted and not self.session.permissions.bypass:
                    choice = await self.push_screen_wait(
                        PermissionDialog(
                            ToolCall(id="live", name="mesaj", arguments=""),
                            title=f"Dışarıdan mesaj: {incoming.sender}",
                            body=incoming.text,
                        )
                    )
                    if choice == "deny":
                        incoming.decide(False, "Kullanıcı reddetti")
                        continue
                    if choice == "always":
                        self.live.trusted = True
                await self.start_turn(incoming.text, agent_task(incoming), incoming=incoming)
                return
        finally:
            self._live_current = None

    def finish_external(self) -> None:
        """The outside message's turn ended or was stopped: hand its result to the sender."""
        incoming, self._external = self._external, None
        if incoming is None:
            return
        incoming.finish(
            turn_result(
                self._active_events,
                self.session_log.path,
                self._external_started,
            )
        )

    async def wait_turn(self) -> None:
        if self._turn is not None:
            with suppress(WorkerCancelled):
                await self._turn.wait()

    def new_thought(self, text: str = "", *, done: bool = False) -> ThoughtBlock:
        return ThoughtBlock(text, collapsed=self.session.thinking == "katli", done=done)

    def copy_to_clipboard(self, text: str) -> None:
        """OSC 52'ye ek olarak sistem pano aracıyla da yazar (VTE OSC 52'yi yok sayar)."""
        super().copy_to_clipboard(text)

        async def copy() -> None:
            if not await asyncio.to_thread(copy_text, text):
                self.notify(
                    "Pano aracı bulunamadı (wl-clipboard ya da xclip kurun); "
                    "terminal destekliyorsa OSC 52 ile kopyalandı.",
                    title="Kopyala",
                    severity="warning",
                )

        self.run_worker(copy(), group="clipboard", exit_on_error=False)

    async def action_interrupt(self) -> None:
        """Ctrl+C, Linux alışkanlığıyla: önce seçili metni kopyalar, sonra işi durdurur,
        sonra taslağı siler; boştayken art arda iki kez basılırsa çıkar."""
        focused = self.focused
        selected = (
            focused.selected_text if isinstance(focused, TextArea) else None
        ) or self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify(f"Kopyalandı ({len(selected)} karakter)", timeout=2)
            return
        if self.screen is not self.screen_stack[0] or self.busy:
            await self.action_stop()
            return
        editor = self.query_one(ComposeInput)
        if editor.text:
            editor.clear()
            self.notice("Taslak silindi · çıkmak için Ctrl+C'ye iki kez bas", timeout=3)
            return
        now = time.monotonic()
        if now - self._last_interrupt < self.QUIT_WINDOW_SECONDS:
            await self.action_quit()
            return
        self._last_interrupt = now
        self.notice("Çıkmak için Ctrl+C'ye tekrar bas", timeout=2)

    def fit_editor(self) -> None:
        """The editor grows with its text: 3 lines at least, about 12 at most (less on a short
        terminal), then it scrolls."""
        editor = self.query_one(ComposeInput)
        lines = editor.wrapped_document.height
        if self.has_class("compact"):
            low, high = 1, 4
        else:
            low, high = 3, max(3, min(12, (self.size.height - 12) // 2))
        editor.styles.height = min(max(lines, low), high) + 2  # + border

    async def action_history_search(self) -> None:
        """Ctrl+R: search the sent prompts of this project; the choice goes into the editor."""
        if self.screen is not self.screen_stack[0]:
            return
        editor = self.query_one(ComposeInput)
        entries = editor.prompts.search("")
        if not entries:
            self.notice("Geçmiş boş · gönderdiğin mesajlar burada birikir", timeout=3)
            return
        choices = tuple(Choice(value=e, label=shorten(e, 300)) for e in entries[:300])

        def picked(choice: Choice | None) -> None:
            if choice is not None:
                editor.load_value(choice.value)
            editor.focus()

        await self.push_screen(PickerScreen(Picker("history", "Geçmişte ara", choices)), picked)

    def action_external_edit(self) -> None:
        """Ctrl+G: the draft opens in $VISUAL/$EDITOR (nano or vi if unset); the result returns."""
        if self.screen is not self.screen_stack[0]:
            return
        editor = self.query_one(ComposeInput)
        try:
            with self.suspend():
                result = edit_text(editor.value)
        except SuspendNotSupported:
            result = edit_text(editor.value)
        if result is None:
            self.notice(
                "Düzenleyici açılamadı · EDITOR tanımla (nano ya da vi kuruluysa o kullanılır)",
                severity="warning",
            )
            return
        editor.load_value(result)
        editor.focus()

    @on(ComposeInput.ShowShortcuts)
    @on(events.Click, "#keys")
    async def action_shortcuts(self) -> None:
        if self.screen is self.screen_stack[0]:
            await self.push_screen(InfoScreen("Kısayollar", self.shortcuts_text()))

    def action_cycle_permissions(self) -> None:
        """Shift+Tab: permission mode default <-> bypass, for this session only."""
        if self.screen is not self.screen_stack[0]:
            self.screen.focus_previous()  # modal dialogs keep Shift+Tab as "previous widget"
            return
        self.session.cycle_permissions()
        self.refresh_infobar()
        self.refresh_summary()
        if self.session.permissions.bypass:
            self.notice(
                "İzin kipi: bypassPermissions · hiçbir şey sorulmaz",
                severity="warning",
                timeout=5,
            )
        else:
            self.notice("İzin kipi: varsayılan · yazma, komut ve ağ araçları sorulur", timeout=4)

    def action_toggle_output(self) -> None:
        """Ctrl+O: the last tool row or group opens (its output, diff or thinking) or closes."""
        if self.screen is not self.screen_stack[0]:
            return
        for widget in reversed(list(self.query_one("#conversation").children)):
            if isinstance(widget, ToolGroup) or (
                isinstance(widget, ToolRow) and (widget.has_detail or widget.thought)
            ):
                widget.collapsed = not widget.collapsed
                return
        self.notice("Açılacak araç çıktısı yok", timeout=2)

    def alert(self, text: str) -> None:
        """A finished turn or a waiting prompt reaches the user even when the terminal is in
        the background: OSC 9 where the terminal shows it, else the bell."""
        if self.app_focus or os.environ.get("OPENHOOD_NO_NOTIFY"):
            return
        self._write_raw(alert_sequence(text))

    def _write_raw(self, sequence: str) -> None:
        driver = getattr(self, "_driver", None)
        if driver is not None and not self.is_headless:
            driver.write(sequence)

    def sync_editor_theme(self, theme: Theme) -> None:
        self.query_one(ComposeInput).theme = theme.name

    def action_cycle_panel(self) -> None:
        name = self.session.cycle_panel()
        self.apply_display()
        self.notify(f"Panel: {name}", timeout=2)

    def tick(self) -> None:
        """Tur sürerken özet panelindeki sayaç ve durum satırındaki süre saniyede bir ilerlesin."""
        if self.busy:
            self.refresh_summary()
            if self._activity:
                self.render_activity()
        elif self._job_started:
            self.render_job()

    async def action_stop(self) -> None:
        if isinstance(self.screen, PermissionDialog):
            self.screen.dismiss("deny")  # Esc izin penceresinde "reddet" demektir
            return
        if isinstance(self.screen, (PickerScreen, KeyScreen, InfoScreen)):
            self.screen.dismiss(None)
            return
        if self.query_one("#suggest", SuggestList).display:
            self._suggest_dismissed = self.query_one(ComposeInput).text
            self.hide_suggestions()
            return
        if not self.busy and self.job is not None and self.job.is_running:
            self.job.cancel()
            self._job_started = 0.0
            self.notice("Komut durduruldu", timeout=3)
            return
        if self.busy and self._turn is not None:
            self._turn.cancel()
            await self.wait_turn()
            # Başlamadan iptal edilen coroutine consume() finally bloğuna giremez.
            if self.busy:
                question = self._active_question or ""
                if self._active_question is not None:
                    self._record_cancelled_turn(self._active_question, self._active_events)
                self.turn_failed = True
                self._last_result = STOPPED_NOTE
                self.set_status(self._last_result)
                await self.end_turn(question)

    def on_unmount(self) -> None:
        self.pop_window_title()
        self.close_live()

    async def action_quit(self) -> None:
        await self.action_stop()
        self.exit()

    def action_latest(self) -> None:
        self.query_one("#conversation", VerticalScroll).scroll_end(animate=False, immediate=True)

    def page_target(self) -> VerticalScroll:
        if isinstance(self.screen, PermissionDialog):
            return self.screen.query_one("#permission-scroll", VerticalScroll)
        flow = self.query_one("#flow", VerticalScroll)
        return (
            flow
            if self.focused is flow or (self.focused is not None and flow in self.focused.ancestors)
            else self.query_one("#conversation", VerticalScroll)
        )

    def action_page_up(self) -> None:
        self.page_target().scroll_page_up(animate=False)

    def action_page_down(self) -> None:
        self.page_target().scroll_page_down(animate=False)

    def action_toggle_theme(self) -> None:
        self.theme = f"harness-{self.session.cycle_theme()}"

    async def build_report(self) -> Path | None:
        """Kayıttan HTML incelemeyi o an üretir (arayüzü dondurmamak için ayrı iş parçacığında)."""
        path = self.session_log.path
        if not path.is_file() or path.stat().st_size == 0:
            self.notice("Henüz inceleme raporu yok.", timeout=3)
            return None
        self.notice("İnceleme hazırlanıyor…", timeout=3)
        try:
            self.report = await asyncio.to_thread(write_report, path)
        except (OSError, ValueError):
            await self.add_flow("! Rapor oluşturulamadı; JSONL kaydına bak.")
            return None
        self.notice(f"İnceleme: {self.report}", timeout=8)
        return self.report

    async def action_inspect(self) -> None:
        report = await self.build_report()
        if report is not None:
            self.open_url(report.resolve().as_uri())


def run_tui(
    make_session: Callable[[httpx.AsyncClient], ChatSession],
    *,
    resume: bool = False,
    pick: bool = False,
) -> Path:
    """Tam ekran sohbeti açar; kapanınca son kullanılan kayıt dosyasının yolunu döner."""

    async def run() -> Path:
        async with httpx.AsyncClient(timeout=120) as http:
            session = make_session(http)
            reply = (
                session.resume_latest()
                if resume
                else await session.run("/resume")
                if pick
                else None
            )
            app = HarnessApp(
                session, initial_reply=reply, keymap=load_keymap(), live_folder=run_dir()
            )
            await app.run_async()
            return session.log.path

    return asyncio.run(run())
