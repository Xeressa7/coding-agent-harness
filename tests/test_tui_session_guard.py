"""A slow /compact owns the session until it ends; /new clears every transcript row; a retried
message enters the history once."""

# pyright: reportPrivateUsage=false
# (these tests look inside the app on purpose)

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from test_tui import until
from textual.pilot import Pilot

from openhood.cli.commands import ChatSession
from openhood.cli.tui import ChatMessage, ErrorCard, HarnessApp
from openhood.cli.tui.widgets import TurnNote
from openhood.core.anatomy import DEFAULT_PRESET, get_preset
from openhood.llm.base import ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.messages import AssistantMessage, Message, ToolSpec, UserMessage

pytestmark = pytest.mark.anyio


def make_app(model: object, tmp_path: Path, anatomy: str = "files") -> HarnessApp:
    async def no_models(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError("testte model listesi yok")

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("chatgpt"),
        model="test-model",
        effort=None,
        make_llm=lambda provider, name, effort: model,  # type: ignore[arg-type,return-value]
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )
    return HarnessApp(session)


class GatedModel:
    """1st call: a reply. 2nd call (the summary): waits for the gate. Later: a reply."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.entered_summary = asyncio.Event()
        self.calls = 0

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.calls += 1
        if self.calls == 2:
            self.entered_summary.set()
            await self.gate.wait()
            return AssistantMessage(text="OZET: konuşma özeti")
        return AssistantMessage(text=f"cevap{self.calls}")


class FailOnce:
    def __init__(self) -> None:
        self.calls = 0
        self.seen: list[list[str]] = []

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.calls += 1
        self.seen.append([f"{type(m).__name__}:{getattr(m, 'text', '')}" for m in history])
        if self.calls == 1:
            raise RuntimeError("boom 500")
        return AssistantMessage(text="tamam")


async def settle(pilot: Pilot[None], rounds: int = 30) -> None:
    for _ in range(rounds):
        await pilot.pause()


def texts(history: Sequence[Message]) -> list[str]:
    return [getattr(m, "text", "") for m in history]


async def test_a_message_typed_during_compact_waits_and_is_not_lost(tmp_path: Path) -> None:
    model = GatedModel()
    app = make_app(model, tmp_path, DEFAULT_PRESET)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("birinci")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the first turn to finish")
        await app.submit("/compact")
        await asyncio.wait_for(model.entered_summary.wait(), 5)
        assert app.job_running and not app.busy
        await app.submit("ikinci mesaj")
        await settle(pilot, 10)  # negative check: give a wrongly started task time to show
        assert not app.busy and model.calls == 2  # no task started under the summary
        assert [p.text for p in app._pending] == ["ikinci mesaj"]
        model.gate.set()
        await until(
            pilot,
            lambda: model.calls == 3 and not app.busy and not app._pending and not app.job_running,
            "the queued message to run after the summary",
        )
        history = texts(app.session.agent.history)
        assert any("OZET" in t for t in history)
        assert history.index("ikinci mesaj") > next(i for i, t in enumerate(history) if "OZET" in t)


async def test_a_setting_command_waits_for_compact_and_keeps_the_summary(tmp_path: Path) -> None:
    model = GatedModel()
    app = make_app(model, tmp_path, DEFAULT_PRESET)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("birinci")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the first turn to finish")
        working = app.session.agent
        await app.submit("/compact")
        await asyncio.wait_for(model.entered_summary.wait(), 5)
        await app.submit("/anatomy bash+tool_guidance")
        await settle(pilot, 10)  # negative check: give a wrong rebuild time to show
        assert app.session.agent is working  # not rebuilt while the summary is written
        assert [p.text for p in app._pending] == ["/anatomy bash+tool_guidance"]
        model.gate.set()
        await until(
            pilot,
            lambda: app.session.agent is not working and not app._pending,
            "the agent to be rebuilt after the summary",
        )
        assert app.session.agent is not working and app.session.anatomy.name != DEFAULT_PRESET
        assert any("OZET" in t for t in texts(app.session.agent.history))  # the new agent has it


async def test_new_session_clears_notes_and_error_cards(tmp_path: Path) -> None:
    model = FailOnce()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("yap")
        await until(
            pilot,
            lambda: bool(app.query(ErrorCard)) and app._turn_error is not None and not app.busy,
            "the error card",
        )
        await app.submit("yap")  # the error card stays; a finished task adds its note
        await until(pilot, lambda: bool(app.query(TurnNote)) and not app.busy, "the turn note")
        await app.submit("/new")
        await until(
            pilot,
            lambda: not app.query(ErrorCard) and not app.query(TurnNote),
            "the new session to clear the chat",
        )
        assert not app.query(ErrorCard) and not app.query(TurnNote)
        assert not app.query(ChatMessage) and app._turn_error is None and app._retry is None


async def test_retry_puts_the_failed_message_into_the_history_once(tmp_path: Path) -> None:
    model = FailOnce()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("yap")
        await until(pilot, lambda: app._retry is not None and not app.busy, "the failed turn")
        await pilot.press("enter")  # empty Enter on the error card retries
        await until(pilot, lambda: model.calls == 2 and not app.busy, "the retry to finish")
        assert model.calls == 2
        assert model.seen[-1].count("UserMessage:yap") == 1
        users = [m for m in app.session.agent.history if isinstance(m, UserMessage)]
        assert [u.text for u in users] == ["yap"]
