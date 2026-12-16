"""Side panel (summary or flow): view modes and entries."""

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli.commands import (
    PANEL_MODES,
    THINKING_MODES,
)
from openhood.cli.safe_text import safe_display
from openhood.cli.tui.keys import KeysMixin
from openhood.cli.tui.widgets import ThoughtBlock


class PanelMixin(KeysMixin):
    """Side panel."""

    def apply_display(self) -> None:
        """Panel and thinking views are applied as classes; CSS decides what shows.

        Tool rows are written to both flow and chat; only CSS decides which one shows,
        so earlier tasks follow a view change too.
        """
        for mode in PANEL_MODES:
            self.set_class(self.session.panel == mode, f"panel-{mode}")
        for mode in THINKING_MODES:
            self.set_class(self.session.thinking == mode, f"thinking-{mode}")
        title = (
            ""
            if self.session.panel == "off"
            else copy.label_of(copy.PANEL_LABELS, self.session.panel)
        )
        self.query_one("#flow-pane").border_title = title
        collapsed = self.session.thinking == "folded"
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
            (copy.SESSION_MODEL, session.model),
            (copy.SESSION_EFFORT, session.effort or copy.VALUE_DEFAULT),
            (copy.SESSION_PROJECT, safe_display(session.root.name)),
            *([(copy.SESSION_CONTEXT, f"{window // 1000}k")] if window else []),
            (
                copy.SESSION_PERMISSION,
                copy.label_of(copy.PERM_LABELS, session.permissions.mode),
            ),
        ]
        text = Text(f"{copy.SESSION_TITLE}\n", style="bold")
        for label, value in items:
            text.append(f"{label:<10}", style="dim")
            text.append(f"{value}\n")
        text.rstrip()
        summary.update(text)

    def pairs_text(self, items: list[tuple[str, str]]) -> Text:
        """Label/value list fitted to the panel: aligned side by side if it fits, otherwise
        the label on one line and the value indented below. Labels are dim."""
        # frame (2) + padding (2) + scrollbar (1)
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

    async def add_flow(self, text: str) -> Static:
        entry = Static(Text(text), classes="flow-entry")
        await self.query_one("#flow", VerticalScroll).mount(entry)
        return entry

    def action_cycle_panel(self) -> None:
        name = self.session.cycle_panel()
        self.apply_display()
        self.notice(copy.toast_panel(copy.label_of(copy.PANEL_LABELS, name)), timeout=2)
