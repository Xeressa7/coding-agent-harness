"""Gerçek Textual yerleşimi: sabit editör, bağımsız kaydırma ve async ajan olayları."""

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Callable, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from textual import events
from textual.containers import VerticalScroll
from textual.events import MouseScrollDown
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import ChatSession
from openhood.cli.inspector import write_report
from openhood.cli.live import Incoming
from openhood.cli.tui import (
    ChatMessage,
    ComposeInput,
    ErrorCard,
    HarnessApp,
    InfoScreen,
    KeyScreen,
    LayerScreen,
    PermissionBlock,
    PickerScreen,
    ThoughtBlock,
    ToolGroup,
    ToolRow,
    load_keymap,
)
from openhood.cli.tui.permission import PermissionOption
from openhood.core.anatomy import get_preset
from openhood.core.events import Event, TaskFinished, TaskStarted
from openhood.core.permissions import PermissionMode
from openhood.core.session_log import read_session
from openhood.environments.live_client import LiveEntry, fetch_status, read_entries, send_message
from openhood.environments.local import find_bash
from openhood.llm.base import Effort, ModelInfo
from openhood.llm.credentials import load_keys
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    ReasoningDelta,
    TextDelta,
    TokenUsage,
    ToolCall,
    ToolSpec,
    UserMessage,
)

pytestmark = pytest.mark.anyio


def make_app(
    model: object,
    tmp_path: Path,
    anatomy: str = "files",
    live_folder: Path | None = None,
    permission_mode: PermissionMode = PermissionMode.DEFAULT,
) -> HarnessApp:
    # Concrete LLM doubles below satisfy the shared complete/stream protocols.
    assert isinstance(model, (ScriptedLLM, ControlledModel, ThinkingModel))

    async def no_models(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError("testte model listesi yok")

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("chatgpt"),
        model="test-model",
        effort=None,
        make_llm=lambda provider, name, effort: model,
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        permission_mode=permission_mode,
    )
    return HarnessApp(session, live_folder=live_folder)


class ControlledModel:
    def __init__(self, first: str = "İlk parça") -> None:
        self.first = first
        self.entered = asyncio.Event()
        self.pieces: asyncio.Queue[str | None] = asyncio.Queue()
        self.closed = False
        self.calls = 0
        self.received: list[tuple[Message, ...]] = []

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        raise AssertionError("Streaming capability should be used")

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | AssistantMessage, None]:
        self.calls += 1
        self.received.append(tuple(history))
        self.entered.set()
        text = self.first
        try:
            yield TextDelta(text=text)
            while True:
                part = await self.pieces.get()
                if part is None:
                    break
                text += part
                yield TextDelta(text=part)
            yield AssistantMessage(text=text, usage=TokenUsage(input_tokens=12, output_tokens=4))
        finally:
            self.closed = True


@pytest.mark.parametrize(
    ("size", "panel"),
    [
        ((120, 40), "flow"),
        ((120, 40), "summary"),
        ((100, 30), "flow"),
        ((80, 24), "flow"),
        ((60, 20), "summary"),
        ((80, 14), "flow"),
    ],
)
async def test_fixed_layout_and_visible_scrollbars_at_terminal_sizes(
    tmp_path: Path,
    size: tuple[int, int],
    panel: str,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    app.session.panel = panel
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        chat = app.query_one("#conversation", VerticalScroll)
        side = app.query_one("#flow" if panel == "flow" else "#summary-scroll", VerticalScroll)
        editor = app.query_one(ComposeInput)
        status = app.query_one("#status", Static)
        assert chat.region.bottom <= editor.region.y
        assert editor.region.bottom <= size[1]
        assert status.region.bottom <= size[1]
        assert chat.region.height > 0
        assert chat.show_vertical_scrollbar
        if size[0] >= 100:  # panel yalnız geniş terminalde görünür
            assert chat.region.right <= side.region.x
            assert side.region.bottom <= editor.region.y
            assert side.show_vertical_scrollbar
            pane = app.query_one("#flow-pane").region.width
            if panel == "flow" and size[0] == 120:
                assert 0.18 <= pane / size[0] <= 0.23
            if panel == "summary":
                assert pane == 30
        else:  # dar terminal: sohbet tam genişlik, panel gizli
            assert app.query_one("#flow-pane").region.width == 0
            assert chat.region.width >= size[0] - 2
        assert app.focused is editor


async def test_short_chat_starts_at_the_top_and_long_chat_follows_the_end(tmp_path: Path) -> None:
    replies = [AssistantMessage(text="\n".join(f"satır {i}" for i in range(6))) for _ in range(8)]
    app = make_app(ScriptedLLM(replies), tmp_path)
    async with app.run_test(size=(100, 24)) as pilot:
        chat = app.query_one("#conversation", VerticalScroll)
        welcome = app.query_one("#welcome")
        await until(pilot, lambda: welcome.region.height > 0, "the welcome to be laid out")
        assert welcome.region.y - chat.region.y <= 1  # not pushed to the bottom
        await app.submit("merhaba")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and len(app.query(ChatMessage)) == 2, "the turn")
        await layout_settled(app, pilot)
        first = app.query(ChatMessage).first()
        assert first.region.y - chat.region.y <= 2  # a short chat still starts at the top
        for i in range(7):
            await app.submit(f"soru {i}")
            await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turns to finish")
        await until(
            pilot,
            lambda: chat.max_scroll_y > 0 and chat.scroll_y >= chat.max_scroll_y - 1,
            "the chat to follow the end",
        )
        chat.scroll_to(y=0, animate=False)  # the reader scrolled up: no yanking down
        await until(pilot, lambda: chat.scroll_y == 0, "the scroll to the top")
        await app.submit("bir daha")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to finish")
        await layout_settled(app, pilot)
        assert chat.scroll_y == 0


async def test_initial_demo_task_runs_after_screen_mount(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="Hazır demo yanıtı")])
    app = make_app(model, tmp_path)
    app.initial_task = "Hazır görev"
    async with app.run_test() as pilot:
        await until(pilot, lambda: len(model.received) == 1, "the initial task to start")
        await app.wait_turn()
        await until(
            pilot, lambda: not app.busy and len(app.query(ChatMessage)) == 2, "the turn to finish"
        )
        assert not app.turn_failed
        assert [c.role for c in app.query(ChatMessage)] == [copy.ROLE_USER, copy.ROLE_AGENT]
        assert len(model.received) == 1 and await app.build_report() is not None


def row_title(widget: Widget) -> str:
    """Text of a chat tool row: a collapsible row keeps it in its title."""
    return cast(str, widget.plain)  # type: ignore[attr-defined]


def group_head(**counts: int) -> str:
    """Start of an exploration group title: "2 dosya okundu, 1 arama"."""
    return ", ".join(f"{n} {copy.EXPLORE_LABELS[kind]}" for kind, n in counts.items())


def toasts(app: HarnessApp) -> list[str]:
    return [n.message for n in app._notifications]  # type: ignore[attr-defined]


def dialog_open(app: HarnessApp) -> bool:
    return app.permission_block is not None


async def until(
    pilot: Pilot[None], cond: Callable[[], object], what: str = "the condition", tries: int = 200
) -> None:
    """Waits (bounded) until `cond()` is truthy; fails with a clear message instead of racing."""
    for _ in range(tries):
        if cond():
            return
        await pilot.pause(0.02)
    raise AssertionError(f"timed out waiting for: {what}")


async def layout_settled(app: HarnessApp, pilot: Pilot[None], tries: int = 200) -> None:
    """Waits until every widget's region is unchanged over several consecutive frames."""

    def snapshot() -> list[tuple[int, int, int, int]]:
        return [tuple(w.region) for w in app.screen.query("*")]  # type: ignore[misc]

    last, quiet = None, 0
    for _ in range(tries):
        await pilot.pause(0.02)
        now = snapshot()
        quiet = quiet + 1 if now == last else 0
        if quiet >= 3:
            return
        last = now
    raise AssertionError("the layout never settled")


async def dialog_ready(app: HarnessApp, pilot: Pilot[None]) -> None:
    """Waits until the request block is mounted and holds the focus: keys pressed before that go
    to the editor, not to the block."""
    for _ in range(100):
        await pilot.pause()
        block = app.permission_block
        if block is not None and block.is_mounted and app.focused is block:
            return
    raise AssertionError("the permission block never took the focus")


