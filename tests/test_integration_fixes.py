# pyright: reportPrivateUsage=false
"""Seams between the review-fix packages: model client closing, auth file errors, cut-off
replies, job reads that are cancelled while waiting."""

import asyncio
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import Event, TaskFinished
from openhood.core.permissions import PermissionManager, PermissionMode
from openhood.environments.local import find_bash
from openhood.llm import anthropic_messages, chat_completions, credentials
from openhood.llm.base import CUT_OFF_REASONS, ModelInfo, ReplyCutOff
from openhood.llm.chat_completions import ChatCompletionsError
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, Message, ToolCall, ToolSpec

pytestmark = pytest.mark.anyio


class Closable:
    def __init__(self) -> None:
        self.closed = False
        self.inner = ScriptedLLM([AssistantMessage(text="tamam")])

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        return await self.inner.complete(history, tools)

    async def aclose(self) -> None:
        self.closed = True


def same[T](client: T) -> Callable[[Provider, str, str | None], T]:
    """A model factory that always returns the one given client."""
    return lambda provider, model, effort: client


def make_session(tmp_path: Path, make_llm: object, provider: str = "deepseek") -> ChatSession:
    async def models(_: Provider) -> list[ModelInfo]:
        return [ModelInfo(slug="m1", display_name="m1"), ModelInfo(slug="m2", display_name="m2")]

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider(provider),
        model="m1",
        effort=None,
        make_llm=make_llm,  # type: ignore[arg-type]
        load_models=models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )


# --- model client ownership ----------------------------------------------------------------


async def test_a_replaced_model_client_is_closed_and_a_shared_one_is_not(tmp_path: Path) -> None:
    made: list[Closable] = []

    def make_llm(provider: Provider, model: str, effort: str | None) -> Closable:
        made.append(Closable())
        return made[-1]

    session = make_session(tmp_path, make_llm)
    first = made[-1]

    session.model = "m2"
    session._rebuild()
    await asyncio.gather(*session._closing)

    assert first.closed and not made[-1].closed

    shared = Closable()
    shared_session = make_session(tmp_path, same(shared))
    shared_session._rebuild()
    await asyncio.sleep(0)
    assert not shared.closed  # the same client under a rebuilt agent stays open


async def test_the_session_closes_the_active_client_on_exit(tmp_path: Path) -> None:
    client = Closable()
    session = make_session(tmp_path, same(client))

    await session.aclose()

    assert client.closed


async def test_a_client_without_aclose_is_fine(tmp_path: Path) -> None:
    session = make_session(tmp_path, same(ScriptedLLM([AssistantMessage(text="x")])))
    session._rebuild()
    await session.aclose()


# --- a broken auth.json -------------------------------------------------------------------


async def test_a_broken_auth_file_is_reported_and_left_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "auth.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(credentials, "AUTH_PATH", broken)
    session = make_session(tmp_path, same(Closable()))

    saved = await session.save_key("deepseek", "sk-test")
    removed = await session.run("/disconnect deepseek")

    assert saved.text == copy.AUTH_FILE_BROKEN
    assert removed.text == copy.AUTH_FILE_BROKEN
    assert broken.read_text(encoding="utf-8") == "{not json"


# --- cut-off replies ----------------------------------------------------------------------


def test_adapters_raise_a_cut_off_error_for_truncated_replies() -> None:
    cases = {
        "max_tokens": "output_limit",
        "model_context_window_exceeded": "context_window",
    }
    for stop, reason in cases.items():
        with pytest.raises(ReplyCutOff) as caught:
            anthropic_messages._check_stop(SimpleNamespace(stop_reason=stop))
        assert caught.value.reason == reason
    for finish, reason in {"length": "output_limit", "content_filter": "content_filter"}.items():
        with pytest.raises(ReplyCutOff) as caught:
            chat_completions._check_finish(finish)
        assert caught.value.reason == reason
    chat_completions._check_finish("stop")
    with pytest.raises(ChatCompletionsError):
        chat_completions._check_finish("error")


@pytest.mark.parametrize("reason", CUT_OFF_REASONS)
def test_a_cut_off_reply_tells_the_user_why(reason: str) -> None:
    error = ReplyCutOff(reason, "detail")

    assert copy.error_text(error) == copy.CUT_OFF_TEXTS[reason]
    assert copy.error_text(str(error)) == copy.CUT_OFF_TEXTS[reason]  # a task's error string


async def test_a_cut_off_reply_ends_the_task_without_running_the_half_written_call(
    tmp_path: Path,
) -> None:
    class Cut:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            raise ReplyCutOff("output_limit", "stop_reason max_tokens")

    tools = get_preset("files").tool_registry(tmp_path)
    agent = Agent(
        Cut(),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools, PermissionMode.BYPASS),
    )
    seen: list[Event] = []

    with pytest.raises(ReplyCutOff):
        async for event in agent.run("write a.txt"):
            seen.append(event)

    finish = seen[-1]
    assert isinstance(finish, TaskFinished) and finish.reason == "error"
    assert copy.error_text(finish.error or "") == copy.CUT_OFF_TEXTS["output_limit"]
    assert not (tmp_path / "a.txt").exists()


# --- job_output waits ----------------------------------------------------------------------


@pytest.mark.skipif(find_bash() is None, reason="bash yok")
async def test_a_cancelled_job_output_wait_does_not_consume_the_output(tmp_path: Path) -> None:
    tools = get_preset("bash").tool_registry(tmp_path)

    def call(name: str, **arguments: object) -> ToolCall:
        return ToolCall(id="c", name=name, arguments=json.dumps(arguments))

    started = await tools.call(
        call("bash", command="sleep 4; echo later-line; sleep 30", background=True)
    )
    assert not started.is_error
    waiting = asyncio.ensure_future(tools.call(call("job_output", job_id="j1", wait_seconds=20)))
    await asyncio.sleep(0.5)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await asyncio.sleep(5)  # the abandoned wait thread would have taken the line by now

    result = await tools.call(call("job_output", job_id="j1"))
    await tools.call(call("job_stop", job_id="j1"))

    assert "later-line" in result.content


# --- flags versus chosen settings ------------------------------------------------------------


async def test_only_the_chat_marks_model_and_effort_as_chosen(tmp_path: Path) -> None:
    session = make_session(tmp_path, same(Closable()))
    assert not session.model_chosen and not session.effort_chosen

    await session.run("/model m2")
    assert session.model_chosen and session.model == "m2"

    await session.run("/effort default")
    assert session.effort_chosen


# --- exit path ----------------------------------------------------------------------------


def test_the_tui_exit_closes_the_client_and_stops_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli import commands
    from openhood.cli.tui import app as tui_app

    client = Closable()
    stopped: list[bool] = []
    monkeypatch.setattr(commands, "shutdown_all", lambda: stopped.append(True))

    class FakeApp:
        def __init__(self, session: ChatSession, **_: object) -> None:
            pass

        async def run_async(self) -> None:
            return None

    monkeypatch.setattr(tui_app, "HarnessApp", FakeApp)

    tui_app.run_tui(lambda http: make_session(tmp_path, same(client)))

    assert client.closed and stopped == [True]
