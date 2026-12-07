"""Permission request in place: a block above the editor, not a window.

Reading order is top to bottom: what is asked, the diff or command, then the choices.
"""

import asyncio
import json
from pathlib import Path
from typing import cast

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.compose import ComposeInput
from openhood.cli.render import PermissionChoice
from openhood.cli.tool_rows import action_text
from openhood.cli.tui.composer import ComposerMixin
from openhood.messages import ToolCall

ANSWERS: tuple[PermissionChoice, ...] = ("allow", "always", "deny")


def permission_text(arguments: str) -> str:
    """Readable arguments: a JSON object becomes "key: value", strings keep real newlines."""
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


class PermissionOption(Static):
    """One answer of the block; a click chooses it."""

    def __init__(self, answer: PermissionChoice) -> None:
        super().__init__(copy.perm_button(answer), id=answer, classes="perm-option")
        self.answer: PermissionChoice = answer

    def press(self) -> None:
        block = next(a for a in self.ancestors if isinstance(a, PermissionBlock))
        block.choose(self.answer)

    def on_click(self) -> None:
        self.press()


class PermissionBlock(Vertical, can_focus=True):
    """A tool call the permission layer wants to ask about: allow, allow for the session, deny.

    Keys: e / o / r answer directly; Left/Right and Tab move the marker, Enter takes it; Up/Down
    scroll long content. Esc (the app's stop key) denies.
    """

    BINDINGS = [
        Binding("e", "choose('allow')", copy.PERM_ALLOW, show=False),
        Binding("o", "choose('always')", copy.PERM_ALWAYS, show=False),
        Binding("r", "choose('deny')", copy.PERM_DENY, show=False),
        Binding("enter", "take", show=False),
        Binding("left,shift+tab", "move(-1)", show=False),
        Binding("right,tab", "move(1)", show=False),
    ]

    def __init__(
        self,
        call: ToolCall,
        summary: str = "",
        *,
        title: str | None = None,
        body: str | None = None,
        diff: str | None = None,
        root: Path | None = None,
    ) -> None:
        """title/body: shown instead of the ones derived from the call (outside messages).

        diff: Textual markup of the edit's unified diff; it replaces the raw arguments."""
        super().__init__(id="permission-block")
        self._call = call
        self._summary = summary
        self._title = title
        self._body = body
        self._diff = diff
        self._root = root
        self.index = 0  # the marked answer
        self.result: asyncio.Future[PermissionChoice] | None = None

    def compose(self) -> ComposeResult:
        title = self._title or copy.permission_title(
            self._call.name, action_text(self._call, self._summary, self._root)
        )
        body = self._body if self._body is not None else permission_text(self._call.arguments)
        yield Static(Text(title), id="permission-title")
        with VerticalScroll(id="permission-scroll"):
            if self._diff is not None:
                yield Static(self._diff, id="permission-args", classes="diff")
            else:
                yield Static(Text(body), id="permission-args")
        with Horizontal(id="permission-options"):
            for answer in ANSWERS:
                yield PermissionOption(answer)

    def on_mount(self) -> None:
        self.mark()
        self.fit_content()

    def on_resize(self) -> None:
        self.fit_content()

    def fit_content(self) -> None:
        """The content box takes at most 60% of the screen; title and answers stay visible."""
        room = max(3, int(self.screen.size.height * 0.6) - 4)  # 4: rule, title, gap, answers
        self.query_one("#permission-scroll", VerticalScroll).styles.max_height = room

    def mark(self) -> None:
        for number, option in enumerate(self.query(PermissionOption)):
            option.set_class(number == self.index, "-marked")
            option.update(
                f"{g.FOCUS} {copy.perm_button(option.answer)}"
                if number == self.index
                else f"  {copy.perm_button(option.answer)}"
            )

    def action_move(self, delta: int) -> None:
        self.index = (self.index + delta) % len(ANSWERS)
        self.mark()

    def action_take(self) -> None:
        self.choose(ANSWERS[self.index])

    def action_choose(self, choice: PermissionChoice) -> None:
        self.choose(choice)

    def choose(self, choice: PermissionChoice) -> None:
        if self.result is not None and not self.result.done():
            self.result.set_result(choice)

    def on_key(self, event: events.Key) -> None:
        # Arrows scroll the content; the marker moves with Left/Right.
        scroll = self.query_one("#permission-scroll", VerticalScroll)
        moves = {"up": scroll.scroll_up, "down": scroll.scroll_down}
        if event.key in moves:
            moves[event.key](animate=False)
            event.stop()


class PermissionMixin(ComposerMixin):
    """Asking inside the chat screen."""

    async def ask_permission(
        self,
        call: ToolCall,
        summary: str = "",
        *,
        title: str | None = None,
        body: str | None = None,
        diff: str | None = None,
    ) -> PermissionChoice:
        """Shows the block in place of the editor and waits for the answer."""
        row = self.query_one("#input-row")
        block = PermissionBlock(
            call, summary, title=title, body=body, diff=diff, root=self.session.root
        )
        block.result = asyncio.get_running_loop().create_future()
        self._permission_block = block
        row.display = False
        await self.query_one("#composer").mount(block, before=row)
        block.focus()
        try:
            return await block.result
        finally:
            self._permission_block = None
            await block.remove()
            row.display = True
            self.query_one(ComposeInput).focus()
