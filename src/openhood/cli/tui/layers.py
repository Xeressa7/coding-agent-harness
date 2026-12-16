"""The layer menu window (/anatomy): groups, on/off, what each layer does, what a change costs."""

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.layer_menu import LayerMenu, LayerRow, layer_changes
from openhood.cli.tool_rows import shorten


class LayerScreen(ModalScreen[frozenset[str] | None]):
    """Arrows move, Space switches a layer, Enter (or `a`) applies what changed, Esc drops it.

    Each row says on or off, one sentence of what it does and, when it differs from the product
    default, the mark. Under the list: the selected layer in a few lines and the cost of the change
    (instruction text changes reset the provider's prompt cache; behavior changes apply at once).
    The session changes only when the window closes, once, so grants and the agent are rebuilt a
    single time.
    """

    def __init__(self, menu: LayerMenu) -> None:
        super().__init__()
        self.menu = menu
        self.start = menu.on
        self.on = set(menu.on)
        self.shown: list[LayerRow | None] = []  # rows in list order; None = group heading

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog layer-dialog"):
            title = copy.layers_title(self.menu.base, self.menu.is_default)
            yield Static(Text(title), classes="dialog-title")
            yield OptionList(id="layer-options")
            yield Static(id="layer-detail")
            yield Static(id="layer-changes")
            yield Static(f"{copy.HINT_LAYERS} · {copy.LAYERS_LEGEND}", classes="dialog-keys")

    def on_mount(self) -> None:
        self.refill(first=True)
        self.query_one(OptionList).focus()

    def on_resize(self) -> None:
        self.refill()

    def refill(self, *, first: bool = False) -> None:
        listing = self.query_one(OptionList)
        keep = listing.highlighted
        width = max(listing.scrollable_content_region.width - 1, 40)
        options: list[Option] = []
        self.shown = []
        group = ""
        title_width = max(len(row.title) for row in self.menu.rows)
        for row in self.menu.rows:
            if row.group != group:
                group = row.group
                heading = copy.label_of(copy.LAYER_GROUPS, group)
                options.append(Option(Content.assemble((heading, "b $text-muted")), disabled=True))
                self.shown.append(None)
            options.append(Option(self.row_content(row, title_width, width)))
            self.shown.append(row)
        listing.clear_options()
        listing.add_options(options)
        if first or keep is None:
            keep = next(i for i, row in enumerate(self.shown) if row is not None)
        listing.highlighted = min(keep, len(options) - 1)
        self.show_detail(self.current_row())
        self.show_changes()

    def row_content(self, row: LayerRow, title_width: int, width: int) -> Content:
        on = row.name in self.on
        mark = (g.CHANGED, "$warning") if on != row.default_on else " "
        dot = (g.SELECTED, "$success") if on else (g.OFF, "$text-muted")
        state = copy.layer_state(on).ljust(len(copy.LAYER_OFF))
        used = 2 + 1 + len(state) + 2 + title_width + 2
        detail = shorten(row.detail, max(width - used, 10))
        return Content.assemble(
            mark, " ", dot, f" {state}  {row.title.ljust(title_width)}  ", (detail, "$text-muted")
        )

    def current_row(self) -> LayerRow | None:
        index = self.query_one(OptionList).highlighted
        if index is None or index >= len(self.shown):
            return None
        return self.shown[index]

    def show_detail(self, row: LayerRow | None) -> None:
        detail = self.query_one("#layer-detail", Static)
        if row is None:
            detail.update("")
            return
        on = row.name in self.on
        head: list[str | tuple[str, str]] = [
            (row.title, "b"),
            (f" ({row.name})", "$text-muted"),  # the id the CLI, panel and report use
            f" · {copy.layer_state(on)}",
        ]
        if on != row.default_on:
            head += [" · ", (copy.LAYER_DIFFERS, "$warning")]
        effect = copy.EFFECT_PROMPT if row.effect == "prompt" else copy.EFFECT_RUNTIME
        detail.update(Content.assemble(*head, "\n", row.long, "\n", (effect, "$text-muted")))

    def show_changes(self) -> None:
        added, removed, resets = layer_changes(self.start, frozenset(self.on))
        text = copy.layer_changes(added, removed, resets)
        self.query_one("#layer-changes", Static).update(Text(text, style="bold" if added else ""))

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        index = event.option_index
        self.show_detail(self.shown[index] if index < len(self.shown) else None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.apply()

    def on_key(self, event: events.Key) -> None:
        if event.key == "space":
            event.stop()
            self.toggle()
        elif event.key == "a":
            event.stop()
            self.apply()

    def toggle(self) -> None:
        row = self.current_row()
        if row is None:
            return
        self.on ^= {row.name}
        self.refill()

    def apply(self) -> None:
        """Enter: the result is the open set when something changed, else nothing."""
        self.dismiss(frozenset(self.on) if frozenset(self.on) != self.start else None)

    def cancel(self) -> None:
        """Esc: nothing is applied."""
        self.dismiss(None)
