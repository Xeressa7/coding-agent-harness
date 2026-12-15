# pyright: basic
"""The terminal page (Qt): the commands the agent ran, its background jobs, and the commands the
user types here.

The agent's commands are read-only (what the agent runs is decided under the permission rules).
The user's own commands go through the input line and run apart from the agent
(`usershell.py`). The only other action is stopping a background job."""

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.desktop.terminal import JobRow
from openhood.cli.desktop.usershell import UserCommand
from openhood.cli.desktop.viewmodel import CommandRun
from openhood.cli.desktop.widgets import header_item, make_button, make_label
from openhood.tools.base import short

KEY_ROLE = Qt.ItemDataRole.UserRole


class TerminalPage(QWidget):
    def __init__(
        self,
        on_stop: Callable[[str], None],
        on_pick: Callable[[int], None],
        on_run: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._on_stop, self._on_pick, self._on_run = on_stop, on_pick, on_run
        self._yours: dict[str, UserCommand] = {}
        self._sessions: list[str] = []
        self._chosen = -1
        self._commands: dict[str, CommandRun] = {}
        self._jobs: dict[str, JobRow] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(8)
        column.addWidget(make_label(copy.DESKTOP_TERMINAL_TITLE, "hero", wrap=False))
        column.addWidget(make_label(copy.DESKTOP_TERMINAL_NOTE, "muted"))
        self.session_row = QHBoxLayout()
        self.session_row.setSpacing(6)
        column.addLayout(self.session_row)
        self.empty = make_label(copy.DESKTOP_TERMINAL_NONE, "muted")
        column.addWidget(self.empty)

        self.body = QWidget()
        row = QHBoxLayout(self.body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.items = QListWidget()
        self.items.setFixedWidth(300)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.items.currentItemChanged.connect(self._show_current)
        row.addWidget(self.items)
        right = QVBoxLayout()
        self.title = make_label("", "title", wrap=False)
        self.state = make_label("", "muted", wrap=False)
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.output.setProperty("kind", "code")
        self.stop = make_button(copy.DESKTOP_TERMINAL_STOP, "danger", self._stop)
        right.addWidget(self.title)
        right.addWidget(self.state)
        right.addWidget(self.output, stretch=1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.stop)
        buttons.addStretch(1)
        right.addLayout(buttons)
        row.addLayout(right, stretch=1)
        column.addWidget(self.body, stretch=1)

        typing = QHBoxLayout()
        self.line = QLineEdit()
        self.line.setPlaceholderText(copy.DESKTOP_TERMINAL_INPUT)
        self.line.setProperty("kind", "code")
        self.line.returnPressed.connect(self._submit)
        self.run = make_button(copy.DESKTOP_TERMINAL_RUN, "primary", self._submit)
        typing.addWidget(self.line, stretch=1)
        typing.addWidget(self.run)
        column.addLayout(typing)
        self.hint = make_label("", "muted", wrap=False)
        column.addWidget(self.hint)

    # ------------------------------------------------------------------ drawing

    def show_sessions(self, titles: list[str], chosen: int) -> None:
        """One chip per open session; the chosen one is the session whose terminal is drawn.
        Rebuilt only when the sessions or the choice change (the page redraws every second)."""
        if titles == self._sessions and chosen == self._chosen:
            return
        self._sessions, self._chosen = list(titles), chosen
        while self.session_row.count():
            item = self.session_row.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if len(titles) > 1:  # with one session there is nothing to switch
            for index, title in enumerate(titles):
                chip = make_button(short(title, 28), "chip")
                chip.setCheckable(True)
                chip.setChecked(index == chosen)
                chip.clicked.connect(lambda _=False, index=index: self._on_pick(index))
                self.session_row.addWidget(chip)
            self.session_row.addStretch(1)

    def show_terminal(
        self,
        commands: list[CommandRun],
        jobs: list[JobRow],
        yours: list[UserCommand],
        *,
        reason: str = "",
    ) -> None:
        """`reason`: why nothing can be typed right now (a task runs); empty when typing is open."""
        chosen = self.current_key()
        self._yours = {c.command_id: c for c in yours}
        typing = not reason
        self.line.setEnabled(typing)
        self.run.setEnabled(typing)
        self.hint.setText(reason)
        self.hint.setVisible(bool(reason))
        self._commands = {c.call_id: c for c in commands}
        self._jobs = {j.job_id: j for j in jobs}
        self.items.blockSignals(True)
        self.items.clear()
        if yours:
            self._header(copy.DESKTOP_TERMINAL_YOURS)
        for mine in reversed(yours):
            glyph = g.RUNNING if mine.running else g.FAIL if mine.failed else g.OK
            self._add(f"{glyph} {short(mine.command, 40)}", f"usr:{mine.command_id}")
        if commands:
            self._header(copy.DESKTOP_TERMINAL_COMMANDS)
        for run in reversed(commands):  # the newest on top
            glyph = g.RUNNING if run.running else g.FAIL if run.failed else g.OK
            self._add(f"{glyph} {short(run.command, 40)}", f"cmd:{run.call_id}")
        if jobs:
            self._header(copy.DESKTOP_TERMINAL_JOBS)
        for job in jobs:
            glyph = g.RUNNING if job.running else g.OK if not job.exit_code else g.FAIL
            self._add(f"{glyph} {job.job_id} · {short(job.command, 34)}", f"job:{job.job_id}")
        self.items.blockSignals(False)
        shown = bool(commands or jobs or yours)
        self.body.setVisible(shown)
        self.empty.setVisible(not shown)
        if shown:
            self._select(chosen)

    def _header(self, text: str) -> None:
        self.items.addItem(header_item(text))

    def _add(self, text: str, key: str) -> None:
        item = QListWidgetItem(text)
        item.setData(KEY_ROLE, key)
        self.items.addItem(item)

    def current_key(self) -> str | None:
        item = self.items.currentItem()
        data = item.data(KEY_ROLE) if item is not None else None
        return str(data) if data else None

    def _select(self, key: str | None) -> None:
        first = None
        for index in range(self.items.count()):
            data = self.items.item(index).data(KEY_ROLE)
            if data and first is None:
                first = index
            if data and data == key:
                self.items.setCurrentRow(index)
                self._show_current()
                return
        if first is not None:
            self.items.setCurrentRow(first)
        self._show_current()

    def _show_current(self) -> None:
        key = self.current_key() or ""
        kind, _, ident = key.partition(":")
        self.stop.setVisible(False)
        if kind == "usr" and ident in self._yours:
            mine = self._yours[ident]
            if mine.running:
                state = copy.DESKTOP_TERMINAL_STATE["running"]
            elif mine.timed_out:
                state = copy.DESKTOP_TERMINAL_TIMEOUT
            else:
                state = copy.desktop_job_state(False, mine.exit_code)
            self._text(mine.command, state, mine.output)
        elif kind == "cmd" and ident in self._commands:
            run = self._commands[ident]
            state = copy.DESKTOP_TERMINAL_STATE["running"] if run.running else run.outcome
            self._text(run.command, state, run.output)
        elif kind == "job" and ident in self._jobs:
            job = self._jobs[ident]
            self._text(job.command, copy.desktop_job_state(job.running, job.exit_code), job.output)
            self.stop.setVisible(job.running)
        else:
            self._text("", copy.DESKTOP_TERMINAL_PICK, "")

    def _text(self, title: str, state: str, output: str) -> None:
        self.title.setText(short(title, 120))
        self.state.setText(state)
        shown = output or copy.DESKTOP_TERMINAL_NO_OUTPUT
        if self.output.toPlainText() != shown:
            bar = self.output.verticalScrollBar()
            at_end = bar.value() >= bar.maximum() - 2
            self.output.setPlainText(shown)
            if at_end:
                bar.setValue(bar.maximum())

    # ------------------------------------------------------------------ buttons

    def _submit(self) -> None:
        text = self.line.text().strip()
        if text and self.line.isEnabled():
            self.line.clear()
            self._on_run(text)

    def select_yours(self, command_id: str) -> None:
        self._select(f"usr:{command_id}")

    def _stop(self) -> None:
        key = self.current_key() or ""
        job = self._jobs.get(key.partition(":")[2])
        if job is None or not job.running:
            return
        box = QMessageBox(self)
        box.setWindowTitle(copy.DESKTOP_TERMINAL_STOP_TITLE)
        box.setText(copy.desktop_terminal_stop_text(job.command))
        yes = box.addButton(copy.DESKTOP_TERMINAL_STOP_YES, QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(copy.DESKTOP_CLOSE_NO, QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is yes:
            self._on_stop(job.job_id)
