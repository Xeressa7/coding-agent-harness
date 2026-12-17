"""Activity line (spinner), top line and footer."""

import time
from contextlib import suppress
from datetime import datetime

from rich.text import Text
from textual.css.query import NoMatches
from textual.widgets import Button, Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.safe_text import safe_display
from openhood.cli.statusline import (
    Segment,
    badge_segment,
    context_segment,
    cost_segment,
    footer_line,
    git_branch,
    limit_hit_segment,
    limit_segment,
    model_segment,
    top_line,
)
from openhood.cli.summary import elapsed
from openhood.cli.tui.panel import PanelMixin

SPINNER_INTERVAL = 0.1  # seconds per frame (~10 fps)
SUMMARY_EVERY = 10  # the side panel counters refresh every this many frames


class StatusMixin(PanelMixin):
    """The activity line above the editor, the top line and the footer."""

    def footer_segments(self) -> list[Segment]:
        """Left sections of the footer (cli/statusline.py): model, badge, context, cost, limit."""
        window = self._model_info.context_window if self._model_info else None
        found: list[Segment] = [model_segment(self.session.model, self.session.effort)]
        if self.session.permissions.bypass:  # a badge, only when the mode is not the default
            found.append(badge_segment())
        refused = self.session.limit_of_current()
        for segment in (
            limit_hit_segment(refused) if refused else None,
            context_segment(self.summary.context_used, window),
            cost_segment(self.summary.cost),
            limit_segment(self._limit_windows, datetime.now().astimezone()),
        ):
            if segment is not None:
                found.append(segment)
        return found

    def project_label(self) -> str:
        """Project folder, with the folder bash `cd`ed into when it differs from the root."""
        folder = safe_display(self.session.root.name)
        work = self.workdir
        if work != self.session.root:
            folder = f"{folder}/{work.relative_to(self.session.root).as_posix()}"
        return folder

    # ---- activity line: one line, only while something runs or waits

    def set_activity(self, text: str) -> None:
        """A task is running: spinner, activity, elapsed time and the stop key."""
        self._activity = text
        self._status_kind = "activity"
        self.draw_status()

    def set_job(self, step: str) -> None:
        """Slow command progress: spinner, step text and elapsed time."""
        self._job_step = step
        self.render_job()

    def render_job(self) -> None:
        if not self._job_started or self.busy:
            return  # an agent turn owns the activity line
        self._status_kind = "job"
        self.draw_status()

    def set_status(self, text: str) -> None:
        """Persistent state without a spinner (waiting for an answer); remarks use `notice`."""
        self._status = text
        self._status_kind = "text"
        self.draw_status()

    def restore_status(self) -> None:
        """After a transient message: the running task's line again, else an empty line."""
        if self.busy:
            self._status_kind = "activity"
            self.draw_status()
        else:
            self.set_status("")

    def status_text(self) -> str:
        """What the activity line says now (without the spinner frame)."""
        match self._status_kind:
            case "activity":
                took = elapsed(time.monotonic() - self._turn_started) if self._turn_started else ""
                stop = self.key_label("stop", "escape").lower()
                return copy.activity_line(self._activity or copy.ACTIVITY_THINKING, took, stop)
            case "job":
                took = elapsed(time.monotonic() - self._job_started)
                return f"{self._job_step} · {took}"
            case _:
                return self._status

    def draw_status(self) -> None:
        text = self.status_text()
        spinning = self._status_kind in ("activity", "job") and bool(text)
        if spinning:
            text = f"{g.SPINNER[self._frame % len(g.SPINNER)]} {text}"
        self.query_one("#status", Static).update(Text(text))
        self.sync_actions(bool(text))
        self.sync_spinner(spinning)

    def sync_spinner(self, running: bool) -> None:
        """The frame timer ticks only while something runs; an idle chat draws nothing."""
        if self._spinner is None:
            return
        if running:
            self._spinner.resume()
        else:
            self._spinner.pause()

    def sync_actions(self, has_status: bool | None = None) -> None:
        """The row above the editor shows only with a status or the "latest" button."""
        if has_status is None:
            has_status = bool(self._status_kind in ("activity", "job") or self._status)
        self.query_one("#actions").display = has_status or self.query_one("#latest", Button).display

    def tick(self) -> None:
        """Spinner frame and elapsed time advance ~10 times a second while something runs."""
        self._frame += 1
        if self._status_kind in ("activity", "job"):
            with suppress(NoMatches):  # the screen is already gone while the app shuts down
                self.draw_status()
        if self.busy and self._frame % SUMMARY_EVERY == 0:
            self.refresh_summary()
        if not self.busy and self._status_kind == "job" and not self._job_started:
            self.set_status("")

    # ---- top line and footer

    def refresh_infobar(self) -> None:
        """Top line (project, branch) and footer (context, cost); fitted to the width."""
        width = self.size.width
        self.query_one("#topbar", Static).update(
            top_line(
                folder=self.project_label(),
                branch=git_branch(self.session.root),
                width=width,
            )
        )
        markup, show_hint = footer_line(self.footer_segments(), len(copy.FOOTER_HINT), width)
        self.query_one("#infobar", Static).update(markup)
        self.query_one("#keys", Static).display = show_hint

    async def refresh_status_info(self) -> None:
        """Context window and account limits (may hit the network, so it runs in the background)."""
        try:
            self._model_info = await self.session.model_info()
            self._limit_windows = await self.session.limits()
        except Exception:  # without the info the section stays hidden; the chat is unaffected
            return
        self.refresh_infobar()
