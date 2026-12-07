"""Status line (activity), info bar and footer sections."""

import time
from datetime import datetime

from rich.text import Text
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.statusline import (
    Segment,
    context_segment,
    cost_segment,
    fit,
    git_branch,
    limit_segment,
    segments,
)
from openhood.cli.summary import elapsed
from openhood.cli.tui.panel import PanelMixin


class StatusMixin(PanelMixin):
    """Activity line, info bar and limits."""

    def footer_segments(self) -> list[Segment]:
        """Sections of the info bar (cli/statusline.py): model, context, cost, project."""
        folder = self.session.root.name
        work = self.workdir
        if work != self.session.root:
            folder = f"{folder}/{work.relative_to(self.session.root).as_posix()}"
        window = self._model_info.context_window if self._model_info else None
        return segments(
            model=self.session.model,
            effort=self.session.effort,
            folder=folder,
            branch=git_branch(self.session.root),
            context=context_segment(self.summary.context_used, window),
            limits=limit_segment(self._limit_windows, datetime.now().astimezone()),
            cost=cost_segment(self.summary.cost),
            bypass=self.session.permissions.bypass,
        )

    def set_activity(self, text: str) -> None:
        """Status line while a task runs: running glyph, activity, elapsed time (tick refreshes)."""
        self._activity = text
        self.render_activity()

    def activity_line(self) -> str:
        took = elapsed(time.monotonic() - self._turn_started) if self._turn_started else ""
        parts = [f"{g.RUNNING} {self._activity or copy.ACTIVITY_THINKING}"]
        return " · ".join([*parts, took] if took else parts)

    def render_activity(self) -> None:
        self.set_status(self.activity_line())

    def set_job(self, step: str) -> None:
        """Slow command progress in the status line: step text and elapsed time."""
        self._job_step = step
        self.render_job()

    def render_job(self) -> None:
        if not self._job_started or self.busy:
            return  # an agent turn owns the status line
        took = elapsed(time.monotonic() - self._job_started)
        self.set_status(f"{g.RUNNING} {self._job_step} · {took}")

    def set_status(self, text: str) -> None:
        """Persistent state only (running, waiting, last result); passing remarks use `notice`."""
        self.query_one("#status", Static).update(Text(text))

    def idle_status(self) -> str:
        """The status line when nothing transient owns it."""
        if self.busy:
            return self.activity_line()
        return self._last_result

    def refresh_infobar(self) -> None:
        """Sections are fitted to the width; the key hint shows only if room is left."""
        keys = self.keys_hint()
        markup, used = fit(self.footer_segments(), self.size.width)
        self.query_one("#infobar", Static).update(markup)
        self.query_one("#keys", Static).display = self.size.width - used - 2 >= len(keys)

    def fit_footer(self) -> None:
        self.refresh_infobar()

    async def refresh_status_info(self) -> None:
        """Context window and account limits (may hit the network, so it runs in the background)."""
        try:
            self._model_info = await self.session.model_info()
            self._limit_windows = await self.session.limits()
        except Exception:  # without the info the section stays hidden; the chat is unaffected
            return
        self.refresh_infobar()

    def tick(self) -> None:
        """While a task runs, the summary counters and status time advance every second."""
        if self.busy:
            self.refresh_summary()
            if self._activity:
                self.render_activity()
        elif self._job_started:
            self.render_job()
