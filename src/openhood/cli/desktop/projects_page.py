# pyright: basic
"""The Projects page (Qt): the folders the app has worked in, and the way to open or add one."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.projects import ProjectRow
from openhood.cli.desktop.tasks import when_text
from openhood.cli.desktop.widgets import Card, make_badge, make_button, make_label


class ProjectsPage(QWidget):
    """One card per project. Opening makes it the project new tasks start in. Removing only drops
    it from the list: the folder is never touched, and a project that is in use cannot be
    removed."""

    def __init__(
        self,
        on_open: Callable[[Path], None],
        on_add: Callable[[Path], None],
        on_remove: Callable[[Path], None],
    ) -> None:
        super().__init__()
        self._on_open, self._on_add, self._on_remove = on_open, on_add, on_remove
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(make_label(copy.DESKTOP_PROJECTS_TITLE, "hero", wrap=False), stretch=1)
        self.add = make_button(copy.DESKTOP_PROJECT_ADD, "primary", self._pick)
        head.addWidget(self.add)
        column.addLayout(head)
        column.addWidget(make_label(copy.DESKTOP_PROJECTS_NOTE, "muted"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self.rows = QVBoxLayout(holder)
        self.rows.setContentsMargins(0, 0, 8, 0)
        self.rows.setSpacing(10)
        self.rows.addStretch(1)
        scroll.setWidget(holder)
        column.addWidget(scroll, stretch=1)
        self.cards: list[Card] = []

    def _pick(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, copy.DESKTOP_PROJECT_PICK)
        if folder:
            self._on_add(Path(folder))

    def show_projects(self, rows: list[ProjectRow]) -> None:
        for card in self.cards:
            card.setParent(None)  # gone from the page now, not at the next event loop turn
            card.deleteLater()
        self.cards.clear()
        for row in rows:
            card = self._card(row)
            self.rows.insertWidget(self.rows.count() - 1, card)
            self.cards.append(card)

    def _card(self, row: ProjectRow) -> Card:
        project = row.project
        card = Card()
        top = QHBoxLayout()
        top.addWidget(make_label(project.name, "title", wrap=False), stretch=1)
        if row.active:
            top.addWidget(make_badge(copy.DESKTOP_PROJECT_ACTIVE, "ok"))
        if not project.exists:
            top.addWidget(make_badge(copy.DESKTOP_PROJECT_MISSING, "warn"))
        card.box.addLayout(top)
        path = make_label(str(project.path), "muted")
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.box.addWidget(path)
        if row.git is not None:
            line = f"{g.BRANCH} {copy.desktop_git_line(row.git.branch, len(row.git.changed))}"
            card.box.addWidget(make_label(line))
        card.box.addWidget(
            make_label(
                copy.desktop_project_meta(row.open_sessions, when_text(project.opened)), "muted"
            )
        )
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        remove = make_button(
            copy.DESKTOP_PROJECT_REMOVE, "", lambda _=False, p=project.path: self._on_remove(p)
        )
        in_use = row.active or row.open_sessions > 0
        remove.setEnabled(not in_use)
        remove.setToolTip(
            copy.DESKTOP_PROJECT_REMOVE_BUSY if in_use else copy.DESKTOP_PROJECT_REMOVE_TIP
        )
        buttons.addWidget(remove)
        if project.exists and not row.active:
            buttons.addWidget(
                make_button(
                    copy.DESKTOP_PROJECT_OPEN,
                    "primary",
                    lambda _=False, p=project.path: self._on_open(p),
                )
            )
        card.box.addLayout(buttons)
        return card
