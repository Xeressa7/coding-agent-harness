"""Footer, welcome, permission badge, diffs, tool output, shortcuts overlay and alerts."""

from collections.abc import Callable
from pathlib import Path

import pytest
from test_tui import calls, make_app, run_turn, toasts
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli.compose import ComposeInput
from openhood.cli.themes import PALETTES, textarea_theme
from openhood.cli.tui import (
    HarnessApp,
    InfoScreen,
    PermissionDialog,
    ToolRow,
    alert_sequence,
)
from openhood.core.permissions import PermissionMode
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage

pytestmark = pytest.mark.anyio


def footer(app: HarnessApp) -> str:
    return str(app.query_one("#infobar", Static).render())


async def test_footer_has_model_context_cost_and_folder_only(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        text = footer(app)
        assert "test-model" in text and tmp_path.name in text
        assert "chatgpt" not in text and "openhood" not in text and "$" not in text
        assert copy.PERM_BYPASS not in text  # default mode: no badge
        app.summary.cost = 0.1234
        app.refresh_infobar()
        assert "$0.12" in footer(app)
        # the buttons are gone; the keys stay
        assert not app.query("#send") and not app.query("#stop") and not app.query("#inspect")
        assert "? kısayollar" in str(app.query_one("#keys", Static).render())


async def test_shift_tab_cycles_the_permission_mode_and_shows_a_badge(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app.session.permissions.mode is PermissionMode.BYPASS
        assert copy.PERM_BYPASS in footer(app)
        assert copy.PERM_TOASTS["bypassPermissions"] in toasts(app)
        assert not any("bypassPermissions" in m for m in toasts(app))
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app.session.permissions.mode is PermissionMode.DEFAULT
        assert copy.PERM_BYPASS not in footer(app)


async def test_welcome_is_quiet_and_the_panel_says_what_the_session_is(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path, permission_mode=PermissionMode.BYPASS)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        welcome = str(app.query_one("#welcome", Static).render())
        assert welcome.startswith(f"{tmp_path.name} · test-model\n")
        assert "bypass" not in welcome.lower() and "›" not in welcome
        assert all(key in welcome for key in ("/", "@", "?"))
        panel = str(app.query_one("#summary", Static).render())
        assert copy.SESSION_TITLE in panel and "test-model" in panel
        assert copy.PERM_BYPASS in panel and "bypass" not in panel.lower()
        assert "TUR" not in panel and "OTURUM" not in panel


async def test_permission_dialog_shows_a_numbered_colored_diff_for_edits(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    edit = calls(
        ("e1", "edit_file", {"path": "a.py", "old_text": "b = 2", "new_text": "b = 20"}),
    )
    app = make_app(ScriptedLLM([edit, AssistantMessage(text="tamam")]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("düzenle")
        for _ in range(100):
            await pilot.pause(0.02)
            if isinstance(app.screen, PermissionDialog):
                break
        assert isinstance(app.screen, PermissionDialog)
        await pilot.pause(0.1)
        shown = app.screen.query_one("#permission-args", Static).render()
        plain = str(shown)
        assert "+1 −1" in plain and "2 - b = 2" in plain and "2 + b = 20" in plain
        assert "old_text" not in plain  # not the raw arguments
        styles = {str(span.style) for span in shown.spans}  # type: ignore[union-attr]
        assert any("$error" in s for s in styles) and any("$success" in s for s in styles)
        app.screen.dismiss("deny")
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
        await pilot.pause()
        assert not write_row.collapsed and edit_row.collapsed
        assert "+ içerik" in str(write_row.query_one(".tool-detail", Static).render())
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert write_row.collapsed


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
        await pilot.pause()
        assert isinstance(app.screen, InfoScreen) and app.screen.title_text == "Kısayollar"
        for key in ("Ctrl+R", "Ctrl+G", "Ctrl+O", "Shift+Tab", "Esc"):
            assert key in app.screen.text
        await pilot.press("escape")
        await pilot.pause()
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
        await pilot.pause()
        assert any(name == "chip" for _, _, name in editor._highlights[0])  # type: ignore[attr-defined]
        style = textarea_theme(PALETTES["dark"]).syntax_styles["chip"]
        assert style.bgcolor is not None and style.color is not None
        await pilot.press("ctrl+t")  # another theme: the editor follows
        await pilot.pause()
        assert editor.theme == app.theme


async def test_status_line_is_empty_when_idle_and_uses_one_activity_vocabulary(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        status = app.query_one("#status", Static)
        assert str(status.render()) == ""
        app.set_activity(copy.activity_tool("read_file"))
        line = str(status.render())
        assert copy.activity_tool("read_file") in line and "adım" not in line
        app.set_activity(copy.ACTIVITY_WRITING)
        assert copy.ACTIVITY_WRITING in str(status.render())
