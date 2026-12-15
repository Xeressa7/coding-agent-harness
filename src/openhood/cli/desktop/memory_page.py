# pyright: basic
"""The memory page (Qt): the project's notes, a search box, one note rendered. Read-only."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli.desktop.memory import MemoryState, Note, read_note, search
from openhood.cli.desktop.widgets import ChipRow, header_item, make_label
from openhood.tools.base import short

PATH_ROLE = Qt.ItemDataRole.UserRole
ALL = "*"  # the chip that lists every folder; no folder is called this


class MemoryPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._state = MemoryState()
        self._notes: dict[str, Note] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(8)
        column.addWidget(make_label(copy.DESKTOP_MEMORY_TITLE, "hero", wrap=False))
        column.addWidget(make_label(copy.DESKTOP_MEMORY_NOTE, "muted"))
        self.status = make_label("", "muted")
        column.addWidget(self.status)
        self.empty = make_label("", "muted")
        column.addWidget(self.empty)

        self.body = QWidget()
        outer = QVBoxLayout(self.body)
        outer.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(copy.DESKTOP_MEMORY_SEARCH)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        outer.addWidget(self.search)
        self.folders = ChipRow(lambda _value: self._filter())
        outer.addWidget(self.folders)
        self.count = make_label("", "muted", wrap=False)
        outer.addWidget(self.count)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.items = QListWidget()
        self.items.setFixedWidth(320)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.items.currentItemChanged.connect(self._show_current)
        row.addWidget(self.items)
        right = QVBoxLayout()
        self.title = make_label("", "title", wrap=False)
        self.path = make_label("", "muted", wrap=False)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)  # a link in a note goes nowhere: it is only text here
        self.text.setOpenExternalLinks(False)
        right.addWidget(self.title)
        right.addWidget(self.path)
        right.addWidget(self.text, stretch=1)
        row.addLayout(right, stretch=1)
        outer.addLayout(row, stretch=1)
        column.addWidget(self.body, stretch=1)

    # ------------------------------------------------------------------ drawing

    def show_memory(self, state: MemoryState) -> None:
        self._state = state
        self._notes = {n.rel: n for n in state.notes}
        self.status.setText(self._status_text(state))
        shown = state.memory_dir is not None and bool(state.notes)
        self.body.setVisible(shown)
        self.empty.setVisible(not shown)
        if state.memory_dir is None:
            self.empty.setText(copy.DESKTOP_MEMORY_NONE)
        elif not state.notes:
            self.empty.setText(copy.DESKTOP_MEMORY_EMPTY)
        if shown:
            self.folders.set_options(self._folder_options(state))
            self._filter()

    @staticmethod
    def _folder_options(state: MemoryState) -> list[tuple[str, str]]:
        """ "all" and then each folder that has notes. With one folder there is nothing to pick."""
        names = sorted({n.folder for n in state.notes})
        if len(names) < 2:
            return []
        labels = [
            (n, copy.label_of(copy.DESKTOP_MEMORY_FOLDERS, n) if n else copy.DESKTOP_MEMORY_TOP)
            for n in names
        ]
        return [(ALL, copy.DESKTOP_MEMORY_ALL), *labels]

    @staticmethod
    def _status_text(state: MemoryState) -> str:
        parts = [copy.DESKTOP_MEMORY_LAYER_ON if state.layer_on else copy.DESKTOP_MEMORY_LAYER_OFF]
        if state.layer_on and not state.ctx_found:
            parts.append(copy.DESKTOP_MEMORY_NO_CTX)
        if state.layer_on and not state.configured:
            parts.append(copy.DESKTOP_MEMORY_NO_CONFIG)
        return " · ".join(parts)

    def _filter(self) -> None:
        chosen = self.current_rel()
        found = search(self._state.notes, self.search.text())
        if self.folders.value not in ("", ALL) and self.folders.chips:
            found = [n for n in found if n.folder == self.folders.value]
        self.items.blockSignals(True)
        self.items.clear()
        folder = None
        for note in found:
            if note.folder != folder:
                folder = note.folder
                title = (
                    copy.label_of(copy.DESKTOP_MEMORY_FOLDERS, folder)
                    if folder
                    else copy.DESKTOP_MEMORY_TOP
                )
                self.items.addItem(header_item(title))
            item = QListWidgetItem(short(note.title, 60))
            item.setToolTip(note.summary or note.rel)
            item.setData(PATH_ROLE, note.rel)
            self.items.addItem(item)
        self.items.blockSignals(False)
        total = len(self._state.notes)
        self.count.setText(
            copy.desktop_memory_count(len(found), total, self._state.truncated)
            if found
            else copy.DESKTOP_MEMORY_NO_MATCH
        )
        self._select(chosen)

    def current_rel(self) -> str | None:
        item = self.items.currentItem()
        data = item.data(PATH_ROLE) if item is not None else None
        return str(data) if data else None

    def _select(self, rel: str | None) -> None:
        first = None
        for index in range(self.items.count()):
            data = self.items.item(index).data(PATH_ROLE)
            if data and first is None:
                first = index
            if data and data == rel:
                self.items.setCurrentRow(index)
                self._show_current()
                return
        if first is not None:
            self.items.setCurrentRow(first)
        self._show_current()

    def _show_current(self) -> None:
        note = self._notes.get(self.current_rel() or "")
        if note is None:
            self.title.setText("")
            self.path.setText("")
            self.text.setPlainText(copy.DESKTOP_MEMORY_PICK)
            return
        self.title.setText(short(note.title, 100))
        self.path.setText(note.rel)
        self.text.setMarkdown(read_note(note))
