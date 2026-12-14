"""The message editor: atomic chips, large-paste placeholders, history, suggestion keys."""

import asyncio
import re
from typing import Any

from textual import events
from textual.message import Message
from textual.widgets import TextArea

from openhood.cli import copy
from openhood.cli.attachments import AttachmentError, dropped_paths, from_file, store
from openhood.cli.clipboard import paste_image, paste_text
from openhood.cli.history import PromptHistory
from openhood.messages import ImageAttachment

PASTE_LINES = 5  # a paste with more lines than this becomes a placeholder
PASTE_CHARS = 800  # ... or one with more characters
CHIP = re.compile(copy.CHIP_PATTERN)
Location = tuple[int, int]
ENTER_KEYS = {"enter", "ctrl+enter"}


class ComposeInput(TextArea):
    """Enter submits; Ctrl+J, Shift+Enter and a trailing `\\` open a new line.

    Most Linux terminals (GNOME Terminal, Konsole) send Shift+Enter as plain Enter; Ctrl+J and
    `\\` + Enter work everywhere. Ctrl+V pastes the system clipboard (Textual's own Ctrl+V only
    knows what was copied inside the app).

    Image attachments and long pastes enter at the cursor as chips (see `copy.chip_image`,
    `copy.chip_paste`). A chip acts as one character: arrows jump over it, Backspace/Delete
    remove it whole; a deleted chip drops its attachment. In the submitted text, paste chips
    are replaced by the real content (`value`).
    """

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class AttachmentsChanged(Message):
        """The attachment list changed: refresh the bar above."""

    class SuggestMove(Message):
        """↑/↓ in the suggestion list."""

        def __init__(self, delta: int) -> None:
            super().__init__()
            self.delta = delta

    class SuggestAccept(Message):
        """Tab (enter=False) or Enter (enter=True) in the suggestion list."""

        def __init__(self, *, enter: bool) -> None:
            super().__init__()
            self.enter = enter

    class ShowShortcuts(Message):
        """`?` on an empty editor: the shortcuts overlay."""

    class PullQueued(Message):
        """↑ on an empty editor: pull the last queued message back."""

    def __init__(self, *args: Any, history: PromptHistory | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._attachments: dict[str, ImageAttachment] = {}  # chip -> image
        self._pastes: dict[str, str] = {}  # chip -> pasted text
        self._next_image = 1
        self._next_paste = 1
        self.prompts = history if history is not None else PromptHistory()
        self.popup_open = False  # app: suggestions are shown; arrows/Tab/Enter go to them
        self.queue_waiting = False  # app: a queued message can be pulled back
        self._browsing: int | None = None  # history entry being browsed (index into entries)
        self._draft = ""
        self._draft_chips: tuple[dict[str, ImageAttachment], dict[str, str]] | None = None

    # ---- chips -------------------------------------------------------------

    def _spans(self, row: int) -> list[tuple[int, int]]:
        """Chip-shaped labels are atomic even when no attachment backs them (recalled text)."""
        if getattr(self, "document", None) is None:
            return []  # TextArea.__init__ builds its first highlight map before the document
        return [(m.start(), m.end()) for m in CHIP.finditer(self.document.get_line(row))]

    def _build_highlight_map(self) -> None:
        """Chips get the theme's "chip" style so they read as one token."""
        super()._build_highlight_map()
        for row in range(self.document.line_count):
            for low, high in self._spans(row):
                line = self.document.get_line(row)
                start = len(line[:low].encode("utf-8"))
                end = len(line[:high].encode("utf-8"))
                self._highlights[row].append((start, end, "chip"))

    def _snap(self, start: Location, end: Location) -> tuple[Location, Location]:
        """A range touching the inside of a chip grows to cover it whole."""
        first, last = sorted((start, end))
        (row_a, col_a), (row_b, col_b) = first, last
        empty = first == last
        for low, high in self._spans(row_a):
            if low < col_a < high:
                col_a = high if empty else low
        if empty:
            return (row_a, col_a), (row_a, col_a)
        for low, high in self._spans(row_b):
            if low < col_b < high:
                col_b = high
        return (row_a, col_a), (row_b, col_b)

    def delete(
        self, start: Location, end: Location, *, maintain_selection_offset: bool = True
    ) -> Any:
        start, end = self._snap(start, end)
        return super().delete(start, end, maintain_selection_offset=maintain_selection_offset)

    def replace(
        self,
        insert: str,
        start: Location,
        end: Location,
        *,
        maintain_selection_offset: bool = True,
    ) -> Any:
        start, end = self._snap(start, end)
        return super().replace(
            insert, start, end, maintain_selection_offset=maintain_selection_offset
        )

    def move_cursor(self, location: Location, *args: Any, **kwargs: Any) -> None:
        """The cursor never rests inside a chip (vertical moves, mouse): snap to the nearer edge."""
        row, column = location
        for low, high in self._spans(row):
            if low < column < high:
                column = low if column - low <= high - column else high
        super().move_cursor((row, column), *args, **kwargs)

    def get_cursor_left_location(self) -> Location:
        row, column = self.cursor_location
        for low, high in self._spans(row):
            if low < column <= high:
                return (row, low)
        return super().get_cursor_left_location()

    def get_cursor_right_location(self) -> Location:
        row, column = self.cursor_location
        for low, high in self._spans(row):
            if low <= column < high:
                return (row, high)
        return super().get_cursor_right_location()

    def _insert_chip(self, label: str) -> None:
        before = self._before_cursor()
        spaced = ("" if not before or before.endswith((" ", "\n")) else " ") + label + " "
        result = self.replace(spaced, *self.selection)
        self.move_cursor(result.end_location)

    def attach(self, image: ImageAttachment) -> None:
        """Inserts the image at the cursor as a chip."""
        label = copy.chip_image(self._next_image)
        self._next_image += 1
        self._attachments[label] = image
        self._insert_chip(label)
        self.post_message(self.AttachmentsChanged())

    def attachments(self) -> list[tuple[str, ImageAttachment]]:
        """Attachments whose chip is still in the text."""
        return [(label, image) for label, image in self._attachments.items() if label in self.text]

    def restore_attachments(self, attached: tuple[tuple[str, ImageAttachment], ...]) -> None:
        """Attachments of a pulled-back message: the chips are in the text unchanged."""
        for label, image in attached:
            self._attachments[label] = image
            number = int(label.strip("[]").split()[-1])
            self._next_image = max(self._next_image, number + 1)
        self._build_highlight_map()
        self.refresh()
        self.post_message(self.AttachmentsChanged())

    def clear_attachments(self) -> None:
        self._attachments.clear()
        self._pastes.clear()
        self._next_image = 1
        self._next_paste = 1
        self._draft_chips = None
        self.history.clear()  # undo must not bring back a label whose image is gone
        self.post_message(self.AttachmentsChanged())

    def paste_chip(self, text: str) -> None:
        """A long text enters at the cursor as a chip; the content returns on submit."""
        label = copy.chip_paste(self._next_paste, len(text.splitlines()) or 1)
        self._next_paste += 1
        self._pastes[label] = text
        self._insert_chip(label)

    def expand_pastes(self, text: str) -> str:
        return CHIP.sub(lambda m: self._pastes.get(m.group(), m.group()), text)

    @property
    def value(self) -> str:
        """The text to send, paste chips replaced by their content."""
        return self.expand_pastes(self.text)

    def insert_pasted(self, text: str) -> None:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if len(text.splitlines()) > PASTE_LINES or len(text) > PASTE_CHARS:
            self.paste_chip(text)
            return
        result = self.replace(text, *self.selection)
        self.move_cursor(result.end_location)

    async def _on_paste(self, event: events.Paste) -> None:
        """Dropped image files (pasted as paths) become attachments; the rest is text."""
        event.stop()
        event.prevent_default()
        paths = dropped_paths(event.text)
        if paths is None:
            if not self.read_only:
                self.insert_pasted(event.text)
            return
        for path in paths:
            try:
                image = await asyncio.to_thread(from_file, path)
            except AttachmentError as exc:
                self.notify(
                    str(exc), title=copy.ATTACH_FAILED_TITLE, severity="error", markup=False
                )
                continue
            self.attach(image)

    # ---- history -----------------------------------------------------------

    def load_value(self, text: str) -> None:
        """Replaces the draft (history, queue pull-back, external editor); cursor at the end."""
        self.load_text(text)
        self.move_cursor(self.document.end)

    def _recall(self, step: int) -> bool:
        """↑ (step=-1) / ↓ (+1) through sent prompts; the unsent draft is kept for the way back."""
        entries = self.prompts.entries
        if step < 0:
            if not entries or self._browsing == 0:
                return False
            if self._browsing is None:
                self._draft = self.text
                self._draft_chips = (self._attachments, self._pastes)
                self._attachments, self._pastes = {}, {}  # old prompts own no attachments
                self._browsing = len(entries)
            self._browsing -= 1
            self.load_value(entries[self._browsing])
            return True
        if self._browsing is None:
            return False
        self._browsing += 1
        if self._browsing >= len(entries):
            self._browsing = None
            self._restore_draft_chips()
            self.load_value(self._draft)
        else:
            self.load_value(entries[self._browsing])
        return True

    def _restore_draft_chips(self) -> None:
        if self._draft_chips is not None:
            self._attachments, self._pastes = self._draft_chips
            self._draft_chips = None

    @property
    def browsing(self) -> bool:
        return self._browsing is not None

    def reset_browsing(self) -> None:
        self._browsing = None
        self._draft = ""
        self._draft_chips = None

    def _cannot_move(self, up: bool) -> bool:
        """Cursor is on the first (up) or last (down) visual row: ↑/↓ leave the text."""
        if not self.selection.is_empty:
            return False
        nav = self.navigator
        here = self.cursor_location
        return nav.is_first_wrapped_line(here) if up else nav.is_last_wrapped_line(here)

    # ---- keys --------------------------------------------------------------

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if self.popup_open and (key in {"up", "down", "tab"} or key in ENTER_KEYS):
            if key in ENTER_KEYS and self._before_cursor().endswith("\\"):
                pass  # `\` + Enter: a new line even with suggestions open
            else:
                event.stop()
                event.prevent_default()
                if key in {"up", "down"}:
                    self.post_message(self.SuggestMove(-1 if key == "up" else 1))
                else:
                    self.post_message(self.SuggestAccept(enter=key != "tab"))
                return
        if event.character == "?" and not self.text:
            event.stop()
            event.prevent_default()
            self.post_message(self.ShowShortcuts())
            return
        if key == "up" and self._cannot_move(up=True):
            if not self.text and self.queue_waiting:
                event.stop()
                event.prevent_default()
                self.post_message(self.PullQueued())
                return
            if self._recall(-1):
                event.stop()
                event.prevent_default()
                return
        elif key == "down" and self._browsing is not None and self._cannot_move(up=False):
            if self._recall(1):
                event.stop()
                event.prevent_default()
                return
        if key in ENTER_KEYS and self._before_cursor().endswith("\\"):
            event.stop()
            event.prevent_default()
            row, column = self.cursor_location
            result = self.replace("\n", (row, column - 1), (row, column))
            self.move_cursor(result.end_location)
        elif key in ENTER_KEYS:
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self.value))
        elif key in {"shift+enter", "ctrl+j"}:
            event.stop()
            event.prevent_default()
            self.insert("\n")
        else:
            await super()._on_key(event)

    def _before_cursor(self) -> str:
        row, column = self.cursor_location
        return self.document.get_line(row)[:column]

    def action_paste(self) -> None:
        """Pastes the system clipboard; without a clipboard tool, the in-app one."""
        if not self.read_only:
            self.run_worker(self._paste_system(), group="paste", exclusive=True)

    async def _paste_system(self) -> None:
        text = await asyncio.to_thread(paste_text)
        if not text:
            data = await asyncio.to_thread(paste_image)
            if data is not None:
                try:
                    image = await asyncio.to_thread(
                        store, data, copy.clipboard_image_name(self._next_image)
                    )
                except AttachmentError as exc:
                    self.notify(
                        str(exc), title=copy.ATTACH_FAILED_TITLE, severity="error", markup=False
                    )
                    return
                self.attach(image)
                return
            text = self.app.clipboard  # pyright: ignore[reportUnknownMemberType]
        if text:
            self.insert_pasted(text)
