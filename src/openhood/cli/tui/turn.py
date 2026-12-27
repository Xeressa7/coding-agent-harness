"""One agent task: event loop, end of turn, stop."""

import asyncio
import time
from contextlib import aclosing
from dataclasses import replace
from datetime import UTC, datetime

from rich.text import Text
from textual.containers import VerticalScroll
from textual.content import Content
from textual.widgets import Static, TextArea

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import (
    refine_choice,
    refine_picker,
)
from openhood.cli.compose import ComposeInput
from openhood.cli.diff_view import diff_block, edit_diff
from openhood.cli.inspector import (
    code_blocks_summary,
    compaction_summary,
    intervention_summary,
    seconds,
    visible_items,
)
from openhood.cli.live import Incoming
from openhood.cli.render import plan_lines
from openhood.cli.safe_text import safe_display
from openhood.cli.summary import elapsed
from openhood.cli.tool_rows import (
    call_target,
    finished_view,
    is_blocked,
    output_excerpt,
    row_glyph,
    row_text,
    shorten,
)
from openhood.cli.tui.commands_ui import CommandsMixin
from openhood.cli.tui.composer import attachment_note
from openhood.cli.tui.layers import LayerScreen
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
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.messages import ImageAttachment

# Layers whose lines stay in the flow panel: the step limit has its own closing note, retries and
# output limits fire often and say little. A checkpoint is not an intervention at all.
FLOW_ONLY_LAYERS = frozenset({"step_limit", "retry", "output_limit", "output_spill"})
PARTS_INTERVAL = 0.5  # seconds between looks at background parts while no turn runs
NOTE_CHARS = 200  # a harness note stays one dim line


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
        retry: bool = False,
    ) -> bool:
        """Starts a task; the screen shows `question`, the agent gets `task` (same if omitted).

        incoming: turn of an outside message; the draft is left alone and the sender gets the
        result when the turn ends. It is approved here once the turn can start, else rejected.

        images/note: for a steer that became the next task (note: the card's attachment list);
        the draft and attachments are kept, the editor is untouched. On a retry the card is already
        in the chat (`retry_last`): it is not drawn again, and the failed attempt's copy of the
        message leaves the history so the model sees it once."""
        editor = self.query_one(ComposeInput)
        if self.busy or self.job_running:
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
            if retry:
                self.session.drop_unanswered(task if task is not None else question)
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
        self._task_finished = False
        self._reply = None
        try:
            async with aclosing(self.agent.run(question, images)) as stream:
                send: bool | str | None = None
                while True:
                    try:
                        event = await stream.asend(send)
                    except StopAsyncIteration:
                        break
                    self.session_log.write(event)
                    events_seen.append(event)
                    self.summary.update(event)
                    self.refresh_summary()
                    send = await self.handle_event(event, events_seen)
        except asyncio.CancelledError:
            if not self._task_finished:
                self._record_cancelled_turn(question, events_seen)
                self.turn_failed = True
            raise
        except Exception as exc:
            self.turn_failed = True
            if not self._task_finished:
                self._turn_error = exc
        finally:
            await self.end_turn(question)

    async def handle_event(self, event: Event, events_seen: list[Event]) -> bool | str | None:
        """Draws one agent event; the return value is the answer sent back to the agent."""
        match event:
            case TaskStarted():
                await self.on_task_started()
            case ModelStarted():
                await self.on_model_started(event)
            case ModelTextDelta():
                await self.on_text_delta(event)
            case ModelReasoningDelta():
                await self.on_reasoning_delta(event)
            case ModelReplied():
                await self.on_replied(event)
            case PermissionRequested():
                return await self.on_permission(event)
            case PromptRefined():
                return await self.on_refinement(event)
            case QuestionAsked():
                return await self.on_question(event)
            case ToolStarted():
                await self.on_tool_started(event)
            case ToolFinished():
                await self.on_tool_finished(event)
            case Steered():
                self.close_group()
                await self.acknowledge_steer(event.text)
                await self.add_flow(f"{g.STEER} {copy.flow_steered(event.step)}")
            case SubagentPart():
                await self.on_part(event)
            case CodeBlocksSaved():
                await self.add_flow(f"{g.OK} {code_blocks_summary(event)}")
            case HarnessIntervened():
                note = f"{copy.APP_NAME} · {intervention_summary(event)}"
                await self.add_flow(f"{g.INTERVENTION} {note}")
                if (
                    event.is_intervention
                    and event.layer not in FLOW_ONLY_LAYERS
                    and not (event.layer == "loop_guard" and event.action == "block")  # row says it
                ):
                    await self.show_harness_note(shorten(note, NOTE_CHARS))
            case ContextCompacted():
                note = f"{copy.APP_NAME} · {compaction_summary(event)}"
                await self.add_flow(f"{g.INTERVENTION} {note}")
                await self.show_harness_note(note)
            case TaskFinished():
                await self.on_task_finished(event, events_seen)
            case ContextAssembled():
                pass  # too big for a terminal; stays in the log and the HTML inspection
        return None

    async def on_task_started(self) -> None:
        self.close_group()
        self._replied_this_turn = False
        self._turn_started = time.monotonic()
        await self.add_flow(copy.flow_task(self._turn_number))

    async def on_model_started(self, event: ModelStarted) -> None:
        self._reply = None
        self._thought = None
        self._last_thought = None
        self.set_activity(copy.ACTIVITY_THINKING)
        running = f"{g.RUNNING} {copy.flow_model(event.step)}"
        self._model_entry = await self.add_flow(running)

    async def mount_reply(self) -> ChatMessage:
        """The reply message of this step, mounted at the end of the chat."""
        self.close_group()
        self._reply = self.new_reply()
        await self.query_one("#conversation", VerticalScroll).mount(self._reply)
        return self._reply

    async def on_text_delta(self, event: ModelTextDelta) -> None:
        reply = self._reply if self._reply is not None else await self.mount_reply()
        self.set_activity(copy.ACTIVITY_WRITING)
        await reply.append_delta(event.text)

    async def on_reasoning_delta(self, event: ModelReasoningDelta) -> None:
        if self._thought is None:
            if self.session.thinking == "open":
                self.close_group()  # open thinking reads inline, in order
            self._thought = self.new_thought()
            await self.query_one("#conversation", VerticalScroll).mount(
                self._thought, before=self._reply
            )
        self.set_activity(copy.ACTIVITY_THINKING)
        self._thought.append(event.text)

    async def on_replied(self, event: ModelReplied) -> None:
        if event.side:  # a job's call: counted by the infobar, nothing to show
            self.refresh_infobar()
            return
        if self._thought is None and event.reasoning:
            # No streaming: the summary comes with the reply.
            self._thought = self.new_thought(event.reasoning, done=True)
            if self.session.thinking == "open":
                self.close_group()
            await self.query_one("#conversation", VerticalScroll).mount(
                self._thought, before=self._reply
            )
        elif self._thought is not None:
            self._thought.finish()
        self._last_thought = self._thought
        self._thought = None
        if self._reply is None and event.text:
            await self.mount_reply()
        if self._reply is not None:
            await self._reply.finish(event.text)
        duration = event.duration_seconds
        done = f"{g.OK} {copy.flow_model(event.step)}" + (
            f" · {seconds(duration)}" if duration and duration >= 0.1 else ""
        )
        self.refresh_infobar()  # cost grows with every reply
        if self._model_entry is not None:
            self._model_entry.update(Text(done))
            self._model_entry = None
        else:
            await self.add_flow(done)

    async def on_permission(self, event: PermissionRequested) -> bool:
        call = event.call
        self.set_status("")  # the permission block says what is asked
        await self.add_flow(f"{g.ASK} {copy.tool_verb(call.name, 'ask')}")
        self.alert(copy.ACTIVITY_WAITING_PERMISSION)
        # The detail shows only in the permission block.
        rows = edit_diff(call, self.session.root)
        diff = diff_block(rows) if rows else None
        choice = await self.ask_permission(call, event.summary, diff=diff)
        self.restore_status()
        if choice == "always":
            self.session.grant(call.name)
        return choice != "deny"

    async def on_refinement(self, event: PromptRefined) -> bool | str | None:
        if self.session.permissions.bypass:
            return None  # no picker: the English version, the first choice
        self.set_status(f"{g.ASK} {copy.ACTIVITY_WAITING_CHOICE}")
        picked = await self.push_screen_wait(PickerScreen(refine_picker(event)))
        self.restore_status()
        return refine_choice(event, picked.value if picked else None)

    async def on_question(self, event: QuestionAsked) -> str | None:
        guided = bool(event.guided)  # every question of a guided process is asked
        if self.session.permissions.bypass and not guided:
            return None  # no answer: the model states its own assumption
        await self.add_flow(f"{g.ASK} {event.question}")
        self.alert(copy.ACTIVITY_WAITING_ANSWER)
        answer = await self.ask_inline(event.question, event.options, event.why or "")
        self.restore_status()
        return answer

    async def on_tool_started(self, event: ToolStarted) -> None:
        call = event.call
        self.set_activity(copy.activity_tool(call_target(call, self.session.root)))
        line, group = await self.add_tool_row(call, event.summary)
        entry = await self.add_flow(f"{g.RUNNING} {copy.tool_verb(call.name, 'running')}")
        self._tool_entries[call.id] = (entry, line, group)

    async def show_idle_parts(self) -> None:
        """Background parts go on after the turn: how they end shows in the chat, not only at
        the next message. During a turn the turn itself shows them."""
        if self.busy or not self.session.parts_busy:
            return
        for event in self.session.flush_parts():
            await self.on_part(event)
            if event.phase not in ("started", "progress"):
                line = copy.part_line(
                    event.role, event.title, event.phase, event.result, event.denials
                )
                await self.show_harness_note(shorten(safe_display(line), NOTE_CHARS))

    async def on_part(self, event: SubagentPart) -> None:
        """A sub-agent moved: its running row says what it is doing."""
        if event.phase in ("started", "progress"):
            action = safe_display(event.action)
            found = self._tool_entries.get(event.call_id)
            if found is not None and not event.background:
                line = found[1]
                note = copy.part_note(event.role, action, event.steps, event.cost_usd)
                line.set_view(replace(line.view, note=note))
                self.set_activity(copy.part_activity(event.role, action))
        if event.phase != "progress":
            line_text = copy.part_line(
                event.role, event.title, event.phase, event.result, event.denials
            )
            await self.add_flow(f"{g.INTERVENTION} {safe_display(line_text)}")

    async def on_tool_finished(self, event: ToolFinished) -> None:
        call, result, duration = event.call, event.result, event.duration_seconds
        root = self.session.root
        entry, line, group = self._tool_entries.pop(call.id, (None, None, None))
        # The flow panel is narrow: command/path show only in the chat row.
        flow_text = Text(
            row_text(event, root, with_action=False)
            + (f"\n  {seconds(duration)}" if duration and duration >= 0.1 else "")
        )
        # Shown only above half a second; shorter means nothing in the chat.
        took = elapsed(duration) if duration is not None and duration >= 0.5 else ""
        view = finished_view(event, root, took)
        if entry is None or line is None:
            entry = await self.add_flow("")
            line = await self.add_tool_line(view)
        entry.update(flow_text)
        line.set_view(view)
        if isinstance(line, ToolRow) and group is None and (result.is_error or not line.has_detail):
            line.set_detail(Content(output_excerpt(result.content, root)))
        line.set_class(result.is_error and not is_blocked(event), "tool-error")
        line.set_class(row_glyph(event) == g.WARN, "tool-warn")
        if group is not None:
            group.errors += result.is_error and not is_blocked(event)
            group.last = time.monotonic()
            group.refresh_title()
        if call.name == "bash":
            # A persistent `cd` moves the folder: refresh the info bar.
            self.refresh_infobar()
        if call.name == "update_plan" and not result.is_error:
            await self.add_flow(copy.FLOW_PLAN + "\n" + "\n".join(plan_lines(event.details)))

    async def on_task_finished(self, event: TaskFinished, events_seen: list[Event]) -> None:
        reason = event.reason
        self._task_finished = True
        self._activity = ""
        self.alert(copy.label_of(copy.FINISH_LABELS, reason))
        self.run_worker(self.refresh_status_info(), group="status-info", exit_on_error=False)
        if reason in {"cancelled", "error"}:
            self.turn_failed = True
        if reason == "error":
            self._turn_error = event.error or ""
        entry = Static(
            self.pairs_text([(str(k), str(v)) for k, v in visible_items(events_seen)]),
            classes="flow-entry",
        )
        await self.query_one("#flow", VerticalScroll).mount(entry)
        took = elapsed(time.monotonic() - self._turn_started)
        if reason == "done":
            await self.show_turn_note(g.OK, took)
        elif reason == "step_limit":
            await self.show_turn_note(g.WARN, copy.step_limit_status(event.steps), state="warn")
        # cancelled and error close in end_turn: a note, or the error card

    async def end_turn(self, question: str) -> None:
        """Turn is over (done, stopped or errored): the session stays usable either way."""
        if self._reply is not None:
            await self._reply.close_stream()
        if self._turn_error is not None:
            self._retry = self._turn_input
            await self.show_turn_error(self._turn_error)
        elif self.turn_failed:
            await self.show_turn_note(g.WARN, copy.STOPPED, state="warn")
        self.busy = False
        self.restore_status()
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
        busy = self.busy or self.session.children_running
        if self.screen is not self.screen_stack[0] or busy or self.permission_block:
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
        # A window on top answers first: Esc closes it; it never answers the request below it.
        if isinstance(self.screen, LayerScreen):
            self.screen.cancel()
            return
        if isinstance(self.screen, (PickerScreen, KeyScreen, InfoScreen)):
            self.screen.dismiss(None)
            return
        if self.permission_block is not None:
            self.permission_block.choose("deny")  # Esc on a permission request means deny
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
                await self.end_turn(question)
        if self.session.children_running:  # parts that outlive the task stop with it
            await self.session.stop_children()
            self.notice(copy.CREW_PARTS_STOPPED, timeout=3)

    async def action_quit(self) -> None:
        await self.action_stop()
        self.exit()
