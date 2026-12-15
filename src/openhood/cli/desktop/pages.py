# pyright: basic
"""The two pages of the desktop app: Home and the Agent Workspace (Qt)."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli.desktop.runner import PermissionChoice
from openhood.cli.desktop.viewmodel import SessionView
from openhood.cli.desktop.widgets import (
    Bubble,
    Card,
    Composer,
    PermissionCard,
    StageList,
    make_button,
    make_label,
)
from openhood.cli.diff_view import edit_diff
from openhood.cli.summary import cost_text
from openhood.cli.themes import Palette
from openhood.core.session_log import SessionSummary
from openhood.tools.base import short

PATH_ROLE = Qt.ItemDataRole.UserRole


def session_when(updated: datetime) -> str:
    today = datetime.now().date()
    return f"{updated:%H:%M}" if updated.date() == today else f"{updated:%d.%m %H:%M}"


class HomePage(QWidget):
    """Start page: one box to describe the task, and the project's recent sessions."""

    def __init__(
        self,
        project: Path,
        model_label: str,
        on_start: Callable[[str], None],
        on_open: Callable[[Path], None],
    ) -> None:
        super().__init__()
        self._on_start = on_start
        self._on_open = on_open
        column = QVBoxLayout(self)
        column.setContentsMargins(48, 40, 48, 24)
        column.setSpacing(14)
        column.addWidget(make_label(copy.DESKTOP_HOME_TITLE, "hero"))
        column.addWidget(make_label(copy.DESKTOP_HOME_HINT, "muted"))
        info = QHBoxLayout()
        info.addWidget(
            make_label(f"{copy.DESKTOP_LABEL_PROJECT}: {project.name}", "muted", wrap=False)
        )
        info.addWidget(
            make_label(f"{copy.DESKTOP_LABEL_MODEL}: {model_label}", "muted", wrap=False)
        )
        info.addStretch(1)
        column.addLayout(info)

        self.composer = Composer()
        self.composer.setPlaceholderText(copy.DESKTOP_HOME_PLACEHOLDER)
        self.composer.setFixedHeight(96)
        self.composer.submitted.connect(self._start)
        column.addWidget(self.composer)
        start = make_button(copy.DESKTOP_START, "primary", self._start)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(start)
        column.addLayout(row)

        column.addWidget(make_label(copy.DESKTOP_RECENT, "title"))
        self.recent = QListWidget()
        self.recent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent.itemActivated.connect(self._open)
        self.recent.itemClicked.connect(self._open)
        column.addWidget(self.recent, stretch=1)
        self.empty = make_label(copy.DESKTOP_RECENT_NONE, "muted")
        column.addWidget(self.empty)
        column.addStretch(1)

    def show_sessions(self, sessions: list[SessionSummary]) -> None:
        self.recent.clear()
        for s in sessions:
            title = short(s.first_task.replace("\n", " "), 70)
            item = QListWidgetItem(
                f"{title}    {copy.desktop_session_meta(session_when(s.updated), s.turns)}"
            )
            item.setData(PATH_ROLE, str(s.path))
            self.recent.addItem(item)
        self.recent.setVisible(bool(sessions))
        self.empty.setVisible(not sessions)

    def _start(self) -> None:
        text = self.composer.toPlainText().strip()
        if text:
            self.composer.clear()
            self._on_start(text)

    def _open(self, item: QListWidgetItem) -> None:
        self._on_open(Path(str(item.data(PATH_ROLE))))


