"""Outside messages and the idle queue."""

import asyncio
from contextlib import suppress

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    is_command,
)
from openhood.cli.live import Incoming, agent_task, turn_result
from openhood.cli.safe_text import safe_display
from openhood.cli.tui.turn import TurnMixin
from openhood.messages import ToolCall


class LiveMixin(TurnMixin):
    """Live channel and idle queue."""

    def open_live(self) -> None:
        if self.live is None:
            return
        self._ui_loop = asyncio.get_running_loop()
        try:
            self.live.start()
        except OSError:
            self.live = None
            return
        self.notify(copy.toast_live_open(self.live.live_id), timeout=5, markup=False)

    def close_live(self) -> None:
        if self.live is None:
            return
        for incoming in [*self._live_queue, *([self._live_current] if self._live_current else [])]:
            incoming.decide(False, copy.LIVE_CLOSED)
        self.live.close()

    def live_state(self) -> tuple[bool, int]:
        """Read from the server thread: (turn running, messages waiting)."""
        return self._busy, len(self._live_queue) + (self._live_current is not None)

    def on_live_message(self, incoming: Incoming) -> None:
        """Called in the server thread; hands the message to the UI loop."""
        if self._ui_loop is not None:
            with suppress(RuntimeError):  # app is closing
                self._ui_loop.call_soon_threadsafe(self.enqueue_live, incoming)

    def enqueue_live(self, incoming: Incoming) -> None:
        self._live_queue.append(incoming)
        if self.busy:
            self.notice(
                f"{g.ASK} {copy.toast_live_queued(safe_display(incoming.sender))}", timeout=3
            )
        self.pump_idle()

    def pump_idle(self) -> None:
        """Starts the first waiting input when idle; called again after every task/command."""
        if self._idle_pumping or self.busy:
            return
        if self.job_running:
            return  # the slow command works on the session; its end calls this again
        first = self._pending[0] if self._pending and not self._hold_pending else None
        if first is None and not self._live_queue:
            return
        self._idle_pumping = True
        self.run_worker(self.drain_idle(), name="idle-queue", group="idle", exit_on_error=False)

    async def drain_idle(self) -> None:
        """Starts one queued input: steer -> task, command -> run, outside message -> approval."""
        try:
            if self._pending and not self._hold_pending:
                item = self._pending.popleft()
                self.refresh_queue()
                if is_command(item.text):
                    self._queued_command = item.text.split()[0]
                    try:
                        await self.run_command(item.text, clear_editor=False)
                    finally:
                        self._queued_command = ""
                else:
                    started = await self.start_turn(item.text, images=item.images, note=item.note)
                    if not started and self.busy:
                        self._pending.appendleft(
                            item
                        )  # the slot was taken: keep it and retry later
                        self.refresh_queue()
                return
            await self.drain_live()
        finally:
            self._idle_pumping = False
            held = self._hold_pending or not self._pending
            if not self.busy and not (held and not self._live_queue):
                self.call_later(self.pump_idle)

    async def drain_live(self) -> None:
        """Approves the next message (no question once trusted) and starts its turn."""
        try:
            while self._live_queue and not self.busy:
                incoming = self._live_current = self._live_queue.popleft()
                if incoming.withdrawn:
                    continue
                assert self.live is not None
                if not self.live.trusted and not self.session.permissions.bypass:
                    choice = await self.ask_permission(
                        ToolCall(id="live", name="message", arguments=""),
                        title=copy.live_message_title(safe_display(incoming.sender)),
                        body=safe_display(incoming.text),
                    )
                    if choice == "deny":
                        incoming.decide(False, copy.DENIED)
                        continue
                    if choice == "always":
                        self.live.trusted = True
                await self.start_turn(incoming.text, agent_task(incoming), incoming=incoming)
                return
        finally:
            self._live_current = None

    def finish_external(self) -> None:
        """The outside message's turn ended or was stopped: hand its result to the sender."""
        incoming, self._external = self._external, None
        if incoming is None:
            return
        incoming.finish(
            turn_result(
                self._active_events,
                self.session_log.path,
                self._external_started,
            )
        )
