"""The permission block under typing, shortcuts and windows; grants that say what they cover;
the frame timer that runs only while something runs; queued commands that must not pop a window."""

# pyright: reportPrivateUsage=false
# (these tests look inside the app on purpose)

import asyncio
import json
from pathlib import Path

import pytest
from test_tui import ControlledModel, make_app, open_dialog, toasts, until
from textual.pilot import Pilot

from openhood.cli import copy
from openhood.cli.tui import HarnessApp, LayerScreen, PermissionBlock
from openhood.cli.tui.pickers import InfoScreen
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

pytestmark = pytest.mark.anyio


def write_call(call_id: str = "c1") -> AssistantMessage:
    arguments = json.dumps({"path": "w.txt", "content": "x"})
    call = ToolCall(id=call_id, name="write_file", arguments=arguments)
    return AssistantMessage(text="", tool_calls=(call,))


def writer_app(tmp_path: Path) -> HarnessApp:
    return make_app(ScriptedLLM([write_call(), AssistantMessage(text="tamam")]), tmp_path)


async def settle(pilot: Pilot[None], rounds: int = 10) -> None:
    for _ in range(rounds):
        await pilot.pause()


async def test_typed_letters_do_not_answer_a_block_that_just_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PermissionBlock, "GUARD_SECONDS", 600)  # never ends by itself here
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        block = await open_dialog(app, pilot)
        assert block.index == 2  # the marker starts on "Reddet"
        await pilot.press("o", "e", "enter", "left")  # the tail of what the user was typing
        await settle(pilot, 3)
        assert app.permission_block is block and block.index == 2
        assert "write_file" not in app.session.session_grants
        block._ready_at = 0.0  # pyright: ignore[reportPrivateUsage]  # the guard time is over
        await pilot.press("enter")  # the marked answer is the safe one
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and app.permission_block is None, "the turn to end")
    assert not (tmp_path / "w.txt").exists()


async def test_escape_denies_even_inside_the_guard_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PermissionBlock, "GUARD_SECONDS", 0.5)
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        await open_dialog(app, pilot)
        await pilot.press("escape")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and app.permission_block is None, "the turn to end")
        assert app.permission_block is None and not (tmp_path / "w.txt").exists()


async def test_shift_tab_moves_the_marker_and_never_changes_the_permission_mode(
    tmp_path: Path,
) -> None:
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        block = await open_dialog(app, pilot)
        await pilot.press("shift+tab")
        await until(pilot, lambda: block.index == 1, "the marker to move")
        assert not app.session.permissions.bypass
        block.choose("deny")
        await app.wait_turn()


async def test_history_search_editor_and_shortcuts_do_nothing_while_a_request_is_open(
    tmp_path: Path,
) -> None:
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        app.query_one("#message-input").prompts.add("eski istem")  # type: ignore[attr-defined]
        await app.submit("yaz")
        block = await open_dialog(app, pilot)
        await pilot.press("ctrl+r", "ctrl+g")
        await app.action_shortcuts()
        await settle(pilot, 5)
        assert app.screen is app.screen_stack[0] and app.permission_block is block
        await pilot.press("escape")  # still answers the request
        await app.wait_turn()


async def test_escape_closes_a_window_on_top_and_leaves_the_request_open(tmp_path: Path) -> None:
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        block = await open_dialog(app, pilot)
        await app.push_screen(InfoScreen("Başlık", "metin"))
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the window on top")
        await pilot.press("escape")
        await until(pilot, lambda: app.screen is app.screen_stack[0], "the window to close")
        assert app.screen is app.screen_stack[0] and app.permission_block is block
        await pilot.press("escape")
        await app.wait_turn()
        assert not (tmp_path / "w.txt").exists()


async def test_session_grant_names_its_tool_and_a_reset_says_so(tmp_path: Path) -> None:
    app = writer_app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("yaz")
        block = await open_dialog(app, pilot)
        labels = [str(o.render()) for o in block.query("PermissionOption")]
        assert any("yazma için oturum boyu" in label for label in labels)
        block.choose("always")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to end")
        assert app.session.session_grants == {"write_file"}
        await app.submit("/new")
        await until(
            pilot,
            lambda: any(copy.toast_grants_reset(["write_file"]) == m for m in toasts(app)),
            "the grants-reset toast",
        )
        assert app.session.session_grants == set()


async def test_frame_timer_runs_only_while_a_task_runs(tmp_path: Path) -> None:
    def timer_running(app: HarnessApp) -> bool:
        assert app._spinner is not None
        return app._spinner._active.is_set()

    async def wait_for_timer(app: HarnessApp, pilot: Pilot[None], running: bool) -> None:
        for _ in range(200):
            await pilot.pause(0.02)
            if timer_running(app) == running:
                return
        raise AssertionError(f"the frame timer never became running={running}")

    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 3)
        assert not timer_running(app)  # idle: no ticks
        await app.submit("uzun iş")
        await asyncio.wait_for(model.entered.wait(), 5)
        await wait_for_timer(app, pilot, True)  # the task runs: the spinner turns
        model.pieces.put_nowait(None)
        await app.wait_turn()
        await wait_for_timer(app, pilot, False)
        done_frame = app._frame
        await settle(pilot, 10)
        assert app._frame == done_frame


async def test_a_command_queued_during_a_task_does_not_open_a_window_by_itself(
    tmp_path: Path,
) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("uzun iş")
        await asyncio.wait_for(model.entered.wait(), 5)
        await app.submit("/anatomy")  # queued behind the task
        assert [p.text for p in app._pending] == ["/anatomy"]
        model.pieces.put_nowait(None)
        await app.wait_turn()
        await until(
            pilot,
            lambda: copy.toast_window_skipped("/anatomy") in toasts(app) and not app.busy,
            "the skipped-window toast",
        )
        assert not isinstance(app.screen, LayerScreen)
        await app.submit("/anatomy")  # typed while idle it still opens
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
