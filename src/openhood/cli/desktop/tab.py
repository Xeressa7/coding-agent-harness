"""One session tab: its own `ChatSession`, its own view and its own running task.

Sessions never share state. Each tab owns an `Agent` (history, permissions, checkpoints, tools and
their commands) through its `ChatSession`, a log file and a `SessionView`; the only things tabs
have in common are the project folder and the process. A tab answers its own permission and
question prompts, so a background tab can wait for an answer while another one works.
"""

import asyncio
import contextlib
from collections.abc import Callable, Collection
from pathlib import Path
from typing import ClassVar, Literal

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.projects import same_folder
from openhood.cli.desktop.review import Review
from openhood.cli.desktop.runner import PermissionChoice, run_task
from openhood.cli.desktop.usershell import UserCommand, UserShell
from openhood.cli.desktop.viewmodel import PermissionAsk, QuestionAsk, SessionView
from openhood.core.checkpoints import CheckpointUnavailable, Restored
from openhood.core.session_log import read_session
from openhood.environments.local import LocalEnvironment
from openhood.tools.ask_user import pick_answer
from openhood.tools.base import short

TabState = Literal["idle", "running", "waiting"]
TITLE_WIDTH = 24
PARTS_POLL_SECONDS = 0.25


class Tab:
    _reverting: ClassVar[list[Path]] = []  # folders where a file is being put back right now

    def __init__(self, session: ChatSession, finished: Callable[[], None] = lambda: None) -> None:
        self.session = session
        self.view = SessionView()
        self.review = Review()
        self._finished = finished
        self._task: asyncio.Task[None] | None = None
        self._permission: asyncio.Future[PermissionChoice] | None = None
        self._answer: asyncio.Future[str | None] | None = None
        self._options: tuple[str, ...] = ()
        self._shell: UserShell | None = None  # made with the first command the user types
        self._parts: asyncio.Task[None] | None = None  # follows sub-agents between turns
        self._stopping: set[asyncio.Future[int]] = set()

    # ------------------------------------------------------------------ state

    @property
    def running(self) -> bool:
        return self._task is not None

    @property
    def state(self) -> TabState:
        if self._permission is not None or self._answer is not None:
            return "waiting"
        return "running" if self.running else "idle"

    @property
    def log_path(self) -> Path:
        return self.session.log.path

    @property
    def title(self) -> str:
        first = next((m.text for m in self.view.messages if m.kind == "user"), "")
        return short(first, TITLE_WIDTH) if first else copy.DESKTOP_NEW_SESSION

    @property
    def blank(self) -> bool:
        """Nothing was said here yet: a new task can use this tab instead of opening another."""
        return not self.view.messages and not self.running

    @property
    def working(self) -> bool:
        """The task runs, or a background part of it still does and may write files."""
        return self.running or self.session.children_running

    # ------------------------------------------------------------------ actions

    @classmethod
    def reverting(cls, root: Path) -> bool:
        """True while a file in this folder is being put back; no task may start then."""
        return any(same_folder(root, folder) for folder in cls._reverting)

    def send(self, text: str) -> bool:
        """A message: the answer to a pending question, a word to the running task, else the
        start of a task.

        The agent reads a word mid-task at its next step; if the task ends first, it is the next
        task. False when the message was not taken (a file in this folder is being put back right
        now), so the window can keep the text and say so.
        """
        if self._answer is not None:
            future = self._answer
            if future.done():
                return False
            answer = pick_answer(text, self._options)
            self.view.add_user(answer if answer is not None else copy.NATIVE_NO_ANSWER)
            self._answer = None
            future.set_result(answer)
            return True
        if self._task is not None:
            self.view.queued.append(text)
            self.session.agent.steer(text)
            self.view.changed()
            return True
        if self.reverting(self.session.root):
            self.view.add_note(copy.DESKTOP_REVIEW_REVERTING, error=True)
            return False
        self._task = asyncio.ensure_future(self._run(text))
        return True

    def take_back(self, text: str) -> bool:
        """A queued message goes back to the user; False once the agent has read it."""
        if text not in self.view.queued:
            return False
        self.view.queued.remove(text)
        self.session.agent.unsteer(text)
        self.view.changed()
        return True

    def stop(self) -> None:
        """Stops the task and every part it handed out, also one that outlived the task."""
        if self._task is not None:
            self._task.cancel()
        if self.session.children_running:
            stopping = asyncio.ensure_future(self.session.stop_children())
            self._stopping.add(stopping)
            stopping.add_done_callback(self._stopping.discard)

    def choose_permission(self, choice: PermissionChoice) -> None:
        if self._permission is not None and not self._permission.done():
            self._permission.set_result(choice)

    def resume(self, path: Path) -> bool:
        """Continues a saved session in this tab (a running tab is left alone)."""
        if self.running:
            return False
        reply = self.session.resume_session(path.stem)
        if reply is None:
            self.view.add_note(copy.resume_unreadable(path.name), error=True)
            return False
        self.view.load_transcript(reply.transcript)
        with contextlib.suppress(OSError, ValueError):  # the crew view of its last task
            for event in read_session(self.session.log.path):
                self.view.crew.apply(event)
        self.view.crew.settle()
        self.view.add_note(copy.DESKTOP_RESUMED)
        return True

    # ------------------------------------------------------------------ the user's commands

    @property
    def user_commands(self) -> list[UserCommand]:
        if self._shell is None:
            return []
        self._shell.sync()  # background commands keep printing
        return self._shell.commands

    @property
    def can_run_command(self) -> bool:
        """Not while a task runs (the agent and the user would change the same files at once),
        nor while the user's previous command is still running."""
        return not self.running and not (self._shell is not None and self._shell.busy)

    async def run_command(self, text: str) -> UserCommand | None:
        """A command typed by the user, in this session's project folder. It is not part of the
        task log and the model never sees it."""
        if not self.can_run_command:
            return None
        return await self._user_shell().run(text)

    def start_command(self, text: str) -> UserCommand | None:
        """Like `run_command`, but in the background: the line is free for the next command at
        once and this one keeps running until it ends or the person stops it."""
        if self.running:
            return None
        return self._user_shell().start(text)

    async def stop_command(self, command_id: str) -> bool:
        return self._shell is not None and await self._shell.stop(command_id)

    @property
    def next_command_id(self) -> str:
        return self._shell.next_id if self._shell is not None else "u1"

    def remove_command(self, command_id: str) -> bool:
        return self._shell is not None and self._shell.remove(command_id)

    def clear_commands(self) -> int:
        return self._shell.clear() if self._shell is not None else 0

    def _user_shell(self) -> UserShell:
        if self._shell is None:
            self._shell = UserShell(LocalEnvironment(self.session.root))
        return self._shell

    async def refresh_review(self) -> None:
        """Reads what this session changed; not while a task runs (the files are still moving)."""
        if not self.working:
            await self.review.refresh(self.session)

    async def reject(self, path: str, only: Collection[str] | None = None) -> str | None:
        """Puts one file (or `only` these places of it) back as it was before the session; the
        error text, or None."""
        if self.working:
            return copy.DESKTOP_REVIEW_RUNNING
        folder = self.session.root
        Tab._reverting.append(folder)  # no task may start in this folder until the file is back
        try:
            return await self.review.reject(self.session, path, only)
        finally:
            Tab._reverting.remove(folder)

    async def restore_to(self, index: int) -> Restored | None:
        """Puts the folder back as it was before task `index` (that task and later ones go)."""
        points = self.session.checkpoints
        if points is None:
            raise CheckpointUnavailable(copy.DESKTOP_TIMELINE_OFF)
        folder = self.session.root
        Tab._reverting.append(folder)  # no task may start in this folder until it is back
        try:
            return await asyncio.to_thread(points.restore_to, index)
        finally:
            Tab._reverting.remove(folder)

    async def aclose(self) -> None:
        """Stops the task and releases what this tab started; other tabs are not touched."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._parts is not None:
            self._parts.cancel()
            await asyncio.gather(self._parts, return_exceptions=True)
        if self._shell is not None:
            self._shell.shutdown()
        await self.session.aclose(own_only=True)

    # ------------------------------------------------------------------ the task

    async def _run(self, text: str) -> None:
        ended = False
        try:
            if self.session.setup.locked():
                self.view.status = copy.CREW_CHANGING
                self.view.changed()
            try:
                async with self.session.setup:  # a change of the crew or the model ends first
                    pass
            except asyncio.CancelledError:
                self.view.add_user(text)  # stopped before it began: the message stays
                raise
            ended = await run_task(self.session, self.view, text, self)
        finally:
            self._task = None
            # After a stop or an error the queue waits for the user instead of running on.
            if ended and self.view.queued and not self.reverting(self.session.root):
                self.send(self.view.queued.pop(0))
            self._finished()
            if self.session.parts_busy and (self._parts is None or self._parts.done()):
                self._parts = asyncio.ensure_future(self._follow_parts())

    async def _follow_parts(self) -> None:
        """Background sub-agents outlive the turn; a running turn publishes them itself."""
        while not self.running:
            for event in self.session.flush_parts():
                self.view.apply(event)
            if not self.session.parts_busy:
                self._finished()  # the files are still now: the review can be read
                break
            await asyncio.sleep(PARTS_POLL_SECONDS)

    # runner.Prompts

    async def ask_permission(self, ask: PermissionAsk) -> PermissionChoice:
        future: asyncio.Future[PermissionChoice] = asyncio.get_running_loop().create_future()
        self._permission = future
        self.view.changed()
        try:
            return await future
        finally:
            self._permission = None

    async def ask_question(self, ask: QuestionAsk) -> str | None:
        future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._answer, self._options = future, ask.options
        self.view.changed()
        try:
            return await future
        finally:
            self._answer, self._options = None, ()
