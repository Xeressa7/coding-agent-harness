"""Modal screens: searchable picker, info window, hidden key field."""

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    Choice,
    KeyRequest,
    Picker,
)


class PickerScreen(ModalScreen[Choice | None]):
    """Searchable list: filters as you type, arrows move, Enter picks, Esc cancels."""

    def __init__(self, picker: Picker) -> None:
        super().__init__()
        self.picker = picker
        self.shown: list[Choice | None] = []  # rows in list order; None = group heading

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(self.picker.title), classes="dialog-title")
            yield Input(placeholder=copy.PICKER_SEARCH, id="picker-search")
            yield OptionList(id="picker-options")
            yield Static(copy.HINT_PICK, classes="dialog-keys")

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
            # Without a query the cursor sits on the current choice; with one, on the first match.
            listing.highlighted = current if current in selectable and not words else selectable[0]

    def on_input_changed(self, event: Input.Changed) -> None:
        self.refill(event.value)

    def on_resize(self) -> None:
        self.refill(self.query_one(Input).value)

    def on_key(self, event: events.Key) -> None:
        # Arrow keys move the list while the search box has focus.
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
    """Window for info commands (/help, /status, /usage, /diff…); nothing goes to the chat."""

    BINDINGS = [
        Binding("escape", "dismiss", copy.BIND_CLOSE),
        Binding("q", "dismiss", show=False),
    ]

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self.title_text = title
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog info-dialog"):
            yield Static(Text(self.title_text), classes="dialog-title")
            warning, body = copy.split_warning(self.text)
            if warning:
                yield Static(Text(warning), classes="dialog-warning")
            with VerticalScroll(id="info-body"):
                yield Markdown(body, open_links=False)
            yield Static(copy.HINT_VIEW, classes="dialog-keys")

    def on_mount(self) -> None:
        self.query_one("#info-body", VerticalScroll).focus()

    async def action_dismiss(self, result: None = None) -> None:
        self.dismiss(result)


class KeyScreen(ModalScreen[str | None]):
    """Hidden field for an API key; typed text is not shown."""

    def __init__(self, request: KeyRequest) -> None:
        super().__init__()
        self.request = request

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(copy.key_dialog_title(self.request.provider)), classes="dialog-title")
            yield Static(Text(self.request.prompt), classes="dialog-text")
            yield Input(placeholder=copy.KEY_PLACEHOLDER, password=True, id="key-input")
            yield Static(copy.HINT_INPUT, classes="dialog-keys")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)
