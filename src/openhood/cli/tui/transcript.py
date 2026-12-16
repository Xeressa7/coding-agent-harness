"""Conversation column: replies, tool rows, groups, scrolling."""

import time

from textual.containers import VerticalScroll
from textual.content import Content
from textual.widgets import Button

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.diff_view import diff_block, edit_diff
from openhood.cli.tool_rows import (
    RowView,
    error_summary,
    exploration_kind,
    full_command,
    running_view,
)
from openhood.cli.tui.statusbar import StatusMixin
from openhood.cli.tui.widgets import (
    ChatMessage,
    ErrorCard,
    LoneRow,
    ThoughtBlock,
    ToolGroup,
    ToolLine,
    ToolRow,
    TurnNote,
)
from openhood.messages import ToolCall

DETAIL_DIFF_LINES = 80  # diff rows kept in an expanded transcript row


class TranscriptMixin(StatusMixin):
    """Rows and messages of the chat."""

    def show_latest(self, _: float = 0) -> None:
        """The "latest" button shows only while the reader is not at the end of the chat."""
        chat = self.query_one("#conversation", VerticalScroll)
        self.query_one("#latest", Button).display = chat.scroll_y < chat.max_scroll_y - 1
        self.sync_actions()

    def new_reply(self) -> ChatMessage:
        """A reply message; the first of a task is the agent's, later ones continue it."""
        message = ChatMessage("" if self._replied_this_turn else copy.ROLE_AGENT)
        self._replied_this_turn = True
        return message

    async def add_tool_line(self, view: RowView) -> ToolLine:
        """One-line tool trace in the chat (says what happened while the flow panel is hidden)."""
        line = ToolLine(view)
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
        view = running_view(call, summary, self.session.root)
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
            command = full_command(call, self.session.root)
            if kind is None:
                row: ToolLine | ToolRow = ToolRow(view, source, self.edit_detail(call), command)
            else:
                row = ToolRow(view, source, None, command) if source or command else ToolLine(view)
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
        line = ToolLine(view)
        await group.add(line)
        return line, group

    def edit_detail(self, call: ToolCall) -> Content | None:
        """Expanded body of an edit/write row: its diff (read before the tool runs)."""
        rows = edit_diff(call, self.session.root)
        return diff_block(rows, limit=DETAIL_DIFF_LINES) if rows else None

    async def promote_lone(self) -> ToolGroup:
        """A second read-only call arrived: the waiting row becomes the group's first member."""
        lone = self._lone
        assert lone is not None
        group = self._group = ToolGroup(lone.started)
        await self.query_one("#conversation", VerticalScroll).mount(group, before=lone.row)
        if isinstance(lone.row, ToolRow) and lone.row.thought:
            await group.add(ThoughtBlock(lone.row.thought, collapsed=True, done=True))
        moved = ToolLine(lone.row.view)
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
        body = error_summary(copy.error_text(error, self.session.root), self.session.root)
        await self.query_one("#conversation", VerticalScroll).mount(ErrorCard(body))

    async def show_turn_note(self, glyph: str, text: str, *, state: str = "done") -> None:
        """The closing line of a task: done with its time, or the reason it did not finish."""
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(
            TurnNote(glyph, text, state=state)
        )

    async def show_harness_note(self, text: str) -> None:
        """One dim line in the chat: a layer stepped in (the flow panel keeps the same line)."""
        self.close_group()
        note = TurnNote(g.INTERVENTION, text, state="running")
        note.add_class("harness-note")
        await self.query_one("#conversation", VerticalScroll).mount(note)

    async def reset_conversation(self, transcript: tuple[tuple[str, str], ...]) -> None:
        """New or resumed session: the screen shows that session's conversation."""
        conversation = self.query_one("#conversation", VerticalScroll)
        for child in list(conversation.children):
            if child.id != "welcome":  # messages, rows, groups, thoughts, notes, error cards
                await child.remove()
        await self.query(".flow-entry").remove()
        self._tool_entries.clear()
        self.close_group()
        self.summary.reset()
        self.refresh_summary()
        for role, text in transcript:
            kind = "user" if role in ("user", copy.ROLE_USER) else "agent"
            label = {"user": copy.ROLE_USER, "agent": copy.ROLE_AGENT}.get(role, role)
            await conversation.mount(ChatMessage(label, text, kind=kind))
        self.query_one("#welcome").display = not transcript
        self.query_one("#flow-empty").display = True
        self._turn_number = sum(role in ("user", copy.ROLE_USER) for role, _ in transcript)
        self.turn_failed = False
        self._retry = None
        self._turn_error = None
        self.report = None

    def action_toggle_output(self) -> None:
        """Ctrl+O: the last tool row or group opens (its output, diff or thinking) or closes."""
        if self.screen is not self.screen_stack[0]:
            return
        for widget in reversed(list(self.query_one("#conversation").children)):
            if isinstance(widget, ToolGroup) or (isinstance(widget, ToolRow) and widget.expandable):
                widget.collapsed = not widget.collapsed
                return
        self.notice(copy.TOAST_NO_OUTPUT, timeout=2)

    def action_latest(self) -> None:
        self.query_one("#conversation", VerticalScroll).scroll_end(animate=False, immediate=True)

    def page_target(self) -> VerticalScroll:
        block = self.permission_block
        if block is not None:
            return block.query_one("#permission-scroll", VerticalScroll)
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
