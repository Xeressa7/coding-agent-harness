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
from openhood.cli import glyphs as g
from openhood.cli.desktop.overview import GitInfo, ProjectOverview
from openhood.cli.desktop.runner import PermissionChoice
from openhood.cli.desktop.tasks import TaskRecord, task_row, totals, when_text
from openhood.cli.desktop.viewmodel import SessionView
from openhood.cli.desktop.widgets import (
    Bubble,
    Card,
    Composer,
    EmptyState,
    PermissionCard,
    StageList,
    StatCard,
    make_badge,
    make_button,
    make_chip,
    make_label,
    repolish,
)
from openhood.cli.diff_view import edit_diff
from openhood.cli.summary import cost_text
from openhood.cli.themes import Palette
from openhood.tools.base import short

PATH_ROLE = Qt.ItemDataRole.UserRole
RECENT_TASKS = 6  # tasks listed on the start page
TASK_ROW_HEIGHT = 52  # a two-line row of that list
MAX_FILES = 6  # changed files named in a card
PANEL_WIDTH = 250
DIFF_WIDTH = 560  # the changes beside the chat


class HomePage(QWidget):
    """The start page: how the work stands, and one box to start the next task.

    Every number is read from the open sessions, the session logs or git. A thing that has no data
    yet shows what it is for and the button that starts it, never a made-up value."""

    def __init__(
        self,
        project: Path,
        model_label: str,
        on_start: Callable[[str], None],
        on_open: Callable[[Path], None],
        on_settings: Callable[[], None],
        on_projects: Callable[[], None],
    ) -> None:
        super().__init__()
        self._on_projects = on_projects
        self._overview: ProjectOverview | None = None
        self._on_start = on_start
        self._on_open = on_open
        self._project = project
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(40, 28, 40, 24)
        column.setSpacing(14)
        scroll.setWidget(holder)

        head = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(make_label(copy.desktop_greeting(datetime.now().hour), "hero", wrap=False))
        self.sub = make_label(copy.desktop_home_sub(project.name), "muted")
        words.addWidget(self.sub)
        head.addLayout(words, stretch=1)
        self.badge = make_badge(copy.DESKTOP_READY, "ok")
        head.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)

        ask = Card()
        ask.box.addWidget(make_label(copy.DESKTOP_HOME_ASK, "title"))
        self.composer = Composer()
        self.composer.setPlaceholderText(copy.DESKTOP_HOME_PLACEHOLDER)
        self.composer.setFixedHeight(84)
        self.composer.submitted.connect(self._start)
        ask.box.addWidget(self.composer)
        row = QHBoxLayout()
        self.model = make_button(copy.desktop_model_chip(model_label), "chip", on_settings)
        self.model.setToolTip(copy.DESKTOP_MODEL_TIP)
        row.addWidget(self.model)
        row.addStretch(1)
        row.addWidget(make_button(copy.DESKTOP_START, "primary", self._start))
        ask.box.addLayout(row)
        column.addWidget(ask)

        chips = QHBoxLayout()
        chips.setSpacing(8)
        for label, prompt in copy.DESKTOP_SUGGESTIONS:
            chips.addWidget(make_chip(label, lambda _=False, prompt=prompt: self.suggest(prompt)))
        chips.addStretch(1)
        column.addLayout(chips)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stat_open = StatCard("0", copy.DESKTOP_STAT_OPEN)
        self.stat_running = StatCard("0", copy.DESKTOP_STAT_RUNNING)
        self.stat_done = StatCard("0", copy.DESKTOP_STAT_DONE)
        self.stat_problems = StatCard("0", copy.DESKTOP_STAT_PROBLEMS)
        self.stat_projects = StatCard("1", copy.DESKTOP_STAT_PROJECTS)
        for card in (
            self.stat_projects,
            self.stat_open,
            self.stat_running,
            self.stat_done,
            self.stat_problems,
        ):
            stats.addWidget(card, stretch=1)
        column.addLayout(stats)

        lower = QHBoxLayout()
        lower.setSpacing(12)
        self.project_card = Card()
        self.project_card.setMinimumWidth(260)
        lower.addWidget(self.project_card, stretch=2, alignment=Qt.AlignmentFlag.AlignTop)
        self.activity = QVBoxLayout()
        self.activity.setSpacing(8)
        lower.addLayout(self.activity, stretch=3)
        column.addLayout(lower)
        column.addStretch(1)
        self._draw_project(None)
        self.show_activity([])

    # ------------------------------------------------------------------ drawing

    def show_live(self, open_tabs: int, running: int, waiting: int) -> None:
        """The open sessions: the badge says what they do right now."""
        self.stat_open.set_value(str(open_tabs))
        self.stat_running.set_value(str(running))
        if waiting:
            text, tone = copy.desktop_busy(running, waiting), "warn"
        elif running:
            text, tone = copy.desktop_busy(running, 0), "active"
        else:
            text, tone = copy.DESKTOP_READY, "ok"
        self.badge.setText(text)
        self.badge.setProperty("tone", tone)
        repolish(self.badge)

    def set_model(self, label: str) -> None:
        self.model.setText(copy.desktop_model_chip(label))

    def show_overview(self, overview: ProjectOverview) -> None:
        self._overview = overview
        self._draw_project(overview)

    def show_projects(self, count: int) -> None:
        self.stat_projects.set_value(str(count))

    def set_project(self, project: Path) -> None:
        """Another project is in front: its numbers follow when they are read."""
        self._project = project
        self._overview = None
        self.sub.setText(copy.desktop_home_sub(project.name))
        self._draw_project(None)
        self.show_activity([])

    def _draw_project(self, overview: ProjectOverview | None) -> None:
        _reset(self.project_card, copy.DESKTOP_PROJECT_TITLE)
        box = self.project_card.box
        box.addWidget(make_label(self._project.name, "title"))
        path = make_label(str(self._project), "muted")
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(path)
        if overview is None:
            return
        git = overview.git
        if git is None:
            box.addWidget(make_label(copy.DESKTOP_NO_GIT, "muted"))
        else:
            box.addWidget(
                make_label(f"{g.BRANCH} {copy.desktop_git_line(git.branch, len(git.changed))}")
            )
            if git.changed:
                box.addWidget(make_label(copy.DESKTOP_CHANGED_FILES, "section"))
                for name in git.changed[:MAX_FILES]:
                    box.addWidget(make_label(short(name, 38), "muted", wrap=False))
                if len(git.changed) > MAX_FILES:
                    more = copy.desktop_more_files(len(git.changed) - MAX_FILES)
                    box.addWidget(make_label(more, "muted"))
        last = when_text(overview.last_work) if overview.last_work else ""
        box.addWidget(make_label(copy.desktop_project_sessions(overview.sessions, last), "muted"))
        box.addWidget(make_button(copy.DESKTOP_ALL_PROJECTS, "link", self._on_projects))

    def show_activity(self, tasks: list[TaskRecord]) -> None:
        """The last tasks (a click opens its session), or what to do when there is none."""
        while self.activity.count():
            entry = self.activity.takeAt(0)
            widget = entry.widget() if entry is not None else None
            if widget is not None:
                widget.setParent(None)  # gone from the page now, not at the next event loop turn
                widget.deleteLater()
        self.activity.addWidget(make_label(copy.DESKTOP_ACTIVITY_TITLE, "title"))
        count = totals(tasks)
        self.stat_done.set_value(str(count.done))
        self.stat_problems.set_value(str(count.problems))
        if not tasks:
            self.activity.addWidget(
                EmptyState(
                    copy.DESKTOP_ACTIVITY_EMPTY_TITLE,
                    copy.DESKTOP_ACTIVITY_EMPTY_TEXT,
                    copy.DESKTOP_ACTIVITY_EMPTY_ACTION,
                    self.composer.setFocus,
                )
            )
            return
        shown = tasks[:RECENT_TASKS]
        box = QListWidget()
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.setTextElideMode(Qt.TextElideMode.ElideRight)
        for task in shown:
            row = QListWidgetItem(task_row(task, 60))
            row.setData(PATH_ROLE, str(task.path))
            box.addItem(row)
        box.setFixedHeight(len(shown) * TASK_ROW_HEIGHT + 8)
        box.itemClicked.connect(self._open)
        box.itemActivated.connect(self._open)
        self.activity.addWidget(box)
        self.activity.addStretch(1)

    # ------------------------------------------------------------------ input

    def suggest(self, prompt: str) -> None:
        """A quick suggestion fills the box. The user reads it, edits it and starts it."""
        self.composer.setPlainText(prompt)
        self.composer.setFocus()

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
        model_label: Callable[[], str] = lambda: "",
        diff_pane: QWidget | None = None,
        on_diff: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__()
        self.view = view
        self._on_diff = on_diff
        self._diff_open = False
        self._changes = 0
        self._model_label = model_label
        self._git: GitInfo | None = None
        self._panel_open, self._narrow = True, False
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
        self.panel_toggle = make_button(copy.DESKTOP_PANEL_HIDE, "", self.toggle_panel)
        self.usage_chip = make_badge("")
        self.usage_chip.hide()  # shown once the session has a token count
        self.diff_toggle = make_button(copy.desktop_diff_toggle(False, 0), "", self.toggle_diff)
        header.addWidget(self.status, stretch=1)
        header.addWidget(self.usage_chip)
        header.addWidget(self.diff_toggle)
        header.addWidget(self.stop)
        header.addWidget(self.panel_toggle)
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

        self.panel = QScrollArea()
        self.panel.setFixedWidth(PANEL_WIDTH)
        self.panel.setWidgetResizable(True)
        self.panel.setFrameShape(QScrollArea.Shape.NoFrame)
        self.panel.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        side = QVBoxLayout(inner)
        side.setContentsMargins(0, 0, 6, 0)
        side.setSpacing(10)
        self.state_card = Card()
        self.plan_card = Card()
        self.files_card = Card()
        self.git_card = Card()
        self.usage_card = Card()
        for card in (
            self.state_card,
            self.plan_card,
            self.files_card,
            self.git_card,
            self.usage_card,
        ):
            side.addWidget(card)
        side.addStretch(1)
        self.panel.setWidget(inner)
        self.diff_pane = diff_pane
        if diff_pane is not None:
            diff_pane.setFixedWidth(DIFF_WIDTH)
            diff_pane.hide()
            outer.insertWidget(1, diff_pane)  # between the chat and the side panel
        else:
            self.diff_toggle.hide()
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
                bubble.setParent(None)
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

    # ------------------------------------------------------------------ context panel

    def toggle_panel(self) -> None:
        self._panel_open = not self._panel_open
        self._apply_panel()

    def set_narrow(self, narrow: bool) -> None:
        """A narrow window hides the panel, whatever the user chose."""
        self._narrow = narrow
        self._apply_panel()

    def toggle_diff(self) -> None:
        """The changes of this session beside the chat. They replace the side panel while open,
        because both together would leave the chat too narrow."""
        self._diff_open = not self._diff_open
        self._apply_panel()
        if self._diff_open:
            self._on_diff()  # read the changes now

    def set_changes(self, count: int) -> None:
        self._changes = count
        self.diff_toggle.setText(copy.desktop_diff_toggle(self._diff_open, count))

    def _apply_panel(self) -> None:
        diff = self._diff_open and not self._narrow and self.diff_pane is not None
        if self.diff_pane is not None:
            self.diff_pane.setVisible(diff)
        self.diff_toggle.setVisible(self.diff_pane is not None and not self._narrow)
        self.diff_toggle.setText(copy.desktop_diff_toggle(self._diff_open, self._changes))
        self.panel.setVisible(self._panel_open and not self._narrow and not diff)
        self.panel_toggle.setVisible(not self._narrow)
        self.panel_toggle.setText(
            copy.DESKTOP_PANEL_HIDE if self._panel_open else copy.DESKTOP_PANEL_SHOW
        )

    def show_git(self, git: GitInfo | None) -> None:
        self._git = git
        self._fill_git()

    def set_warning(self, text: str) -> None:
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _state(self) -> str:
        view = self.view
        if view.permission is not None or view.question is not None:
            return "waiting"
        return "running" if view.running else "idle"

    def _fill_git(self) -> None:
        _reset(self.git_card, copy.DESKTOP_GIT_TITLE)
        git = self._git
        if git is None:
            self.git_card.box.addWidget(make_label(copy.DESKTOP_NO_GIT, "muted"))
            return
        line = f"{g.BRANCH} {copy.desktop_git_line(git.branch, len(git.changed))}"
        self.git_card.box.addWidget(make_label(line))
        for name in git.changed[:MAX_FILES]:
            self.git_card.box.addWidget(make_label(short(name, 34), "muted", wrap=False))
        if len(git.changed) > MAX_FILES:
            more = copy.desktop_more_files(len(git.changed) - MAX_FILES)
            self.git_card.box.addWidget(make_label(more, "muted"))

    def _fill_panel(self) -> None:
        summary = self.view.summary
        _reset(self.state_card, copy.DESKTOP_STATUS_TITLE)
        state = self._state()
        tone = {"running": "active", "waiting": "warn"}.get(state, "ok")
        self.state_card.box.addWidget(
            make_badge(copy.label_of(copy.DESKTOP_TAB_STATE, state), tone),
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        self.state_card.box.addWidget(
            make_label(copy.desktop_model_chip(self._model_label()), "muted")
        )
        asked = next((m.text for m in reversed(self.view.messages) if m.kind == "user"), "")
        self.state_card.box.addWidget(make_label(copy.DESKTOP_CURRENT_TASK, "section"))
        self.state_card.box.addWidget(
            make_label(
                short(asked.replace("\n", " "), 90) if asked else copy.DESKTOP_CURRENT_TASK_NONE,
                "" if asked else "muted",
            )
        )

        self._fill_git()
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
        self.usage_chip.setVisible(summary.usage_seen)
        if summary.usage_seen:
            total = summary.input_tokens + summary.output_tokens
            chip = copy.desktop_tokens(total)
            self.usage_chip.setText(
                f"{chip} · {cost_text(summary.cost)}" if summary.cost is not None else chip
            )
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
            widget.setParent(None)  # gone now, not at the next event loop turn
            widget.deleteLater()
    card.box.addWidget(make_label(title, "title"))
