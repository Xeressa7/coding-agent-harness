"""Permission request window."""

import json
from pathlib import Path
from typing import cast

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from openhood.cli import copy
from openhood.cli.render import PermissionChoice
from openhood.cli.tool_rows import (
    action_text,
)
from openhood.messages import ToolCall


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


class PermissionDialog(ModalScreen[PermissionChoice]):
    """Shows a tool call the permission layer wants to ask about: allow, deny or session-wide.

    Long arguments scroll in their own box and the buttons stay visible; keys: Enter/e allow,
    o always, Esc/r deny.
    """

    BINDINGS = [
        Binding("e", "choose('allow')", copy.PERM_ALLOW),
        Binding("o", "choose('always')", copy.PERM_ALWAYS),
        Binding("r", "choose('deny')", copy.PERM_DENY),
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
        super().__init__()
        self._call = call
        self._summary = summary
        self._title = title
        self._body = body
        self._diff = diff
        self._root = root

    def compose(self) -> ComposeResult:
        title = self._title or copy.permission_title(
            self._call.name, action_text(self._call, self._summary, self._root)
        )
        body = self._body if self._body is not None else permission_text(self._call.arguments)
        with Vertical(id="permission-dialog"):
            yield Static(Text(title), id="permission-title")
            with Horizontal(id="permission-actions"):
                yield Button(copy.perm_button("allow"), id="allow", variant="primary")
                yield Button(copy.perm_button("always"), id="always")
                yield Button(copy.perm_button("deny"), id="deny")
            yield Static(copy.PERM_SCROLL_HINT, id="permission-keys")
            with VerticalScroll(id="permission-scroll"):
                if self._diff is not None:
                    yield Static(self._diff, id="permission-args", classes="diff")
                else:
                    yield Static(Text(body), id="permission-args")

    def on_mount(self) -> None:
        self.query_one("#allow", Button).focus()
        self.query_one("#permission-keys", Static).display = False
        self.call_after_refresh(self.fit_content)

    def on_resize(self) -> None:
        self.call_after_refresh(self.fit_content)

    def fit_content(self) -> None:
        """The content box is as tall as fits, keeping the window within 90% of the screen."""
        title = self.query_one("#permission-title", Static).outer_size.height
        rest = self.query_one("#permission-actions").outer_size.height + 1  # 1: scroll hint
        room = int(self.size.height * 0.9) - 2 - title - rest  # 2: window frame
        scroll = self.query_one("#permission-scroll", VerticalScroll)
        scroll.styles.max_height = max(1, room)
        self.call_after_refresh(self.show_scroll_hint)

    def show_scroll_hint(self) -> None:
        """The scroll hint appears only when the content does not fit."""
        scroll = self.query_one("#permission-scroll", VerticalScroll)
        self.query_one("#permission-keys", Static).display = scroll.max_scroll_y > 0

    def on_key(self, event: events.Key) -> None:
        # Arrows scroll the content even while a button has focus.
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
