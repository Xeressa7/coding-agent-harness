"""Editor side: submit, queue, suggestions, attachments, questions."""

import asyncio

from rich.text import Text
from textual import on
from textual.app import SuspendNotSupported
from textual.containers import VerticalScroll
from textual.theme import Theme
from textual.widgets import Button, Static, TextArea
from textual.widgets.option_list import Option

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.attachments import human_size
from openhood.cli.commands import (
    Choice,
    Picker,
    is_command,
    matching_commands,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.external_editor import edit_text
from openhood.cli.mentions import match_files, mention_at
from openhood.cli.tool_rows import (
    shorten,
)
from openhood.cli.tui.base import PendingInput
from openhood.cli.tui.pickers import PickerScreen
from openhood.cli.tui.transcript import TranscriptMixin
from openhood.cli.tui.widgets import ChatMessage, SuggestList
from openhood.messages import ImageAttachment
from openhood.tools.ask_user import pick_answer


def attachment_note(attached: list[tuple[str, ImageAttachment]]) -> str:
    """Attachment list under the user message in the chat (Markdown)."""
    if not attached:
        return ""
    lines = [f"- {label} {image.name} · {human_size(image.size)}" for label, image in attached]
    return "\n\n" + "\n".join(lines)


def note_text(markdown: str) -> str:
    """Plain text for a toast: Markdown marks are dropped (toasts do not render Markdown)."""
    return markdown.replace("**", "").replace("`", "")


class ComposerMixin(TranscriptMixin):
    """Input handling."""

    @on(ComposeInput.Submitted)
    async def input_submitted(self, event: ComposeInput.Submitted) -> None:
        await self.submit(event.text)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "latest":
                self.action_latest()
            case _:
                pass

    def answer_question(self, typed: str) -> None:
        """Resolves the pending ask_user question: empty is no answer, a number picks an option."""
        future = self._ask_answer
        if future is None or future.done():
            return
        self.query_one(ComposeInput).clear()
        future.set_result(pick_answer(typed, self._ask_options))

    async def ask_inline(
        self, question: str, options: tuple[str, ...], why: str = ""
    ) -> str | None:
        """The question lands in the chat; the answer comes from the editor (no window).

        While waiting, Enter sends the answer, info commands work and Esc stops the task.
        The answer is appended under the question so the chat reads as one piece.
        """
        hint = copy.ask_hint(bool(options))
        body = question
        if why:
            body += f"\n\n*{why}*"  # its own paragraph, or Markdown glues it to the sentence
        if options:
            body += "\n\n" + "\n".join(f"{i}. {option}" for i, option in enumerate(options, 1))
        body += f"\n\n*{hint}*"
        message = ChatMessage(copy.ROLE_AGENT_ASKING, body, kind="ask")
        self.close_group()
        await self.query_one("#conversation", VerticalScroll).mount(message)
        answer_future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._ask_options = options
        self._ask_answer = answer_future
        self.query_one(ComposeInput).focus()
        # Status says waiting only once the answer path is ready, else an early Enter is lost.
        self.set_status(f"{g.ASK} {copy.ACTIVITY_WAITING_ANSWER}")
        try:
            answer = await answer_future
        finally:
            self._ask_answer = None
            self._ask_options = ()
        suffix = (
            f"\n\n**{copy.ASK_ANSWER}:** {answer}"
            if answer is not None
            else f"\n\n*{copy.ASK_SKIPPED}*"
        )
        await message.finish(body + suffix)
        return answer

    async def submit(self, text: str) -> None:
        if self._ask_answer is not None:
            typed = text.strip()
            if is_command(typed):
                # Info commands also work while a question waits; the rest hit the busy guard.
                await self.run_command(typed)
                return
            self.answer_question(text)
            return
        question = text.strip()
        if not question:
            await self.retry_last()
            return
        self.release_pending()
        editor = self.query_one(ComposeInput)
        editor.prompts.add(question)
        editor.reset_browsing()
        if is_command(question):
            await self.run_command(question)
            return
        if self.busy:
            await self.steer(question)
            return
        if self.job_running:
            await self.queue_message(question)
            return
        await self.start_turn(question)

    async def retry_last(self) -> None:
        """Empty Enter after an error card sends the failed message again (card stays)."""
        if self._retry is None or self.busy or self.job_running:
            return
        question, task, images = self._retry
        await self.start_turn(question, task, images=images, show=False, retry=True)

    def release_pending(self) -> None:
        """The user sent something after a stop: held inputs may run again after it."""
        self._hold_pending = False

    async def steer(self, text: str) -> None:
        """A message sent mid-task waits above the editor as queued; it joins the chat once the
        agent takes it at its next step (Steered).

        If the task ends without taking it, the same text becomes the next task; nothing is retyped.
        Images queue with the message. In an empty editor, Up takes the message back before the
        agent has it.
        """
        editor = self.query_one(ComposeInput)
        attached = editor.attachments()
        images = tuple(image for _, image in attached)
        if images and await self.session.image_support() is False:
            self.notice(copy.toast_no_images(self.session.model), severity="warning")
            return
        if not self.busy:  # the task ended while image support was checked: run it normally
            await self.start_turn(text)
            return
        editor.clear()
        editor.clear_attachments()
        editor.focus()
        self._pending.append(
            PendingInput(text, images, True, attachment_note(attached), tuple(attached))
        )
        self.agent.steer(text, images)
        self.refresh_queue()

    async def queue_message(self, text: str) -> None:
        """A message typed while a slow command works: it waits above the editor and starts the
        task when the command ends (the command is working on the history it would change)."""
        editor = self.query_one(ComposeInput)
        attached = editor.attachments()
        editor.clear()
        editor.clear_attachments()
        editor.focus()
        images = tuple(image for _, image in attached)
        self._pending.append(
            PendingInput(text, images, False, attachment_note(attached), tuple(attached))
        )
        self.refresh_queue()
        self.notice(copy.TOAST_QUEUED_MESSAGE, timeout=3)

    async def acknowledge_steer(self, text: str) -> None:
        """The agent took the steer: it leaves the queue and joins the chat."""
        note = ""
        for index, item in enumerate(self._pending):
            if item.steered and item.text == text:
                note = item.note
                del self._pending[index]
                break
        self.refresh_queue()
        message = ChatMessage(copy.ROLE_USER, text + note, kind="user")
        await self.query_one("#conversation", VerticalScroll).mount(message)

    def refresh_queue(self) -> None:
        """Dim queue preview above the editor; Up takes the last message back."""
        bar = self.query_one("#queue", Static)
        editor = self.query_one(ComposeInput)
        items = list(self._pending)
        editor.queue_waiting = bool(items)
        bar.display = bool(items)
        if not items:
            return
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(copy.queue_header(len(items)))
        for item in items[-3:]:
            first = " ".join(item.text.split())
            text.append(f"\n  {g.STEER if item.steered else g.PENDING} {first}")
        if len(items) > 3:
            text.append(f"\n  {copy.queue_more(len(items) - 3)}")
        bar.update(text)

    @on(ComposeInput.PullQueued)
    def pull_queued(self) -> None:
        if not self._pending:
            return
        item = self._pending[-1]
        if item.steered and not self.agent.unsteer(item.text, item.images):
            self.notice(copy.TOAST_STEER_SENT, severity="warning", timeout=3)
            return
        self._pending.pop()
        editor = self.query_one(ComposeInput)
        editor.load_value(item.text)
        editor.restore_attachments(item.attached)
        self.refresh_queue()

    @on(ComposeInput.AttachmentsChanged)
    @on(TextArea.Changed, "#message-input")
    def show_attachments(self) -> None:
        """Attached images above the message box; an image whose label was deleted drops out."""
        attached = self.query_one(ComposeInput).attachments()
        bar = self.query_one("#attachments", Static)
        bar.display = bool(attached)
        if attached:
            shown = "   ".join(
                f"{g.IMAGE} {copy.attachment_bar_item(label, image.name, human_size(image.size))}"
                for label, image in attached
            )
            bar.update(Text(shown, no_wrap=True))

    @on(TextArea.Changed, "#message-input")
    def update_suggestions(self, event: TextArea.Changed) -> None:
        """`/xx` command and `@xx` file suggestions above the editor; Tab/Enter accepts."""
        self.fit_editor()
        editor = event.text_area
        text = editor.text
        if text == self._suggest_dismissed or self._ask_answer is not None or editor.browsing:
            self.hide_suggestions()
            return
        self._suggest_dismissed = None
        if text.startswith("/") and " " not in text and "\n" not in text:
            found = matching_commands(text)
            items = [(c.name, f"{c.name}  {c.summary.split(';')[0]}") for c in found]
            self.show_suggestions("command", items)
            return
        row, column = editor.cursor_location
        mention = mention_at(editor.document.get_line(row)[:column])
        if mention is not None and self._files:
            paths = match_files(mention[1], self._files)
            self.show_suggestions("file", [(p, p) for p in paths])
            return
        self.hide_suggestions()

    def show_suggestions(self, kind: str, items: list[tuple[str, str]]) -> None:
        if not items:
            self.hide_suggestions()
            return
        popup = self.query_one("#suggest", SuggestList)
        self._suggest_kind = kind
        self._suggest_items = [value for value, _ in items]
        self._suggest_moved = False
        popup.clear_options()
        options: list[Option] = []
        for value, label in items:
            line = Text(no_wrap=True, overflow="ellipsis")
            if kind == "command":
                name, _, summary = label.partition("  ")
                line.append(name)
                line.append(f"  {summary}", style="dim")
            else:
                folder, slash, name = value.rpartition("/")
                line.append(f"{folder}{slash}", style="dim")
                line.append(name)
            options.append(Option(line))
        popup.add_options(options)
        popup.highlighted = 0
        popup.display = True
        self.query_one(ComposeInput).popup_open = True

    def hide_suggestions(self) -> None:
        self._suggest_kind = ""
        self._suggest_items = []
        self.query_one("#suggest", SuggestList).display = False
        self.query_one(ComposeInput).popup_open = False

    @on(ComposeInput.SuggestMove)
    def move_suggestion(self, event: ComposeInput.SuggestMove) -> None:
        popup = self.query_one("#suggest", SuggestList)
        self._suggest_moved = True
        popup.action_cursor_down() if event.delta > 0 else popup.action_cursor_up()

    @on(ComposeInput.SuggestAccept)
    async def accept_suggestion(self, event: ComposeInput.SuggestAccept) -> None:
        editor = self.query_one(ComposeInput)
        popup = self.query_one("#suggest", SuggestList)
        index = popup.highlighted or 0
        if not self._suggest_items:
            return
        value = self._suggest_items[min(index, len(self._suggest_items) - 1)]
        kind = self._suggest_kind
        moved = self._suggest_moved
        self.hide_suggestions()
        if kind == "file":
            row, column = editor.cursor_location
            start = mention_at(editor.document.get_line(row)[:column])
            if start is not None:
                result = editor.replace(f"{value} ", (row, start[0]), (row, column))
                editor.move_cursor(result.end_location)
            return
        text = editor.text
        if event.enter and (text == value or (text == "/" and not moved)):
            await self.submit(editor.value)  # typed in full (or a bare `/`): run as written
            return
        command = next((c for c in matching_commands(value) if c.name == value), None)
        if event.enter and command is not None and not command.usage:
            await self.submit(value)
            return
        editor.load_value(value + " ")

    def fit_editor(self) -> None:
        """The editor grows with its text: one line at least, about 12 at most (less on a short
        terminal), then it scrolls."""
        editor = self.query_one(ComposeInput)
        lines = editor.wrapped_document.height
        high = 4 if self.has_class("compact") else max(3, min(12, (self.size.height - 12) // 2))
        editor.styles.height = min(max(lines, 1), high)

    async def action_history_search(self) -> None:
        """Ctrl+R: search the sent prompts of this project; the choice goes into the editor."""
        if self.screen is not self.screen_stack[0] or self.permission_block is not None:
            return
        editor = self.query_one(ComposeInput)
        entries = editor.prompts.search("")
        if not entries:
            self.notice(copy.TOAST_HISTORY_EMPTY, timeout=3)
            return
        choices = tuple(Choice(value=e, label=shorten(e, 300)) for e in entries[:300])

        def picked(choice: Choice | None) -> None:
            if choice is not None:
                editor.load_value(choice.value)
            editor.focus()

        await self.push_screen(PickerScreen(Picker("history", copy.HISTORY_TITLE, choices)), picked)

    def action_external_edit(self) -> None:
        """Ctrl+G: the draft opens in $VISUAL/$EDITOR (nano or vi if unset); the result returns."""
        if self.screen is not self.screen_stack[0] or self.permission_block is not None:
            return
        editor = self.query_one(ComposeInput)
        try:
            with self.suspend():
                result = edit_text(editor.value)
        except SuspendNotSupported:
            result = edit_text(editor.value)
        if result is None:
            self.notice(copy.TOAST_EDITOR_MISSING, severity="warning")
            return
        editor.load_value(result)
        editor.focus()

    def sync_editor_theme(self, theme: Theme) -> None:
        self.query_one(ComposeInput).theme = theme.name
