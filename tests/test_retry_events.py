"""Retry waits reach the session record and stay out of the model time."""

import asyncio
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from openhood.core.agent import Agent
from openhood.core.events import Event, HarnessIntervened, ModelReplied
from openhood.core.permissions import PermissionManager
from openhood.llm.base import LLMClient, LLMError
from openhood.llm.retry import RetryingLLM, RetryPolicy
from openhood.messages import AssistantMessage, Message, ToolSpec
from openhood.tools.base import ToolRegistry

pytestmark = pytest.mark.anyio
POLICY = RetryPolicy(jitter=0)  # no jitter: exact waits


class Flaky:
    def __init__(self, errors: list[BaseException]) -> None:
        self.errors = errors

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        if self.errors:
            raise self.errors.pop(0)
        return AssistantMessage(text="tamam")


async def run(llm: RetryingLLM, root: Path) -> list[Event]:
    tools = ToolRegistry([])
    agent = Agent(llm, tools, "talimat", permissions=PermissionManager(root, tools))
    return [event async for event in agent.run("selam")]


def retrying(errors: list[BaseException], sleep_for: float = 0.0) -> RetryingLLM:
    async def sleep(seconds: float) -> None:
        await asyncio.sleep(sleep_for)

    inner: LLMClient = Flaky(errors)
    return RetryingLLM(inner, POLICY, sleep)


async def test_each_wait_is_recorded_and_not_counted_as_model_time(tmp_path: Path) -> None:
    llm = retrying([LLMError("HTTP 429: slow down", status=429, retry_after=7)], sleep_for=0.25)

    events = await run(llm, tmp_path)

    [note] = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "retry"]
    assert note.action == "wait" and note.step == 1
    assert "HTTP 429" in note.summary and "7 sn" in note.summary
    reply = next(e for e in events if isinstance(e, ModelReplied))
    assert reply.duration_seconds is not None
    assert reply.duration_seconds < 0.2  # the 0.25 s of sleeping is not the model's time
    assert events.index(note) < events.index(reply)


async def test_connection_errors_have_no_status(tmp_path: Path) -> None:
    llm = retrying([httpx.ConnectError("kopma")])

    events = await run(llm, tmp_path)

    [note] = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "retry"]
    assert note.summary.startswith("bağlantı hatası") and llm.waits[0].status is None


async def test_a_call_without_retries_records_nothing(tmp_path: Path) -> None:
    events = await run(retrying([]), tmp_path)

    assert not [e for e in events if isinstance(e, HarnessIntervened)]
