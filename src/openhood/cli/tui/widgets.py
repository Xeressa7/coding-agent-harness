"""Chat widgets: messages, error line, thought block, tool rows and groups."""

from collections import Counter
from dataclasses import dataclass

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.markup import escape
from textual.widget import Widget
from textual.widgets import Collapsible, Markdown, OptionList, Static
from textual.widgets.markdown import MarkdownStream

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.tool_rows import BULLET_COLORS, RowView, group_title

USER_FOLD_LINES = 8  # longer user messages start folded


class ChatMessage(Vertical):
    """One message of the flat transcript: no frame, no role label.

    kind: user (a prompt mark), ask (the agent's question, marked), agent (plain text) or
    command (a /command reply). `role` says who speaks; only an outside sender is shown, as a dim
    line above its text.
    """

    def __init__(self, role: str, source: str = "", *, kind: str = "agent") -> None:
        super().__init__(classes=f"message {kind}-message")
        self.role = role
        self.kind = kind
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
            return Text(copy.FOLD_LESS)
        return Text(copy.fold_more(len(self.source.splitlines()) - USER_FOLD_LINES))

    def compose(self) -> ComposeResult:
        if self.kind == "user" and self.role and self.role != copy.ROLE_USER:
            yield Static(Text(self.role), classes="message-sender")  # an outside sender
        mark = {"user": g.PROMPT, "ask": g.ASK}.get(self.kind)
        if mark is None:
            yield self.markdown
        else:
            with Horizontal(classes="message-row"):
                yield Static(mark, classes="message-mark")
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
    """A task ended with an error: one classified line and the way to retry, no frame."""

    def __init__(self, body: str) -> None:
        super().__init__(classes="message error-message")
        self.body = body

    def compose(self) -> ComposeResult:
        yield Static(f"[$error]{g.FAIL}[/] {escape(self.body)}", classes="error-body")
        yield Static(Text(copy.RETRY_HINT), classes="error-hint")


class TurnNote(Static):
    """The closing line of a task: done with its time, or the reason it did not finish."""

    def __init__(self, glyph: str, text: str, *, state: str = "done") -> None:
        color = BULLET_COLORS[state]
        super().__init__(f"[{color}]{glyph}[/] [$text-muted]{escape(text)}[/]", classes="turn-note")
        self.plain = f"{glyph} {text}"


class ThoughtBlock(Collapsible):
    """Reasoning the provider shows (summary or open); dim, above the reply.

    The view is chosen with `/thinking`: folded (one heading line, click to open), open
    (fully visible while streaming) or hidden (never drawn; stays in the log). The heading
    shows the thinking activity while streaming, then a label and the word count.
    """

    def __init__(self, text: str = "", *, collapsed: bool = False, done: bool = False) -> None:
        self.source = text
        self.done = done
        self._body = Static(Text(text), classes="thought-text")
        super().__init__(self._body, title=self._heading(), collapsed=collapsed, classes="thought")

    def _heading(self) -> str:
        return copy.thought_heading(self.done, len(self.source.split()))

    def append(self, text: str) -> None:
        self.source += text
        self._body.update(Text(self.source))
        self.title = self._heading()

    def finish(self) -> None:
        self.done = True
        self.title = self._heading()


class ToolLine(Static):
    """Tool row without anything to expand; `view` keeps what is shown so it can join a group."""

    def __init__(self, view: RowView) -> None:
        super().__init__(view.markup(), classes="tool-line tool-plain")
        self.view = view

    @property
    def plain(self) -> str:
        return self.view.plain()

    def set_view(self, view: RowView) -> None:
        self.view = view
        self.update(view.markup())


class ToolRow(Collapsible):
    """Tool row: expanding it shows the step's thinking and the tool's output (a diff for edits).

    Ctrl+O toggles the last one. Without anything to show the row looks like a plain line.
    """

    def __init__(self, view: RowView, thought: str, detail: str = "") -> None:
        self.view = view
        self.thought = thought
        self.has_detail = False
        self._detail = Static("", classes="tool-detail")
        body: list[Widget] = []
        if thought:
            body.append(Static(Text(thought), classes="thought-text thought"))
        body.append(self._detail)
        super().__init__(
            *body,
            title=view.markup(),
            collapsed=True,
            collapsed_symbol="",
            expanded_symbol="",
            classes="tool-line tool-thought" + ("" if thought else " tool-plain"),
        )
        if detail:
            self.set_detail(detail)

    @property
    def plain(self) -> str:
        return self.view.plain()

    def set_view(self, view: RowView) -> None:
        self.view = view
        self.title = view.markup()

    def set_detail(self, markup: str) -> None:
        """Output shown when expanded (Textual markup)."""
        self._detail.update(markup)
        self.has_detail = bool(markup)


@dataclass
class LoneRow:
    call_id: str
    row: ToolLine | ToolRow
    kind: str
    started: float


class ToolGroup(Collapsible):
    """Consecutive read-only steps in one collapsed row (title from tool_rows.group_title)."""

    def __init__(self, started: float) -> None:
        super().__init__(
            title=copy.GROUP_TITLE,
            collapsed=True,
            collapsed_symbol="",
            expanded_symbol="",
            classes="tool-group",
        )
        self.counts: Counter[str] = Counter()
        self.errors = 0
        self.started = started
        self.last = started

    async def add(self, widget: Widget) -> None:
        await self.query_one(Collapsible.Contents).mount(widget)

    @property
    def plain(self) -> str:
        return f"{g.DOT} {group_title(dict(self.counts), self.errors, '')}"

    def refresh_title(self) -> None:
        color = BULLET_COLORS["error" if self.errors else "done"]
        title = escape(group_title(dict(self.counts), self.errors, ""))
        self.title = f"[{color}]{g.DOT}[/] {title}"
