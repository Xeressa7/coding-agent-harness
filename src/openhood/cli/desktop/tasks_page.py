# pyright: basic
"""The tasks page (Qt): what is running now, and the project's task history."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.pages import PATH_ROLE
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.tasks import TASK_KINDS, TaskRecord, filter_tasks, task_row, totals
from openhood.cli.desktop.widgets import make_button, make_label
from openhood.cli.summary import cost_text
from openhood.tools.base import short

LIVE_ROWS, LIVE_ROW_HEIGHT = 5, 38  # open sessions shown without scrolling; one row's height
TAB_ROLE = Qt.ItemDataRole.UserRole + 1
STATE_GLYPHS = {"idle": g.PENDING, "running": g.RUNNING, "waiting": g.ASK}


def _list(on_click: Callable[[QListWidgetItem], None]) -> QListWidget:
    box = QListWidget()
    box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    box.setTextElideMode(Qt.TextElideMode.ElideRight)
    box.itemClicked.connect(on_click)
    box.itemActivated.connect(on_click)
    return box


class TasksPage(QWidget):
    """Open sessions on top (click: go to its tab), the task history under it (click: open it).

    The history is read from the session logs, so a task the agent could not finish shows up as
    such (`Yarım kaldı`) instead of vanishing."""

    def __init__(self, on_focus: Callable[[int], None], on_open: Callable[[Path], None]) -> None:
        super().__init__()
        self._on_focus, self._on_open = on_focus, on_open
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(8)
        column.addWidget(make_label(copy.DESKTOP_TASKS_TITLE, "hero", wrap=False))
        self.summary = make_label("", "muted")
        column.addWidget(self.summary)

        column.addWidget(make_label(copy.DESKTOP_TASKS_LIVE, "section", wrap=False))
        self.live = _list(self._focus)
        column.addWidget(self.live)
        self.live_none = make_label(copy.DESKTOP_TASKS_LIVE_NONE, "muted")
        column.addWidget(self.live_none)

        column.addWidget(make_label(copy.DESKTOP_TASKS_HISTORY, "section", wrap=False))
        self._tasks: list[TaskRecord] = []
        self._kind = "all"
        filters = QHBoxLayout()
        filters.setSpacing(6)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.filters: dict[str, QPushButton] = {}
        for kind in TASK_KINDS:
            button = make_button(copy.desktop_filter_label(kind, 0), "chip")
            button.setCheckable(True)
            button.setChecked(kind == "all")
            button.clicked.connect(lambda _=False, kind=kind: self._pick(kind))
            self._group.addButton(button)
            self.filters[kind] = button
            filters.addWidget(button)
        filters.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText(copy.DESKTOP_TASKS_SEARCH)
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(self._apply)
        filters.addWidget(self.search)
        column.addLayout(filters)
        self.history = _list(self._open)
        column.addWidget(self.history, stretch=1)
        self.history_none = make_label(copy.DESKTOP_TASKS_NONE, "muted")
        column.addWidget(self.history_none)
        column.addStretch(0)  # a hidden list leaves the rest at its own height, not spread

    def show_live(self, tabs: list[Tab]) -> None:
        self.live.clear()
        for index, tab in enumerate(tabs):
            state = copy.label_of(copy.DESKTOP_TAB_STATE, tab.state)
            item = QListWidgetItem(f"{STATE_GLYPHS[tab.state]} {short(tab.title, 50)}  ·  {state}")
            item.setData(TAB_ROLE, index)
            self.live.addItem(item)
        self.live.setFixedHeight(min(len(tabs), LIVE_ROWS) * LIVE_ROW_HEIGHT + 12)
        self.live.setVisible(bool(tabs))
        self.live_none.setVisible(not tabs)

    def show_history(self, tasks: list[TaskRecord]) -> None:
        """The whole history. The group buttons and the search box decide what is listed."""
        self._tasks = tasks
        for kind, button in self.filters.items():
            button.setText(copy.desktop_filter_label(kind, len(filter_tasks(tasks, kind))))
        self._apply()
        count = totals(tasks)
        self.summary.setVisible(bool(tasks))
        self.summary.setText(
            copy.desktop_tasks_summary(
                count.total,
                count.done,
                count.problems,
                count.stopped,
                cost_text(count.cost) if count.cost is not None else "",
            )
        )

    def _pick(self, kind: str) -> None:
        self._kind = kind
        self._apply()

    def _apply(self) -> None:
        shown = filter_tasks(self._tasks, self._kind, self.search.text())
        self.history.clear()
        for task in shown:
            item = QListWidgetItem(task_row(task))
            item.setData(PATH_ROLE, str(task.path))
            self.history.addItem(item)
        self.history.setVisible(bool(shown))
        self.history_none.setText(
            copy.DESKTOP_TASKS_NO_MATCH if self._tasks else copy.DESKTOP_TASKS_NONE
        )
        self.history_none.setVisible(not shown)

    def _focus(self, item: QListWidgetItem) -> None:
        self._on_focus(int(item.data(TAB_ROLE)))

    def _open(self, item: QListWidgetItem) -> None:
        self._on_open(Path(str(item.data(PATH_ROLE))))
