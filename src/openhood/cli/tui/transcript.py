"""Conversation column: replies, tool rows, groups, scrolling."""

import time

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Button, Static

from openhood.cli import copy
from openhood.cli.diff_view import diff_markup, edit_diff, stat_text
from openhood.cli.tool_rows import (
    error_summary,
    exploration_kind,
    running_text,
)
from openhood.cli.tui.permission import PermissionDialog
from openhood.cli.tui.statusbar import StatusMixin
from openhood.cli.tui.widgets import (
    ChatMessage,
    ErrorCard,
    LoneRow,
    ThoughtBlock,
    ToolGroup,
    ToolLine,
    ToolRow,
)
from openhood.messages import ToolCall

DETAIL_DIFF_LINES = 80  # diff rows kept in an expanded transcript row


class TranscriptMixin(StatusMixin):
    """Rows and messages of the chat."""

    def show_latest(self, _: float = 0) -> None:
        """The "latest" button shows only while the reader is not at the end of the chat."""
        chat = self.query_one("#conversation", VerticalScroll)
        self.query_one("#latest", Button).display = chat.scroll_y < chat.max_scroll_y - 1

    def new_reply(self) -> ChatMessage:
        """First reply of a task carries the role heading; a continuation after tools does not."""
        message = ChatMessage("" if self._replied_this_turn else copy.ROLE_AGENT)
        if self._replied_this_turn:
            message.add_class("continued")
        self._replied_this_turn = True
        return message

    async def add_tool_line(self, text: str) -> ToolLine:
        """One-line tool trace in the chat (says what happened while the flow panel is hidden)."""
        line = ToolLine(Text(text, no_wrap=True, overflow="ellipsis"))
        await self.query_one("#conversation", VerticalScroll).mount(line)
        return line

    def close_group(self) -> None:
        """The read-only series ended: the next read starts a new one."""
        self._group = None
        self._lone = None

    async def add_tool_row(
        self, call: ToolCall, summary: str
    ) -> tuple[ToolLine | ToolRow, ToolGroup | None]:
        """The call's row in the chat; a second read-only call in a row opens a group.

        In folded thinking mode the step's thinking (when there is no reply text) moves into the
        the group instead of staying a separate row.
        """
        text = Text(
            running_text(call, summary, self.session.root), no_wrap=True, overflow="ellipsis"
        )
        kind = exploration_kind(call, summary)
        thought, self._last_thought = self._last_thought, None
        if self._reply is not None or self.session.thinking != "folded":
            thought = None
        source = thought.source if thought is not None else ""
        if thought is not None:
            await thought.remove()
        conversation = self.query_one("#conversation", VerticalScroll)
        now = time.monotonic()
        if kind is None or (self._group is None and self._lone is None):
            if kind is None:
                self.close_group()
            if kind is None:
                row: ToolLine | ToolRow = ToolRow(text, source, self.edit_detail(call))
            else:
                row = ToolRow(text, source) if source else ToolLine(text)
            await conversation.mount(row)
            if kind is not None:
                self._lone = LoneRow(call.id, row, kind, now)
            return row, None
        group = self._group
        if group is None:
            group = await self.promote_lone()
        if source:
            await group.add(ThoughtBlock(source, collapsed=True, done=True))
        group.counts[kind] += 1
        group.last = now
        group.refresh_title()
        line = ToolLine(text)
        await group.add(line)
        return line, group

    def edit_detail(self, call: ToolCall) -> str:
        """Expanded body of an edit/write row: its diff (read before the tool runs)."""
        rows = edit_diff(call, self.session.root)
        if not rows:
            return ""
        return f"[$text-muted]{stat_text(rows)}[/]\n" + diff_markup(rows, limit=DETAIL_DIFF_LINES)

    async def promote_lone(self) -> ToolGroup:
        """A second read-only call arrived: the waiting row becomes the group's first member."""
        lone = self._lone
        assert lone is not None
        group = self._group = ToolGroup(lone.started)
        await self.query_one("#conversation", VerticalScroll).mount(group, before=lone.row)
        if isinstance(lone.row, ToolRow) and lone.row.thought:
            await group.add(ThoughtBlock(lone.row.thought, collapsed=True, done=True))
        moved = ToolLine(lone.row.text)
        moved.set_class("tool-error" in lone.row.classes, "tool-error")
        moved.set_class("tool-warn" in lone.row.classes, "tool-warn")
        await lone.row.remove()
        await group.add(moved)
        group.counts[lone.kind] += 1
        group.errors += "tool-error" in lone.row.classes
        group.refresh_title()
        self._lone = None
        entry = self._tool_entries.get(lone.call_id)
        if entry is not None:
            self._tool_entries[lone.call_id] = (entry[0], moved, group)
        return group

    def new_thought(self, text: str = "", *, done: bool = False) -> ThoughtBlock:
        return ThoughtBlock(text, collapsed=self.session.thinking == "folded", done=done)

    async def show_turn_error(self, error: str | BaseException) -> None:
        """Error card: one classified line (the raw text stays in the log) and the way on."""
        self.close_group()
        body = error_summary(copy.error_text(error), self.session.root)
        await self.query_one("#conversation", VerticalScroll).mount(ErrorCard(body))

    async def show_turn_note(self, text: str) -> None:
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(
            Static(Text(text), classes="turn-note")
        )

    async def reset_conversation(self, transcript: tuple[tuple[str, str], ...]) -> None:
        """New or resumed session: the screen shows that session's conversation."""
        await self.query(ChatMessage).remove()
        await self.query(".flow-entry").remove()
        await self.query(".tool-line").remove()
        await self.query(ToolGroup).remove()
        await self.query(ThoughtBlock).remove()
        self._tool_entries.clear()
        self.close_group()
        self.summary.reset()
        self.refresh_summary()
        conversation = self.query_one("#conversation", VerticalScroll)
        for role, text in transcript:
            kind = "user" if role in ("user", copy.ROLE_USER) else "agent"
            label = {"user": copy.ROLE_USER, "agent": copy.ROLE_AGENT}.get(role, role)
            await conversation.mount(ChatMessage(label, text, kind=kind))
        self.query_one("#welcome").display = not transcript
        self.query_one("#flow-empty").display = True
        self._turn_number = sum(role in ("user", copy.ROLE_USER) for role, _ in transcript)
        self.turn_failed = False
        self._last_result = ""
        self._retry = None
        self.report = None

    def action_toggle_output(self) -> None:
        """Ctrl+O: the last tool row or group opens (its output, diff or thinking) or closes."""
        if self.screen is not self.screen_stack[0]:
            return
        for widget in reversed(list(self.query_one("#conversation").children)):
            if isinstance(widget, ToolGroup) or (
                isinstance(widget, ToolRow) and (widget.has_detail or widget.thought)
            ):
                widget.collapsed = not widget.collapsed
                return
        self.notice(copy.TOAST_NO_OUTPUT, timeout=2)

    def action_latest(self) -> None:
        self.query_one("#conversation", VerticalScroll).scroll_end(animate=False, immediate=True)

    def page_target(self) -> VerticalScroll:
        if isinstance(self.screen, PermissionDialog):
            return self.screen.query_one("#permission-scroll", VerticalScroll)
        flow = self.query_one("#flow", VerticalScroll)
        return (
            flow
            if self.focused is flow or (self.focused is not None and flow in self.focused.ancestors)
            else self.query_one("#conversation", VerticalScroll)
        )

    def action_page_up(self) -> None:
        self.page_target().scroll_page_up(animate=False)

    def action_page_down(self) -> None:
        self.page_target().scroll_page_down(animate=False)