async def test_permission_dialog_session_grant_skips_the_second_question(tmp_path: Path) -> None:
    def write(call_id: str, text: str) -> AssistantMessage:
        arguments = f'{{"path": "not.txt", "content": "{text}"}}'
        return AssistantMessage(
            text="", tool_calls=(ToolCall(id=call_id, name="write_file", arguments=arguments),)
        )

    model = ScriptedLLM([write("c1", "bir"), write("c2", "iki"), AssistantMessage(text="Yazdım.")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        await dialog_ready(app, pilot)
        first = app.permission_block
        assert first is not None
        # Koordinata tıklamak yük altında, blok yerleşmeden ıskalayabiliyor; seçeneğe doğrudan
        # basmak aynı işleyiciyi çalıştırır.
        first.query_one("#always", PermissionOption).press()
        # Takılmak yerine başarısız ol: ikinci bir soru açılırsa tur hiç bitmez. İlk pencerenin
        # kapanması da birkaç kare sürer; o hâlâ açıkken "ikinci soru" sayılmaz.
        for _ in range(100):
            await pilot.pause()
            second = dialog_open(app) and app.permission_block is not first
            if second or (not app.busy and not dialog_open(app)):
                break
        assert not dialog_open(app)
        assert not app.busy and not app.turn_failed
    assert (tmp_path / "not.txt").read_text(encoding="utf-8") == "iki"
    kinds = [e.kind for e in read_session(app.session_log.path)]
    assert kinds.count("permission_requested") == 1


@pytest.mark.parametrize("size", [(120, 40), (80, 24), (60, 16)])
async def test_permission_block_long_content_keeps_options_and_keys(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    body = "\n".join(f"satır {i}" for i in range(200))
    arguments = json.dumps({"path": "uzun.md", "content": body}, ensure_ascii=False)
    call = ToolCall(id="c1", name="write_file", arguments=arguments)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=size) as pilot:
        asking = asyncio.create_task(app.ask_permission(call, "uzun.md"))
        await dialog_ready(app, pilot)
        await layout_settled(app, pilot)
        block = app.permission_block
        assert block is not None
        options = [block.query_one(f"#{a}", PermissionOption) for a in ("allow", "always", "deny")]
        for option in options:
            assert option.region.height > 0 and option.region.bottom <= size[1]
        assert app.focused is block
        # Metin kaçışsız, gerçek satırlarla görünür.
        shown = str(block.query_one("#permission-args", Static).render())
        assert "satır 1\nsatır 2" in shown and "\\n" not in shown
        scroll = block.query_one("#permission-scroll", VerticalScroll)
        assert scroll.region.bottom <= size[1]
        await pilot.press("pagedown")
        await until(pilot, lambda: scroll.scroll_y > 0, "the block to scroll")
        await pilot.press(
            "right", "enter"
        )  # the marker starts on "Reddet"; Right wraps to the first
        assert await asking == "allow"
        await until(
            pilot,
            lambda: not dialog_open(app) and app.focused is app.query_one(ComposeInput),
            "the dialog to close and the editor to take the focus",
        )

        asking = asyncio.create_task(app.ask_permission(call))
        await dialog_ready(app, pilot)
        await pilot.press("escape")
        assert await asking == "deny"
        asking = asyncio.create_task(app.ask_permission(call))
        await dialog_ready(app, pilot)
        await pilot.press("o")
        assert await asking == "always"
        asking = asyncio.create_task(app.ask_permission(call))
        await dialog_ready(app, pilot)
        await pilot.press("left", "enter")  # the marker moves from "Reddet" to "Oturum boyu"
        assert await asking == "always"


async def test_permission_block_speaks_in_verbs_and_orders_the_answers(
    tmp_path: Path,
) -> None:
    call = ToolCall(id="c1", name="edit_file", arguments='{"path": "a.py"}')
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        asking = asyncio.create_task(app.ask_permission(call, "a.py"))
        await dialog_ready(app, pilot)
        await layout_settled(app, pilot)
        block = app.permission_block
        assert block is not None
        title = str(block.query_one("#permission-title", Static).render())
        assert title == f"{copy.tool_verb('edit_file', 'ask')}: a.py" and "edit_file" not in title
        shown = [
            str(o.render()).removeprefix(g.FOCUS).strip() for o in block.query(PermissionOption)
        ]
        assert shown == [copy.perm_button(a, "edit_file") for a in ("allow", "always", "deny")]
        assert "düzenleme için oturum boyu" in shown[1]  # the grant says what it covers
        # The block sits above the editor: title first, then the choices.
        editor_row = app.query_one("#input-row")
        assert not editor_row.display and block.region.bottom <= app.size.height
        await pilot.press("r")
        assert await asking == "deny"


async def test_enter_send_shift_enter_multiline_and_history(tmp_path: Path) -> None:
    model = ScriptedLLM(
        [AssistantMessage(text="Birinci yanıt"), AssistantMessage(text="İkinci yanıt")]
    )
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        editor = app.query_one(ComposeInput)
        editor.load_text("ilk")
        editor.move_cursor((0, 3))
        await pilot.press("shift+enter")
        editor.insert("ikinci satır")
        assert editor.text == "ilk\nikinci satır"
        await pilot.press("enter")
        await until(pilot, lambda: bool(model.received), "the message to be sent")
        await app.wait_turn()
        await until(
            pilot, lambda: not app.busy and len(app.query(ChatMessage)) == 2, "the first turn"
        )
        assert editor.text == ""
        cards = list(app.query(ChatMessage))
        assert [c.role for c in cards] == [copy.ROLE_USER, copy.ROLE_AGENT]
        assert cards[0].source == "ilk\nikinci satır"
        assert cards[1].source == "Birinci yanıt"
        editor.load_text("devam")
        await pilot.press("enter")
        await until(pilot, lambda: len(model.received) == 2, "the second message to be sent")
        await app.wait_turn()
        await until(
            pilot,
            lambda: (
                not app.busy
                and [c.role for c in app.query(ChatMessage)]
                == [copy.ROLE_USER, copy.ROLE_AGENT] * 2
            ),
            "the second turn",
        )
        assert len(model.received) == 2
        assert any(
            isinstance(m, AssistantMessage) and m.text == "Birinci yanıt" for m in model.received[1]
        )
        report = await app.build_report()
        assert report is not None and report.is_file()


async def test_second_turn_is_registered_before_slow_message_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_mount(message: ChatMessage) -> None:
        if message.role == copy.ROLE_USER and message.source == "ikinci":
            entered.set()
            await release.wait()

    monkeypatch.setattr(ChatMessage, "on_mount", slow_mount, raising=False)
    model = ScriptedLLM([AssistantMessage(text="ilk yanıt"), AssistantMessage(text="ikinci yanıt")])
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("ilk")
        await app.wait_turn()
        submission = asyncio.create_task(app.submit("ikinci"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert submission.done(), "Mesaj çizimi yeni worker kaydını geciktirmemeli"
            await app.action_stop()
            assert not app.busy and app.turn_failed
            assert len(model.received) == 1
        finally:
            release.set()
            await submission
        await until(pilot, lambda: not app.busy, "the turn to finish")


async def test_message_typed_during_a_turn_steers_and_becomes_the_next_turn(
    tmp_path: Path,
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("başla")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        for _ in range(200):  # the first piece must be on screen before typing
            await pilot.pause(0.02)
            messages = list(app.query(ChatMessage))
            if app.busy and messages and messages[-1].source == "İlk parça":
                break
        assert app.busy
        assert list(app.query(ChatMessage))[-1].source == "İlk parça"
        for _ in range(200):
            await pilot.pause(0.02)
            if "İlk" in app.export_screenshot():
                break
        assert "İlk" in app.export_screenshot()
        editor = app.query_one(ComposeInput)
        editor.load_text("şuna da bak")
        await pilot.press("enter")
        for _ in range(200):  # the message moves to the queue preview
            await pilot.pause(0.02)
            if editor.text == "" and app._pending:
                break
        # Mesaj "Sırada" önizlemesinde, editör boşaldı; model hâlâ ilk turda.
        assert editor.text == "" and model.calls == 1
        assert [c.role for c in app.query(ChatMessage)] == [copy.ROLE_USER, copy.ROLE_AGENT]
        queue = app.query_one("#queue", Static)
        assert queue.display and "şuna da bak" in str(queue.render())
        # Tur mesajı almadan bitti: aynı metin sıradaki tur olur, yeniden yazılmaz.
        model.pieces.put_nowait(" tamamlandı")
        model.pieces.put_nowait(None)
        model.pieces.put_nowait(" ikinci yanıt")
        model.pieces.put_nowait(None)
        for _ in range(100):
            await pilot.pause(0.02)
            if not app.busy and not app._pending and model.calls == 2:  # type: ignore[attr-defined]
                break
        await until(pilot, lambda: not app.busy and model.calls == 2, "the second turn")
        assert not app.turn_failed
        assert [c.role for c in app.query(ChatMessage)] == [copy.ROLE_USER, copy.ROLE_AGENT] * 2
        assert [c.source for c in app.query(ChatMessage)].count("şuna da bak") == 1
        second_task = model.received[1][-1]
        assert isinstance(second_task, UserMessage) and second_task.text == "şuna da bak"
        events = read_session(app.session_log.path)
        assert [e.kind for e in events].count("task_started") == 2
        assert model.closed


async def test_steered_message_reaches_the_model_at_the_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.tools.read_file import ReadFile

    entered, release = asyncio.Event(), asyncio.Event()
    real_run = ReadFile.run

    async def slow_run(self: ReadFile, params: object) -> object:
        entered.set()
        await release.wait()
        return await real_run(self, params)  # type: ignore[arg-type]

    monkeypatch.setattr(ReadFile, "run", slow_run)
    (tmp_path / "a.txt").write_text("içerik", encoding="utf-8")
    call = ToolCall(id="r1", name="read_file", arguments='{"path": "a.txt"}')
    model = ScriptedLLM([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="gördüm")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("oku")
        await asyncio.wait_for(entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        editor = app.query_one(ComposeInput)
        editor.load_text("bir de b.txt'ye bak")
        await pilot.press("enter")
        await until(
            pilot,
            lambda: "b.txt" in str(app.query_one("#queue", Static).render()),
            "the steer in the queue preview",
        )
        assert app.busy
        release.set()
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to finish")
        assert not app.turn_failed
        events = read_session(app.session_log.path)
        steered = [e for e in events if e.kind == "steered"]
        assert [e.step for e in steered] == [2]  # type: ignore[attr-defined]
        steered_message = model.received[1][-1]
        assert isinstance(steered_message, UserMessage)
        assert steered_message.text == "bir de b.txt'ye bak"
        flow = "\n".join(str(entry.render()) for entry in app.query(".flow-entry"))
        assert copy.flow_steered(2) in flow
        # Ajan alınca önizleme boşalır, mesaj sohbete düşer.
        assert not app.query_one("#queue", Static).display
        assert "bir de b.txt'ye bak" in [c.source for c in app.query(ChatMessage)]


async def test_command_typed_during_a_turn_runs_when_it_ends(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("başla")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        editor = app.query_one(ComposeInput)
        editor.load_text("/style concise")
        await pilot.press("enter")
        await until(
            pilot, lambda: copy.toast_queued("/style") in toasts(app), "the queued-command toast"
        )
        assert editor.text == "" and app.session.style == "default"
        model.pieces.put_nowait(None)
        for _ in range(100):
            await pilot.pause(0.02)
            if cast(str, app.session.style) == "concise":
                break
        assert cast(str, app.session.style) == "concise"
        assert not app.busy and not app.turn_failed


async def test_escape_stops_the_turn_and_the_session_continues(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("bekle")
        await asyncio.wait_for(model.entered.wait(), timeout=2)

        def first_piece_shown() -> bool:
            messages = list(app.query(ChatMessage))
            return app.busy and bool(messages) and messages[-1].source == "İlk parça"

        await until(pilot, first_piece_shown, "the running turn shows its first piece")
        await pilot.press("escape")
        await app.wait_turn()
        await until(
            pilot,
            lambda: (
                model.closed
                and app.turn_failed
                and not app.busy
                and any("Durduruldu" in str(n.render()) for n in app.query(".turn-note"))
            ),
            "the stopped state",
        )
        assert list(app.query(ChatMessage))[-1].source == "İlk parça"
        events = read_session(app.session_log.path)
        assert isinstance(events[-1], TaskFinished) and events[-1].reason == "cancelled"
        assert await app.build_report() is not None
        # The next message continues the same session; the editor was never locked.
        model.pieces.put_nowait(None)
        await app.submit("devam et")
        await app.wait_turn()
        await until(pilot, lambda: model.calls == 2 and not app.busy, "the next turn to finish")
        assert not app.turn_failed
        assert any(getattr(m, "text", "") == "devam et" for m in model.received[1])


def slow_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[asyncio.Event, asyncio.Event]:
    """`/deps` whose network step reports progress and then waits for the test."""
    from openhood.core import dependency_lookup

    (tmp_path / "requirements.txt").write_text("httpx==0.28.1\n", encoding="utf-8")
    reached, release = asyncio.Event(), asyncio.Event()
    real_check = dependency_lookup.check

    async def slow_check(
        found: object, *, refresh: bool, offline: bool, on_progress: Callable[[str], None]
    ) -> object:
        on_progress("ecosyste.ms soruluyor · 1/3 parti")
        reached.set()
        await release.wait()
        return await real_check(found, offline=True)  # type: ignore[arg-type]

    monkeypatch.setattr("openhood.cli.commands.check_dependencies", slow_check)
    return reached, release


async def test_deps_runs_in_a_worker_with_live_progress_and_one_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached, release = slow_deps(tmp_path, monkeypatch)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("/deps")  # returns at once: the command runs in a worker
        await asyncio.wait_for(reached.wait(), timeout=2)
        await until(
            pilot,
            lambda: (
                "ecosyste.ms soruluyor · 1/3 parti"
                in str(app.query_one("#status", Static).render())
            ),
            "the progress line in the status bar",
        )
        status = str(app.query_one("#status", Static).render())
        assert status[0] in g.SPINNER
        assert " sn" in status  # elapsed time
        assert not app.busy  # no agent turn: input stays usable

        await app.submit("/status")  # the UI is not blocked meanwhile
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the status window")
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Durum"
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, InfoScreen), "the window to close")

        await app.submit("/deps")  # a second one is refused, the first goes on
        await until(
            pilot,
            lambda: copy.TOAST_COMMAND_RUNNING in toasts(app),  # type: ignore[attr-defined]
            "the refusal toast",
        )

        release.set()
        assert app.job is not None
        await app.job.wait()
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the deps window")
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Bağımlılıklar"
        assert "**1 bağımlılık**" in app.screen.text
        assert "ecosyste.ms" not in str(app.query_one("#status", Static).render())


async def test_escape_stops_a_running_deps_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached, _ = slow_deps(tmp_path, monkeypatch)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("/deps")
        await asyncio.wait_for(reached.wait(), timeout=2)
        await pilot.press("escape")
        await until(pilot, lambda: any("durduruldu" in m for m in toasts(app)), "the stopped toast")
        await until(
            pilot, lambda: app.job is not None and not app.job.is_running, "the job to stop"
        )
        assert not isinstance(app.screen, InfoScreen)


async def test_new_command_clears_the_stopped_state(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("bekle")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        await pilot.press("escape")
        await app.wait_turn()
        await until(pilot, lambda: app.turn_failed and not app.busy, "the stopped state")
        old_log = app.session_log.path

        await app.submit("/help")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the help window")
        assert isinstance(app.screen, InfoScreen)
        assert "/resume" in app.screen.text and not app.query(".command-message")
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, InfoScreen), "the window to close")
        assert app.turn_failed  # help is only information; the flag is not a lock

        await app.submit("/new")
        await until(pilot, lambda: not app.turn_failed, "the stopped state to clear")
        assert list(app.query(ChatMessage)) == []  # "Yeni oturum" bildirimi sohbete düşmez
        assert app.session_log.path != old_log
        assert len(app.agent.history) == 1


async def test_tool_path_shows_in_chat_row_but_content_only_in_report(tmp_path: Path) -> None:
    (tmp_path / "PRIVATE_PATH.txt").write_text("PRIVATE_TOOL_RESULT", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path":"PRIVATE_PATH.txt"}')
    model = ScriptedLLM(
        [
            AssistantMessage(text="Dosyaya bakıyorum.", tool_calls=(call,)),
            AssistantMessage(text="İnceleme tamamlandı."),
        ]
    )
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("incele")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and bool(app.query(".tool-line")), "the tool row")
        await until(
            pilot,
            lambda: (
                f"{g.OK} {copy.tool_verb('read_file')} · 1 satır"
                in "\n".join(str(s.render()) for s in app.query("#flow Static"))
            ),
            "the flow entry",
        )
        shown = "\n".join(c.source for c in app.query(ChatMessage))
        shown += "\n".join(str(s.render()) for s in app.query("#flow Static"))
        assert "PRIVATE_PATH" not in shown and "PRIVATE_TOOL_RESULT" not in shown
        # Dar akış paneli yalnız araç ve sonucu söyler; sohbet satırı göreli yolu da gösterir.
        assert f"{g.OK} {copy.tool_verb('read_file')} · 1 satır" in shown
        row = row_title(app.query_one(".tool-line"))
        assert row.startswith(f"{g.DOT} {copy.tool_verb('read_file')} PRIVATE_PATH.txt  1 satır")
        assert "PRIVATE_TOOL_RESULT" not in row
        report = await app.build_report()
        assert report is not None
        html = report.read_text(encoding="utf-8")
        assert "PRIVATE_PATH" in html and "PRIVATE_TOOL_RESULT" in html


class ThinkingModel:
    """Önce düşünce özetini, sonra cevabı akıtan model."""

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        raise AssertionError("Streaming capability should be used")

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        yield ReasoningDelta(text="Önce testlere ")
        yield ReasoningDelta(text="bakmalıyım.")
        yield TextDelta(text="Testler geçiyor.")
        yield AssistantMessage(text="Testler geçiyor.", reasoning="Önce testlere bakmalıyım.")


async def test_thought_streams_above_the_answer_folded_by_default(tmp_path: Path) -> None:
    app = make_app(ThinkingModel(), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("kontrol et")
        await app.wait_turn()
        await until(
            pilot,
            lambda: (
                not app.busy and bool(app.query(ThoughtBlock)) and len(app.query(ChatMessage)) == 2
            ),
            "the thought and the reply",
        )
        thoughts = list(app.query(ThoughtBlock))
        assert [t.source for t in thoughts] == ["Önce testlere bakmalıyım."]
        # Varsayılan görünüm katlı: tek satır başlık, kaç kelime olduğu görünür.
        assert thoughts[0].collapsed and thoughts[0].title == "Düşünce · 3 kelime"
        # Düşünce cevabın üstünde, cevaptan ayrı durur; cevap metnine karışmaz.
        conversation = list(app.query_one("#conversation").children)
        reply = [m for m in app.query(ChatMessage) if m.role == copy.ROLE_AGENT][-1]
        assert conversation.index(thoughts[0]) < conversation.index(reply)
        assert reply.source == "Testler geçiyor."


async def test_thought_of_a_non_streaming_model_is_shown_with_the_reply(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="Bitti.", reasoning="Kısa bir plan yaptım.")])
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("yap")
        await app.wait_turn()
        await until(
            pilot,
            lambda: [t.source for t in app.query(ThoughtBlock)] == ["Kısa bir plan yaptım."],
            "the thought block",
        )


async def test_plan_progress_shows_in_the_flow(tmp_path: Path) -> None:
    steps = [
        {"step": "Oku", "status": "completed"},
        {"step": "Düzelt", "status": "in_progress"},
        {"step": "Test et", "status": "pending"},
    ]
    plan = ToolCall(id="p1", name="update_plan", arguments=json.dumps({"steps": steps}))
    model = ScriptedLLM([AssistantMessage(tool_calls=(plan,)), AssistantMessage(text="Tamam.")])
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("planla")
        await app.wait_turn()
        await until(
            pilot,
            lambda: "✓ Oku" in "\n".join(str(s.render()) for s in app.query("#flow Static")),
            "the plan in the flow",
        )
        flow = "\n".join(str(s.render()) for s in app.query("#flow Static"))
    assert f"{copy.tool_verb('update_plan')} · 1/3 tamam · şimdi: Düzelt" in flow
    assert "Plan" in flow and "▸ Düzelt" in flow and "✓ Oku" in flow


async def test_scrolling_is_independent_editor_fixed_and_new_text_does_not_steal_position(
    tmp_path: Path,
) -> None:
    long_text = "\n\n".join(f"Paragraf {n}: test içeriği." for n in range(50))
    model = ControlledModel(long_text)
    app = make_app(model, tmp_path)
    app.session.panel = "flow"  # bağımsız kaydırma akış günlüğüyle sınanır
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("uzun yanıt")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        for n in range(40):
            await app.add_flow(f"Adım {n}")
        await pilot.pause()
        chat = app.query_one("#conversation", VerticalScroll)
        flow = app.query_one("#flow", VerticalScroll)
        editor = app.query_one(ComposeInput)
        editor_region = editor.region
        assert chat.max_scroll_y > 0 and flow.max_scroll_y > 0
        chat.scroll_to(y=0, animate=False, immediate=True)
        await pilot.pause()
        before_flow = flow.scroll_y
        chat.focus()
        await pilot.press("pagedown")
        await pilot.pause()
        assert chat.scroll_y > 0 and flow.scroll_y == before_flow
        chat.scroll_to(y=0, animate=False, immediate=True)
        await pilot.pause()
        scrollbar = chat.vertical_scrollbar
        await pilot.click(scrollbar, offset=(0, scrollbar.size.height - 1))
        await pilot.wait_for_scheduled_animations()
        assert chat.scroll_y > 0
        chat.scroll_to(y=0, animate=False, immediate=True)
        chat.post_message(MouseScrollDown(chat, 1, 1, 0, 1, 0, False, False, False))
        await pilot.pause()
        assert chat.scroll_y > 0
        chat.scroll_to(y=0, animate=False, immediate=True)
        model.pieces.put_nowait("\n\nYeni gelen metin.")
        await pilot.pause()
        assert chat.scroll_y == 0
        assert editor.region == editor_region
        await pilot.click("#latest")
        await pilot.pause()
        assert chat.is_vertical_scroll_end
        model.pieces.put_nowait("\n\nEn alta dönüldükten sonra gelen metin.")
        for _ in range(200):  # the piece must be rendered and scrolled to before reading the offset
            await pilot.pause(0.02)
            if "En alta dönüldükten" in list(app.query(ChatMessage))[-1].source and (
                chat.is_vertical_scroll_end
            ):
                break
        await pilot.pause()
        assert chat.is_vertical_scroll_end
        flow.focus()
        chat_y = chat.scroll_y
        await pilot.press("pageup")
        await pilot.pause()
        assert flow.scroll_y < before_flow and chat.scroll_y == chat_y
        model.pieces.put_nowait(None)
        await app.wait_turn()


async def test_stop_before_worker_starts_does_not_leave_interface_busy(tmp_path: Path) -> None:
    app = make_app(ControlledModel(), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("hemen dur")
        await app.action_stop()
        await pilot.pause()
        assert not app.busy and app.turn_failed
        assert not app.query_one(ComposeInput).disabled
    assert app.session_log.path.exists()
    events = read_session(app.session_log.path)
    assert isinstance(events[0], TaskStarted) and events[0].task == "hemen dur"
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "cancelled"


async def test_cancel_during_delta_render_records_cancelled_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    model = ControlledModel()
    app = make_app(model, tmp_path)

    async def blocked_append(message: ChatMessage, text: str) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ChatMessage, "append_delta", blocked_append)
    async with app.run_test():
        await app.submit("render beklerken iptal")
        await asyncio.wait_for(entered.wait(), timeout=2)
        await app.action_stop()

    events = read_session(app.session_log.path)
    assert isinstance(events[-1], TaskFinished)
    assert events[-1].reason == "cancelled"
    assert "Durduruldu" in write_report(app.session_log.path).read_text(encoding="utf-8")


async def test_quit_waits_for_cancellation_and_preserves_log(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("bekle")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        await pilot.press("ctrl+q")
    assert model.closed
    events = read_session(app.session_log.path)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "cancelled"


async def test_model_failure_shows_an_error_card_and_enter_retries(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("hata")
        await app.wait_turn()
        await until(
            pilot,
            lambda: app.turn_failed and not app.busy and bool(app.query(ErrorCard)),
            "the error card",
        )
        assert await app.build_report() is not None
        events = read_session(app.session_log.path)
        assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"
        assert events[-1].error
        card = app.query_one(ErrorCard)
        assert card.body == copy.error_text(events[-1].error)  # classified, never the raw text
        assert copy.RETRY_HINT in str(app.query_one(".error-hint", Static).render())
        # The error is told once, in the card: the status line stays empty.
        assert str(app.query_one("#status", Static).render()) == ""
        await app.submit("/help")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the help window")
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, InfoScreen), "the window to close")
        assert str(app.query_one("#status", Static).render()) == ""
        # Empty Enter sends the failed message again; no second "Sen" card.
        await pilot.press("enter")
        await app.wait_turn()
        starts = [e for e in read_session(app.session_log.path) if e.kind == "task_started"]
        assert len(starts) == 2
        assert [c.role for c in app.query(ChatMessage)].count(copy.ROLE_USER) == 1
        assert len(app.query(ErrorCard)) == 2


async def test_exception_in_the_turn_loop_is_a_per_turn_error_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(
        ScriptedLLM([AssistantMessage(text="ikinci"), AssistantMessage(text="üç")]), tmp_path
    )
    real = app.summary.update
    raised: list[bool] = []

    def flaky(event: Event) -> None:
        if not raised:
            raised.append(True)
            raise RuntimeError(f"bozuk {tmp_path}/src/x.py")
        real(event)

    monkeypatch.setattr(app.summary, "update", flaky)
    async with app.run_test() as pilot:
        await app.submit("bir")
        await app.wait_turn()
        await until(pilot, lambda: bool(app.query(ErrorCard)), "the error card")
        card = app.query_one(ErrorCard)
        assert "bozuk src/x.py" in card.body and str(tmp_path) not in card.body
        assert app.turn_failed and not app.busy
        await app.submit("iki")
        await app.wait_turn()
        assert not app.turn_failed and list(app.query(ChatMessage))[-1].source == "ikinci"


async def test_resize_and_theme_preserve_draft_and_messages(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([AssistantMessage(text="Yanıt")]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("ilk mesaj")
        await app.wait_turn()
        editor = app.query_one(ComposeInput)
        editor.load_text("korunacak taslak")
        await pilot.resize_terminal(60, 20)
        await pilot.press("ctrl+t")
        await until(pilot, lambda: app.theme == "harness-light", "the light theme")
        assert editor.text == "korunacak taslak"
        assert len(app.query(ChatMessage)) == 2
        assert editor.region.bottom <= 20


def picker_app(tmp_path: Path) -> HarnessApp:
    """ChatGPT'de iki model; diğer sağlayıcılar kapalı ya da bağlı değil."""

    async def load_models(provider: Provider) -> list[ModelInfo]:
        if provider.name != "chatgpt":
            raise RuntimeError("kapalı")
        return [
            ModelInfo(slug="luna", display_name="Luna", efforts=[Effort(name="low")]),
            ModelInfo(
                slug="sol",
                display_name="Sol",
                efforts=[Effort(name="medium"), Effort(name="high")],
            ),
        ]

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, name, effort: ScriptedLLM([]),
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )
    return HarnessApp(session)


async def test_model_window_filters_as_you_type_and_then_asks_the_effort(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/model")
        await until(pilot, lambda: isinstance(app.screen, PickerScreen), "the model window")
        screen = app.screen
        assert isinstance(screen, PickerScreen) and screen.picker.kind == "model"
        await until(
            pilot, lambda: screen.query_one(OptionList).highlighted is not None, "the cursor"
        )
        listing = screen.query_one(OptionList)
        # İmleç şu anki modelde başlar (0: grup başlığı).
        assert listing.highlighted is not None
        assert screen.shown[listing.highlighted].value == "chatgpt/luna"  # type: ignore[union-attr]

        await pilot.press(*"sol")
        await until(
            pilot, lambda: [c.value for c in screen.shown if c] == ["chatgpt/sol"], "the filter"
        )
        await pilot.press("enter")
        await until(
            pilot,
            lambda: isinstance(app.screen, PickerScreen) and app.screen.picker.kind == "effort",
            "the effort window",
        )

        assert app.session.model == "sol"
        await pilot.press("down", "down", "enter")  # varsayılan → medium → high
        await until(pilot, lambda: not isinstance(app.screen, PickerScreen), "the window to close")
        assert app.session.label == "sol · düşünme: high · chatgpt"
        assert "sol · high" in str(app.query_one("#infobar", Static).render())
        assert "sol" not in str(app.query_one("#topbar", Static).render())


async def test_escape_closes_the_window_without_changing_anything(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/anatomy")
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
        screen = app.screen
        assert isinstance(screen, LayerScreen)
        # The cursor starts on the first layer row, not on a group heading.
        await until(pilot, lambda: screen.current_row() is not None, "the cursor row")
        row = screen.current_row()
        assert row is not None and row.name == "agents_md"
        await pilot.press("down", "escape")
        await until(pilot, lambda: not isinstance(app.screen, LayerScreen), "the window to close")
        assert app.session.anatomy.name == "files"


async def test_layer_menu_escape_drops_the_changes_and_a_applies_them(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/anatomy")
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
        # context_prune, below the five instruction layers: switched, then dropped
        await pilot.press(*["down"] * 5, "space", "escape")
        await until(pilot, lambda: not isinstance(app.screen, LayerScreen), "the window to close")
        assert not app.session.anatomy.context_prune
        await app.submit("/anatomy")
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
        await pilot.press(*["down"] * 5, "space", "a")
        await until(pilot, lambda: app.session.anatomy.context_prune, "the layer to apply")


async def test_layer_menu_switches_layers_and_applies_them_once_on_close(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/anatomy")
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
        screen = app.screen
        assert isinstance(screen, LayerScreen)
        await until(pilot, lambda: screen.current_row() is not None, "the cursor row")
        await pilot.press(*["down"] * 5, "space")  # context_prune: a runtime layer
        await pilot.press("down", "down", "down", "down", "space")  # memory: changes the prompt
        await until(
            pilot,
            lambda: (
                "önbellek sıfırlanır" in str(screen.query_one("#layer-changes", Static).render())
            ),
            "the change summary",
        )
        changes = str(screen.query_one("#layer-changes", Static).render())
        assert copy.change_marks(["Bağlam budama", "Hafıza"], []) in changes
        assert "önbellek sıfırlanır" in changes
        assert not app.session.anatomy.context_prune  # nothing applied while the window is open
        detail = str(screen.query_one("#layer-detail", Static).render())
        assert copy.EFFECT_PROMPT in detail and copy.LAYER_DIFFERS in detail
        hint = str(screen.query_one(".dialog-keys", Static).render())
        assert "Enter uygula" in hint and "Esc vazgeç" in hint
        await pilot.press("enter")
        await until(pilot, lambda: not isinstance(app.screen, LayerScreen), "the window to close")
        assert app.session.anatomy.context_prune and app.session.anatomy.memory
        shown = toasts(app)
        assert any("Katmanlar: +Bağlam budama · +Hafıza" in m for m in shown)


async def test_connect_asks_for_a_hidden_key_and_saves_it(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/connect deepseek")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen), "the key window")
        screen = app.screen
        assert isinstance(screen, KeyScreen)
        field = screen.query_one(Input)
        assert field.password  # yazılan ekranda görünmez
        await until(pilot, lambda: app.focused is field, "the key field focus")
        await pilot.press(*"ds-gizli", "enter")
        # Bağlanınca o sağlayıcının modelleri açılır (burada sunucu "kapalı").
        await until(pilot, lambda: isinstance(app.screen, PickerScreen), "the model window")
        assert load_keys() == {"DEEPSEEK_API_KEY": "ds-gizli"}
        assert all("ds-gizli" not in m.source for m in app.query(ChatMessage))
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, PickerScreen), "the window to close")

        await app.submit("/connect openai")
        await until(pilot, lambda: isinstance(app.screen, KeyScreen), "the key window")
        await until(pilot, lambda: app.focused is app.screen.query_one(Input), "the key field")
        await pilot.press("escape")
        await until(pilot, lambda: copy.TOAST_KEY_NOT_SAVED in toasts(app), "the not-saved toast")
        assert "OPENAI_API_KEY" not in load_keys()


async def test_slash_opens_palette_suggests_and_tab_completes(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.text = "/se"
        popup = app.query_one("#suggest", OptionList)
        await until(
            pilot,
            lambda: (
                popup.display
                and bool(popup.options)
                and "/sessions" in str(popup.options[0].prompt)
            ),
            "the suggestions",
        )
        await pilot.press("tab")
        await until(
            pilot, lambda: editor.text == "/sessions " and not popup.display, "the completion"
        )

        editor.text = "/"
        # a bare `/` lists commands; Enter without moving opens the palette
        await until(pilot, lambda: popup.display and bool(popup.options), "the command list")
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, PickerScreen), "the palette")
        palette = app.screen
        assert isinstance(palette, PickerScreen) and palette.picker.kind == "command"
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, PickerScreen), "the palette to close")

        await app.submit("/status")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the status window")
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Durum"
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, InfoScreen), "the window to close")
        await app.submit("/theme light")
        await until(
            pilot, lambda: any(copy.THEME_LABELS["light"] in m for m in toasts(app)), "the toast"
        )
        assert not app.query(".command-message")  # onay sohbete değil bildirime düştü


async def test_ask_user_question_joins_the_chat_and_is_answered_from_the_editor(
    tmp_path: Path,
) -> None:
    arguments = json.dumps({"question": "Sayaç gizlensin mi?", "options": ["evet", "hayır"]})
    model = ScriptedLLM(
        [
            AssistantMessage(tool_calls=(ToolCall(id="q1", name="ask_user", arguments=arguments),)),
            AssistantMessage(text="Gizledim."),
        ]
    )
    app = make_app(model, tmp_path, "files+ask_user")
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("sayacı düzelt")
        status = app.query_one("#status", Static)
        await until(
            pilot,
            lambda: copy.ACTIVITY_WAITING_ANSWER in str(status.render()),
            "the waiting-for-answer status",
        )
        # Soru sohbetin bir parçası olarak düştü; ayrı pencere açılmadı.
        [question] = [m for m in app.query(ChatMessage) if "Sayaç gizlensin mi?" in m.source]
        editor = app.query_one(ComposeInput)
        editor.text = "1"
        await pilot.press("enter")
        await until(pilot, lambda: not app.busy, "the turn to finish")
        assert not app.turn_failed
        assert f"**{copy.ASK_ANSWER}:** evet" in question.source  # cevap sorunun altına işlendi
    finished = [e for e in read_session(app.session_log.path) if e.kind == "tool_finished"]
    assert finished[0].result.content == "The user answered: evet"  # pyright: ignore[reportAttributeAccessIssue]


async def test_blank_enter_answers_the_ask_user_question_with_no_answer(tmp_path: Path) -> None:
    arguments = json.dumps({"question": "Hangi biçim?", "options": ["csv", "json"]})
    model = ScriptedLLM(
        [
            AssistantMessage(tool_calls=(ToolCall(id="q1", name="ask_user", arguments=arguments),)),
            AssistantMessage(text="Varsayım: csv."),
        ]
    )
    app = make_app(model, tmp_path, "files+ask_user")
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("veriyi yaz")
        status = app.query_one("#status", Static)
        await until(
            pilot,
            lambda: copy.ACTIVITY_WAITING_ANSWER in str(status.render()),
            "the waiting-for-answer status",
        )
        app.query_one(ComposeInput).text = ""
        await pilot.press("enter")  # boş: cevap yok, ajan varsayımla sürer
        await until(pilot, lambda: not app.busy, "the turn to finish")
        assert not app.turn_failed
        [question] = [m for m in app.query(ChatMessage) if "Hangi biçim?" in m.source]
        assert copy.ASK_SKIPPED in question.source and copy.ask_hint(True) in question.source
    finished = [e for e in read_session(app.session_log.path) if e.kind == "tool_finished"]
    assert finished[0].result.content.startswith(  # pyright: ignore[reportAttributeAccessIssue]
        "The user cannot be asked right now"
    )


@pytest.mark.skipif(find_bash() is None, reason="bash yok")
async def test_infobar_follows_the_folder_bash_moved_into(tmp_path: Path) -> None:
    """Üst bar komutların başladığı klasörü gösterir: `cd alt` sonrası yol .../alt olur."""

    def cd(call_id: str, where: str) -> AssistantMessage:
        return AssistantMessage(
            tool_calls=(
                ToolCall(id=call_id, name="bash", arguments=json.dumps({"command": f"cd {where}"})),
            )
        )

    (tmp_path / "alt").mkdir()
    model = ScriptedLLM(
        [
            cd("c1", "alt"),
            AssistantMessage(text="Alt klasördeyim."),
            cd("c2", ".."),
            AssistantMessage(text="Köke döndüm."),
        ]
    )
    app = make_app(model, tmp_path, "bash")
    app.session.permissions.grant("bash")
    async with app.run_test(size=(140, 40)) as pilot:
        top = app.query_one("#topbar", Static)
        assert tmp_path.name in str(top.render()) and "/alt" not in str(top.render())
        await app.submit("alt klasöre geç")
        await app.wait_turn()
        await until(pilot, lambda: f"{tmp_path.name}/alt" in str(top.render()), "the folder")
        await app.submit("geri dön")
        await app.wait_turn()
        await until(pilot, lambda: "/alt" not in str(top.render()), "the folder to change back")


async def test_thinking_view_open_and_hidden_apply_to_past_thoughts(tmp_path: Path) -> None:
    app = make_app(ThinkingModel(), tmp_path)
    async with app.run_test() as pilot:
        await app.submit("kontrol et")
        await app.wait_turn()
        await app.run_command("/thinking açık")
        thought = app.query_one(ThoughtBlock)
        await until(pilot, lambda: not thought.collapsed and thought.display, "the open thought")
        assert app.session.thinking == "open"
        await app.run_command("/thinking hidden")
        await until(
            pilot, lambda: thought.region.height == 0, "the thought to hide"
        )  # çizilmez; kaynak metin kayıtta kalır


async def test_tool_lines_show_in_chat_unless_flow_panel_is_visible(tmp_path: Path) -> None:
    call = ToolCall(id="c1", name="list_dir", arguments='{"path": "."}')
    model = ScriptedLLM([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="Tamam.")])
    app = make_app(model, tmp_path)
    app.session.panel = "summary"
    async with app.run_test(size=(120, 36)) as pilot:
        await app.submit("listele")
        await app.wait_turn()
        await until(
            pilot,
            lambda: (
                bool(app.query(".tool-line"))
                and app.query_one(".tool-line").region.height == 1
                and app.query_one("#summary-scroll").region.height > 0
            ),
            "the tool row to be laid out",
        )
        # Başlangıç ve bitiş aynı satırdır: "● list_dir …" yerini sonuca bırakır.
        lines = [row_title(line) for line in app.query(".tool-line")]
        assert len(lines) == 1 and lines[0].startswith(f"{g.DOT} {copy.tool_verb('list_dir')}")
        line = app.query_one(".tool-line")
        assert app.session.panel == "summary" and line.region.height == 1
        assert app.query_one("#summary-scroll").region.height > 0
        await pilot.press("ctrl+b")  # özet -> akış: araç satırı akışta, sohbette değil
        await until(
            pilot,
            lambda: (
                app.session.panel == "flow"
                and line.region.height == 0
                and any(
                    str(e.render()).startswith(f"{g.OK} {copy.tool_verb('list_dir')}")
                    for e in app.query(".flow-entry")
                )
            ),
            "the flow panel",
        )
        flow = [str(e.render()) for e in app.query(".flow-entry")]
        done = f"{g.OK} {copy.tool_verb('list_dir')}"
        running = f"{g.RUNNING} {copy.tool_verb('list_dir', 'running')}"
        assert sum(e.startswith(done) for e in flow) == 1
        assert not any(e.startswith(running) for e in flow)
        await pilot.press("ctrl+b")  # akış -> kapalı: panel yok, sohbet tam genişlik
        await until(
            pilot,
            lambda: (
                app.session.panel == "off"
                and app.query_one("#flow-pane").region.width == 0
                and line.region.height == 1
            ),
            "the panel to close",
        )


async def test_narrow_terminal_hides_the_panel_but_keeps_the_choice(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    app.session.panel = "summary"
    async with app.run_test(size=(80, 30)) as pilot:
        await until(
            pilot, lambda: app.query_one("#flow-pane").region.width == 0, "the panel to hide"
        )
        assert app.session.panel == "summary"


async def test_summary_panel_tracks_plan_files_and_turn(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    steps = [{"step": "Oku", "status": "completed"}, {"step": "Düzelt", "status": "in_progress"}]
    calls = (
        ToolCall(id="p1", name="update_plan", arguments=json.dumps({"steps": steps})),
        ToolCall(id="r1", name="read_file", arguments='{"path": "a.py"}'),
    )
    model = ScriptedLLM([AssistantMessage(tool_calls=calls), AssistantMessage(text="Tamam.")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await app.submit("planla")
        await app.wait_turn()
        await until(
            pilot,
            lambda: re.search(
                rf"{copy.ROW_TOOLS}\s+2", str(app.query_one("#summary", Static).render())
            ),
            "the summary",
        )
        shown = str(app.query_one("#summary", Static).render())
    assert f"{copy.TASK} 1 · {copy.DONE}" in shown
    assert "✓ Oku" in shown and "▸ Düzelt" in shown
    assert copy.SECTION_FILES in shown and "a.py" in shown
    assert re.search(rf"{copy.ROW_TOOLS}\s+2", shown)


async def test_newline_keys_work_where_shift_enter_is_plain_enter(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("b", "i", "r", "ctrl+j", "i", "k", "i", "backslash", "enter", "u", "c")
        assert app.query_one(ComposeInput).text == "bir\niki\nuc"
        assert not app.busy  # hiçbiri göndermedi


async def test_ctrl_c_clears_draft_then_needs_two_presses_to_quit(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("t", "a", "s", "l", "a", "k")
        await pilot.press("ctrl+c")
        assert app.query_one(ComposeInput).text == "" and app.is_running
        await pilot.press("ctrl+c")
        assert app.is_running  # tek basış çıkmaz, uyarır
        await pilot.press("ctrl+c")
        await until(pilot, lambda: not app.is_running, "the app to exit")
    assert app.return_code == 0


async def test_ctrl_c_stops_a_running_turn(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        await app.submit("uzun iş")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        await pilot.press("ctrl+c")
        await until(pilot, lambda: not app.busy and app.turn_failed, "the stopped state")
        assert app.is_running


async def test_copy_also_uses_the_system_clipboard_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied: list[str] = []

    def copy(text: str) -> bool:
        copied.append(text)
        return True

    monkeypatch.setattr("openhood.cli.tui.base.copy_text", copy)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        app.copy_to_clipboard("merhaba")
        await until(pilot, lambda: bool(copied), "the clipboard tool call")
    assert copied == ["merhaba"] and app.clipboard == "merhaba"


async def test_ctrl_v_pastes_the_system_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def paste() -> str | None:
        return "panodan gelen"

    monkeypatch.setattr("openhood.cli.compose.paste_text", paste)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+v")
        await until(pilot, lambda: bool(app.query_one(ComposeInput).text), "the pasted text")
        assert app.query_one(ComposeInput).text == "panodan gelen"


async def test_keymap_file_rebinds_and_updates_the_hint(tmp_path: Path) -> None:
    (tmp_path / "keys.json").write_text('{"panel": "f2", "bozuk": 3}', encoding="utf-8")
    keymap = load_keymap(tmp_path / "keys.json")
    assert keymap == {"panel": "f2"}
    assert load_keymap(tmp_path / "yok.json") == {}
    app = make_app(ScriptedLLM([]), tmp_path)
    app._keymap = keymap  # pyright: ignore[reportPrivateUsage]
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.press("f2")
        await until(
            pilot, lambda: app.session.panel == "summary", "the panel switch"
        )  # off -> summary
        assert copy.FOOTER_HINT in str(app.query_one("#keys", Static).render())
        assert "`F2`" in app.shortcuts_text() and "Ctrl+B" not in app.shortcuts_text()
        await pilot.press("question_mark")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the shortcuts window")
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Kısayollar"


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def attachments_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "ekler"
    monkeypatch.setattr("openhood.cli.attachments.ATTACHMENTS_HOME", folder)
    return folder


async def settle(pilot: Pilot[None], done: Callable[[], object]) -> None:
    """Ek, iş parçacığında okunur: koşul sağlanana dek birkaç kare bekle."""
    await until(pilot, done, "the attachment to be read", tries=200)


async def test_dropped_image_becomes_a_label_and_goes_with_the_message(
    tmp_path: Path, attachments_home: Path
) -> None:
    picture = tmp_path / "ekran.png"
    picture.write_bytes(PNG_BYTES)
    model = ScriptedLLM([AssistantMessage(text="Bir ekran görüntüsü.")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        editor = app.query_one(ComposeInput)
        await pilot.press(*"bu ne")
        editor.post_message(events.Paste(f"'{picture}'"))  # terminal sürükleneni böyle yollar
        await settle(pilot, lambda: editor.attachments())
        assert editor.text == "bu ne [Görsel 1] "
        bar = app.query_one("#attachments", Static)
        assert bar.display and "[Görsel 1] ekran.png" in str(bar.render())
        await pilot.press("enter")
        await until(pilot, lambda: bool(model.received), "the message to reach the model")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and not bar.display, "the turn to finish")
        sent = model.received[0][-1]
        assert isinstance(sent, UserMessage) and sent.text == "bu ne [Görsel 1]"
        assert [Path(i.path).parent for i in sent.images] == [attachments_home]
        user = next(m for m in app.query(ChatMessage) if m.role == copy.ROLE_USER)
        assert "- [Görsel 1] ekran.png · 1 KB" in user.source
        assert not bar.display and not editor.attachments()  # gönderince ekler temizlenir


async def test_deleting_the_label_drops_the_attachment(
    tmp_path: Path, attachments_home: Path
) -> None:
    picture = tmp_path / "a.png"
    picture.write_bytes(PNG_BYTES)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.post_message(events.Paste(str(picture)))
        await settle(pilot, lambda: editor.attachments())
        assert editor.attachments()
        editor.text = "etiketsiz metin"
        await until(
            pilot,
            lambda: (
                editor.attachments() == [] and not app.query_one("#attachments", Static).display
            ),
            "the attachment to drop",
        )


async def test_model_without_image_input_keeps_the_draft(
    tmp_path: Path, attachments_home: Path
) -> None:
    picture = tmp_path / "a.png"
    picture.write_bytes(PNG_BYTES)
    model = ScriptedLLM([AssistantMessage(text="gitmemeli")])
    app = make_app(model, tmp_path)

    async def text_only() -> bool | None:
        return False

    app.session.image_support = text_only  # type: ignore[method-assign]
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        await pilot.press(*"bak")
        editor.post_message(events.Paste(str(picture)))
        await settle(pilot, lambda: editor.attachments())
        await pilot.press("enter")
        await until(
            pilot, lambda: copy.toast_no_images(app.session.model) in toasts(app), "the toast"
        )
        assert not app.busy and model.received == []
        assert editor.text == "bak [Görsel 1] " and editor.attachments()


async def test_ctrl_v_attaches_a_clipboard_image_when_there_is_no_text(
    tmp_path: Path, attachments_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_text() -> str | None:
        return None

    def screenshot() -> bytes | None:
        return PNG_BYTES

    monkeypatch.setattr("openhood.cli.compose.paste_text", no_text)
    monkeypatch.setattr("openhood.cli.compose.paste_image", screenshot)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        await pilot.press("ctrl+v")
        await settle(pilot, lambda: editor.attachments())
        [(label, image)] = editor.attachments()
        assert label == "[Görsel 1]" and image.name == "pano-1"
        assert image.media_type == "image/png" and Path(image.path).parent == attachments_home


async def test_slash_skill_shows_the_command_and_sends_the_skill_to_the_agent(
    tmp_path: Path,
) -> None:
    skill = tmp_path / ".agents/skills/uml/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\ndescription: Diyagram.\n---\n\nÖnce tara.\n", encoding="utf-8")
    model = ScriptedLLM([AssistantMessage(text="tamam")])
    app = make_app(model, tmp_path, anatomy="bash+skills")
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("/uml core katmanı")
        await app.wait_turn()
        await until(pilot, lambda: len(app.query(ChatMessage)) == 2 and not app.busy, "the cards")
        user = app.agent.history[-2]
        assert isinstance(user, UserMessage)
        assert "Önce tara." in user.text and user.text.endswith("User request: core katmanı")
        cards = [(c.role, c.source) for c in app.query(ChatMessage)]
        assert cards == [("Sen", "/uml core katmanı"), ("Ajan", "tamam")]


async def test_flow_pairs_never_glue_label_and_value(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    app.session.panel = "flow"
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        items = [("Durum", "Tamamlandı"), ("Openhood müdahalesi", "1"), ("Önbellekten girdi", "—")]
        lines = app.pairs_text(items).plain.splitlines()
        assert lines[0].startswith("Durum ") and lines[0].endswith("Tamamlandı")
        for line in lines:
            assert "müdahalesi1" not in line and "girdi—" not in line


async def test_window_title_names_the_project_and_marks_a_running_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    written: list[str] = []
    monkeypatch.setattr(HarnessApp, "is_headless", property(lambda self: False))
    async with app.run_test() as pilot:
        await until(pilot, lambda: app._driver is not None, "the driver")  # pyright: ignore[reportPrivateUsage]
        driver = app._driver  # pyright: ignore[reportPrivateUsage]
        assert driver is not None
        monkeypatch.setattr(driver, "write", written.append)
        app.push_window_title()
        app.busy = True
        app.busy = False
        app.pop_window_title()
        monkeypatch.setenv("OPENHOOD_NO_TITLE", "1")
        app.push_window_title()
    name = tmp_path.name
    written = [w for w in written if w.startswith(("\x1b]2;", "\x1b[22;", "\x1b[23;"))]
    assert written == [
        "\x1b[22;0t",
        f"\x1b]2;Openhood · {name}\x07",
        f"\x1b]2;● Openhood · {name}\x07",
        f"\x1b]2;Openhood · {name}\x07",
        "\x1b[23;0t",
    ]


# ---------------------------------------------------------------- live channel (outside messages)


async def open_dialog(app: HarnessApp, pilot: Pilot[None]) -> PermissionBlock:
    await dialog_ready(app, pilot)
    return cast(PermissionBlock, app.permission_block)


def live_entry(app: HarnessApp, folder: Path) -> LiveEntry:
    assert app.live is not None
    return next(e for e in read_entries(folder) if e.live_id == app.live.live_id)


async def test_outside_message_asks_then_runs_as_a_marked_turn(
    tmp_path: Path, run_home: Path
) -> None:
    model = ScriptedLLM([AssistantMessage(text="Dışarıya cevap")])
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        editor = app.query_one(ComposeInput)
        editor.load_text("yarım kalan taslak")
        sending = asyncio.create_task(
            send_message(live_entry(app, run_home), "durum nedir?", sender="claude")
        )
        dialog = await open_dialog(app, pilot)
        title = str(dialog.query_one("#permission-title", Static).render())
        body = str(dialog.query_one("#permission-args", Static).render())
        assert "Dışarıdan mesaj: claude" in title and body == "durum nedir?"
        dialog.query_one("#allow", PermissionOption).press()
        reply = await asyncio.wait_for(sending, timeout=10)
        await until(
            pilot,
            lambda: not app.busy and len(app.query(ChatMessage)) == 2,
            "the outside turn to settle",
        )

        assert reply.kind == "result" and reply.result is not None
        assert reply.result["result"] == "Dışarıya cevap"
        assert reply.result["subtype"] == "success" and reply.result["num_turns"] == 1
        assert Path(reply.result["log_path"]) == app.session_log.path
        assert [c.role for c in app.query(ChatMessage)] == ["Dışarıdan (claude)", "Ajan"]
        assert editor.text == "yarım kalan taslak"  # the draft is not touched
        assert not app.busy and not app.turn_failed
    sent = [m for m in model.received[0] if m.role == "user"][-1].text
    assert sent == "[Message from another harness: claude]\ndurum nedir?"
    kinds = [e.kind for e in read_session(app.session_log.path)]
    assert kinds.count("task_started") == 1 and kinds.count("task_finished") == 1
    assert read_entries(run_home) == []  # registry removed on exit


async def test_denied_outside_message_never_reaches_the_model(
    tmp_path: Path, run_home: Path
) -> None:
    model = ScriptedLLM([])
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        sending = asyncio.create_task(send_message(live_entry(app, run_home), "yap", sender="x"))
        await open_dialog(app, pilot)
        await pilot.press("escape")  # Esc is "reddet"
        reply = await asyncio.wait_for(sending, timeout=10)
        await until(pilot, lambda: not dialog_open(app), "the dialog to close")

        assert (reply.kind, reply.reason) == ("rejected", copy.DENIED)
        assert not dialog_open(app) and not app.busy
        assert model.received == [] and len(app.query(ChatMessage)) == 0


async def test_session_grant_skips_the_question_for_later_messages(
    tmp_path: Path, run_home: Path
) -> None:
    model = ScriptedLLM([AssistantMessage(text="bir"), AssistantMessage(text="iki")])
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        entry = live_entry(app, run_home)
        first = asyncio.create_task(send_message(entry, "a", sender="claude"))
        dialog = await open_dialog(app, pilot)
        dialog.query_one("#always", PermissionOption).press()
        assert (await asyncio.wait_for(first, timeout=10)).kind == "result"
        await until(pilot, lambda: not app.busy and not dialog_open(app), "the turn to settle")

        second = await asyncio.wait_for(send_message(entry, "b", sender="claude"), timeout=10)

        assert second.kind == "result" and second.result is not None
        assert second.result["result"] == "iki" and not dialog_open(app)


async def test_message_during_a_turn_is_queued_and_asked_afterwards(
    tmp_path: Path, run_home: Path
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("kendi işim")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        entry = live_entry(app, run_home)
        status = await fetch_status(entry)
        assert status is not None and status["busy"] is True and status["queued"] == 0

        queued = await asyncio.wait_for(
            send_message(entry, "sıradaki", sender="claude", wait=False), timeout=10
        )
        assert queued.kind == "queued"
        assert not dialog_open(app)  # not asked while the user's own turn runs
        status = await fetch_status(entry)
        assert status is not None and status["queued"] == 1

        waiting = asyncio.create_task(send_message(entry, "ikinci", sender="codex"))
        model.pieces.put_nowait(None)  # the user's turn ends
        dialog = await open_dialog(app, pilot)
        assert "claude" in str(dialog.query_one("#permission-title", Static).render())
        dialog.query_one("#allow", PermissionOption).press()  # no-wait sender: its turn runs
        model.pieces.put_nowait(None)
        await until(
            pilot,
            lambda: dialog_open(app) and app.permission_block is not dialog,
            "the second dialog",
        )
        dialog2 = await open_dialog(app, pilot)
        assert "codex" in str(dialog2.query_one("#permission-title", Static).render())
        dialog2.query_one("#allow", PermissionOption).press()
        model.pieces.put_nowait(None)
        reply = await asyncio.wait_for(waiting, timeout=10)
        expected = ["Sen", "Ajan", "Dışarıdan (claude)", "Ajan", "Dışarıdan (codex)", "Ajan"]
        await until(
            pilot, lambda: [c.role for c in app.query(ChatMessage)] == expected, "the chat roles"
        )

        assert reply.kind == "result" and reply.result is not None
        roles = [c.role for c in app.query(ChatMessage)]
        assert roles == ["Sen", "Ajan", "Dışarıdan (claude)", "Ajan", "Dışarıdan (codex)", "Ajan"]


async def test_stopping_an_outside_turn_sends_the_cancelled_result(
    tmp_path: Path, run_home: Path
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        sending = asyncio.create_task(
            send_message(live_entry(app, run_home), "uzun iş", sender="claude")
        )
        dialog = await open_dialog(app, pilot)
        dialog.query_one("#allow", PermissionOption).press()
        await asyncio.wait_for(model.entered.wait(), timeout=5)
        await until(pilot, lambda: app.busy, "the outside turn to be busy")
        await app.action_stop()
        reply = await asyncio.wait_for(sending, timeout=10)

        assert reply.kind == "result" and reply.result is not None
        assert (reply.result["subtype"], reply.result["is_error"]) == ("cancelled", True)
        assert app.turn_failed


async def test_outside_message_is_still_handled_after_the_user_stops_a_turn(
    tmp_path: Path, run_home: Path
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("başla")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        entry = live_entry(app, run_home)
        waiting = asyncio.create_task(send_message(entry, "sırada", sender="claude"))
        for _ in range(200):  # wait until it is queued behind the running turn
            await pilot.pause(0.02)
            status = await fetch_status(entry)
            if status is not None and status["queued"] == 1:
                break
        else:
            raise AssertionError("the outside message was never queued")
        await app.action_stop()  # the user's turn is cancelled; the session stays usable
        await until(pilot, lambda: dialog_open(app), "the approval dialog")
        assert dialog_open(app)  # the queued message asks for approval
        app.permission_block.choose("deny")  # type: ignore[union-attr]
        reply = await asyncio.wait_for(waiting, timeout=10)

        assert (reply.kind, reply.reason) == ("rejected", copy.DENIED)


async def test_status_reports_the_live_session_id(tmp_path: Path, run_home: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        status = await fetch_status(live_entry(app, run_home))

        assert status is not None and status["session_id"] == app.session_log.path.stem
        assert status["busy"] is False and status["root"] == tmp_path.as_posix()
        assert app.live is not None
        assert any(f"Canlı kanal açık: {app.live.live_id}" in m for m in toasts(app))
        assert app.live.live_id not in str(app.query_one("#welcome", Static).render())


async def test_no_live_channel_without_a_folder(tmp_path: Path, run_home: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert app.live is None and not run_home.exists()


async def test_start_turn_rejects_an_outside_message_it_cannot_start(
    tmp_path: Path, run_home: Path
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path, live_folder=run_home)
    async with app.run_test(size=(100, 30)) as pilot:
        loop = asyncio.get_running_loop()
        await app.submit("kendi işim")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        busy = Incoming("x", "claude", True, loop)
        await app.start_turn("x", incoming=busy)
        assert await asyncio.wait_for(busy.verdict, timeout=2) == (False, "Oturum meşgul")

        model.pieces.put_nowait(None)
        await app.wait_turn()
        await until(
            pilot, lambda: not app.busy and len(app.query(ChatMessage)) == 2, "the turn to finish"
        )
        assert model.calls == 1


# ---------------------------------------------------------------- bypassPermissions


async def test_bypass_runs_a_write_without_a_dialog_and_answers_ask_user_blank(
    tmp_path: Path,
) -> None:
    write = ToolCall(id="w", name="write_file", arguments='{"path": "yeni.txt", "content": "x"}')
    ask = ToolCall(id="q", name="ask_user", arguments=json.dumps({"question": "Hangi biçim?"}))
    model = ScriptedLLM(
        [
            AssistantMessage(tool_calls=(write,)),
            AssistantMessage(tool_calls=(ask,)),
            AssistantMessage(text="Varsayım: düz metin."),
        ]
    )
    app = make_app(model, tmp_path, "files+ask_user", permission_mode=PermissionMode.BYPASS)
    async with app.run_test(size=(100, 30)) as pilot:
        opened: list[object] = []
        original = app.push_screen_wait

        async def spy(screen: Any) -> Any:
            opened.append(screen)
            return await original(screen)

        app.push_screen_wait = spy  # type: ignore[method-assign]
        await app.submit("dosyayı yaz")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to finish")
        assert not app.turn_failed
        assert opened == []  # neither a permission dialog nor a picker
        assert copy.PERM_BYPASS in str(app.query_one("#infobar", Static).render())
    assert (tmp_path / "yeni.txt").read_text(encoding="utf-8") == "x"
    finished = [e for e in read_session(app.session_log.path) if e.kind == "tool_finished"]
    assert finished[1].result.content.startswith(  # pyright: ignore[reportAttributeAccessIssue]
        "The user cannot be asked right now"
    )


async def test_bypass_outside_message_skips_the_approval_dialog(
    tmp_path: Path, run_home: Path
) -> None:
    model = ScriptedLLM([AssistantMessage(text="Tamam")])
    app = make_app(model, tmp_path, live_folder=run_home, permission_mode=PermissionMode.BYPASS)
    async with app.run_test(size=(100, 30)) as pilot:
        await until(pilot, lambda: app.live is not None, "the live channel")
        sending = asyncio.create_task(
            send_message(live_entry(app, run_home), "yap", sender="claude")
        )
        reply = await asyncio.wait_for(sending, timeout=10)
        await until(pilot, lambda: not app.busy, "the turn to settle")
        assert reply.kind == "result" and not dialog_open(app)


async def test_step_limit_shows_the_final_report_in_the_conversation(tmp_path: Path) -> None:
    call = ToolCall(id="r1", name="read_file", arguments='{"path": "yok.txt"}')
    model = ScriptedLLM(
        [AssistantMessage(tool_calls=(call,)), AssistantMessage(text="Kapanış: dosya yok.")]
    )
    app = make_app(model, tmp_path)
    app.session.max_steps = 1
    app.session.agent = app.session._build_agent([])  # pyright: ignore[reportPrivateUsage]
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("oku")
        await app.wait_turn()
        await until(
            pilot,
            lambda: (
                not app.busy and len(app.query(ChatMessage)) == 2 and bool(app.query(".turn-note"))
            ),
            "the final report and the step-limit note",
        )
        assert not app.turn_failed
        assert [c.role for c in app.query(ChatMessage)] == [copy.ROLE_USER, copy.ROLE_AGENT]
        assert list(app.query(ChatMessage))[-1].source == "Kapanış: dosya yok."
        notes = [n.plain for n in app.query(".turn-note")]  # type: ignore[attr-defined]
        assert notes == [f"{g.WARN} {copy.step_limit_status(1)}"]
        events = read_session(app.session_log.path)
        assert any(
            e.kind == "harness_intervened" and e.layer == "step_limit"
            for e in events  # type: ignore[attr-defined]
        )


def tool_rows(app: HarnessApp) -> list[str]:
    """Chat rows in order, groups included: tool lines show their text, groups their title."""
    rows: list[str] = []
    for widget in app.query_one("#conversation").children:
        if not (widget.has_class("tool-line") or widget.has_class("tool-group")):
            continue
        if isinstance(widget, ToolGroup):
            rows.append(f"[group] {widget.plain}")
        else:
            rows.append(cast(str, widget.plain))  # type: ignore[attr-defined]
    return rows


def calls(*items: tuple[str, str, dict[str, Any]], reasoning: str = "") -> AssistantMessage:
    tool_calls = tuple(
        ToolCall(id=call_id, name=name, arguments=json.dumps(args)) for call_id, name, args in items
    )
    return AssistantMessage(tool_calls=tool_calls, reasoning=reasoning)


async def run_turn(app: HarnessApp, pilot: Pilot[None], text: str = "yap") -> None:
    await app.submit(text)
    await app.wait_turn()
    await until(pilot, lambda: not app.busy, "the turn to finish")
    await layout_settled(app, pilot)


async def test_failed_tool_row_has_a_fail_glyph_and_a_short_reason(tmp_path: Path) -> None:
    model = ScriptedLLM(
        [calls(("c1", "read_file", {"path": "yok.txt"})), AssistantMessage(text="Bulamadım.")]
    )
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await run_turn(app, pilot)
        row = app.query_one(".tool-line")
        text = row_title(row)
        head = f"{g.DOT} {copy.tool_verb('read_file', 'failed')} yok.txt\n   {g.CHILD} {g.FAIL} "
        assert text.startswith(head) and len(text) > len(head)
        assert "list_dir" not in text  # no tool id on the screen
        assert row.has_class("tool-error") and not row.has_class("tool-warn")


@pytest.mark.skipif(find_bash() is None, reason="bash yok")
async def test_bash_row_shows_the_command_and_marks_a_nonzero_exit(tmp_path: Path) -> None:
    # bash runs through Git Bash on Windows: a native backslash path in the command
    # text gets eaten by its own escaping, so write it the way a model actually must.
    command = f"cd {tmp_path.as_posix()} && echo hi && exit 3"
    model = ScriptedLLM(
        [
            calls(("c1", "bash", {"command": "echo selam"})),
            calls(("c2", "bash", {"command": command})),
            AssistantMessage(text="Bitti."),
        ]
    )
    app = make_app(model, tmp_path, "bash")
    app.session.permissions.grant("bash")
    async with app.run_test(size=(120, 36)) as pilot:
        await run_turn(app, pilot)
        ok_row, bad_row = (row_title(r) for r in app.query(".tool-line"))
        # Success: no exit code; the command is the row.
        run = copy.tool_verb("bash")
        assert ok_row.startswith(f"{g.DOT} {run} echo selam") and "çıkış" not in ok_row
        # Non-zero exit: warning glyph, exit code kept, `cd <root> &&` and the root path gone.
        assert bad_row.startswith(f"{g.DOT} {run} echo hi && exit 3")
        assert bad_row.endswith(f"{g.CHILD} {g.WARN} {copy.outcome_text('çıkış kodu 3')}")
        assert str(tmp_path) not in bad_row
        assert [r.has_class("tool-warn") for r in app.query(".tool-line")] == [False, True]


async def test_file_row_shows_the_relative_path_even_when_given_absolute(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("", encoding="utf-8")  # an empty file may be rewritten unread
    absolute = str(tmp_path / "a.py")
    model = ScriptedLLM(
        [
            calls(("c1", "write_file", {"path": absolute, "content": "y = 2\n"})),
            AssistantMessage(text="Yazdım."),
        ]
    )
    app = make_app(model, tmp_path)
    app.session.permissions.grant("write_file")
    async with app.run_test(size=(120, 36)) as pilot:
        await run_turn(app, pilot)
        row = row_title(app.query_one(".tool-line"))
    assert (
        row.startswith(f"{g.DOT} {copy.tool_verb('write_file')} a.py") and str(tmp_path) not in row
    )


async def test_long_user_message_starts_folded_and_a_click_expands_it(tmp_path: Path) -> None:
    text = "\n".join(f"satır {n}" for n in range(1, 21))
    app = make_app(ScriptedLLM([AssistantMessage(text="Tamam.")]), tmp_path)
    async with app.run_test(size=(120, 50)) as pilot:
        await run_turn(app, pilot, text)
        message = next(m for m in app.query(ChatMessage) if m.role == copy.ROLE_USER)
        more = message.query_one(".message-more", Static)
        assert message.source == text  # the full text stays the source of truth
        assert str(more.render()) == copy.fold_more(12)
        folded_height = message.region.height
        assert "satır 8" in message.markdown.source and "satır 9" not in message.markdown.source
        await pilot.click(message)
        # The click handler re-renders the Markdown asynchronously: wait for it, not one frame.
        await settle(pilot, lambda: "satır 20" in message.markdown.source)
        await until(pilot, lambda: message.region.height > folded_height, "the message to grow")
        assert "satır 20" in message.markdown.source
        short = ChatMessage("Sen", "\n".join(["a"] * 8), kind="user")
        assert not short.has_class("foldable")


async def test_consecutive_reads_collapse_into_one_exploration_row(tmp_path: Path) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    model = ScriptedLLM(
        [
            calls(("c1", "read_file", {"path": "a.py"})),
            calls(("c2", "read_file", {"path": "b.py"})),
            calls(("c3", "search", {"pattern": "x"})),
            calls(("c4", "write_file", {"path": "d.py", "content": "z = 3\n"})),
            calls(("c5", "read_file", {"path": "c.py"})),
            AssistantMessage(text="Bitti."),
        ]
    )
    app = make_app(model, tmp_path)
    app.session.permissions.grant("write_file")
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        groups = list(app.query(ToolGroup))
        assert len(groups) == 1 and groups[0].collapsed
        assert groups[0].plain.startswith(f"{g.DOT} {group_head(read=2, search=1)}")
        inside = [row_title(r) for r in groups[0].query(".tool-line")]
        read = f"{g.DOT} {copy.tool_verb('read_file')}"
        assert [r.split("  ")[0] for r in inside] == [
            f"{read} a.py",
            f"{read} b.py",
            f"{g.DOT} {copy.tool_verb('search')} “x”",
        ]
        # The write closes the group; the single read after it stays a plain row.
        rows = tool_rows(app)
        assert rows[-2].startswith(f"{g.DOT} {copy.tool_verb('write_file')} d.py")
        assert rows[-1].startswith(f"{g.DOT} {copy.tool_verb('read_file')} c.py")
        assert sum(r.startswith("[group]") for r in rows) == 1


async def test_model_text_closes_the_exploration_group(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    read = ("c1", "read_file", {"path": "a.py"})
    model = ScriptedLLM(
        [
            calls(read),
            AssistantMessage(text="Bakıyorum.", tool_calls=calls(("c2", *read[1:])).tool_calls),
            calls(("c3", *read[1:])),
            AssistantMessage(text="Bitti."),
        ]
    )
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        # read | text + read | read: the text keeps the first read out of the later pair.
        assert [r.startswith("[group]") for r in tool_rows(app)] == [False, True]
        assert tool_rows(app)[1].startswith(f"[group] {g.DOT} {group_head(read=2)}")


@pytest.mark.skipif(find_bash() is None, reason="bash yok")
async def test_read_only_bash_groups_but_a_write_command_does_not(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("abc\n", encoding="utf-8")
    model = ScriptedLLM(
        [
            calls(("c1", "bash", {"command": "cat a.txt"})),
            calls(("c2", "bash", {"command": 'grep -rn "abc" . | head -5'})),
            calls(("c3", "bash", {"command": "echo x > out.txt"})),
            AssistantMessage(text="Bitti."),
        ]
    )
    app = make_app(model, tmp_path, "bash")
    app.session.permissions.grant("bash")
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        rows = tool_rows(app)
        assert rows[0].startswith(f"[group] {g.DOT} {group_head(read=1, search=1)}")
        assert rows[1].startswith(f"{g.DOT} {copy.tool_verb('bash')} echo x > out.txt")
        assert len(rows) == 2


async def test_folded_thinking_moves_into_the_group_or_onto_the_row(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    model = ScriptedLLM(
        [
            calls(("c1", "read_file", {"path": "a.py"}), reasoning="Önce a.py'ye bakayım."),
            calls(("c2", "read_file", {"path": "a.py"}), reasoning="Bir daha okuyayım."),
            calls(
                ("c3", "write_file", {"path": "b.py", "content": "y\n"}), reasoning="Şimdi yazarım."
            ),
            AssistantMessage(text="Bitti.", reasoning="Özet."),
        ]
    )
    app = make_app(model, tmp_path)
    app.session.panel = "summary"
    app.session.permissions.grant("write_file")
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        group = app.query_one(ToolGroup)
        assert [t.source for t in group.query(ThoughtBlock)] == [
            "Önce a.py'ye bakayım.",
            "Bir daha okuyayım.",
        ]
        row = app.query_one(ToolRow)
        assert row.thought == "Şimdi yazarım." and row.plain.startswith(
            f"{g.DOT} {copy.tool_verb('write_file')} b.py"
        )
        # Only the answer's own thought stays a separate row, and it is not inside the others.
        loose = [t for t in app.query(ThoughtBlock) if t not in group.query(ThoughtBlock)]
        assert [t.source for t in loose] == ["Özet."]
        # Expanding the group shows the rows; the flow panel still logs every call.
        group.collapsed = False
        await until(
            pilot,
            lambda: group.query(".tool-line").first().region.height == 1,
            "the group to expand",
        )
        await pilot.press("ctrl+b")
        done = f"{g.OK} {copy.tool_verb('read_file')}"
        await until(
            pilot,
            lambda: (
                sum(str(e.render()).startswith(done) for e in app.query(".flow-entry")) == 2
                and group.region.height == 0
            ),
            "the flow panel to list the calls",
        )  # the panel lists the calls, the chat group hides
