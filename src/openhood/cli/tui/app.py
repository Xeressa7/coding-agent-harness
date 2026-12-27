"""The full-screen chat app: composition of the parts above."""

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    ChatSession,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.history import PromptHistory, history_file
from openhood.cli.mentions import project_files
from openhood.cli.themes import available, textarea_theme
from openhood.cli.tui.base import NARROW_WIDTH
from openhood.cli.tui.keys import load_keymap
from openhood.cli.tui.live_channel import LiveMixin
from openhood.cli.tui.statusbar import SPINNER_INTERVAL
from openhood.cli.tui.turn import PARTS_INTERVAL
from openhood.cli.tui.widgets import SuggestList
from openhood.environments.live_client import run_dir
from openhood.llm.providers import readiness


class HarnessApp(LiveMixin):
    """Full-screen chat."""

    TITLE = copy.APP_NAME
    CSS_PATH = "tui.tcss"

    def welcome_text(self) -> str:
        """Opening screen: the name and the keys the footer does not show."""
        ready, _ = readiness(self.session.provider)
        return copy.welcome_markup(connected=ready)

    def compose(self) -> ComposeResult:
        yield Static("", id="topbar")
        with Horizontal(id="body"):
            with (
                Vertical(id="chat-pane"),
                VerticalScroll(id="conversation", can_focus=True),
            ):
                yield Static(self.welcome_text(), id="welcome")
            with Vertical(id="flow-pane"):
                with VerticalScroll(id="flow", can_focus=True):
                    yield Static(Text(copy.FLOW_EMPTY), id="flow-empty")
                with VerticalScroll(id="summary-scroll", can_focus=True):
                    yield Static(id="summary")
        with Vertical(id="composer"):
            yield Static(id="queue")
            yield Static(id="attachments")
            with Horizontal(id="actions"):
                yield Static("", id="status")
                # Visible only while the chat is scrolled up (`show_latest`).
                yield Button(copy.BUTTON_LATEST, id="latest", compact=True)
            yield SuggestList(id="suggest")
            with Horizontal(id="input-row"):
                yield Static(g.PROMPT, id="prompt-mark")
                yield ComposeInput(
                    history=PromptHistory(history_file(self.session.root)),
                    id="message-input",
                    placeholder=copy.EDITOR_PLACEHOLDER,
                    soft_wrap=True,
                    show_line_numbers=False,
                    highlight_cursor_line=False,
                )
        with Horizontal(id="footer"):
            yield Static("", id="infobar")
            yield Static(self.keys_hint(), id="keys")

    async def on_mount(self) -> None:
        self.push_window_title()
        self._spinner = self.set_interval(SPINNER_INTERVAL, self.tick, pause=True)
        self.set_interval(PARTS_INTERVAL, self.show_idle_parts)
        if self._keymap:
            self.set_keymap(self._keymap)
        editor = self.query_one(ComposeInput)
        for palette in available().values():
            editor.register_theme(textarea_theme(palette))
        editor.theme = self.theme
        self.theme_changed_signal.subscribe(self, self.sync_editor_theme)
        self.apply_display()
        conversation = self.query_one("#conversation", VerticalScroll)
        self.query_one("#latest", Button).display = False
        self.sync_actions(False)
        self.refresh_infobar()
        self.watch(conversation, "scroll_y", self.show_latest, init=False)
        self.watch(conversation, "max_scroll_y", self.show_latest, init=False)
        for scroll in (conversation, self.query_one("#flow", VerticalScroll)):
            self.follow_end(scroll)
        self.query_one(ComposeInput).focus()
        if self.initial_reply is not None:  # -c / -r: previous session or a picker
            await self.handle_reply(self.initial_reply)
        if self.initial_task:
            await self.submit(self.initial_task)
        self.run_worker(self.load_files(), group="files", exit_on_error=False)
        self.run_worker(self.show_deps_notice(), group="deps", exit_on_error=False)
        self.run_worker(self.refresh_status_info(), group="status-info", exit_on_error=False)
        self.open_live()

    def follow_end(self, scroll: VerticalScroll) -> None:
        """Keep a view at its end while the reader is at the end; short content stays on top.

        Unlike `anchor()`, which bottom-aligns content shorter than the viewport."""
        following = True

        def moved(_: float) -> None:
            nonlocal following
            following = scroll.scroll_y >= scroll.max_scroll_y - 1

        def grew(_: object) -> None:
            if following:
                scroll.scroll_end(animate=False, immediate=True)

        self.watch(scroll, "scroll_y", moved, init=False)
        self.watch(scroll, "virtual_size", grew, init=False)

    async def load_files(self) -> None:
        self._files = await asyncio.to_thread(project_files, self.session.root)

    async def show_deps_notice(self) -> None:
        """One-line note when cached dependency info has a vulnerability or a major update."""
        try:
            notice = await self.session.deps_notice()
        except Exception:  # a missing note must not affect the chat
            return
        if notice and not self.busy:
            self.notice(notice, timeout=8)

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.height < 25, "compact")
        # On a narrow terminal the panel would crush the chat: the setting stays, the panel hides.
        self.set_class(event.size.width < NARROW_WIDTH, "narrow")
        self.refresh_infobar()
        self.call_after_refresh(self.fit_editor)
        self.call_after_refresh(self.refresh_summary)

    def on_unmount(self) -> None:
        self.pop_window_title()
        self.close_live()


def run_tui(
    make_session: Callable[[httpx.AsyncClient], ChatSession],
    *,
    resume: bool = False,
    pick: bool = False,
) -> Path:
    """Opens the full-screen chat; on exit returns the path of the last used log file."""

    async def run() -> Path:
        async with httpx.AsyncClient(timeout=120) as http:
            session = make_session(http)
            reply = (
                session.resume_latest()
                if resume
                else await session.run("/resume")
                if pick
                else None
            )
            app = HarnessApp(
                session, initial_reply=reply, keymap=load_keymap(), live_folder=run_dir()
            )
            try:
                await app.run_async()
            finally:
                await session.aclose()  # model client + running commands/jobs
            return session.log.path

    return asyncio.run(run())
