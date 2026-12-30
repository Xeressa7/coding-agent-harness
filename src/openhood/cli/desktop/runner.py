"""Runs one task of a session and feeds its events to the view (pure asyncio).

Same contract as the other front ends: `Agent.run()` is driven with `asend()`; a permission
request is answered with a bool, a question with text. The window supplies the two prompts, so the
loop itself can be tested with fake prompts and a scripted model.
"""

import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Literal, Protocol

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.viewmodel import PermissionAsk, QuestionAsk, SessionView
from openhood.core.events import (
    Event,
    ModelStarted,
    PermissionRequested,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
)

PermissionChoice = Literal["allow", "always", "deny"]


class Prompts(Protocol):
    async def ask_permission(self, ask: PermissionAsk) -> PermissionChoice: ...

    async def ask_question(self, ask: QuestionAsk) -> str | None: ...


async def run_task(session: ChatSession, view: SessionView, text: str, prompts: Prompts) -> bool:
    """One task from the user's message to its end; never raises (errors show in the view).

    False when it was stopped or failed."""
    view.add_user(text)
    seen: list[Event] = []
    try:
        async with aclosing(session.agent.run(text)) as stream:
            send: bool | str | None = None
            while True:
                try:
                    event = await stream.asend(send)
                except StopAsyncIteration:
                    break
                send = None
                session.log.write(event)
                seen.append(event)
                view.apply(event)
                if isinstance(event, PermissionRequested):
                    choice = await prompts.ask_permission(PermissionAsk(event.call, event.summary))
                    if choice == "always":
                        session.grant(event.call.name)
                    send = choice != "deny"
                    view.permission = None
                elif isinstance(event, QuestionAsked):
                    answer = await prompts.ask_question(
                        QuestionAsk(event.question, event.options, event.why or "")
                    )
                    view.answer_question()
                    send = answer
    except asyncio.CancelledError:
        _finish_cancelled(session, view, text, seen)
        return False
    except Exception as exc:  # noqa: BLE001 - the window must not crash; the error is shown
        view.running = False
        view.permission = None
        view.question = None
        view.status = copy.error_text(exc)
        view.add_note(view.status, error=True)
        return False
    ends = [e.reason for e in seen if isinstance(e, TaskFinished)]
    return bool(ends) and ends[-1] not in ("cancelled", "error")


def _finish_cancelled(
    session: ChatSession, view: SessionView, text: str, seen: list[Event]
) -> None:
    """The log must stay consistent (a started task has an end), and the view must stop."""
    now = datetime.now(UTC)
    if not any(isinstance(e, TaskStarted) for e in seen):
        session.log.write(TaskStarted(task=text, timestamp=now))
    if not any(isinstance(e, TaskFinished) for e in seen):
        steps = max((e.step for e in seen if isinstance(e, ModelStarted)), default=0)
        finished = TaskFinished(reason="cancelled", steps=steps, timestamp=now)
        session.log.write(finished)
        view.apply(finished)
    else:
        view.running = False
