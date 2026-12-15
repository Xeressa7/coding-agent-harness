# pyright: basic
"""The tasks page (Qt): what is running now, and the project's task history."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.pages import PATH_ROLE, session_when
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.tasks import TaskRecord, totals
from openhood.cli.desktop.widgets import make_label
from openhood.cli.summary import cost_text, elapsed
from openhood.tools.base import short

LIVE_ROWS, LIVE_ROW_HEIGHT = 5, 38  # open sessions shown without scrolling; one row's height
TAB_ROLE = Qt.ItemDataRole.UserRole + 1
OUTCOME_GLYPHS = {"done": g.OK, "error": g.FAIL, "step_limit": g.WARN, "cancelled": g.OFF}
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
        self.history = _list(self._open)
        column.addWidget(self.history, stretch=1)
        self.history_none = make_label(copy.DESKTOP_TASKS_NONE, "muted")
        column.addWidget(self.history_none)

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
        self.history.clear()
        for task in tasks:
            glyph = OUTCOME_GLYPHS.get(task.reason or "", g.WARN)
            label = (
                copy.UNFINISHED
                if task.reason is None
                else copy.label_of(copy.FINISH_LABELS, task.reason)
            )
            meta = copy.desktop_task_meta(
                label,
                session_when(task.when),
                task.steps,
                elapsed(task.seconds) if task.seconds is not None else "",
                cost_text(task.cost) if task.cost is not None else "",
            )
            item = QListWidgetItem(f"{glyph} {short(task.text.replace(chr(10), ' '), 80)}\n{meta}")
            item.setData(PATH_ROLE, str(task.path))
            self.history.addItem(item)
        self.history.setVisible(bool(tasks))
        self.history_none.setVisible(not tasks)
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

    def _focus(self, item: QListWidgetItem) -> None:
        self._on_focus(int(item.data(TAB_ROLE)))

    def _open(self, item: QListWidgetItem) -> None:
        self._on_open(Path(str(item.data(PATH_ROLE))))
