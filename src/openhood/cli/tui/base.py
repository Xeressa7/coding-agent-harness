"""Shared state of the chat screen: session, turn flags, window title, toasts."""

import asyncio
import os
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from textual.app import App
from textual.notifications import SeverityLevel
from textual.timer import Timer
from textual.widgets import Static
from textual.worker import Worker, WorkerCancelled

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.clipboard import copy_text
from openhood.cli.commands import (
    ChatSession,
    CommandReply,
)
from openhood.cli.live import Incoming, LiveServer
from openhood.cli.safe_text import safe_display
from openhood.cli.summary import WorkSummary
from openhood.cli.themes import available, textual_theme
from openhood.cli.tui.terminal import alert_sequence

if TYPE_CHECKING:
    from openhood.cli.tui.permission import PermissionBlock
from openhood.cli.tui.widgets import (
    ChatMessage,
    LoneRow,
    ThoughtBlock,
    ToolGroup,
    ToolLine,
    ToolRow,
)
from openhood.core.agent import Agent
from openhood.core.events import (
    Event,
)
from openhood.core.session_log import SessionLogger
from openhood.llm.base import ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.messages import ImageAttachment


@dataclass
class PendingInput:
    """Queued input: a message typed during a task, or a command that runs after it.

    steered: sent to the agent as a mid-task steer; it joins the chat when the agent takes it
    (Steered), or becomes the next task if the task ends first. note: attachment list of the card.
    attached: attachments with their labels; put back into the editor when pulled back.
    """

    text: str
    images: tuple[ImageAttachment, ...] = ()
    steered: bool = False
    note: str = ""
    attached: tuple[tuple[str, ImageAttachment], ...] = ()


NARROW_WIDTH = 100  # below this width the side panel hides so the chat stays readable


