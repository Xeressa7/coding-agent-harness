# pyright: basic
"""The desktop main window: sidebar, session tabs, Home and Workspace pages, and the startup.

Every tab is an independent `Tab` (own `ChatSession`, view and task; `tab.py`). The window only
opens and closes tabs, shows their state and keeps one rule: a log file is open in at most one tab.
`cli/native.py` forwards `run_native()` here, and `available()` has already checked that PySide6
and qasync import (Qt + qasync).
"""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import qasync
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import ChatSession
from openhood.cli.desktop import settings as settings_data
from openhood.cli.desktop.memory import load_memory
from openhood.cli.desktop.memory_page import MemoryPage
from openhood.cli.desktop.overview import GitInfo, project_overview
from openhood.cli.desktop.pages import PATH_ROLE, HomePage, WorkspacePage
from openhood.cli.desktop.qss import stylesheet
from openhood.cli.desktop.review import Review
from openhood.cli.desktop.review_page import ReviewPage
from openhood.cli.desktop.settings_page import SettingsPage
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.tasks import TaskRecord, scan_tasks
from openhood.cli.desktop.tasks_page import TasksPage
from openhood.cli.desktop.terminal import job_rows, stop_job
from openhood.cli.desktop.terminal_page import TerminalPage
from openhood.cli.desktop.widgets import header_item, make_button, make_label, repolish
from openhood.cli.themes import PALETTES, Palette, palette_for
from openhood.core.session_log import SessionSummary, list_sessions
from openhood.environments.local import shutdown_all
from openhood.tools.base import short

ICON_PATH = Path(__file__).parent.parent / "native_assets" / "icon.ico"
HOME, WORKSPACE, REVIEW, TASKS, TERMINAL, MEMORY, SETTINGS = 0, 1, 2, 3, 4, 5, 6
# The desktop's own look is the purple design until the user picks another in the settings. The
# terminal chat's saved theme is a different setting and is never read here.
DESKTOP_THEME = settings_data.DEFAULT_THEME
TERMINAL_REFRESH_MS = 1000  # a running job's output is read again this often
PANEL_MIN_WIDTH = 1020  # below this window width the context panel hides
SIDEBAR_WIDE, SIDEBAR_NARROW = 220, 58
RECENT = 8
_STATE_GLYPH = {"running": g.RUNNING, "waiting": g.ASK}
_TAB_GLYPH = {**_STATE_GLYPH, "idle": g.PENDING}
TAB_ROLE = Qt.ItemDataRole.UserRole + 1
# The sidebar: a title, then the pages of that group. Pages are numbered in this order.
NAV_GROUPS = (
    (
        copy.DESKTOP_SECTION_WORK,
        (
            (HOME, g.NAV_HOME, copy.DESKTOP_NAV_HOME),
            (WORKSPACE, g.NAV_WORKSPACE, copy.DESKTOP_NAV_WORKSPACE),
        ),
    ),
    (
        copy.DESKTOP_SECTION_DEV,
        (
            (REVIEW, g.NAV_REVIEW, copy.DESKTOP_NAV_REVIEW),
            (TASKS, g.NAV_TASKS, copy.DESKTOP_NAV_TASKS),
            (TERMINAL, g.NAV_TERMINAL, copy.DESKTOP_NAV_TERMINAL),
        ),
    ),
    (copy.DESKTOP_SECTION_KNOWLEDGE, ((MEMORY, g.NAV_MEMORY, copy.DESKTOP_NAV_MEMORY),)),
    (copy.DESKTOP_SECTION_PREFS, ((SETTINGS, g.NAV_SETTINGS, copy.DESKTOP_NAV_SETTINGS),)),
)


