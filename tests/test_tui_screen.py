"""Footer, welcome, permission badge, diffs, tool output, shortcuts overlay and alerts."""

import asyncio
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from test_tui import calls, make_app, run_turn, toasts, until
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.compose import ComposeInput
from openhood.cli.themes import PALETTES, textarea_theme
from openhood.cli.tui import (
    ChatMessage,
    HarnessApp,
    InfoScreen,
    ToolRow,
    alert_sequence,
)
from openhood.cli.tui.widgets import TurnNote
from openhood.core.permissions import PermissionMode
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage

pytestmark = pytest.mark.anyio


def footer(app: HarnessApp) -> str:
    return str(app.query_one("#infobar", Static).render())


async def test_footer_has_model_context_cost_and_top_has_folder_only(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await until(pilot, lambda: "test-model" in footer(app), "the footer")
        text = footer(app)
        top = str(app.query_one("#topbar", Static).render())
        assert tmp_path.name in top and "test-model" not in top  # project on top
        assert "test-model" in text  # the model sits in the bottom line
        assert "chatgpt" not in top + text and "openhood" not in top + text and "$" not in text
        assert copy.PERM_BYPASS not in text  # default mode: no badge
        app.summary.cost = 0.1234
        app.refresh_infobar()
        assert "$0.12" in footer(app)
        # the buttons are gone; the keys stay
        assert not app.query("#send") and not app.query("#stop") and not app.query("#inspect")
        assert copy.FOOTER_HINT in str(app.query_one("#keys", Static).render())


async def test_shift_tab_cycles_the_permission_mode_and_shows_a_badge(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.press("shift+tab")
        await until(
            pilot,
            lambda: (
                copy.PERM_BYPASS in footer(app)
                and copy.PERM_TOASTS["bypassPermissions"] in toasts(app)
            ),
            "the bypass badge and toast",
        )
        assert app.session.permissions.mode is PermissionMode.BYPASS
        assert not any("bypassPermissions" in m for m in toasts(app))
        await pilot.press("shift+tab")
        await until(pilot, lambda: copy.PERM_BYPASS not in footer(app), "the badge to go")
        assert app.session.permissions.mode is PermissionMode.DEFAULT


async def test_welcome_is_quiet_and_the_panel_says_what_the_session_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.cli.tui.app.readiness", lambda provider: (True, ""))
    app = make_app(ScriptedLLM([]), tmp_path, permission_mode=PermissionMode.BYPASS)
    async with app.run_test(size=(120, 36)) as pilot:
        await until(
            pilot,
            lambda: copy.SESSION_TITLE in str(app.query_one("#summary", Static).render()),
            "the summary panel",
        )
        welcome = str(app.query_one("#welcome", Static).render())
        assert welcome.startswith(f"{copy.APP_NAME}\n")
        assert "bypass" not in welcome.lower() and "›" not in welcome
        quiet = welcome.split("\n\n")[0]
        assert "@" in welcome and quiet.count("\n") == 1  # two quiet lines, then the examples
        assert copy.WELCOME_EXAMPLES[0] in welcome
        panel = str(app.query_one("#summary", Static).render())
        assert copy.SESSION_TITLE in panel and "test-model" in panel
        assert copy.PERM_BYPASS in panel and "bypass" not in panel.lower()
        assert "TUR" not in panel and "OTURUM" not in panel


async def test_permission_dialog_shows_a_numbered_colored_diff_for_edits(
    tmp_path: Path, mark_read: Callable[..., None]
) -> None:
    (tmp_path / "a.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    mark_read("a.py")
    edit = calls(
        ("e1", "edit_file", {"path": "a.py", "old_text": "b = 2", "new_text": "b = 20"}),
    )
    app = make_app(ScriptedLLM([edit, AssistantMessage(text="tamam")]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("düzenle")
        await until(
            pilot,
            lambda: (
                app.permission_block is not None
                and "2 + b = 20"
                in str(app.permission_block.query_one("#permission-args", Static).render())
            ),
            "the diff in the permission block",
        )
        assert app.permission_block is not None
        shown = app.permission_block.query_one("#permission-args", Static).render()
        plain = str(shown)
        assert "+1 −1" in plain and "2 - b = 2" in plain and "2 + b = 20" in plain
        assert "old_text" not in plain  # not the raw arguments
        styles = {str(span.style) for span in shown.spans}  # type: ignore[union-attr]
        assert any("$error" in s for s in styles) and any("$success" in s for s in styles)
        app.permission_block.choose("deny")
        await app.wait_turn()


async def test_edit_rows_expand_to_the_diff_and_ctrl_o_toggles_the_last_row(
    tmp_path: Path, mark_read: Callable[..., None]
) -> None:
    (tmp_path / "a.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    mark_read("a.py")
    model = ScriptedLLM(
        [
            calls(("e1", "edit_file", {"path": "a.py", "old_text": "a = 1", "new_text": "a = 10"})),
            calls(("w1", "write_file", {"path": "z.txt", "content": "içerik\n"})),
            AssistantMessage(text="bitti"),
        ]
    )
    app = make_app(model, tmp_path)
    app.session.permissions.grant("edit_file")
    app.session.permissions.grant("write_file")
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        edit_row, write_row = list(app.query(ToolRow))
        assert edit_row.collapsed and edit_row.has_detail
        assert "a = 10" in str(edit_row.query_one(".tool-detail", Static).render())
        await pilot.press("ctrl+o")  # the last row: the write
        await until(pilot, lambda: not write_row.collapsed and edit_row.collapsed, "the toggle")
        assert "+ içerik" in str(write_row.query_one(".tool-detail", Static).render())
        await pilot.press("ctrl+o")
        await until(pilot, lambda: write_row.collapsed, "the row to fold")


async def test_error_result_text_fills_the_expanded_row(tmp_path: Path) -> None:
    model = ScriptedLLM(
        [
            calls(("e1", "edit_file", {"path": "yok.txt", "old_text": "a", "new_text": "b"})),
            AssistantMessage(text="olmadı"),
        ]
    )
    app = make_app(model, tmp_path)
    app.session.permissions.grant("edit_file")
    async with app.run_test(size=(120, 40)) as pilot:
        await run_turn(app, pilot)
        row = app.query_one(ToolRow)
        assert row.has_detail and "tool-error" in row.classes


async def test_question_mark_on_an_empty_editor_opens_the_shortcuts(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("question_mark")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the shortcuts window")
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Kısayollar"
        for key in ("Ctrl+R", "Ctrl+G", "Ctrl+O", "Shift+Tab", "Esc"):
            assert key in app.screen.text
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, InfoScreen), "the window to close")
        editor = app.query_one(ComposeInput)
        editor.insert("neden")
        await pilot.press("question_mark")  # inside a draft it is just a character
        assert editor.text == "neden?" and not isinstance(app.screen, InfoScreen)


async def test_unfocused_terminal_gets_an_alert_when_a_turn_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    app = make_app(ScriptedLLM([AssistantMessage(text="x"), AssistantMessage(text="y")]), tmp_path)
    monkeypatch.setattr(app, "_write_raw", sent.append)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    async with app.run_test(size=(120, 40)) as pilot:
        app.app_focus = True
        await run_turn(app, pilot)
        assert sent == []  # looking at it: no alert
        app.app_focus = False
        await run_turn(app, pilot, "bir daha")
        assert sent == ["\a"]


def test_alert_sequence_is_osc9_only_where_it_is_shown() -> None:
    assert alert_sequence("Görev bitti", {"TERM_PROGRAM": "WezTerm"}) == "\x1b]9;Görev bitti\x07"
    assert alert_sequence("x\x1b[31m", {"TERM_PROGRAM": "iTerm.app"}) == "\x1b]9;x[31m\x07"
    assert alert_sequence("x", {"TERM_PROGRAM": "gnome-terminal"}) == "\a"
    assert alert_sequence("x", {}) == "\a"


async def test_chips_are_tinted_tokens_in_the_editor_theme(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        editor = app.query_one(ComposeInput)
        assert editor.theme == app.theme
        editor.insert("a ")
        editor.paste_chip("\n".join("x" * 3 for _ in range(10)))
        await until(
            pilot,
            lambda: any(name == "chip" for _, _, name in editor._highlights[0]),  # type: ignore[attr-defined]
            "the chip highlight",
        )
        style = textarea_theme(PALETTES["dark"]).syntax_styles["chip"]
        assert style.bgcolor is not None and style.color is not None
        await pilot.press("ctrl+t")  # another theme: the editor follows
        await until(pilot, lambda: editor.theme == app.theme, "the editor theme to follow")


async def test_status_line_is_empty_when_idle_and_uses_one_activity_vocabulary(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        status = app.query_one("#status", Static)
        await until(pilot, lambda: app.is_running and status.is_mounted, "the app to start")
        await pilot.pause()
        assert str(status.render()) == "" and not app.query_one("#actions").display
        app.set_activity(copy.activity_tool("src/a.py"))
        line = str(status.render())
        assert copy.activity_tool("src/a.py") in line and "adım" not in line
        assert line[0] in g.SPINNER and line.endswith("· esc")  # spinner first, stop key last
        assert app.query_one("#actions").display
        app.tick()  # the spinner advances one frame
        assert str(status.render())[0] in g.SPINNER and str(status.render())[0] != line[0]
        app.set_activity(copy.ACTIVITY_WRITING)
        assert copy.ACTIVITY_WRITING in str(status.render())


async def test_transcript_is_flat_and_a_task_closes_with_its_time(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="Merhaba.")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await run_turn(app, pilot, "selam")
        user, reply = list(app.query(ChatMessage))
        # No frame and no role label: the user line has a prompt mark, the reply is plain text.
        assert not app.query(".message-role")
        assert str(user.query_one(".message-mark", Static).render()) == g.PROMPT
        assert not reply.query(".message-mark")
        assert user.region.y + user.region.height == reply.region.y  # no gap inside a task
        notes = [n.plain for n in app.query(TurnNote)]
        assert len(notes) == 1 and re.fullmatch(rf"{g.OK} \d+,\d sn", notes[0])
        assert not app.query_one("#actions").display  # the activity line is gone with the task
        assert app.query_one("#status", Static).render().plain == ""  # type: ignore[attr-defined]


async def test_task_end_leaves_one_blank_line_before_the_next_message(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="Bir."), AssistantMessage(text="İki.")])
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await run_turn(app, pilot, "ilk")
        await run_turn(app, pilot, "ikinci")
        note = list(app.query(TurnNote))[0]
        second = list(app.query(ChatMessage))[2]
        assert second.region.y - (note.region.y + note.region.height) == 1


async def test_stopped_task_closes_with_a_warning_note_and_no_time(tmp_path: Path) -> None:
    from test_tui import ControlledModel

    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("bekle")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        await pilot.press("escape")
        await app.wait_turn()
        await until(
            pilot,
            lambda: [n.plain for n in app.query(TurnNote)] == [f"{g.WARN} {copy.STOPPED}"],
            "the stopped note",
        )


async def test_welcome_points_to_connect_when_the_provider_is_not_connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.cli.tui.app.readiness", lambda provider: (False, "yok"))
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)):
        welcome = str(app.query_one("#welcome", Static).render())
        assert copy.WELCOME_NO_PROVIDER in welcome


async def test_welcome_follows_the_connection_after_a_command_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli.commands import CommandReply

    state = {"ready": False}
    monkeypatch.setattr("openhood.cli.tui.app.readiness", lambda provider: (state["ready"], ""))
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)):
        assert copy.WELCOME_NO_PROVIDER in str(app.query_one("#welcome", Static).render())
        state["ready"] = True
        await app.show_reply(CommandReply("bağlandı"))
        assert copy.WELCOME_NO_PROVIDER not in str(app.query_one("#welcome", Static).render())


def test_the_scripted_demo_provider_counts_as_connected() -> None:
    from openhood.cli.app import DEMO_PROVIDER
    from openhood.llm.providers import readiness

    assert readiness(DEMO_PROVIDER)[0]
