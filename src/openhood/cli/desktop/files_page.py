# pyright: basic
"""The files page (Qt): the project's folder tree with a preview, and its git history. Read-only."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.files import Commit, list_dir
from openhood.cli.desktop.widgets import ChipRow, make_label

PATH_ROLE = Qt.ItemDataRole.UserRole
LOADED_ROLE = Qt.ItemDataRole.UserRole + 1
MAX_PREVIEW = 100_000  # characters of a file the preview reads
TREE, LOG = "tree", "log"


class FilesPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._root: Path | None = None
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(8)
        column.addWidget(make_label(copy.DESKTOP_TREE_TITLE, "hero", wrap=False))
        column.addWidget(make_label(copy.DESKTOP_TREE_NOTE, "muted"))
        self.tabs = ChipRow(self._switch)
        self.tabs.set_options(
            [(TREE, copy.DESKTOP_TREE_TAB_TREE), (LOG, copy.DESKTOP_TREE_TAB_LOG)], TREE
        )
        column.addWidget(self.tabs)
        self.pages = QStackedWidget()
        column.addWidget(self.pages, stretch=1)

        row = QWidget()
        side = QHBoxLayout(row)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setFixedWidth(340)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.currentItemChanged.connect(self._preview_current)
        side.addWidget(self.tree)
        right = QVBoxLayout()
        self.name = make_label("", "title", wrap=False)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.preview.setProperty("kind", "code")
        right.addWidget(self.name)
        right.addWidget(self.preview, stretch=1)
        side.addLayout(right, stretch=1)
        self.pages.addWidget(row)

        history = QWidget()
        box = QVBoxLayout(history)
        box.setContentsMargins(0, 0, 0, 0)
        self.log_note = make_label("", "muted")
        self.log = QListWidget()
        self.log.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.log.setTextElideMode(Qt.TextElideMode.ElideRight)
        box.addWidget(self.log_note)
        box.addWidget(self.log, stretch=1)
        self.pages.addWidget(history)

    # ------------------------------------------------------------------ drawing

    def show_root(self, root: Path) -> None:
        """Starts the tree at the project folder (the top level only; the rest opens on demand)."""
        if self._root == root and self.tree.topLevelItemCount():
            return
        self._root = root
        self.tree.clear()
        self.preview.clear()
        self.name.setText("")
        self._fill(self.tree.invisibleRootItem(), root)

    def _fill(self, parent: QTreeWidgetItem, folder: Path) -> None:
        listing = list_dir(folder)
        for entry in listing.entries:
            item = QTreeWidgetItem([f"{g.NAV_FILES} {entry.name}" if entry.is_dir else entry.name])
            item.setData(0, PATH_ROLE, str(entry.path))
            item.setData(0, LOADED_ROLE, not entry.is_dir)
            if entry.is_dir:
                item.addChild(QTreeWidgetItem())  # a placeholder: gives the folder its arrow
            parent.addChild(item)
        if listing.hidden:
            parent.addChild(QTreeWidgetItem([copy.desktop_files_hidden(listing.hidden)]))

    def _expand(self, item: QTreeWidgetItem) -> None:
        if item.data(0, LOADED_ROLE):
            return
        item.takeChildren()
        item.setData(0, LOADED_ROLE, True)
        self._fill(item, Path(str(item.data(0, PATH_ROLE))))

    def _preview_current(self, item: QTreeWidgetItem | None) -> None:
        path = (
            Path(str(item.data(0, PATH_ROLE)))
            if item is not None and item.data(0, PATH_ROLE)
            else None
        )
        if path is None or not path.is_file():
            self.name.setText("")
            self.preview.setPlainText(copy.DESKTOP_TREE_PICK if path is None else "")
            return
        self.name.setText(path.name)
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_PREVIEW)
        except OSError:
            raw = b""
        text = None if b"\0" in raw else raw.decode("utf-8", "replace")
        self.preview.setPlainText(text if text is not None else copy.DESKTOP_TREE_BINARY)

    def show_log(self, commits: list[Commit] | None) -> None:
        self.log.clear()
        for commit in commits or []:
            self.log.addItem(
                QListWidgetItem(
                    copy.desktop_commit(commit.short, commit.subject, commit.author, commit.when)
                )
            )
        note = ""
        if commits is None:
            note = copy.DESKTOP_TREE_NO_GIT
        elif not commits:
            note = copy.DESKTOP_TREE_NO_COMMITS
        self.log_note.setText(note)
        self.log_note.setVisible(bool(note))
        self.log.setVisible(bool(commits))

    def _switch(self, value: str) -> None:
        self.pages.setCurrentIndex(0 if value == TREE else 1)