class AppBase(App[None]):
    """State and small helpers every part of the screen uses."""

    QUIT_WINDOW_SECONDS = 2.0  # two Ctrl+C presses within this window quit (when idle)

    if TYPE_CHECKING:  # implemented by the later mixins of the chain

        async def start_turn(
            self,
            question: str,
            task: str | None = None,
            *,
            images: tuple[ImageAttachment, ...] | None = None,
            note: str | None = None,
            show: bool = True,
            incoming: Incoming | None = None,
            retry: bool = False,
        ) -> bool: ...

        async def run_command(self, text: str, *, clear_editor: bool = True) -> None: ...
        def pump_idle(self) -> None: ...
        def finish_external(self) -> None: ...
        def live_state(self) -> tuple[bool, int]: ...
        def on_live_message(self, incoming: Incoming) -> None: ...

    def __init__(
        self,
        session: ChatSession,
        *,
        initial_task: str | None = None,
        initial_reply: CommandReply | None = None,
        keymap: dict[str, str] | None = None,
        live_folder: Path | None = None,
    ) -> None:
        """keymap: binding id -> key (`load_keymap`; empty in tests, default keys).

        live_folder: registry folder of the live channel (cli/live.py); None: no channel."""
        super().__init__()
        self.session = session
        self.initial_task = initial_task
        self.initial_reply = initial_reply
        self._busy = False
        self.turn_failed = False  # the last turn was stopped or errored; nothing is blocked by it
        self._retry: tuple[str, str | None, tuple[ImageAttachment, ...]] | None = None
        self._turn_input: tuple[str, str | None, tuple[ImageAttachment, ...]] | None = None
        self._turn_error: str | BaseException | None = None  # error of the running turn
        self._hold_pending = False  # queued inputs wait after a stop until the user sends again
        self._files: list[str] = []  # project files for `@` mentions (loaded in a worker)
        self._suggest_kind = ""  # "command" or "file" while the suggestion list is open
        self._suggest_items: list[str] = []
        self._suggest_moved = False
        self._suggest_dismissed: str | None = None  # text whose suggestions Esc closed
        self.report: Path | None = None
        self._title_pushed = False
        self._replied_this_turn = False
        self._model_info: ModelInfo | None = None
        self._limit_windows: list[LimitWindow] = []
        self._activity = ""  # subject of the activity line while a task runs
        self._status = ""  # plain text of the activity line (no spinner)
        self._status_kind = "text"  # "activity" and "job" are computed with the clock; else plain
        self._frame: int = 0  # spinner frame counter
        self._spinner: Timer | None = None  # runs only while a task or command is in progress
        self._turn_started = 0.0
        self._task_finished = False  # the running task's finish event was seen
        self.job: Worker[None] | None = None  # running slow command (/deps)
        self._job_step = ""
        self._job_started = 0.0
        self._turn: Worker[None] | None = None
        self._reply: ChatMessage | None = None
        self._thought: ThoughtBlock | None = None
        self._turn_number: int = 0
        self._active_question: str | None = None
        self._active_events: list[Event] = []
        self._permission_block: PermissionBlock | None = None  # the open permission request
        self._ask_options: tuple[str, ...] = ()  # options of the pending ask_user question
        self._ask_answer: asyncio.Future[str | None] | None = None
        self.summary = WorkSummary()
        # call -> (flow entry, chat row, exploration group)
        self._tool_entries: dict[str, tuple[Static, ToolLine | ToolRow, ToolGroup | None]] = {}
        self._group: ToolGroup | None = None  # open exploration group; any other event closes it
        self._lone: LoneRow | None = None  # single read-only row that may become a group
        # this step's thinking; it may move into a tool row or a group
        self._last_thought: ThoughtBlock | None = None
        self._model_entry: Static | None = None
        self._last_interrupt = 0.0
        self._keymap = dict(keymap or {})
        self._live_queue: deque[Incoming] = deque()  # outside messages waiting for approval
        self._live_current: Incoming | None = None  # message being approved, not started yet
        self._pending: deque[PendingInput] = deque()  # messages/commands typed during a task
        self._idle_pumping = False  # the one worker that drains the idle queue
        self._queued_command = ""  # name of the queued command being run now ("" = typed live)
        self._external: Incoming | None = None  # outside message that owns the running turn
        self._external_started = 0.0
        self._ui_loop: asyncio.AbstractEventLoop | None = None
        self.live: LiveServer | None = (
            LiveServer(
                root=session.root,
                label=lambda: session.label,
                session_id=lambda: session.log.path.stem,
                state=self.live_state,
                on_message=self.on_live_message,
                folder=live_folder,
            )
            if live_folder is not None
            else None
        )
        for palette in available().values():
            self.register_theme(textual_theme(palette))
        self.theme = f"harness-{session.theme}"

    @property
    def permission_block(self) -> "PermissionBlock | None":
        return self._permission_block

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def job_running(self) -> bool:
        """A slow command (/compact, /deps) works on the session: no task or setting may start.

        `_job_started` drops to 0 when the command's own work ends, before its reply is shown."""
        return self._job_started > 0 and self.job is not None and self.job.is_running

    @busy.setter
    def busy(self, value: bool) -> None:
        self._busy = value
        self.update_window_title()

    def _write_terminal(self, sequence: str) -> None:
        if os.environ.get("OPENHOOD_NO_TITLE") or self.is_headless:
            return
        driver = getattr(self, "_driver", None)
        if driver is not None:
            driver.write(sequence)

    def window_title(self) -> str:
        mark = f"{g.RUNNING} " if self._busy else ""
        return f"{mark}{copy.APP_NAME} · {safe_display(self.session.root.name)}"

    def update_window_title(self) -> None:
        if not self._title_pushed:
            return
        self._write_terminal(f"\x1b]2;{self.window_title()}\x07")

    def push_window_title(self) -> None:
        self._write_terminal("\x1b[22;0t")
        self._title_pushed = True
        self.update_window_title()

    def pop_window_title(self) -> None:
        if self._title_pushed:
            self._write_terminal("\x1b[23;0t")
            self._title_pushed = False

    # Model, agent and log can change through /commands; always read from the session.
    @property
    def agent(self) -> Agent:
        return self.session.agent

    @property
    def session_log(self) -> SessionLogger:
        return self.session.log

    @property
    def model_label(self) -> str:
        return self.session.label

    @property
    def workdir(self) -> Path:
        """Folder commands start in: root plus bash's persistent `cd` (the root itself if none).

        The project root is fixed (file tools and the session log are relative to it); bash's `cd`
        only changes where commands run. The info bar shows both as one path.
        When tools are rebuilt (anatomy/model change) bash restarts at the root.
        """
        bash = self.session.tools.get("bash")
        cwd = getattr(bash, "cwd", ".")
        return self.session.root if cwd in ("", ".") else self.session.root / cwd

    def notice(
        self, text: str, *, severity: SeverityLevel = "information", timeout: float = 4
    ) -> None:
        """Transient remark as a toast: it never overwrites the status line."""
        self.notify(text, severity=severity, timeout=timeout, markup=False)

    def copy_to_clipboard(self, text: str) -> None:
        """Besides OSC 52, also writes with the system clipboard tool (VTE ignores OSC 52)."""
        super().copy_to_clipboard(text)

        async def write() -> None:
            if not await asyncio.to_thread(copy_text, text):
                self.notify(
                    copy.TOAST_CLIPBOARD_MISSING,
                    title=copy.TOAST_COPY_TITLE,
                    severity="warning",
                )

        self.run_worker(write(), group="clipboard", exit_on_error=False)

    def alert(self, text: str) -> None:
        """A finished turn or a waiting prompt reaches the user even when the terminal is in
        the background: OSC 9 where the terminal shows it, else the bell."""
        if self.app_focus or os.environ.get("OPENHOOD_NO_NOTIFY"):
            return
        self._write_raw(alert_sequence(text))

    def _write_raw(self, sequence: str) -> None:
        driver = getattr(self, "_driver", None)
        if driver is not None and not self.is_headless:
            driver.write(sequence)

    async def wait_turn(self) -> None:
        if self._turn is not None:
            with suppress(WorkerCancelled):
                await self._turn.wait()