class WorkspacePage(QWidget):
    """The agent at work: messages, stage timeline, permission card, composer, context panel."""

    def __init__(
        self,
        view: SessionView,
        on_send: Callable[[str], None],
        on_stop: Callable[[], None],
        on_choice: Callable[[PermissionChoice], None],
        on_change: Callable[[], None],
        palette: Palette,
        root: Path,
    ) -> None:
        super().__init__()
        self.view = view
        self._on_change = on_change
        self._root = root
        self._on_send = on_send
        self._bubbles: list[Bubble] = []
        self._refresh_due = False
        view.changed = self._schedule_refresh

        outer = QHBoxLayout(self)
        outer.setContentsMargins(20, 16, 12, 16)
        outer.setSpacing(16)
        center = QVBoxLayout()
        center.setSpacing(10)
        outer.addLayout(center, stretch=1)

        header = QHBoxLayout()
        self.status = make_label("", "muted", wrap=False)
        self.stop = make_button(copy.NATIVE_STOP, "danger", on_stop)
        header.addWidget(self.status, stretch=1)
        header.addWidget(self.stop)
        center.addLayout(header)
        self.warning = make_label("", "warn")
        self.warning.hide()
        center.addWidget(self.warning)

        self.messages_area = QScrollArea()
        self.messages_area.setWidgetResizable(True)
        self.messages_area.setFrameShape(QScrollArea.Shape.NoFrame)
        holder = QWidget()
        self.flow = QVBoxLayout(holder)
        self.flow.setContentsMargins(0, 0, 8, 0)
        self.flow.setSpacing(8)
        self.flow.addStretch(1)
        self.messages_area.setWidget(holder)
        center.addWidget(self.messages_area, stretch=1)

        self.stages = StageList()
        center.addWidget(self.stages)
        self.permission = PermissionCard(on_choice, palette)
        center.addWidget(self.permission)

        self.composer = Composer()
        self.composer.setPlaceholderText(copy.NATIVE_PLACEHOLDER)
        self.composer.setFixedHeight(64)
        self.composer.submitted.connect(self._send)
        send = make_button(copy.NATIVE_SEND, "primary", self._send)
        bottom = QHBoxLayout()
        bottom.addWidget(self.composer, stretch=1)
        bottom.addWidget(send, alignment=Qt.AlignmentFlag.AlignBottom)
        center.addLayout(bottom)

        self.panel = QWidget()
        self.panel.setFixedWidth(230)
        side = QVBoxLayout(self.panel)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(10)
        self.plan_card = Card()
        self.files_card = Card()
        self.usage_card = Card()
        for card in (self.plan_card, self.files_card, self.usage_card):
            side.addWidget(card)
        side.addStretch(1)
        outer.addWidget(self.panel)
        self.refresh()

    # ------------------------------------------------------------------ input

    def _send(self) -> None:
        text = self.composer.toPlainText().strip()
        if text:
            self.composer.clear()
            self._on_send(text)

    def message_texts(self) -> list[str]:
        return [bubble.body.text() for bubble in self._bubbles]

    def focus_input(self) -> None:
        self.composer.setFocus()

    # ------------------------------------------------------------------ drawing

    def _schedule_refresh(self) -> None:
        """Streaming makes many small updates; draw at most about 25 times a second."""
        if not self._refresh_due:
            self._refresh_due = True
            QTimer.singleShot(40, self.refresh)

    def refresh(self) -> None:
        self._refresh_due = False
        view = self.view
        bar = self.messages_area.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4

        messages = view.messages
        if len(messages) < len(self._bubbles):  # reset / another session
            for bubble in self._bubbles:
                bubble.deleteLater()
            self._bubbles.clear()
        for index, message in enumerate(messages):
            if index < len(self._bubbles):
                self._bubbles[index].set_text(message.text)
            else:
                bubble = Bubble(message)
                self.flow.insertWidget(self.flow.count() - 1, bubble)
                self._bubbles.append(bubble)
        if at_end:
            QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

        self._on_change()
        self.status.setText(view.status)
        self.stop.setVisible(view.running)
        self.stages.show_stages(view.stages)
        self.stages.setVisible(bool(view.stages))
        if view.permission is not None:
            if not self.permission.isVisible():
                ask = view.permission
                self.permission.show_ask(ask, edit_diff(ask.call, self._root))
        else:
            self.permission.hide()
        self._fill_panel()

    def set_warning(self, text: str) -> None:
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _fill_panel(self) -> None:
        summary = self.view.summary
        _reset(self.plan_card, copy.DESKTOP_PLAN_TITLE)
        if summary.plan:
            for line in summary.plan:
                self.plan_card.box.addWidget(make_label(line))
        else:
            self.plan_card.box.addWidget(make_label(copy.DESKTOP_PLAN_NONE, "muted"))

        _reset(self.files_card, copy.DESKTOP_FILES_TITLE)
        if summary.files:
            for path, codes in sorted(summary.files.items(), key=_changed_first):
                self.files_card.box.addWidget(make_label(short(path, 34)))
                self.files_card.box.addWidget(make_label(copy.desktop_file_marks(codes), "muted"))
        else:
            self.files_card.box.addWidget(make_label(copy.DESKTOP_FILES_NONE, "muted"))

        _reset(self.usage_card, copy.DESKTOP_USAGE_TITLE)
        if summary.usage_seen:
            total = summary.input_tokens + summary.output_tokens
            self.usage_card.box.addWidget(make_label(copy.desktop_tokens(total)))
            if summary.cost is not None:
                self.usage_card.box.addWidget(make_label(cost_text(summary.cost), "muted"))
        else:
            self.usage_card.box.addWidget(make_label(copy.DESKTOP_USAGE_NONE, "muted"))


def _changed_first(item: tuple[str, str]) -> tuple[int, str]:
    return (0 if set(item[1]) & {"e", "w", "d"} else 1, item[0])


def _reset(card: Card, title: str) -> None:
    """Empties a card and writes its title again."""
    while card.box.count():
        entry = card.box.takeAt(0)
        widget = entry.widget() if entry is not None else None
        if widget is not None:
            widget.deleteLater()
    card.box.addWidget(make_label(title, "title"))
