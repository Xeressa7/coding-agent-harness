"""One session tab: its own `ChatSession`, its own view and its own running task (no Qt).

Sessions never share state. Each tab owns an `Agent` (history, permissions, checkpoints, tools and
their commands) through its `ChatSession`, a log file and a `SessionView`; the only things tabs
have in common are the project folder and the process. A tab answers its own permission and
question prompts, so a background tab can wait for an answer while another one works.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar, Literal

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.projects import same_folder
from openhood.cli.desktop.review import Review
from openhood.cli.desktop.runner import PermissionChoice, run_task
from openhood.cli.desktop.viewmodel import PermissionAsk, QuestionAsk, SessionView
from openhood.tools.ask_user import pick_answer
from openhood.tools.base import short

TabState = Literal["idle", "running", "waiting"]
TITLE_WIDTH = 24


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

    # ------------------------------------------------------------------ actions

    def send(self, text: str) -> None:
        """A message: the answer to a pending question, else the start of a task."""
        if self._answer is not None:
            answer = pick_answer(text, self._options)
            self.view.add_user(answer if answer is not None else copy.NATIVE_NO_ANSWER)
            future, self._answer = self._answer, None
            future.set_result(answer)
            return
        if self._task is None:
            if any(same_folder(self.session.root, folder) for folder in Tab._reverting):
                self.view.add_note(copy.DESKTOP_REVIEW_REVERTING, error=True)
                return
            self._task = asyncio.ensure_future(self._run(text))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()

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
        self.view.add_note(copy.DESKTOP_RESUMED)
        return True

    async def refresh_review(self) -> None:
        """Reads what this session changed; not while a task runs (the files are still moving)."""
        if not self.running:
            await self.review.refresh(self.session)

    async def reject(self, path: str) -> str | None:
        """Puts one file back as it was before the session; the error text, or None."""
        if self.running:
            return copy.DESKTOP_REVIEW_RUNNING
        folder = self.session.root
        Tab._reverting.append(folder)  # no task may start in this folder until the file is back
        try:
            return await self.review.reject(self.session, path)
        finally:
            Tab._reverting.remove(folder)

    async def aclose(self) -> None:
        """Stops the task and releases what this tab started; other tabs are not touched."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.session.aclose(own_only=True)

    # ------------------------------------------------------------------ the task

    async def _run(self, text: str) -> None:
        try:
            await run_task(self.session, self.view, text, self)
        finally:
            self._task = None
            self._finished()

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