class MainWindow(QMainWindow):
    def __init__(
        self,
        first: ChatSession,
        make_session: Callable[[], ChatSession],
        *,
        title: str = "Openhood",
        palette: Palette = PALETTES["violet"],
        settings_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._palette = palette
        self._settings_path = settings_path  # None: the user's settings file
        self._make_session = make_session
        self._spare: ChatSession | None = first  # the first tab's session, until it is needed
        self._project = first.root
        self._sessions_dir = first.sessions_dir
        self._label = first.label
        self.tabs: list[Tab] = []
        self.pages: list[WorkspacePage] = []
        self.last_log: Path = first.log.path  # the session in front when the window closes
        self._found: list[SessionSummary] = []  # the project's saved sessions, newest first
        self._git: GitInfo | None = None
        self._collapsed = False
        self._review_count = 0
        self.setWindowTitle(title)
        self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.resize(1180, 760)
        self.setMinimumSize(860, 560)

        self.home = HomePage(
            self._project, self._label, self.start_task, self.open_session, self.show_settings
        )
        self.workspaces = QStackedWidget()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.workspaces)
        self.review_page = ReviewPage(
            palette, self.accept_change, self.accept_all_changes, self.reject_change
        )
        self.stack.addWidget(self.review_page)
        self.tasks_page = TasksPage(self._focus_tab, self.open_session)
        self.stack.addWidget(self.tasks_page)
        self._tasks: list[TaskRecord] = []
        self.terminal_page = TerminalPage(self._stop_job)
        self.stack.addWidget(self.terminal_page)
        self.memory_page = MemoryPage()
        self.stack.addWidget(self.memory_page)
        self.settings_page = SettingsPage(
            self._set_model, self._set_effort, self._set_layers, self._set_theme
        )
        self.stack.addWidget(self.settings_page)
        self._terminal_timer = QTimer(self)
        self._terminal_timer.setInterval(TERMINAL_REFRESH_MS)
        self._terminal_timer.timeout.connect(self._redraw_terminal)
        self.bar = QTabBar()
        self.bar.setExpanding(False)
        self.bar.setDrawBase(False)
        self.bar.currentChanged.connect(self._select)
        self.bar.hide()

        main = QWidget()
        column = QVBoxLayout(main)
        column.setContentsMargins(12, 8, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.bar)
        column.addWidget(self.stack, stretch=1)
        central = QWidget()
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._sidebar())
        row.addWidget(main, stretch=1)
        self.setCentralWidget(central)
        self.home.composer.setFocus()
        asyncio.ensure_future(self.reload_sessions())

    # ------------------------------------------------------------------ state

    @property
    def current(self) -> Tab | None:
        index = self.bar.currentIndex()
        return self.tabs[index] if 0 <= index < len(self.tabs) else None

    @property
    def running(self) -> bool:
        return any(tab.running for tab in self.tabs)

    # ------------------------------------------------------------------ sidebar

    def _sidebar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("sidebar")
        bar.setFixedWidth(SIDEBAR_WIDE)
        self._sidebar_frame = bar
        column = QVBoxLayout(bar)
        column.setContentsMargins(10, 14, 10, 12)
        column.setSpacing(2)
        top = QHBoxLayout()
        self._brand = make_label("Openhood", "brand", wrap=False)
        top.addWidget(self._brand, stretch=1)
        self._toggle = make_button(g.SIDEBAR_COLLAPSE, "toggle", self.toggle_sidebar)
        self._toggle.setToolTip(copy.DESKTOP_SIDEBAR_COLLAPSE)
        top.addWidget(self._toggle)
        column.addLayout(top)
        group = QButtonGroup(self)
        group.setExclusive(True)
        shows = {
            HOME: self.show_home,
            WORKSPACE: self.show_workspace,
            REVIEW: self.show_review,
            TASKS: self.show_tasks,
            TERMINAL: self.show_terminal,
            MEMORY: self.show_memory,
            SETTINGS: self.show_settings,
        }
        self._nav_meta: dict[int, tuple[str, str]] = {}
        self._sections: list[QWidget] = []
        for title, entries in NAV_GROUPS:
            section = make_label(title, "section", wrap=False)
            self._sections.append(section)
            column.addWidget(section)
            for page, icon, text in entries:
                button = make_button("")
                button.setCheckable(True)
                button.setChecked(page == HOME)
                button.clicked.connect(lambda _=False, show=shows[page]: show())
                group.addButton(button)
                column.addWidget(button)
                self._nav_meta[page] = (icon, text)
        self._nav = group
        self._apply_nav_text()
        self._side_title = make_label(copy.DESKTOP_SIDE_OPEN, "section", wrap=False)
        self.side_sessions = _SessionList(self.open_session, self._focus_tab)
        column.addWidget(self.side_sessions, stretch=1)
        self._side_spacer = QWidget()  # takes the room of the list while the sidebar is narrow
        self._side_spacer.setStyleSheet("background: transparent")
        self._side_spacer.hide()
        column.addWidget(self._side_spacer, stretch=1)
        self._new_button = make_button(f"{g.NEW}  {copy.DESKTOP_NEW_SESSION}", "", self.show_home)
        column.addWidget(self._new_button)
        return bar

    def _nav_label(self, page: int) -> str:
        icon, text = self._nav_meta[page]
        if page == REVIEW:
            text = copy.desktop_review_nav(self._review_count)
        return icon if self._collapsed else text

    def _apply_nav_text(self) -> None:
        for page, button in enumerate(self._nav.buttons()):
            button.setText(self._nav_label(page))
            tip = (
                copy.desktop_review_nav(self._review_count)
                if page == REVIEW
                else self._nav_meta[page][1]
            )
            button.setToolTip(tip if self._collapsed else "")

    def toggle_sidebar(self) -> None:
        """Narrow sidebar: icons only. The sessions list and the titles come back when it opens."""
        self._collapsed = not self._collapsed
        collapsed = self._collapsed
        self._sidebar_frame.setFixedWidth(SIDEBAR_NARROW if collapsed else SIDEBAR_WIDE)
        for widget in (*self._sections, self._brand, self.side_sessions, self._new_button):
            widget.setVisible(not collapsed)
        self._side_spacer.setVisible(collapsed)
        self._toggle.setText(g.SIDEBAR_EXPAND if collapsed else g.SIDEBAR_COLLAPSE)
        self._toggle.setToolTip(
            copy.DESKTOP_SIDEBAR_EXPAND if collapsed else copy.DESKTOP_SIDEBAR_COLLAPSE
        )
        for button in self._nav.buttons():
            button.setProperty("collapsed", "true" if collapsed else "false")
            repolish(button)
        self._apply_nav_text()

    def _mark_nav(self, page: int) -> None:
        for index, button in enumerate(self._nav.buttons()):
            button.setChecked(index == page)

    def show_home(self) -> None:
        """A new task starts here; a tab is made when the task is sent."""
        self.stack.setCurrentIndex(HOME)
        self._mark_nav(HOME)
        self.home.composer.setFocus()

    def show_workspace(self) -> None:
        if not self.tabs:
            self.show_home()
            return
        self.stack.setCurrentIndex(WORKSPACE)
        self._mark_nav(WORKSPACE)
        self.pages[self.bar.currentIndex()].focus_input()

    def show_review(self) -> None:
        self.stack.setCurrentIndex(REVIEW)
        self._mark_nav(REVIEW)
        asyncio.ensure_future(self._load_review())

    async def _load_review(self) -> None:
        tab = self.current
        if tab is not None:
            await tab.refresh_review()
        self._redraw_review()

    def _redraw_review(self) -> None:
        tab = self.current
        review = tab.review if tab is not None else Review()
        self.review_page.show_review(review, busy=tab is not None and tab.running)
        count = len(review.items) if tab is not None and not tab.running else 0
        self._review_count = count
        self._apply_nav_text()

    def accept_change(self, path: str) -> None:
        if self.current is not None:
            self.current.review.accept(path)
        self._redraw_review()

    def accept_all_changes(self) -> None:
        if self.current is not None:
            self.current.review.accept_all()
        self._redraw_review()

    def reject_change(self, path: str) -> None:
        asyncio.ensure_future(self._reject(path))

    async def _reject(self, path: str) -> None:
        tab = self.current
        if tab is None:
            return
        error = await tab.reject(path)
        if error is not None:
            QMessageBox.warning(self, copy.DESKTOP_REJECT_TITLE, error)
        self._redraw_review()

    async def reload_sessions(self) -> None:
        """Reads the logs and git off the UI thread, then redraws everything that shows them."""
        self._found = await asyncio.to_thread(self._scan_sessions)
        self._tasks = await asyncio.to_thread(scan_tasks, self._sessions_dir)
        overview = await asyncio.to_thread(
            project_overview, self._project, [s.updated for s in self._found]
        )
        self._git = overview.git
        for page in self.pages:
            page.show_git(self._git)
        self.home.show_overview(overview)
        self._redraw_sessions()
        self._redraw_tasks()

    def _redraw_sessions(self) -> None:
        """The sidebar list and the start page's counts follow the open tabs."""
        states = {tab.log_path: tab.state for tab in self.tabs}
        self.side_sessions.show_sessions(self.tabs, self._found[:RECENT], states)
        running = sum(tab.running for tab in self.tabs)
        waiting = sum(tab.state == "waiting" for tab in self.tabs)
        self.home.show_live(len(self.tabs), running, waiting)

    def show_tasks(self) -> None:
        self.stack.setCurrentIndex(TASKS)
        self._mark_nav(TASKS)
        self._redraw_tasks()
        asyncio.ensure_future(self.reload_sessions())

    def _redraw_tasks(self) -> None:
        """Open sessions, and the history without the task a tab is still working on."""
        working = {tab.log_path for tab in self.tabs if tab.running}
        history = [t for t in self._tasks if not (t.reason is None and t.path in working)]
        self.tasks_page.show_live(self.tabs)
        self.tasks_page.show_history(history)
        self.home.show_activity(history)

    # ------------------------------------------------------------------ terminal

    def show_terminal(self) -> None:
        self.stack.setCurrentIndex(TERMINAL)
        self._mark_nav(TERMINAL)
        self._redraw_terminal()
        self._terminal_timer.start()

    def _redraw_terminal(self) -> None:
        tab = self.current
        if self.stack.currentIndex() != TERMINAL:
            self._terminal_timer.stop()
            return
        commands = tab.view.commands if tab is not None else []
        jobs = job_rows(tab.session) if tab is not None else []
        self.terminal_page.show_terminal(commands, jobs)

    def _stop_job(self, job_id: str) -> None:
        tab = self.current
        if tab is not None:
            asyncio.ensure_future(self._stop(tab.session, job_id))

    async def _stop(self, session: ChatSession, job_id: str) -> None:
        await stop_job(session, job_id)
        self._redraw_terminal()

    # ------------------------------------------------------------------ memory

    def show_memory(self) -> None:
        self.stack.setCurrentIndex(MEMORY)
        self._mark_nav(MEMORY)
        asyncio.ensure_future(self._load_memory())

    async def _load_memory(self) -> None:
        session = self._settings_session()
        state = await asyncio.to_thread(load_memory, session.root, layer_on=session.anatomy.memory)
        self.memory_page.show_memory(state)

    # ------------------------------------------------------------------ settings

    def _settings_session(self) -> ChatSession:
        """The session the settings apply to: the tab in front, else the one kept for the next."""
        if self.current is not None:
            return self.current.session
        if self._spare is None:
            self._spare = self._make_session()
        return self._spare

    def tabs_or_spare_layers(self) -> list[str]:
        """The open layers of the session the settings apply to."""
        return self._settings_session().anatomy_layers()

    def show_settings(self) -> None:
        self.stack.setCurrentIndex(SETTINGS)
        self._mark_nav(SETTINGS)
        asyncio.ensure_future(self._load_settings())

    def _set_theme(self, name: str) -> None:
        """A theme picked: the whole window wears it at once, and it is remembered."""
        palette = palette_for(name)
        if palette.name != name:  # no such theme any more (a removed theme.toml)
            return
        self.apply_palette(palette)
        settings_data.save_theme(name, self._settings_path)

    def apply_palette(self, palette: Palette) -> None:
        """Restyles the window live: the stylesheet and the widgets with colors of their own."""
        self._palette = palette
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(stylesheet(palette))
        self.review_page.diff.set_palette(palette)
        for page in self.pages:
            page.permission.diff.set_palette(palette)

    async def _load_settings(self) -> None:
        self.settings_page.show_loading()
        self.settings_page.show_themes(settings_data.theme_options(self._palette.name))
        session = self._settings_session()
        data = await settings_data.load(session)
        busy = self.current is not None and self.current.running
        self.settings_page.show_data(data, busy=busy)

    def _set_model(self, value: str) -> None:
        asyncio.ensure_future(self._change(settings_data.set_model, value, "model"))

    def _set_effort(self, value: str) -> None:
        asyncio.ensure_future(self._change(settings_data.set_effort, value, "effort"))

    def _set_layers(self, on: frozenset[str]) -> None:
        asyncio.ensure_future(self._apply_layers(on))

    async def _apply_layers(self, on: frozenset[str]) -> None:
        if self.current is not None and self.current.running:
            return
        text = settings_data.set_layers(self._settings_session(), on)
        await self._load_settings()
        self.settings_page.set_layers_status(text)

    async def _change(
        self, change: Callable[[ChatSession, str], Awaitable[str]], value: str, which: str
    ) -> None:
        if self.current is not None and self.current.running:
            return
        text = await change(self._settings_session(), value)
        self.home.set_model(self._settings_session().label)
        await self._load_settings()
        show = (
            self.settings_page.set_model_status
            if which == "model"
            else (self.settings_page.set_effort_status)
        )
        show(text)

    def _focus_tab(self, index: int) -> None:
        if 0 <= index < len(self.tabs):
            self.bar.setCurrentIndex(index)
            self.show_workspace()

    def _scan_sessions(self) -> list[SessionSummary]:
        folder = self._sessions_dir
        return list_sessions(folder) if folder.is_dir() else []

    # ------------------------------------------------------------------ tabs

    def _new_tab(self) -> Tab:
        session, self._spare = self._spare or self._make_session(), None
        tab = Tab(session, finished=self._on_finished)
        page = WorkspacePage(
            tab.view,
            tab.send,
            tab.stop,
            tab.choose_permission,
            lambda: self._tab_changed(tab),
            self._palette,
            tab.session.root,
            lambda: tab.session.label,
        )
        page.set_narrow(self.width() < PANEL_MIN_WIDTH)
        page.show_git(self._git)
        self.tabs.append(tab)
        self.pages.append(page)
        self.workspaces.addWidget(page)
        index = self.bar.addTab(tab.title)
        close = make_button(g.CLOSE, "ghost", lambda: self.close_tab(self.tabs.index(tab)))
        close.setFixedSize(22, 22)
        close.setToolTip(copy.DESKTOP_CLOSE_TITLE)
        self.bar.setTabButton(index, QTabBar.ButtonPosition.RightSide, close)
        self.bar.show()
        self.bar.setCurrentIndex(len(self.tabs) - 1)
        self._redraw_sessions()
        return tab

    def _select(self, index: int) -> None:
        if 0 <= index < len(self.pages):
            self.workspaces.setCurrentWidget(self.pages[index])
        if self.stack.currentIndex() == REVIEW:  # the review follows the tab in front
            self.show_review()
        if self.stack.currentIndex() == TERMINAL:
            self._redraw_terminal()

    def _tab_changed(self, tab: Tab) -> None:
        """A tab's view changed: its label shows what it is doing, even when it is not in front."""
        if tab not in self.tabs:
            return
        glyph = _STATE_GLYPH.get(tab.state)
        label = f"{glyph} {tab.title}" if glyph else tab.title
        self.bar.setTabText(self.tabs.index(tab), label)
        self._update_warning()
        self._redraw_sessions()
        if self.stack.currentIndex() == TASKS:
            self._redraw_tasks()
        if self.stack.currentIndex() == TERMINAL:
            self._redraw_terminal()

    def _update_warning(self) -> None:
        """Two tasks in one folder can edit the same file: say so on the busy tabs."""
        shared = sum(tab.running for tab in self.tabs) > 1
        for tab, page in zip(self.tabs, self.pages, strict=True):
            page.set_warning(copy.DESKTOP_SHARED_FOLDER if shared and tab.running else "")

    def _on_finished(self) -> None:
        self._update_warning()
        for index, tab in enumerate(self.tabs):
            self._tab_changed(tab)
            self.pages[index].refresh()
        asyncio.ensure_future(self.reload_sessions())
        asyncio.ensure_future(self._load_review())

    def close_tab(self, index: int) -> None:
        tab = self.tabs[index]
        if tab.running and not self._confirm_close():
            return
        self.tabs.pop(index)
        page = self.pages.pop(index)
        self.bar.removeTab(index)
        self.workspaces.removeWidget(page)
        page.deleteLater()
        asyncio.ensure_future(tab.aclose())
        if not self.tabs:
            self.bar.hide()
            self.show_home()
        self._update_warning()
        self._redraw_sessions()
        self._redraw_review()

    def _confirm_close(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle(copy.DESKTOP_CLOSE_TITLE)
        box.setText(copy.DESKTOP_CLOSE_RUNNING)
        yes = box.addButton(copy.DESKTOP_CLOSE_YES, QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(copy.DESKTOP_CLOSE_NO, QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    # ------------------------------------------------------------------ actions

    def _usable_tab(self) -> Tab:
        """The tab a new task goes to: the one in front when it is blank, else a new one."""
        current = self.current
        if current is not None and current.blank:
            return current
        return self._new_tab()

    def start_task(self, text: str) -> None:
        """From Home: run the task in a blank tab (or a new one) and show it."""
        tab = self._usable_tab()
        self.show_workspace()
        tab.send(text)

    def open_session(self, path: Path) -> None:
        """A saved session: its tab if it is open already (a log is never open twice)."""
        for index, tab in enumerate(self.tabs):
            if tab.log_path == path:
                self.bar.setCurrentIndex(index)
                self.show_workspace()
                return
        tab = self._usable_tab()
        tab.resume(path)
        self._tab_changed(tab)
        self.pages[self.tabs.index(tab)].refresh()
        self.show_workspace()

    # ------------------------------------------------------------------ window events

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        for page in self.pages:
            page.set_narrow(event.size().width() < PANEL_MIN_WIDTH)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt naming)
        if self.current is not None:
            self.last_log = self.current.log_path
        for tab in self.tabs:
            tab.stop()
        super().closeEvent(event)

    async def aclose(self) -> None:
        """Every tab's task stops and its session is released, then nothing of ours runs on."""
        await asyncio.gather(*(tab.aclose() for tab in self.tabs))
        if self._spare is not None:
            await self._spare.aclose(own_only=True)
        shutdown_all()


class _SessionList(QListWidget):
    """The sidebar's sessions: the open ones with their state, then the project's recent ones.

    A row of an open session goes to its tab. A saved one opens as a session (never twice)."""

    def __init__(self, on_open: Callable[[Path], None], on_focus: Callable[[int], None]) -> None:
        super().__init__()
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._on_open, self._on_focus = on_open, on_focus
        self.itemClicked.connect(self._clicked)

    def show_sessions(
        self, tabs: list[Tab], recent: list[SessionSummary], states: dict[Path, str]
    ) -> None:
        self.clear()
        if tabs:
            self.addItem(header_item(copy.DESKTOP_SIDE_OPEN))
        for index, tab in enumerate(tabs):
            first = next((m.text for m in tab.view.messages if m.kind == "user"), "")
            item = QListWidgetItem(f"{_TAB_GLYPH[tab.state]} {short(tab.title, 22)}")
            item.setData(TAB_ROLE, index)
            item.setToolTip(short(first.replace("\n", " "), 200) or copy.DESKTOP_NEW_SESSION)
            self.addItem(item)
        saved = [s for s in recent if s.path not in states]
        if saved:
            self.addItem(header_item(copy.DESKTOP_RECENT))
        for s in saved:
            item = QListWidgetItem(short(s.first_task.replace("\n", " "), 26))
            item.setData(PATH_ROLE, str(s.path))
            item.setToolTip(short(s.first_task, 200))
            self.addItem(item)

    def _clicked(self, item: QListWidgetItem) -> None:
        index = item.data(TAB_ROLE)
        if index is not None:
            self._on_focus(int(index))
        elif item.data(PATH_ROLE) is not None:
            self._on_open(Path(str(item.data(PATH_ROLE))))


def run_desktop(
    make_session: Callable[[httpx.AsyncClient], ChatSession],
    *,
    title: str = "Openhood",
    initial_task: str | None = None,
) -> Path:
    """Opens the desktop app; returns the log path of the session in front when it closes."""
    app = QApplication.instance() or QApplication(sys.argv)
    assert isinstance(app, QApplication)
    app.setStyle("Fusion")
    palette = palette_for(settings_data.saved_theme())
    app.setStyleSheet(stylesheet(palette))
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    async def run() -> Path:
        async with httpx.AsyncClient(timeout=120) as http:
            first = make_session(http)
            window = MainWindow(first, lambda: make_session(http), title=title, palette=palette)
            window.show()
            if initial_task is not None:
                window.start_task(initial_task)
            closed: asyncio.Future[None] = asyncio.get_event_loop().create_future()
            app.lastWindowClosed.connect(lambda: closed.done() or closed.set_result(None))
            await closed
            await window.aclose()
            return window.last_log

    with loop:
        return loop.run_until_complete(run())
