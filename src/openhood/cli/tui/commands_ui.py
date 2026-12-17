"""Slash commands in the screen: run, reply, windows."""

import asyncio
import time
from pathlib import Path

from textual.containers import VerticalScroll
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    Choice,
    CommandReply,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.inspector import (
    write_report,
)
from openhood.cli.tui.base import PendingInput
from openhood.cli.tui.composer import note_text
from openhood.cli.tui.layers import LayerScreen
from openhood.cli.tui.permission import PermissionMixin
from openhood.cli.tui.pickers import InfoScreen, KeyScreen, PickerScreen
from openhood.cli.tui.widgets import ChatMessage

READ_ONLY_COMMANDS = {
    "/help",
    "/inspect",
    "/exit",
    "/quit",
    "/q",
    "/status",
    "/context",
    "/tools",
    "/usage",
    "/cost",
    "/diff",  # reads git diff; shows the files of the running task
    "/skills",  # reads the list
    "/copy",  # writes the last reply to the clipboard
    "/export",  # writes the log as Markdown
    "/watch",  # reads the panel log; meant to be opened while a run is going
    "/theme",
    "/panel",  # changes the view only
    "/thinking",
}


SLOW_COMMANDS = {"/deps", "/compact"}


class CommandsMixin(PermissionMixin):
    """Command execution."""

    async def run_command(self, text: str, *, clear_editor: bool = True) -> None:
        name = text.split()[0].lower()
        working = self.busy or self.job_running
        if working and name not in READ_ONLY_COMMANDS and (self.busy or name not in SLOW_COMMANDS):
            # A settings command cannot run under the agent or a slow command: it runs after it.
            self._pending.append(PendingInput(text))
            self.refresh_queue()
            if clear_editor:
                self.query_one(ComposeInput).clear()
            self.notice(copy.toast_queued(name), timeout=3)
            return
        if name in SLOW_COMMANDS:
            if self.job_running:
                if not clear_editor:  # a command from the queue must not get lost
                    self._pending.appendleft(PendingInput(text))
                    self.refresh_queue()
                self.notice(copy.TOAST_COMMAND_RUNNING, timeout=3)
                return
            if clear_editor:
                self.query_one(ComposeInput).clear()
            self._job_started = time.monotonic()
            self.set_job(copy.COMMAND_RUNNING)
            self.job = self.run_worker(
                self.run_slow_command(text), name="command", group="command", exit_on_error=False
            )
            return
        if clear_editor:
            self.query_one(ComposeInput).clear()
        self.set_status(f"{copy.COMMAND_RUNNING}…")
        await self.finish_command(text, await self.session.run(text))

    async def run_slow_command(self, text: str) -> None:
        try:
            reply = await self.session.run(text, on_progress=self.set_job)
        except Exception as exc:
            self.notice(copy.toast_command_failed(copy.error_text(exc)), severity="error")
            self.call_later(self.pump_idle)  # what waited behind the command may go on
            return
        finally:
            self._job_started = 0.0
            if not self.busy:
                self.set_status("")  # the spinner timer stops with the job
        await self.finish_command(text, reply)

    async def finish_command(self, text: str, reply: CommandReply) -> None:
        if reply.exit:
            await self.action_quit()
            return
        if reply.inspect:
            await self.action_inspect()
            return
        if (
            reply.task is not None
        ):  # `/<skill>`: the screen shows the command, the agent gets the skill task
            self.set_status("")
            await self.start_turn(text, task=reply.task)
            return
        await self.handle_reply(reply)

    async def handle_reply(self, reply: CommandReply) -> None:
        """Shows the reply; opens the next step if there is one (list, key, login)."""
        if reply.theme is not None:
            self.theme = f"harness-{reply.theme}"
        if reply.display:
            self.apply_display()
        await self.show_reply(reply)
        if self._queued_command and (reply.layers or reply.picker or reply.key or reply.login):
            # A window must not open by itself while the user is typing after the task.
            self.notice(copy.toast_window_skipped(self._queued_command), severity="warning")
            return
        if reply.layers is not None:

            async def applied(layers: frozenset[str] | None) -> None:
                if layers is not None:
                    await self.handle_reply(self.session.apply_layers(layers))

            await self.push_screen(LayerScreen(reply.layers), applied)
        elif reply.picker is not None:
            picker = reply.picker

            async def picked(choice: Choice | None) -> None:
                if choice is not None:
                    kind = choice.kind or picker.kind
                    await self.handle_reply(await self.session.choose(kind, choice.value))

            await self.push_screen(PickerScreen(picker), picked)
        elif reply.key is not None:
            request = reply.key

            async def entered(key: str | None) -> None:
                if key is None:
                    self.notice(copy.TOAST_KEY_NOT_SAVED, timeout=3)
                else:
                    await self.handle_reply(await self.session.save_key(request.provider, key))

            await self.push_screen(KeyScreen(request), entered)
        elif reply.login:
            self.notice(copy.TOAST_LOGIN_WAITING, timeout=8)
            self.run_worker(self.login(), group="login", exclusive=True, exit_on_error=False)

    async def login(self) -> None:
        def show_url(url: str) -> None:
            message = ChatMessage(copy.ROLE_APP, copy.browser_url_note(url), kind="command")
            try:  # the login waits in its own thread
                self.call_from_thread(self.query_one("#conversation").mount, message)
            except RuntimeError:
                self.query_one("#conversation").mount(message)

        await self.handle_reply(await self.session.login(show_url))

    async def show_reply(self, reply: CommandReply) -> None:
        """A command reply stays out of the chat: info in a window, confirmation in a toast."""
        if reply.reset:
            await self.reset_conversation(reply.transcript)
        lost = self.session.take_dropped_grants()
        if lost:
            self.notice(copy.toast_grants_reset(lost), severity="warning", timeout=5)
        if reply.clipboard is not None:
            self.copy_to_clipboard(reply.clipboard)
        if reply.text:
            if reply.view == "chat":
                self.query_one("#welcome").display = False
                await self.query_one("#conversation", VerticalScroll).mount(
                    ChatMessage(copy.ROLE_APP, reply.text, kind="command")
                )
            elif reply.view == "panel":
                await self.push_screen(InfoScreen(reply.title or copy.APP_NAME, reply.text))
            else:
                self.notify(note_text(reply.text), title=copy.APP_NAME, timeout=8, markup=False)
        self.query_one("#welcome", Static).update(self.welcome_text())  # connection may change
        self.refresh_infobar()
        self.restore_status()
        self.pump_idle()

    def action_cycle_permissions(self) -> None:
        """Shift+Tab: permission mode default <-> bypass, for this session only."""
        if self.screen is not self.screen_stack[0]:
            self.screen.focus_previous()  # modal dialogs keep Shift+Tab as "previous widget"
            return
        if self.permission_block is not None:
            self.permission_block.action_move(-1)  # a request is open: the mode must not change
            return
        self.session.cycle_permissions()
        self.refresh_infobar()
        self.refresh_summary()
        bypass = self.session.permissions.bypass
        self.notice(
            copy.label_of(copy.PERM_TOASTS, self.session.permissions.mode),
            severity="warning" if bypass else "information",
            timeout=5 if bypass else 4,
        )

    def action_toggle_theme(self) -> None:
        self.theme = f"harness-{self.session.cycle_theme()}"

    async def build_report(self) -> Path | None:
        """Builds the HTML inspection from the log now (in a thread so the UI does not freeze)."""
        path = self.session_log.path
        if not path.is_file() or path.stat().st_size == 0:
            self.notice(copy.TOAST_INSPECT_NONE, timeout=3)
            return None
        self.notice(copy.TOAST_INSPECT_BUILDING, timeout=3)
        try:
            self.report = await asyncio.to_thread(write_report, path)
        except (OSError, ValueError):
            await self.add_flow(f"{g.WARN} {copy.FLOW_INSPECT_FAILED}")
            return None
        self.notice(copy.toast_inspect_ready(self.report), timeout=8)
        return self.report

    async def action_inspect(self) -> None:
        report = await self.build_report()
        if report is not None:
            self.open_url(report.resolve().as_uri())
