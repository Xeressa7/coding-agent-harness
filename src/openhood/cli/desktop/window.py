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
from datetime import datetime
from pathlib import Path

import httpx
import qasync
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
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
from openhood.cli.desktop.custom_page import CustomPage
from openhood.cli.desktop.customizations import load_customizations
from openhood.cli.desktop.files import read_log
from openhood.cli.desktop.files_page import FilesPage
from openhood.cli.desktop.memory import load_memory
from openhood.cli.desktop.memory_page import MemoryPage
from openhood.cli.desktop.overview import GitInfo, project_overview, read_git
from openhood.cli.desktop.pages import PATH_ROLE, HomePage, WorkspacePage
from openhood.cli.desktop.projects import (
    PROJECTS_FILE,
    Project,
    ProjectRow,
    forget,
    load_projects,
    remember,
    same_folder,
    save_projects,
)
from openhood.cli.desktop.projects_page import ProjectsPage
from openhood.cli.desktop.qss import stylesheet
from openhood.cli.desktop.review import Review
from openhood.cli.desktop.review_page import ReviewPage
from openhood.cli.desktop.settings_page import SettingsPage
from openhood.cli.desktop.sidebar import (
    PINS_FILE,
    Group,
    SessionRow,
    build_groups,
    load_pins,
    save_pins,
)
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.tasks import TaskRecord, scan_tasks
from openhood.cli.desktop.tasks_page import TasksPage
from openhood.cli.desktop.terminal import job_rows, stop_job
from openhood.cli.desktop.terminal_page import TerminalPage
from openhood.cli.desktop.widgets import header_item, make_button, make_label, repolish
from openhood.cli.themes import PALETTES, Palette, palette_for
from openhood.core.config import project_sessions_dir
from openhood.core.session_log import SessionSummary, list_sessions
from openhood.environments.local import shutdown_all
from openhood.tools.base import short

