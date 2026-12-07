# pyright: basic
"""The only place that touches PySide6/qasync: the native chat window and its startup.

Nothing outside `run_native()`/`create_window()` imports PySide6, and both import lazily inside
the function body, so this module can be imported without PySide6 (`tests/test_imports.py` asks
that of every module; `create_window`/`run_native` themselves are called only after
`available()` in `cli/native.py` has checked). The `basic` mode at the top is deliberate: with
PySide6/qasync missing, the Qt types here are unknown to pyright anyway (`reportMissingImports`),
and the cascading "Unknown type" warnings strict mode would give are not real errors. The pure
functions (`cli/native.py`) stay in strict mode.

The event contract is the same as `HarnessApp.consume()` in `cli/tui/`: the same events
(`core/events.py`), the same permission/question flow. The only real modal window is the
permission dialog; `QuestionAsked` lands in the chat as a message like in the TUI, and the answer
is the next submit (no separate window).
"""

import asyncio
from collections.abc import Callable
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from openhood.cli import copy, glyphs
from openhood.cli.commands import ChatSession
from openhood.cli.inspector import seconds, visible_items
from openhood.cli.native import Block, render_blocks
from openhood.cli.render import live_outcome, plan_lines
from openhood.cli.tool_rows import call_target
from openhood.cli.tui import permission_text
from openhood.core.events import (
    CodeBlocksSaved,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ToolCall
from openhood.tools.ask_user import pick_answer

_ICON_PATH = Path(__file__).parent / "native_assets" / "icon.ico"


def create_window(session: ChatSession, *, title: str = "Openhood") -> Any:
    """Builds and returns the `NativeWindow`; PySide6 is imported only here."""
    from PySide6.QtGui import QCloseEvent, QIcon
    from PySide6.QtWidgets import (
        QDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QPushButton,
        QTextBrowser,
        QVBoxLayout,
        QWidget,
    )

    class PermissionDialog(QDialog):
        """Shows a permission request: the same three choices as the TUI permission block."""

        def __init__(self, call: ToolCall, summary: str, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setWindowTitle(copy.NATIVE_PERMISSION_TITLE)
            self.choice: str = "deny"  # closing the window (Esc/X) is the safe side

            layout = QVBoxLayout(self)
            layout.addWidget(QLabel(copy.permission_title(call.name, summary)))

            args = QTextBrowser()
            args.setPlainText(permission_text(call.arguments))
            args.setMaximumHeight(160)
            layout.addWidget(args)

            buttons = QHBoxLayout()
            allow = QPushButton(copy.PERM_ALLOW)
            always = QPushButton(copy.PERM_ALWAYS)
            deny = QPushButton(copy.PERM_DENY)
            allow.setDefault(True)
            deny.clicked.connect(lambda: self._choose("deny"))
            always.clicked.connect(lambda: self._choose("always"))
            allow.clicked.connect(lambda: self._choose("allow"))
            for button in (allow, always, deny):
                buttons.addWidget(button)
            layout.addLayout(buttons)
            allow.setFocus()

        def _choose(self, choice: str) -> None:
            self.choice = choice
            self.accept()

    class NativeWindow(QMainWindow):
        """Chat window: consumes `ChatSession.agent.run()` directly."""

        def __init__(self, session: ChatSession, *, title: str = "Openhood") -> None:
            super().__init__()
            self.session = session
            self.setWindowTitle(title)
            self.setWindowIcon(QIcon(str(_ICON_PATH)))
            self.resize(760, 640)

            self._blocks: list[Block] = []
            self._current_reply: Block | None = None
            self._current_thought: Block | None = None
            self._pending_answer: asyncio.Future[str | None] | None = None
            self._pending_options: tuple[str, ...] = ()
            self._current_task: asyncio.Task[None] | None = None
            self._task_number = 0

            central = QWidget()
            layout = QVBoxLayout(central)
            self.status = QLabel(copy.native_status_idle(session.label))
            layout.addWidget(self.status)

            self.chat = QTextBrowser()
            self.chat.setOpenExternalLinks(False)
            layout.addWidget(self.chat, stretch=1)

            composer = QHBoxLayout()
            self.input = QLineEdit()
            self.input.setPlaceholderText(copy.NATIVE_PLACEHOLDER)
            self.input.returnPressed.connect(self._on_submit)
            self.send_button = QPushButton(copy.NATIVE_SEND)
            self.send_button.clicked.connect(self._on_submit)
            self.stop_button = QPushButton(copy.NATIVE_STOP)
            self.stop_button.setEnabled(False)
            self.stop_button.clicked.connect(self._on_stop)
            composer.addWidget(self.input, stretch=1)
            composer.addWidget(self.send_button)
            composer.addWidget(self.stop_button)
            layout.addLayout(composer)

            self.setCentralWidget(central)
            self.input.setFocus()

        # -------------------------------------------------------------- log

        def _add(self, kind: str, text: str = "") -> Block:
            block = Block(kind, text)
            self._blocks.append(block)
            self._redraw()
            return block

        def _append(self, block: Block, text: str) -> None:
            block.text += text
            self._redraw()

        def _redraw(self) -> None:
            self.chat.setHtml(render_blocks(self._blocks))
            bar = self.chat.verticalScrollBar()
            bar.setValue(bar.maximum())

        # -------------------------------------------------------------- submit

        def _on_submit(self) -> None:
            asyncio.ensure_future(self._submit())

        async def _submit(self) -> None:
            text = self.input.text().strip()
            if self._pending_answer is not None:
                self.input.clear()
                future = self._pending_answer
                self._pending_answer = None
                answer = pick_answer(text, self._pending_options)
                self._add("user", answer if answer is not None else copy.NATIVE_NO_ANSWER)
                future.set_result(answer)
                return
            if not text or self._current_task is not None:
                return
            self.input.clear()
            self._current_task = asyncio.ensure_future(self.run_turn(text))

        def _on_stop(self) -> None:
            if self._current_task is not None:
                self._current_task.cancel()

        def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt naming)
            if self._current_task is not None:
                self._current_task.cancel()
            super().closeEvent(event)

        # -------------------------------------------------------------- task

        async def run_turn(self, task: str) -> None:
            self._task_number += 1
            self.send_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            try:
                await self.consume(task)
            finally:
                self._current_task = None
                self.send_button.setEnabled(True)
                self.stop_button.setEnabled(False)
                self.input.setFocus()

        async def consume(self, task: str) -> None:
            events_seen: list[Event] = []
            try:
                async with aclosing(self.session.agent.run(task)) as stream:
                    send: bool | str | None = None
                    while True:
                        try:
                            event = await stream.asend(send)
                        except StopAsyncIteration:
                            break
                        send = None
                        self.session.log.write(event)
                        events_seen.append(event)
                        match event:
                            case TaskStarted():
                                self._add("turn", copy.native_task_heading(self._task_number))
                            case ModelStarted():
                                self._current_reply = None
                                self._current_thought = None
                                self.status.setText(copy.ACTIVITY_THINKING)
                            case ModelTextDelta(text=text):
                                if self._current_reply is None:
                                    self._current_reply = self._add("agent")
                                self.status.setText(copy.ACTIVITY_WRITING)
                                self._append(self._current_reply, text)
                            case ModelReasoningDelta(text=text):
                                if self._current_thought is None:
                                    self._current_thought = self._add("thought")
                                self.status.setText(copy.ACTIVITY_THINKING)
                                self._append(self._current_thought, text)
                            case ModelReplied(text=text, reasoning=reasoning):
                                if self._current_thought is None and reasoning:
                                    self._add("thought", reasoning)
                                self._current_thought = None
                                if self._current_reply is None and text:
                                    self._add("agent", text)
                                self._current_reply = None
                            case PermissionRequested(call=call, summary=summary):
                                self.status.setText(copy.ACTIVITY_WAITING_PERMISSION)
                                choice = await self._ask_permission(call, summary)
                                if choice == "always":
                                    self.session.agent.permissions.grant(call.name)
                                send = choice != "deny"
                            case QuestionAsked(question=question, options=options):
                                body = question
                                if options:
                                    body += "\n" + "\n".join(
                                        f"{i}. {o}" for i, o in enumerate(options, 1)
                                    )
                                self._add("question", body)
                                self.status.setText(copy.ACTIVITY_WAITING_ANSWER)
                                future: asyncio.Future[str | None] = (
                                    asyncio.get_event_loop().create_future()
                                )
                                self._pending_answer = future
                                self._pending_options = options
                                self.send_button.setEnabled(True)
                                try:
                                    send = await future
                                finally:
                                    self._pending_answer = None
                                    self._pending_options = ()
                            case ToolStarted(call=call):
                                running = copy.activity_tool(call_target(call))
                                self.status.setText(running)
                                self._add("note", f"{glyphs.RUNNING} {running}")
                            case (
                                ToolFinished(duration_seconds=duration, details=details) as finished
                            ):
                                self._add(
                                    "note-error" if finished.result.is_error else "note",
                                    f"{live_outcome(finished)} · {seconds(duration)}",
                                )
                                if (
                                    finished.call.name == "update_plan"
                                    and not finished.result.is_error
                                ):
                                    self._add(
                                        "note",
                                        copy.SECTION_PLAN + "\n" + "\n".join(plan_lines(details)),
                                    )
                            case CodeBlocksSaved(saved=saved, rejected=rejected, unnamed=unnamed):
                                blocks = copy.code_blocks_text(saved, rejected, unnamed)
                                self._add("note", f"{glyphs.OK} {blocks}")
                            case HarnessIntervened(layer=layer, summary=summary):
                                line = copy.native_intervention(layer, summary)
                                self._add("note", f"{glyphs.INTERVENTION} {line}")
                            case TaskFinished(reason=reason, error=error):
                                self._add(
                                    "note",
                                    "\n".join(
                                        f"{label}: {value}"
                                        for label, value in visible_items(events_seen)
                                    ),
                                )
                                outcome = copy.native_finished_status(reason, error)
                                if reason == "error":
                                    self._add("note-error", outcome)
                                self.status.setText(outcome)
                            case _:
                                pass
            except asyncio.CancelledError:
                self._write_cancelled(task, events_seen)
                self.status.setText(copy.STOPPED)
            except Exception as exc:  # noqa: BLE001 - the window must not crash; show the error
                message = copy.error_text(exc)
                self._add("note-error", message)
                self.status.setText(message)

        def _write_cancelled(self, task: str, events_seen: list[Event]) -> None:
            if not any(isinstance(e, TaskStarted) for e in events_seen):
                self.session.log.write(TaskStarted(task=task, timestamp=datetime.now(UTC)))
            if not any(isinstance(e, TaskFinished) for e in events_seen):
                steps = max(
                    (e.step for e in events_seen if isinstance(e, ModelStarted)),
                    default=0,
                )
                self.session.log.write(
                    TaskFinished(reason="cancelled", steps=steps, timestamp=datetime.now(UTC))
                )

        async def _ask_permission(self, call: ToolCall, summary: str) -> str:
            dialog = PermissionDialog(call, summary, self)
            dialog.exec()
            return dialog.choice

    return NativeWindow(session, title=title)


def run_native(
    make_session: Callable[[httpx.AsyncClient], ChatSession],
    *,
    title: str = "Openhood",
    initial_task: str | None = None,
) -> Path:
    """Opens the native window; returns the session log path when it closes.

    `cli/native.py:run_native()` forwards here; `available()` has already checked.
    """
    import sys

    import qasync
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    app: QApplication = QApplication.instance() or QApplication(sys.argv)  # pyright: ignore[reportAssignmentType] - instance() returns the QCoreApplication base class
    app.setWindowIcon(
        QIcon(str(_ICON_PATH))
    )  # taskbar + child windows such as the permission dialog
    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    async def run() -> Path:
        async with httpx.AsyncClient(timeout=120) as http:
            session = make_session(http)
            window = create_window(session, title=title)
            window.show()
            if initial_task is not None:
                asyncio.ensure_future(window.run_turn(initial_task))
            closed: asyncio.Future[None] = asyncio.get_event_loop().create_future()

            def on_last_window_closed() -> None:
                if not closed.done():
                    closed.set_result(None)

            app.lastWindowClosed.connect(on_last_window_closed)
            await closed
            return session.log.path

    with loop:
        return loop.run_until_complete(run())
