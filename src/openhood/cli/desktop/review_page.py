# pyright: basic
"""The review page (Qt): the files the agent changed, the chosen diff, accept and reject."""

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.overview import GitInfo
from openhood.cli.desktop.review import MAX_ROWS, Review, analyse, stat_of
from openhood.cli.desktop.tasks import when_text
from openhood.cli.desktop.widgets import DiffView, EmptyState, make_button, make_label
from openhood.cli.themes import Palette

PATH_ROLE = Qt.ItemDataRole.UserRole
COMPACT_LIST = 200  # width of the file list beside the chat
HISTORY_ROWS, HISTORY_ROW_HEIGHT = 4, 30  # recent decisions listed, and a row's height


class ReviewPage(QWidget):
    """Shows one tab's `Review`. It decides nothing itself: buttons call back into the window."""

    def __init__(
        self,
        palette: Palette,
        on_accept: Callable[[str], None],
        on_accept_all: Callable[[], None],
        on_reject: Callable[[str], None],
        on_refresh: Callable[[], None],
        on_ask: Callable[[], None],
        *,
        compact: bool = False,
    ) -> None:
        """`compact`: the copy that sits beside the chat in the workspace: only the files, the diff
        and the buttons (no repo line, no empty-state card, no list of earlier decisions)."""
        super().__init__()
        self._compact = compact
        self._on_accept, self._on_reject = on_accept, on_reject
        self._review: Review | None = None
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(make_label(copy.DESKTOP_REVIEW_TITLE, "hero", wrap=False))
        self.count = make_label("", "muted", wrap=False)
        head.addWidget(self.count, stretch=1)
        self.accept_all = make_button(copy.DESKTOP_ACCEPT_ALL, "", on_accept_all)
        head.addWidget(self.accept_all)
        column.addLayout(head)
        self.repo = make_label("", "muted", wrap=False)
        column.addWidget(self.repo)
        self.message = make_label("", "muted")
        column.addWidget(self.message)
        self.empty = EmptyState(
            copy.DESKTOP_REVIEW_NONE,
            copy.DESKTOP_REVIEW_EMPTY_TEXT,
            copy.DESKTOP_REVIEW_ASK,
            on_ask,
            also=(copy.DESKTOP_REVIEW_REFRESH, on_refresh),
        )
        column.addWidget(self.empty)

        self.body = QWidget()
        row = QHBoxLayout(self.body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.files = QListWidget()
        self.files.setFixedWidth(COMPACT_LIST if compact else 280)
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.files.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.files.currentItemChanged.connect(self._show_current)
        row.addWidget(self.files)

        right = QVBoxLayout()
        self.title = make_label("", "title", wrap=False)
        self.note = make_label("", "muted")
        self.diff = DiffView(palette)
        buttons = QHBoxLayout()
        self.accept = make_button(copy.DESKTOP_ACCEPT, "primary", self._accept)
        self.reject = make_button(copy.DESKTOP_REJECT, "danger", self._reject)
        buttons.addWidget(self.accept)
        buttons.addWidget(self.reject)
        buttons.addStretch(1)
        right.addWidget(self.title)
        right.addWidget(self.note)
        right.addWidget(self.diff, stretch=1)
        right.addLayout(buttons)
        row.addLayout(right, stretch=1)
        column.addWidget(self.body, stretch=1)
        column.setAlignment(self.empty, Qt.AlignmentFlag.AlignTop)
        self.history_title = make_label(copy.DESKTOP_REVIEW_HISTORY, "section", wrap=False)
        column.addWidget(self.history_title)
        self.history = QListWidget()
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.history.setFixedHeight(HISTORY_ROWS * HISTORY_ROW_HEIGHT + 8)
        column.addWidget(self.history)
        self.history.setVisible(False)  # nothing decided yet
        self.history_title.setVisible(False)
        column.addStretch(0)  # keeps the empty state at its own height when the list is hidden

    # ------------------------------------------------------------------ drawing

    def show_review(self, review: Review, *, busy: bool) -> None:
        """`busy`: a task is running in this tab, so no list is shown and nothing can be decided."""
        self._review = review
        chosen = self.current_path()
        self.files.blockSignals(True)
        self.files.clear()
        if not busy:
            for change in review.items:
                added, removed = stat_of(change)
                status = copy.label_of(copy.DESKTOP_CHANGE_STATUS, change.status)
                item = QListWidgetItem(f"{change.path}\n{status} · +{added} −{removed}")
                item.setData(PATH_ROLE, change.path)
                self.files.addItem(item)
        self.files.blockSignals(False)

        shown = not busy and bool(review.items)
        self.body.setVisible(shown)
        self.accept_all.setVisible(shown)
        if shown:
            stats = [stat_of(c) for c in review.items]
            self.count.setText(
                copy.desktop_review_stat(
                    len(review.items), sum(a for a, _ in stats), sum(r for _, r in stats)
                )
            )
        else:
            self.count.setText("")
        text = copy.DESKTOP_REVIEW_RUNNING if busy else review.message
        if self._compact and not text:
            text = copy.DESKTOP_REVIEW_NONE
        self.message.setVisible(not shown and bool(text))
        self.message.setText(text)
        # nothing to review: what to do next (the beside-the-chat copy just says so)
        self.empty.setVisible(not shown and not text)
        self._show_history(review)
        if shown:
            self._select(chosen)

    def show_repo(self, git: GitInfo | None) -> None:
        """The branch and how many files git sees changed (what the agent did and what the user
        did by hand). Empty when the folder is no git repository."""
        if git is None:
            self.repo.setText("")
        else:
            self.repo.setText(f"{g.BRANCH} {copy.desktop_git_line(git.branch, len(git.changed))}")
        self.repo.setVisible(git is not None and not self._compact)

    def _show_history(self, review: Review) -> None:
        self.history.clear()
        for decision in review.history[:HISTORY_ROWS]:
            glyph = g.OK if decision.verdict == "accepted" else g.OFF
            line = copy.desktop_decision(decision.path, decision.verdict, when_text(decision.when))
            self.history.addItem(QListWidgetItem(f"{glyph} {line}"))
        shown = bool(review.history) and not self._compact
        self.history.setVisible(shown)
        self.history_title.setVisible(shown)

    def current_path(self) -> str | None:
        item = self.files.currentItem()
        return str(item.data(PATH_ROLE)) if item is not None else None

    def _select(self, path: str | None) -> None:
        for index in range(self.files.count()):
            if self.files.item(index).data(PATH_ROLE) == path:
                self.files.setCurrentRow(index)
                return
        self.files.setCurrentRow(0)

    def _show_current(self) -> None:
        path = self.current_path()
        change = self._review.get(path) if self._review is not None and path else None
        self.accept.setEnabled(change is not None)
        self.reject.setEnabled(change is not None and change.revertable)
        if change is None:
            self.title.setText("")
            self.note.setText(copy.DESKTOP_REVIEW_PICK)
            self.diff.clear()
            return
        self.title.setText(change.path)
        analysis = analyse(change)
        note = copy.label_of(copy.DESKTOP_CHANGE_NOTES, change.note) if change.note else ""
        if not change.revertable:
            note = copy.label_of(copy.DESKTOP_CHANGE_NOTES, "nested")
        elif analysis.too_long:
            note = copy.label_of(copy.DESKTOP_CHANGE_NOTES, "long")
        elif analysis.cut:
            note = copy.desktop_diff_cut(MAX_ROWS, analysis.cut)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.diff.show_rows(analysis.rows)

    # ------------------------------------------------------------------ buttons

    def _accept(self) -> None:
        if (path := self.current_path()) is not None:
            self._on_accept(path)

    def _reject(self) -> None:
        path = self.current_path()
        if path is not None and self._confirm(path):
            self._on_reject(path)

    def _confirm(self, path: str) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle(copy.DESKTOP_REJECT_TITLE)
        box.setText(copy.desktop_reject_text(path))
        yes = box.addButton(copy.DESKTOP_REJECT_YES, QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(copy.DESKTOP_CLOSE_NO, QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is yes