ICON_PATH = Path(__file__).parent.parent / "native_assets" / "icon.ico"
(
    HOME,
    PROJECTS,
    WORKSPACE,
    REVIEW,
    TASKS,
    TERMINAL,
    FILES,
    MEMORY,
    CUSTOM,
    SETTINGS,
) = range(10)
# The desktop's own look is the purple design until the user picks another in the settings. The
# terminal chat's saved theme is a different setting and is never read here.
DESKTOP_THEME = settings_data.DEFAULT_THEME
TERMINAL_REFRESH_MS = 1000  # a running job's output is read again this often
PANEL_MIN_WIDTH = 1020  # below this window width the context panel hides
SIDEBAR_WIDE, SIDEBAR_NARROW = 220, 58
RECENT = 8
KEY_ROLE = Qt.ItemDataRole.UserRole + 2  # a sidebar row's session key (its log path)
_STATE_GLYPH = {"running": g.RUNNING, "waiting": g.ASK}
_TAB_GLYPH = {**_STATE_GLYPH, "idle": g.PENDING}
TAB_ROLE = Qt.ItemDataRole.UserRole + 1
# The sidebar: a title, then the pages of that group. Pages are numbered in this order.
NAV_GROUPS = (
    (
        copy.DESKTOP_SECTION_WORK,
        (
            (HOME, g.NAV_HOME, copy.DESKTOP_NAV_HOME),
            (PROJECTS, g.NAV_PROJECTS, copy.DESKTOP_NAV_PROJECTS),
            (WORKSPACE, g.NAV_WORKSPACE, copy.DESKTOP_NAV_WORKSPACE),
        ),
    ),
    (
        copy.DESKTOP_SECTION_DEV,
        (
            (REVIEW, g.NAV_REVIEW, copy.DESKTOP_NAV_REVIEW),
            (TASKS, g.NAV_TASKS, copy.DESKTOP_NAV_TASKS),
            (TERMINAL, g.NAV_TERMINAL, copy.DESKTOP_NAV_TERMINAL),
            (FILES, g.NAV_FILES, copy.DESKTOP_NAV_FILES),
        ),
    ),
    (
        copy.DESKTOP_SECTION_KNOWLEDGE,
        (
            (MEMORY, g.NAV_MEMORY, copy.DESKTOP_NAV_MEMORY),
            (CUSTOM, g.NAV_CUSTOM, copy.DESKTOP_NAV_CUSTOM),
        ),
    ),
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
        make_session_in: Callable[[Path], ChatSession] | None = None,
        projects_file: Path | None = None,
        pins_file: Path | None = None,
    ) -> None:
        super().__init__()
        self._palette = palette
        self._settings_path = settings_path  # None: the user's settings file
        self._make_session = make_session
        self._spare: ChatSession | None = first  # the first tab's session, until it is needed
        self._first = first.root  # the folder the app was opened in
        self._active = first.root  # the project new tasks start in
        self._make_session_in = make_session_in  # None: this window works in one project only
        self._projects_file = projects_file  # None: the list is kept in memory, not written
        self._pins_file = pins_file  # None: pins are kept in memory, not written
        self._pins: set[str] = load_pins(pins_file) if pins_file else set()
        self._first_dir = first.sessions_dir
        self._home_dir = first.sessions_dir.parent
        self._label = first.label
        self.projects: list[Project] = load_projects(projects_file) if projects_file else []
        self._remember(first.root)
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
            self._active,
            self._label,
            self.start_task,
            self.open_session,
            self.show_settings,
            self.show_projects,
        )
        self.workspaces = QStackedWidget()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.home)
        self.projects_page = ProjectsPage(self._open_clicked, self.add_project, self.remove_project)
        self.stack.addWidget(self.projects_page)
        self.stack.addWidget(self.workspaces)
        self.review_page = ReviewPage(
            palette,
            self.accept_change,
            self.accept_all_changes,
            self.reject_change,
            self.refresh_review,
            self.ask_for_review,
        )
        self.stack.addWidget(self.review_page)
        self.tasks_page = TasksPage(self._focus_tab, self.open_session)
        self.stack.addWidget(self.tasks_page)
        self._tasks: list[TaskRecord] = []
        self.terminal_page = TerminalPage(self._stop_job, self._pick_terminal, self._run_command)
        self._terminal_tab: Tab | None = None  # the session whose terminal is shown
        self.stack.addWidget(self.terminal_page)
        self.files_page = FilesPage()
        self.stack.addWidget(self.files_page)
        self.memory_page = MemoryPage()
        self.stack.addWidget(self.memory_page)
        self.custom_page = CustomPage()
        self.stack.addWidget(self.custom_page)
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
            PROJECTS: self.show_projects,
            WORKSPACE: self.show_workspace,
            REVIEW: self.show_review,
            TASKS: self.show_tasks,
            TERMINAL: self.show_terminal,
            FILES: self.show_files,
            MEMORY: self.show_memory,
            CUSTOM: self.show_custom,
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
        self.side_search = QLineEdit()
        self.side_search.setPlaceholderText(copy.DESKTOP_SIDE_SEARCH)
        self.side_search.setClearButtonEnabled(True)
        self.side_search.textChanged.connect(lambda _text: self._redraw_sessions())
        column.addWidget(self.side_search)
        self.side_sessions = _SessionList(self.open_session, self._focus_tab, self.toggle_pin)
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
        for widget in (
            *self._sections,
            self._brand,
            self.side_search,
            self.side_sessions,
            self._new_button,
        ):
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

    # ------------------------------------------------------------------ projects

    def _dir_of(self, root: Path) -> Path:
        """Where the session logs of a project live."""
        if same_folder(root, self._first):
            return self._first_dir
        return project_sessions_dir(root, self._home_dir)

    def _remember(self, root: Path) -> None:
        self.projects = remember(self.projects, root.resolve(), datetime.now())
        if self._projects_file is not None:
            save_projects(self.projects, self._projects_file)

    def _build_session(self, root: Path) -> ChatSession:
        if same_folder(root, self._first) or self._make_session_in is None:
            return self._make_session()
        return self._make_session_in(root)

    def _set_active(self, root: Path) -> None:
        """New tasks, the start page and the memory follow this project."""
        if same_folder(root, self._active):
            return
        self._active = root
        self.home.set_project(root)
        asyncio.ensure_future(self.reload_sessions())

    def show_projects(self) -> None:
        self.stack.setCurrentIndex(PROJECTS)
        self._mark_nav(PROJECTS)
        asyncio.ensure_future(self._load_projects())

    async def _load_projects(self) -> None:
        """The list at once, then each project's git state read off the UI thread."""
        rows = self._project_rows({})
        self.projects_page.show_projects(rows)
        gits = await asyncio.to_thread(
            lambda: {r.project.path: read_git(r.project.path) for r in rows if r.project.exists}
        )
        self.projects_page.show_projects(self._project_rows(gits))
        self.home.show_projects(len(self.projects))

    def _project_rows(self, gits: dict[Path, GitInfo | None]) -> list[ProjectRow]:
        return [
            ProjectRow(
                project,
                same_folder(project.path, self._active),
                sum(same_folder(t.session.root, project.path) for t in self.tabs),
                gits.get(project.path),
            )
            for project in self.projects
        ]

    def open_project(self, path: Path) -> bool:
        """Makes `path` the project new tasks start in and shows its start page. False (and
        nothing changes) when it is no folder, or this window cannot open other projects."""
        root = path.expanduser().resolve()
        if not root.is_dir() or (
            self._make_session_in is None and not same_folder(root, self._first)
        ):
            return False
        self._remember(root)
        self._set_active(root)
        self.home.show_projects(len(self.projects))
        self.show_home()
        return True

    def _open_clicked(self, path: Path) -> None:
        self.open_project(path)

    def add_project(self, path: Path) -> None:
        if not self.open_project(path):
            QMessageBox.warning(
                self, copy.DESKTOP_PROJECT_FAILED_TITLE, copy.DESKTOP_PROJECT_FAILED
            )

    def remove_project(self, path: Path) -> None:
        """Drops a project from the list. Never the active one or one with an open session, and
        never anything on disk."""
        in_use = same_folder(path, self._active) or any(
            same_folder(t.session.root, path) for t in self.tabs
        )
        if in_use:
            return
        self.projects = forget(self.projects, path)
        if self._projects_file is not None:
            save_projects(self.projects, self._projects_file)
        asyncio.ensure_future(self._load_projects())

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

    def refresh_review(self) -> None:
        """Reads the agent's changes and git again."""
        asyncio.ensure_future(self._load_review())
        asyncio.ensure_future(self.reload_sessions())

    def ask_for_review(self) -> None:
        """Puts a review request into the start page's box. The user reads it and starts it."""
        self.show_home()
        self.home.suggest(copy.DESKTOP_REVIEW_PROMPT)

    async def _load_review(self) -> None:
        tab = self.current
        if tab is not None:
            await tab.refresh_review()
        self._redraw_review()

    def _redraw_review(self) -> None:
        tab = self.current
        review = tab.review if tab is not None else Review()
        self.review_page.show_repo(self._git)
        busy = tab is not None and self._folder_busy(tab)
        self.review_page.show_review(review, busy=busy)
        count = len(review.items) if tab is not None and not busy else 0
        if tab is not None and tab in self.tabs:  # the same list, beside this tab's chat
            page = self.pages[self.tabs.index(tab)]
            if isinstance(page.diff_pane, ReviewPage):
                page.diff_pane.show_review(review, busy=busy)
            page.set_changes(count)
        self._review_count = count
        self._apply_nav_text()

    def _folder_busy(self, tab: Tab) -> bool:
        """A task runs in this tab or in any tab on the same folder: they share one checkpoint
        repository, so the list is a moving target and a reject could undo the other task."""
        return any(
            other.running and same_folder(other.session.root, tab.session.root)
            for other in self.tabs
        )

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
        error = copy.DESKTOP_REVIEW_RUNNING if self._folder_busy(tab) else await tab.reject(path)
        if error is not None:
            QMessageBox.warning(self, copy.DESKTOP_REJECT_TITLE, error)
        self._redraw_review()

    async def reload_sessions(self) -> None:
        """Reads the logs and git off the UI thread, then redraws everything that shows them."""
        root = self._active
        folder = self._dir_of(root)
        found = await asyncio.to_thread(self._scan_sessions, folder)
        tasks = await asyncio.to_thread(scan_tasks, folder)
        overview = await asyncio.to_thread(project_overview, root, [s.updated for s in found])
        if not same_folder(root, self._active):  # another project was opened while this read
            return
        self._found, self._tasks, self._git = found, tasks, overview.git
        for page in self.pages:
            page.show_git(self._git)
        self.home.show_overview(overview)
        self.home.show_projects(len(self.projects))
        self.review_page.show_repo(self._git)
        self._redraw_sessions()
        self._redraw_tasks()

    def _redraw_sessions(self) -> None:
        """The sidebar list and the start page's counts follow the open tabs."""
        open_paths = {tab.log_path for tab in self.tabs}
        projects = {tab.session.root.name for tab in self.tabs}
        firsts = [
            next((m.text for m in t.view.messages if m.kind == "user"), "") for t in self.tabs
        ]
        opened = [
            SessionRow(
                key=str(tab.log_path),
                title=" ".join(firsts[index].split()) or tab.title,  # Qt elides it once
                first=firsts[index],
                state=tab.state,
                project=tab.session.root.name if len(projects) > 1 else "",
                changed=len(tab.review.items),
                index=index,
            )
            for index, tab in enumerate(self.tabs)
        ]
        saved = [
            SessionRow(str(s.path), s.first_task.replace("\n", " "), s.first_task, "", "")
            for s in self._found
            if s.path not in open_paths
        ]
        query = self.side_search.text()
        groups = build_groups(opened, saved[:RECENT] if not query else saved, self._pins, query)
        self.side_sessions.show_groups(groups, self._pins, searching=bool(query.strip()))
        running = sum(tab.running for tab in self.tabs)
        waiting = sum(tab.state == "waiting" for tab in self.tabs)
        self.home.show_live(len(self.tabs), running, waiting)

    def toggle_pin(self, key: str) -> None:
        """Pins a session to the top of the list, or lets it go. Remembered between runs."""
        self._pins ^= {key}
        if self._pins_file is not None:
            save_pins(self._pins, self._pins_file)
        self._redraw_sessions()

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

    def _terminal_target(self) -> Tab | None:
        """The session the Terminal page shows: the one picked there, else the front tab."""
        if self._terminal_tab is not None and self._terminal_tab in self.tabs:
            return self._terminal_tab
        return self.current

    def _pick_terminal(self, index: int) -> None:
        if 0 <= index < len(self.tabs):
            self._terminal_tab = self.tabs[index]
            self._redraw_terminal()

    def show_terminal(self) -> None:
        self._terminal_tab = None  # opening the page starts at the front tab
        self.stack.setCurrentIndex(TERMINAL)
        self._mark_nav(TERMINAL)
        self._redraw_terminal()
        self._terminal_timer.start()

    def _redraw_terminal(self) -> None:
        tab = self._terminal_target()
        if self.stack.currentIndex() != TERMINAL:
            self._terminal_timer.stop()
            return
        self.terminal_page.show_sessions(
            [t.title for t in self.tabs], self.tabs.index(tab) if tab in self.tabs else -1
        )
        commands = tab.view.commands if tab is not None else []
        jobs = job_rows(tab.session) if tab is not None else []
        yours = tab.user_commands if tab is not None else []
        reason = ""
        if tab is None or tab.running:
            reason = copy.DESKTOP_TERMINAL_BUSY_TASK
        elif not tab.can_run_command:
            reason = copy.DESKTOP_TERMINAL_BUSY_COMMAND
        self.terminal_page.show_terminal(commands, jobs, yours, reason=reason)

    def _run_command(self, text: str) -> None:
        tab = self._terminal_target()
        if tab is not None and tab.can_run_command:
            asyncio.ensure_future(self._run_user_command(tab, text))

    async def _run_user_command(self, tab: Tab, text: str) -> None:
        pending = asyncio.ensure_future(tab.run_command(text))
        await asyncio.sleep(0)  # the command is listed as running at once
        self._redraw_terminal()
        entry = await pending
        if entry is not None and self._terminal_target() is tab:
            self.terminal_page.select_yours(entry.command_id)
        self._redraw_terminal()

    def _stop_job(self, job_id: str) -> None:
        tab = self._terminal_target()
        if tab is not None:
            asyncio.ensure_future(self._stop(tab.session, job_id))

    async def _stop(self, session: ChatSession, job_id: str) -> None:
        await stop_job(session, job_id)
        self._redraw_terminal()

    # ------------------------------------------------------------------ files

    def show_files(self) -> None:
        self.stack.setCurrentIndex(FILES)
        self._mark_nav(FILES)
        self.files_page.show_root(self._active)
        asyncio.ensure_future(self._load_log())

    async def _load_log(self) -> None:
        root = self._active
        commits = await asyncio.to_thread(read_log, root)
        if same_folder(root, self._active):
            self.files_page.show_log(commits)

    # ------------------------------------------------------------------ customization

    def show_custom(self) -> None:
        self.stack.setCurrentIndex(CUSTOM)
        self._mark_nav(CUSTOM)
        asyncio.ensure_future(self._load_custom())

    async def _load_custom(self) -> None:
        root = self._active
        data = await asyncio.to_thread(load_customizations, root)
        if same_folder(root, self._active):
            self.custom_page.show_customizations(data)

    # ------------------------------------------------------------------ memory

    def show_memory(self) -> None:
        self.stack.setCurrentIndex(MEMORY)
        self._mark_nav(MEMORY)
        asyncio.ensure_future(self._load_memory())

    async def _load_memory(self) -> None:
        session = self._settings_session()
        state = await asyncio.to_thread(load_memory, self._active, layer_on=session.anatomy.memory)
        self.memory_page.show_memory(state)

    # ------------------------------------------------------------------ settings

    def _settings_session(self) -> ChatSession:
        """The session the settings apply to: the tab in front, else the one kept for the next."""
        if self.current is not None:
            return self.current.session
        return self._ensure_spare()

    def _ensure_spare(self) -> ChatSession:
        """The session kept ready for the next tab: always one of the active project."""
        spare = self._spare
        if spare is not None and same_folder(spare.root, self._active):
            return spare
        fresh = self._build_session(self._active)
        self._spare = fresh
        if spare is not None:
            asyncio.ensure_future(spare.aclose(own_only=True))
        return fresh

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

    @staticmethod
    def _scan_sessions(folder: Path) -> list[SessionSummary]:
        return list_sessions(folder) if folder.is_dir() else []

    # ------------------------------------------------------------------ tabs

    def _new_tab(self) -> Tab:
        session, self._spare = self._ensure_spare(), None
        self._remember(session.root)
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
            diff_pane=ReviewPage(
                self._palette,
                self.accept_change,
                self.accept_all_changes,
                self.reject_change,
                self.refresh_review,
                self.ask_for_review,
                compact=True,
            ),
            on_diff=self.refresh_review,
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
            self._set_active(self.tabs[index].session.root)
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
        for tab, page in zip(self.tabs, self.pages, strict=True):
            busy_here = sum(
                other.running and same_folder(other.session.root, tab.session.root)
                for other in self.tabs
            )
            page.set_warning(copy.DESKTOP_SHARED_FOLDER if tab.running and busy_here > 1 else "")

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
        if (
            current is not None
            and current.blank
            and same_folder(current.session.root, self._active)
        ):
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
    """The sidebar's sessions in groups: pinned, waiting for you, working, idle, then the
    project's saved ones. A row of an open session goes to its tab. A saved one opens as a
    session (never twice). Right click pins or unpins a row."""

    def __init__(
        self,
        on_open: Callable[[Path], None],
        on_focus: Callable[[int], None],
        on_pin: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._on_open, self._on_focus, self._on_pin = on_open, on_focus, on_pin
        self._pins: set[str] = set()
        self.itemClicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def show_groups(self, groups: list[Group], pins: set[str], *, searching: bool) -> None:
        self._pins = pins
        self.clear()
        if searching and not groups:
            self.addItem(header_item(copy.DESKTOP_SIDE_NO_MATCH))
        for group in groups:
            self.addItem(header_item(copy.label_of(copy.DESKTOP_SIDE_GROUPS, group.key)))
            for row in group.rows:
                glyph = _TAB_GLYPH[row.state] if row.state else ""
                text = copy.desktop_session_row(glyph, row.title, row.changed, row.project)
                item = QListWidgetItem(text.strip())
                item.setToolTip(short(row.first.replace("\n", " "), 200) or row.title)
                item.setData(KEY_ROLE, row.key)
                if row.index is not None:
                    item.setData(TAB_ROLE, row.index)
                else:
                    item.setData(PATH_ROLE, row.key)
                self.addItem(item)

    def _menu(self, where: QPoint) -> None:
        item = self.itemAt(where)
        key = item.data(KEY_ROLE) if item is not None else None
        if key is None:
            return
        menu = QMenu(self)
        pinned = str(key) in self._pins
        act = menu.addAction(copy.DESKTOP_UNPIN if pinned else copy.DESKTOP_PIN)
        if menu.exec(self.viewport().mapToGlobal(where)) is act:
            self._on_pin(str(key))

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
    make_session_in: Callable[[httpx.AsyncClient, Path], ChatSession] | None = None,
    remember_projects: bool = True,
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
            build_in = make_session_in
            window = MainWindow(
                first,
                lambda: make_session(http),
                title=title,
                palette=palette,
                make_session_in=(lambda root: build_in(http, root)) if build_in else None,
                projects_file=PROJECTS_FILE if remember_projects else None,
                pins_file=PINS_FILE if remember_projects else None,
            )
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
