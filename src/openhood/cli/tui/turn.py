"""One agent task: event loop, end of turn, stop."""

import asyncio
import time
from contextlib import aclosing
from datetime import UTC, datetime

from rich.text import Text
from textual.containers import VerticalScroll
from textual.markup import escape
from textual.widgets import Static, TextArea

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    refine_choice,
    refine_picker,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.diff_view import diff_markup, edit_diff, stat_text
from openhood.cli.inspector import (
    code_blocks_summary,
    compaction_summary,
    intervention_summary,
    seconds,
    visible_items,
)
from openhood.cli.live import Incoming
from openhood.cli.render import plan_lines
from openhood.cli.summary import elapsed
from openhood.cli.tool_rows import (
    output_excerpt,
    row_glyph,
    row_text,
)
from openhood.cli.tui.commands_ui import CommandsMixin
from openhood.cli.tui.composer import attachment_note
from openhood.cli.tui.permission import PermissionDialog
from openhood.cli.tui.pickers import InfoScreen, KeyScreen, PickerScreen
from openhood.cli.tui.widgets import ChatMessage, SuggestList, ToolRow
from openhood.core.events import (
    CodeBlocksSaved,
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    PromptRefined,
    QuestionAsked,
    Steered,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ImageAttachment

STOPPED_NOTE = f"{g.WARN} {copy.STOPPED}"


class TurnMixin(CommandsMixin):
    """Agent turn."""

    async def start_turn(
        self,
        question: str,
        task: str | None = None,
        *,
        images: tuple[ImageAttachment, ...] | None = None,
        note: str | None = None,
        show: bool = True,
        incoming: Incoming | None = None,
    ) -> bool:
        """Starts a task; the screen shows `question`, the agent gets `task` (same if omitted).

        incoming: turn of an outside message; the draft is left alone and the sender gets the
        result when the turn ends. It is approved here once the turn can start, else rejected.

        images/note: for a steer that became the next task (note: the card's attachment list);
        the draft and attachments are kept, the editor is untouched. On a retry the card is already
        in the chat (`retry_last`): it is not drawn again."""
        editor = self.query_one(ComposeInput)
        if self.busy:
            if incoming is not None:
                incoming.decide(False, copy.LIVE_BUSY)
            self.notice(copy.TOAST_BUSY, timeout=2)
            return False
        queued = note is not None
        attached = editor.attachments() if incoming is None and show and not queued else []
        if images is None:
            images = tuple(image for _, image in attached)
        if images and await self.session.image_support() is False:
            self.notice(copy.toast_no_images(self.session.model), severity="warning")
            return False
        if incoming is not None:
            incoming.decide(True)
        self.busy = True
        self.turn_failed = False
        self._last_result = ""
        self._retry = None
        self._turn_input = (question, task, images)
        self._turn_error = None
        self._active_question = question
        self._active_events = []
        self._turn_number += 1
        if show and incoming is None and not queued:
            editor.clear()
            editor.clear_attachments()
            editor.focus()
        if incoming is not None:
            self._external = incoming
            self._external_started = time.monotonic()
        self.query_one("#welcome").display = False
        self.query_one("#flow-empty").display = False
        # Register the worker without waiting for the draw; a stop must not hit the previous task.
        role = copy.ROLE_USER if incoming is None else copy.role_external(incoming.sender)
        user_mounted = (
            self.query_one("#conversation", VerticalScroll).mount(
                ChatMessage(role, question + (note or attachment_note(attached)), kind="user")
            )
            if show
            else None
        )

        async def turn() -> None:
            if user_mounted is not None:
                await user_mounted
            await self.consume(task if task is not None else question, images)

        self._turn = self.run_worker(
            turn,
            name="agent-turn",
            group="agent",
            exit_on_error=False,
        )
        return True

    async def consume(self, question: str, images: tuple[ImageAttachment, ...] = ()) -> None:
        events_seen = self._active_events
        finished = False
        self._reply = None
        try:
            async with aclosing(self.agent.run(question, images)) as stream:
                send: bool | str | None = None
                while True:
                    try:
                        event = await stream.asend(send)
                    except StopAsyncIteration:
                        break
                    send = None
                    self.session_log.write(event)
                    events_seen.append(event)
                    self.summary.update(event)
                    self.refresh_summary()
                    match event:
                        case TaskStarted():
                            self.close_group()
                            self._replied_this_turn = False
                            self._turn_started = time.monotonic()
                            await self.add_flow(copy.flow_task(self._turn_number))
                        case ModelStarted(step=step):
                            self._reply = None
                            self._thought = None
                            self._last_thought = None
                            self.set_activity(copy.ACTIVITY_THINKING)
                            running = f"{g.RUNNING} {copy.flow_model(step)}"
                            self._model_entry = await self.add_flow(running)
                        case ModelTextDelta(text=text):
                            if self._reply is None:
                                self.close_group()
                                self._reply = self.new_reply()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._reply
                                )
                            self.set_activity(copy.ACTIVITY_WRITING)
                            await self._reply.append_delta(text)
                        case ModelReasoningDelta(text=text):
                            if self._thought is None:
                                if self.session.thinking == "open":
                                    self.close_group()  # open thinking reads inline, in order
                                self._thought = self.new_thought()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._thought, before=self._reply
                                )
                            self.set_activity(copy.ACTIVITY_THINKING)
                            self._thought.append(text)
                        case ModelReplied(
                            step=step, text=text, duration_seconds=duration, reasoning=reasoning
                        ):
                            if self._thought is None and reasoning:
                                # No streaming: the summary comes with the reply.
                                self._thought = self.new_thought(reasoning, done=True)
                                if self.session.thinking == "open":
                                    self.close_group()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._thought, before=self._reply
                                )
                            elif self._thought is not None:
                                self._thought.finish()
                            self._last_thought = self._thought
                            self._thought = None
                            if self._reply is None and text:
                                self.close_group()
                                self._reply = self.new_reply()
                                await self.query_one("#conversation", VerticalScroll).mount(
                                    self._reply
                                )
                            if self._reply is not None:
                                await self._reply.finish(text)
                            done = f"{g.OK} {copy.flow_model(step)}" + (
                                f" · {seconds(duration)}" if duration and duration >= 0.1 else ""
                            )
                            self.refresh_infobar()  # cost grows with every reply
                            if self._model_entry is not None:
                                self._model_entry.update(Text(done))
                                self._model_entry = None
                            else:
                                await self.add_flow(done)
                        case PermissionRequested(call=call, summary=summary):
                            self.set_status(f"{g.ASK} {copy.ACTIVITY_WAITING_PERMISSION}")
                            await self.add_flow(f"{g.ASK} {copy.tool_verb(call.name, 'ask')}")
                            self.alert(copy.ACTIVITY_WAITING_PERMISSION)
                            # Detail shows only in the window.
                            rows = edit_diff(call, self.session.root)
                            diff = (
                                f"[$text-muted]{stat_text(rows)}[/]\n" + diff_markup(rows)
                                if rows
                                else None
                            )
                            choice = await self.push_screen_wait(
                                PermissionDialog(call, summary, diff=diff, root=self.session.root)
                            )
                            if choice == "always":
                                self.agent.permissions.grant(call.name)
                            send = choice != "deny"
                        case PromptRefined() if self.session.permissions.bypass:
                            send = None  # no picker: the English version, the first choice
                        case PromptRefined():
                            self.set_status(f"{g.ASK} {copy.ACTIVITY_WAITING_CHOICE}")
                            picked = await self.push_screen_wait(PickerScreen(refine_picker(event)))
                            send = refine_choice(event, picked.value if picked else None)
                        case QuestionAsked() if self.session.permissions.bypass:
                            send = None  # no answer: the model states its own assumption
                        case QuestionAsked(question=question, options=options):
                            await self.add_flow(f"{g.ASK} {question}")
                            self.alert(copy.ACTIVITY_WAITING_ANSWER)
                            send = await self.ask_inline(question, options)
                        case ToolStarted(call=call, summary=summary):
                            self.set_activity(copy.activity_tool(call.name))
                            line, group = await self.add_tool_row(call, summary)
                            self._tool_entries[call.id] = (
                                await self.add_flow(
                                    f"{g.RUNNING} {copy.tool_verb(call.name, 'running')}"
                                ),
                                line,
                                group,
                            )
                        case ToolFinished(
                            call=call,
                            result=result,
                            duration_seconds=duration,
                            details=details,
                        ):
                            root = self.session.root
                            entry, line, group = self._tool_entries.pop(call.id, (None, None, None))
                            # The flow panel is narrow: command/path show only in the chat row.
                            flow_text = Text(
                                row_text(event, root, with_action=False)
                                + (
                                    f"\n  {seconds(duration)}"
                                    if duration and duration >= 0.1
                                    else ""
                                )
                            )
                            # Shown only above half a second; shorter means nothing in the chat.
                            took = (
                                f" · {elapsed(duration)}"
                                if duration is not None and duration >= 0.5
                                else ""
                            )
                            line_text = Text(
                                f"{row_text(event, root)}{took}", no_wrap=True, overflow="ellipsis"
                            )
                            if entry is None or line is None:
                                entry = await self.add_flow("")
                                line = await self.add_tool_line("")
                            entry.update(flow_text)
                            line.set_text(line_text)
                            if (
                                isinstance(line, ToolRow)
                                and group is None
                                and (result.is_error or not line.has_detail)
                            ):
                                line.set_detail(escape(output_excerpt(result.content, root)))
                            line.set_class(result.is_error, "tool-error")
                            line.set_class(row_glyph(event) == g.WARN, "tool-warn")
                            if group is not None:
                                group.errors += result.is_error
                                group.last = time.monotonic()
                                group.refresh_title()
                            if call.name == "bash":
                                # A persistent `cd` moves the folder: refresh the info bar.
                                self.refresh_infobar()
                            if call.name == "update_plan" and not result.is_error:
                                await self.add_flow(
                                    copy.FLOW_PLAN + "\n" + "\n".join(plan_lines(details))
                                )
                        case Steered(step=step, text=text):
                            self.close_group()
                            await self.acknowledge_steer(text)
                            await self.add_flow(f"{g.STEER} {copy.flow_steered(step)}")
                        case CodeBlocksSaved():
                            await self.add_flow(f"{g.OK} {code_blocks_summary(event)}")
                        case HarnessIntervened():
                            note = intervention_summary(event)
                            await self.add_flow(f"{g.INTERVENTION} {copy.APP_NAME} · {note}")
                        case ContextCompacted():
                            await self.add_flow(
                                f"{g.INTERVENTION} {copy.APP_NAME} · {compaction_summary(event)}"
                            )
                        case TaskFinished(reason=reason):
                            finished = True
                            self._activity = ""
                            self.alert(copy.label_of(copy.FINISH_LABELS, reason))
                            self.run_worker(
                                self.refresh_status_info(), group="status-info", exit_on_error=False
                            )
                            if reason in {"cancelled", "error"}:
                                self.turn_failed = True
                            if reason == "error":
                                self._turn_error = event.error or ""
                            entry = Static(
                                self.pairs_text(
                                    [(str(k), str(v)) for k, v in visible_items(events_seen)]
                                ),
                                classes="flow-entry",
                            )
                            await self.query_one("#flow", VerticalScroll).mount(entry)
                            took = elapsed(time.monotonic() - self._turn_started)
                            self._last_result = {
                                "done": f"{g.OK} {copy.DONE} · {took}",
                                "step_limit": f"{g.WARN} {copy.step_limit_status(event.steps)}",
                                "cancelled": STOPPED_NOTE,
                                "error": "",  # the error card says it, once
                            }[reason]
                            self.set_status(self._last_result)
                        case ContextAssembled():
                            pass  # too big for a terminal; stays in the log and the HTML inspection
        except asyncio.CancelledError:
            if not finished:
                self._record_cancelled_turn(question, events_seen)
                self.turn_failed = True
                self._last_result = STOPPED_NOTE
                self.set_status(self._last_result)
            raise
        except Exception as exc:
            self.turn_failed = True
            if not finished:
                self._turn_error = exc
                self._last_result = ""
                self.set_status("")
        finally:
            await self.end_turn(question)

    async def end_turn(self, question: str) -> None:
        """Turn is over (done, stopped or errored): the session stays usable either way."""
        if self._reply is not None:
            await self._reply.close_stream()
            if self.turn_failed:
                self._reply.query_one(".message-role", Static).update(Text(copy.ROLE_AGENT_PARTIAL))
        if self._turn_error is not None:
            self._retry = self._turn_input
            await self.show_turn_error(self._turn_error)
        elif self.turn_failed:
            await self.show_turn_note(STOPPED_NOTE)
        self.busy = False
        self.finish_external()
        if self._active_question == question:
            self._active_question = None
            self._active_events = []
        if self.turn_failed and self._pending:
            self._hold_pending = True
            self.notice(copy.toast_held(len(self._pending)), severity="warning")
        self.pump_idle()

    def _record_cancelled_turn(self, question: str, events_seen: list[Event]) -> None:
        if not any(isinstance(event, TaskStarted) for event in events_seen):
            started = TaskStarted(
                task=question,
                model=self.model_label,
                timestamp=datetime.now(UTC),
            )
            self.session_log.write(started)
            events_seen.append(started)
        if any(isinstance(event, TaskFinished) for event in events_seen):
            return
        steps = max(
            (event.step for event in events_seen if isinstance(event, ModelStarted)),
            default=0,
        )
        finished = TaskFinished(
            reason="cancelled",
            steps=steps,
            timestamp=datetime.now(UTC),
        )
        self.session_log.write(finished)
        events_seen.append(finished)

    async def action_interrupt(self) -> None:
        """Ctrl+C, Linux style: copies the selection first, then stops the task,
        then clears the draft; pressed twice in a row while idle it quits."""
        focused = self.focused
        selected = (
            focused.selected_text if isinstance(focused, TextArea) else None
        ) or self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify(copy.toast_copied(len(selected)), timeout=2)
            return
        if self.screen is not self.screen_stack[0] or self.busy:
            await self.action_stop()
            return
        editor = self.query_one(ComposeInput)
        if editor.text:
            editor.clear()
            self.notice(copy.TOAST_DRAFT_CLEARED, timeout=3)
            return
        now = time.monotonic()
        if now - self._last_interrupt < self.QUIT_WINDOW_SECONDS:
            await self.action_quit()
            return
        self._last_interrupt = now
        self.notice(copy.TOAST_QUIT_AGAIN, timeout=2)

    async def action_stop(self) -> None:
        if isinstance(self.screen, PermissionDialog):
            self.screen.dismiss("deny")  # Esc izin penceresinde "reddet" demektir
            return
        if isinstance(self.screen, (PickerScreen, KeyScreen, InfoScreen)):
            self.screen.dismiss(None)
            return
        if self.query_one("#suggest", SuggestList).display:
            self._suggest_dismissed = self.query_one(ComposeInput).text
            self.hide_suggestions()
            return
        if not self.busy and self.job is not None and self.job.is_running:
            self.job.cancel()
            self._job_started = 0.0
            self.notice(copy.TOAST_COMMAND_STOPPED, timeout=3)
            return
        if self.busy and self._turn is not None:
            self._turn.cancel()
            await self.wait_turn()
            # A coroutine cancelled before it starts never enters consume()'s finally block.
            if self.busy:
                question = self._active_question or ""
                if self._active_question is not None:
                    self._record_cancelled_turn(self._active_question, self._active_events)
                self.turn_failed = True
                self._last_result = STOPPED_NOTE
                self.set_status(self._last_result)
                await self.end_turn(question)

    async def action_quit(self) -> None:
        await self.action_stop()
        self.exit()
