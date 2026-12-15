# pyright: basic
"""Small reusable widgets of the desktop app (Qt). Looks come from `qss.py`; no colors here."""

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QResizeEvent, QTextBlockFormat, QTextCharFormat
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.runner import PermissionChoice
from openhood.cli.desktop.viewmodel import Message, PermissionAsk, Stage
from openhood.cli.diff_view import DiffLine
from openhood.cli.themes import Palette
from openhood.cli.tui import permission_text


def repolish(widget: QWidget) -> None:
    """Re-reads the stylesheet after a dynamic property changed."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class WrapLabel(QLabel):
    """A wrapping label that is never shorter than its text needs at its real width.

    Inside a scroll area the layout can size a wrapped label for another width (the scroll bar
    appearing or a font that is wider on this screen), and the text is then clipped at both ends.
    Keeping the minimum height equal to `heightForWidth` at the width it has makes the card around
    it grow to fit."""

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        need = self.heightForWidth(self.width())
        if need > 0 and need != self.minimumHeight():
            self.setMinimumHeight(need)


def make_label(text: str = "", kind: str = "", *, wrap: bool = True) -> QLabel:
    label = WrapLabel(text) if wrap else QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)  # model and file text is never read as markup
    label.setWordWrap(wrap)
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    if kind:
        label.setProperty("kind", kind)
    return label


def make_button(
    text: str, kind: str = "", on_click: Callable[[], None] | None = None
) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        button.setProperty("kind", kind)
    if on_click is not None:
        button.clicked.connect(on_click)
    return button


def make_badge(text: str, tone: str = "") -> QLabel:
    """A small pill that says a state in words (`tone`: ok, warn or active: the color follows)."""
    label = make_label(text, "badge", wrap=False)
    if tone:
        label.setProperty("tone", tone)
    return label


def make_chip(text: str, on_click: Callable[[], None]) -> QPushButton:
    """A pill button for a quick choice."""
    return make_button(text, "chip", on_click)


def header_item(text: str) -> QListWidgetItem:
    """A group title inside a list: bold, and neither selectable nor clickable."""
    item = QListWidgetItem(text)
    item.setFlags(Qt.ItemFlag.NoItemFlags)
    font = item.font()
    font.setBold(True)
    item.setFont(font)
    return item


class Card(QFrame):
    def __init__(self, kind: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        if kind:
            self.setProperty("kind", kind)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(14, 12, 14, 12)
        self.box.setSpacing(6)


class ChipRow(QWidget):
    """A row of exclusive chips: one value is chosen, `on_pick(value)` says which.

    Used where a page holds groups (memory folders, setting categories) and shows one at a time."""

    def __init__(self, on_pick: Callable[[str], None]) -> None:
        super().__init__()
        self._on_pick = on_pick
        self._options: list[tuple[str, str]] = []
        self.value = ""
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(6)
        self.chips: dict[str, QPushButton] = {}

    def set_options(self, options: list[tuple[str, str]], value: str = "") -> None:
        """`options`: (value, label) pairs. The chosen value stays when it is still offered."""
        keep = self.value if any(v == self.value for v, _ in options) else ""
        value = value or keep or (options[0][0] if options else "")
        if options == self._options and value == self.value:
            return
        self._options, self.value = list(options), value
        while self._row.count():
            item = self._row.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.chips.clear()
        for option, label in options:
            chip = make_button(label, "chip")
            chip.setCheckable(True)
            chip.setChecked(option == value)
            chip.clicked.connect(lambda _=False, option=option: self.pick(option))
            self.chips[option] = chip
            self._row.addWidget(chip)
        self._row.addStretch(1)

    def pick(self, value: str) -> None:
        self.value = value
        for option, chip in self.chips.items():
            chip.setChecked(option == value)
        self._on_pick(value)


class StatCard(Card):
    """One number and what it counts. The number is real or the card is not shown."""

    def __init__(self, value: str, label: str) -> None:
        super().__init__()
        self.box.setSpacing(2)
        self.value = make_label(value, "stat", wrap=False)
        self.box.addWidget(self.value)
        self.box.addWidget(make_label(label, "muted", wrap=False))

    def set_value(self, value: str) -> None:
        self.value.setText(value)


class EmptyState(Card):
    """A place with nothing in it yet: what it is for, and the buttons that start it.

    `also` is a second button (label, callback), drawn before the main one."""

    def __init__(
        self,
        title: str,
        text: str,
        action: str = "",
        on_click: Callable[[], None] | None = None,
        also: tuple[str, Callable[[], None]] | None = None,
    ) -> None:
        super().__init__()
        self.box.setSpacing(6)
        self.box.addWidget(make_label(title, "title"))
        self.box.addWidget(make_label(text, "muted"))
        if action and on_click is not None:
            row = QHBoxLayout()
            if also is not None:
                row.addWidget(make_button(also[0], "", also[1]))
            row.addWidget(make_button(action, "primary", on_click))
            row.addStretch(1)
            self.box.addLayout(row)


class Bubble(Card):
    """One message: a small role line and the text (selectable, wrapped)."""

    def __init__(self, message: Message) -> None:
        super().__init__()
        roles = {
            "user": (copy.ROLE_USER, "role"),
            "agent": (copy.ROLE_AGENT, "agent"),
            "question": (copy.ROLE_AGENT_ASKING, "agent"),
        }
        role, kind = roles.get(message.kind, ("", ""))
        if role:
            self.box.addWidget(make_label(role, kind))
        body_kind = (
            "error" if message.kind == "error" else "muted" if message.kind == "note" else ""
        )
        self.body = make_label(message.text, body_kind)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.box.addWidget(self.body)

    def set_text(self, text: str) -> None:
        if self.body.text() != text:
            self.body.setText(text)


_STAGE_GLYPH = {"running": (g.RUNNING, "active"), "done": (g.OK, "ok"), "failed": (g.FAIL, "error")}


class StageList(Card):
    """The stage timeline: what the agent is doing, with a glyph and a word for each state."""

    def __init__(self) -> None:
        super().__init__()
        self.box.addWidget(make_label(copy.DESKTOP_STAGES_TITLE, "title"))
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        self.box.addLayout(self.rows)

    def show_stages(self, stages: list[Stage]) -> None:
        while self.rows.count():
            item = self.rows.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)  # gone now, not at the next event loop turn
                widget.deleteLater()
        if not stages:
            self.rows.addWidget(make_label(copy.DESKTOP_STAGES_NONE, "muted"))
        for stage in stages:
            glyph, kind = _STAGE_GLYPH[stage.status]
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            mark = make_label(glyph, kind, wrap=False)
            mark.setFixedWidth(16)
            line.addWidget(mark)
            line.addWidget(
                make_label(stage.label, "active" if stage.status == "running" else "", wrap=False)
            )
            detail = stage.target or (copy.desktop_tool_count(stage.count) if stage.count else "")
            line.addWidget(make_label(detail, "muted", wrap=False), stretch=1)
            self.rows.addWidget(row)


MAX_DIFF_ROWS = 2000


class DiffView(QTextEdit):
    """A diff with line numbers: added lines on a green wash, removed ones on a red wash.

    The sign and the colour say the same thing (`+` / `-`), so it reads without the colours."""

    def __init__(self, palette: Palette) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setProperty("kind", "code")
        self._rows: list[DiffLine] = []
        self._wash: dict[str, QColor] = {}
        self._muted = QColor()
        self.set_palette(palette)

    def set_palette(self, palette: Palette) -> None:
        """A theme change: the washes follow, and what is shown is drawn again."""
        self._wash = {
            "add": QColor(palette.tinted("success")),
            "del": QColor(palette.tinted("error")),
        }
        self._muted = QColor(palette.muted)
        if self._rows:
            self.show_rows(self._rows)

    def show_rows(self, rows: list[DiffLine]) -> None:
        self._rows = rows
        self.clear()
        shown = rows[:MAX_DIFF_ROWS]
        width = max((len(str(r.number)) for r in shown), default=1)
        cursor = self.textCursor()
        for index, row in enumerate(shown):
            block, text = QTextBlockFormat(), QTextCharFormat()
            if row.kind in self._wash:
                block.setBackground(self._wash[row.kind])
            if row.kind == "gap":
                text.setForeground(self._muted)
            if index:
                cursor.insertBlock(block, text)
            else:
                cursor.setBlockFormat(block)
            cursor.insertText(_diff_text(row, width), text)
        if len(rows) > len(shown):
            cursor.insertBlock()
            cursor.insertText(copy.more_lines(len(rows) - len(shown)))
        self.moveCursor(cursor.MoveOperation.Start)

    def show_text(self, text: str) -> None:
        self._rows = []
        self.setPlainText(text)


def _diff_text(row: DiffLine, width: int) -> str:
    if row.kind == "gap":
        return f"{' ' * width}  {g.GAP}"
    sign = {"add": "+", "del": "-"}.get(row.kind, " ")
    return f"{row.number:>{width}} {sign} {row.text}"


class PermissionCard(Card):
    """The permission request in the flow: what will run, and the three answers."""

    def __init__(self, on_choice: Callable[[PermissionChoice], None], palette: Palette) -> None:
        super().__init__("ask")
        self._on_choice = on_choice
        self.title = make_label("", "title")
        self.args = QPlainTextEdit()
        self.args.setReadOnly(True)
        self.args.setMaximumHeight(120)
        self.diff = DiffView(palette)
        self.diff.setMaximumHeight(220)
        buttons = QHBoxLayout()
        self.allow = make_button(copy.PERM_ALLOW, "primary", lambda: on_choice("allow"))
        self.always = make_button(copy.PERM_ALWAYS, "", lambda: on_choice("always"))
        self.deny = make_button(copy.PERM_DENY, "danger", lambda: on_choice("deny"))
        for button in (self.allow, self.always, self.deny):
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.box.addWidget(self.title)
        self.box.addWidget(self.args)
        self.box.addWidget(self.diff)
        self.box.addLayout(buttons)
        self.hide()

    def show_ask(self, ask: PermissionAsk, rows: list[DiffLine] | None = None) -> None:
        """`rows`: the change a file edit would make, shown instead of the raw arguments."""
        self.title.setText(copy.permission_title(ask.call.name, ask.summary))
        self.args.setPlainText(permission_text(ask.call.arguments))
        self.args.setVisible(rows is None)
        self.diff.setVisible(rows is not None)
        if rows is not None:
            self.diff.show_rows(rows)
        self.show()
        self.allow.setFocus()


class Composer(QPlainTextEdit):
    """Message box: Enter sends, Shift+Enter adds a line."""

    submitted = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt naming)
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)
