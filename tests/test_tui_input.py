"""The message editor: chips, large pastes, history, growing height, suggestions, queue."""

import asyncio
import json
from pathlib import Path

import pytest
from test_tui import PNG_BYTES, ControlledModel, make_app, toasts, until
from textual import events
from textual.widgets import OptionList, Static

from openhood.cli import copy
from openhood.cli.attachments import store
from openhood.cli.compose import ComposeInput
from openhood.cli.history import PromptHistory
from openhood.cli.mentions import match_files, mention_at, project_files
from openhood.cli.tui import PickerScreen
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, UserMessage

pytestmark = pytest.mark.anyio


def chip_image(editor: ComposeInput, tmp_path: Path) -> None:
    editor.attach(store(PNG_BYTES, "pano-1", tmp_path / "att"))


async def test_backspace_and_delete_remove_a_chip_whole_and_undo_restores_it(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert("a ")
        chip_image(editor, tmp_path)
        await pilot.pause()
        assert editor.text == "a [Görsel 1] " and len(editor.attachments()) == 1
        await pilot.press("backspace")  # the trailing space
        await pilot.press("backspace")  # the chip, whole
        assert editor.text == "a " and not editor.attachments()
        await pilot.press("ctrl+z")
        assert "[Görsel 1]" in editor.text and len(editor.attachments()) == 1

        # arrows jump over the chip
        editor.move_cursor((0, 2))
        await pilot.press("right")
        assert editor.cursor_location == (0, 2 + len("[Görsel 1]"))
        await pilot.press("left")
        assert editor.cursor_location == (0, 2)
        await pilot.press("delete")  # Delete in front of the chip removes it whole
        assert "[Görsel" not in editor.text and not editor.attachments()


async def test_selection_touching_a_chip_deletes_it_whole(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert("ab")
        chip_image(editor, tmp_path)
        await pilot.pause()
        editor.delete((0, 4), (0, 6))  # both ends inside the label
        assert editor.text == "ab  " and not editor.attachments()
        await pilot.pause()


async def test_large_paste_becomes_a_placeholder_and_is_expanded_on_send(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="tamam")])
    app = make_app(model, tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        big = "\n".join(f"satır {i}" for i in range(12))
        await editor._on_paste(events.Paste(big))
        assert editor.text.strip() == "[Yapıştırılan metin #1 · 12 satır]"
        await editor._on_paste(events.Paste("kısa metin"))  # short pastes stay inline
        assert "kısa metin" in editor.text
        await editor._on_paste(events.Paste("x" * 900))  # long single line is a chip too
        assert "[Yapıştırılan metin #2 · 1 satır]" in editor.text
        assert big in editor.value and "x" * 900 in editor.value

        editor.load_text("")
        await editor._on_paste(events.Paste(big))
        await pilot.press("backspace", "backspace")  # trailing space, then the whole chip
        assert editor.text == ""

        await editor._on_paste(events.Paste(big))
        await pilot.press("enter")
        await app.wait_turn()
        sent = model.received[0][-1]
        assert isinstance(sent, UserMessage) and big in sent.text
        assert "[Yapıştırılan" not in sent.text


async def test_up_and_down_walk_the_history_and_keep_the_draft(tmp_path: Path) -> None:
    app = make_app(
        ScriptedLLM([AssistantMessage(text="bir"), AssistantMessage(text="iki")]), tmp_path
    )
    async with app.run_test() as pilot:
        for text in ("ilk soru", "ikinci soru"):
            await app.submit(text)
            await app.wait_turn()
        editor = app.query_one(ComposeInput)
        editor.insert("yarım taslak")
        await pilot.press("up")
        assert editor.text == "ikinci soru"
        await pilot.press("up")
        assert editor.text == "ilk soru"
        await pilot.press("up")  # the oldest: stays
        assert editor.text == "ilk soru"
        await pilot.press("down")
        assert editor.text == "ikinci soru"
        await pilot.press("down")
        assert editor.text == "yarım taslak"  # the draft came back
        # persisted for this project
        files = list((tmp_path / "prompt-history").glob("*.jsonl"))
        assert len(files) == 1
        assert [json.loads(line) for line in files[0].read_text().splitlines()] == [
            "ilk soru",
            "ikinci soru",
        ]


def test_history_dedupes_caps_and_searches(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    history = PromptHistory(path, cap=3)
    for text in ("a bir", "a bir", "b iki", "c üç", "d dört"):
        history.add(text)
    assert history.entries == ["b iki", "c üç", "d dört"]
    again = PromptHistory(path, cap=3)
    assert again.entries == history.entries
    assert again.search("ÜÇ") == ["c üç"] and again.search("") == ["d dört", "c üç", "b iki"]
    path.write_text('"ok"\nbozuk\n', encoding="utf-8")
    assert PromptHistory(path).entries == ["ok"]


async def test_ctrl_r_searches_the_history_and_loads_the_choice(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([AssistantMessage(text="x")] * 2), tmp_path)
    async with app.run_test() as pilot:
        for text in ("migration yaz", "testleri çalıştır"):
            await app.submit(text)
            await app.wait_turn()
        await pilot.press("ctrl+r")
        await until(pilot, lambda: isinstance(app.screen, PickerScreen), "the history window")
        assert isinstance(app.screen, PickerScreen) and app.screen.picker.kind == "history"
        await pilot.press(*"migr")
        screen = app.screen
        assert isinstance(screen, PickerScreen)
        await until(
            pilot, lambda: [c.value for c in screen.shown if c] == ["migration yaz"], "the filter"
        )
        await pilot.press("enter")
        await until(
            pilot, lambda: app.query_one(ComposeInput).text == "migration yaz", "the chosen entry"
        )


async def test_editor_grows_with_its_text_within_limits(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        editor = app.query_one(ComposeInput)
        await until(pilot, lambda: editor.outer_size.height == 1, "one line, no frame")
        editor.load_text("\n".join("x" * 5 for _ in range(8)))
        await until(pilot, lambda: editor.outer_size.height == 8, "eight lines")
        editor.load_text("\n".join("x" * 5 for _ in range(40)))
        await until(pilot, lambda: editor.outer_size.height == 12, "capped at 12 lines")
        editor.load_text("")
        await until(pilot, lambda: editor.outer_size.height == 1, "back to one line")


async def test_slash_popup_filters_moves_and_enter_runs_argumentless_commands(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        popup = app.query_one("#suggest", OptionList)
        assert not popup.display
        await pilot.press("/", "s", "t")
        await until(
            pilot,
            lambda: (
                popup.display and "/status" in [str(o.prompt).split()[0] for o in popup.options]
            ),
            "the filtered list",
        )
        names = [str(o.prompt).split()[0] for o in popup.options]
        assert "/help" not in names
        await pilot.press("escape")  # Esc closes the popup first, it does not stop anything
        assert not popup.display
        await pilot.press("backspace", "t")
        await until(pilot, lambda: popup.display, "the popup to reopen")
        names = [str(o.prompt).split()[0] for o in popup.options]
        index = names.index("/status")
        for _ in range(index):
            await pilot.press("down")
        await pilot.press("enter")  # accepts /status and runs it (no arguments)
        await until(
            pilot, lambda: app.screen.__class__.__name__ == "InfoScreen", "the status window"
        )
        assert app.query_one(ComposeInput).text == ""


async def test_slash_enter_with_arguments_only_completes(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await pilot.press("/", "e", "x", "p")
        await until(pilot, lambda: app.query_one("#suggest").display, "the suggestions")
        await pilot.press("enter")
        await until(
            pilot,
            lambda: (
                app.query_one(ComposeInput).text == "/export "
                and not app.query_one("#suggest").display
            ),
            "the completion",
        )


async def test_at_popup_suggests_project_files_and_inserts_a_relative_path(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x", encoding="utf-8")
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        await until(pilot, lambda: app._files, "the project file scan")  # type: ignore[attr-defined]
        editor = app.query_one(ComposeInput)
        editor.insert("bak ")
        await pilot.press("@", "a", "p")
        popup = app.query_one("#suggest", OptionList)
        await until(
            pilot,
            lambda: popup.display and str(popup.options[0].prompt) == "src/app.py",
            "the file suggestion",
        )
        await pilot.press("tab")
        await until(
            pilot, lambda: editor.text == "bak src/app.py " and not popup.display, "the insertion"
        )


def test_mentions_match_and_detect() -> None:
    files = ["docs/guide.md", "src/app.py", "src/application/main.py", "app.toml", "README.md"]
    assert match_files("app", files)[:2] == ["app.toml", "src/app.py"]
    assert match_files("gd", files) == ["docs/guide.md"]  # letters in order
    assert match_files("", files)[0] == "README.md" or match_files("", files)[0] == "app.toml"
    assert mention_at("bak @src/a") == (4, "src/a") and mention_at("a@b") is None


def test_project_files_skips_ignored_folders(tmp_path: Path) -> None:
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    assert project_files(tmp_path) == ["a.py"]


async def test_ctrl_g_edits_the_draft_in_the_external_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake(text: str) -> str | None:
        seen.append(text)
        return "düzenlenmiş\nmetin"

    monkeypatch.setattr("openhood.cli.tui.composer.edit_text", fake)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert("taslak")
        await pilot.press("ctrl+g")
        await until(pilot, lambda: editor.text == "düzenlenmiş\nmetin", "the edited draft")
        assert seen == ["taslak"]
        monkeypatch.setattr("openhood.cli.tui.composer.edit_text", lambda text: None)
        await pilot.press("ctrl+g")
        await until(pilot, lambda: copy.TOAST_EDITOR_MISSING in toasts(app), "the toast")
        assert editor.text == "düzenlenmiş\nmetin"


async def test_up_on_an_empty_editor_pulls_the_queued_message_back(tmp_path: Path) -> None:
    model = ControlledModel()
    app = make_app(model, tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.submit("başla")
        await asyncio.wait_for(model.entered.wait(), timeout=2)
        await until(pilot, lambda: app.busy, "the turn to be busy")
        editor = app.query_one(ComposeInput)
        editor.load_text("vazgeçeceğim mesaj")
        await pilot.press("enter")
        queue = app.query_one("#queue", Static)
        await until(
            pilot, lambda: queue.display and "Sırada" in str(queue.render()), "the queue preview"
        )
        await pilot.press("up")
        await until(
            pilot,
            lambda: editor.text == "vazgeçeceğim mesaj" and not queue.display,
            "the message to come back",
        )
        assert not app._pending  # type: ignore[attr-defined]
        assert not app.agent._steering  # type: ignore[attr-defined]  # the agent never gets it
        editor.load_text("")
        model.pieces.put_nowait(None)
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to finish")
        assert model.calls == 1  # no second turn from the withdrawn message


async def test_new_shortcuts_follow_the_keymap_file(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([AssistantMessage(text="x")]), tmp_path)
    app._keymap = {"history": "f4"}  # type: ignore[attr-defined]
    async with app.run_test() as pilot:
        await app.submit("bir mesaj")
        await app.wait_turn()
        await pilot.press("ctrl+r")  # replaced by the custom key
        await pilot.pause()  # negative check: give a wrongly bound key time to act
        assert not isinstance(app.screen, PickerScreen)
        await pilot.press("f4")
        await until(pilot, lambda: isinstance(app.screen, PickerScreen), "the history window")
        assert isinstance(app.screen, PickerScreen) and app.screen.picker.kind == "history"


def chip_spans(editor: ComposeInput) -> list[tuple[int, int, int]]:
    from openhood.cli.compose import CHIP

    return [
        (row, m.start(), m.end())
        for row in range(editor.document.line_count)
        for m in CHIP.finditer(editor.document.get_line(row))
    ]


# (text before the chip, text after it, key, cursor offset relative to the first chip, expected)
DELETE_CASES = [
    ("ab ", "cd", "backspace", "end", "ab cd"),
    ("ab ", "cd", "delete", "start", "ab cd"),
    ("ab ", "cd", "delete", "inside", "ab cd"),
    ("ab ", "cd", "ctrl+w", "end", "ab cd"),
    ("ab ", "cd", "ctrl+u", "end", "cd"),
    ("", "cd", "backspace", "end", "cd"),  # chip at the very start
    ("", "cd", "delete", "start", "cd"),
    ("ab ", "", "ctrl+w", "end", "ab "),  # chip at the very end of the text
    ("x\n", "y\nz", "backspace", "end", "x\ny\nz"),  # chip leads its own line
    ("x\n", "y\nz", "delete", "start", "x\ny\nz"),
    ("x\n", "y\nz", "ctrl+u", "end", "x\ny\nz"),
]


@pytest.mark.parametrize(("before", "after", "key", "where", "expected"), DELETE_CASES)
async def test_one_key_deletes_a_chip_whole_without_touching_other_text(
    tmp_path: Path, before: str, after: str, key: str, where: str, expected: str
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert(before)
        chip_image(editor, tmp_path)
        editor.insert(after)
        await pilot.pause()
        row, low, high = chip_spans(editor)[0]
        editor.move_cursor(
            {"start": (row, low), "end": (row, high), "inside": (row, low + 4)}[where]
        )
        await pilot.press(key)
        # the chip's own trailing space may remain; compare without chip debris
        assert "Görsel" not in editor.text
        assert not editor.attachments()
        assert editor.text.replace(" ", "") == expected.replace(" ", "")
        await pilot.press("ctrl+z")
        assert len(editor.attachments()) == 1 and "[Görsel 1]" in editor.text


async def test_two_adjacent_chips_delete_one_at_a_time(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        chip_image(editor, tmp_path)
        chip_image(editor, tmp_path)
        await pilot.pause()
        assert editor.text == "[Görsel 1] [Görsel 2] "
        editor.move_cursor((0, 10))
        await pilot.press("backspace")  # right after the first chip
        assert editor.text == " [Görsel 2] "
        assert [label for label, _ in editor.attachments()] == ["[Görsel 2]"]
        await pilot.press("ctrl+z")
        editor.move_cursor((0, 11))
        await pilot.press("delete")  # in front of the second chip
        assert editor.text == "[Görsel 1]  "
        assert [label for label, _ in editor.attachments()] == ["[Görsel 1]"]


async def test_selection_across_text_and_a_chip_deletes_all_of_it(tmp_path: Path) -> None:
    from textual.widgets.text_area import Selection

    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert("ab ")
        chip_image(editor, tmp_path)
        editor.insert("cd\nef")
        await pilot.pause()
        editor.selection = Selection((0, 1), (0, 6))  # ends inside the chip
        await pilot.press("backspace")
        assert editor.text == "a cd\nef" and not editor.attachments()
        await pilot.press("ctrl+z")
        assert len(editor.attachments()) == 1
        editor.selection = Selection((1, 1), (0, 5))  # reversed, starts inside the chip
        await pilot.press("delete")
        assert editor.text == "ab f" and not editor.attachments()


async def test_cursor_never_rests_inside_a_chip(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.insert("0123456789abcdef\nxy ")
        chip_image(editor, tmp_path)
        await pilot.pause()
        editor.move_cursor((0, 5))
        await pilot.press("down")  # column 5 of row 1 is inside the chip
        row, column = editor.cursor_location
        assert all(not (low < column < high) for r, low, high in chip_spans(editor) if r == row)
        await pilot.press("Q")
        assert "[Görsel 1]" in editor.text and len(editor.attachments()) == 1


async def test_recalled_chip_text_is_atomic_and_never_inherits_the_draft_image(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        editor.prompts.add("[Görsel 1] old")
        chip_image(editor, tmp_path)  # the draft's own [Görsel 1]
        editor.insert("new")
        await pilot.pause()
        await pilot.press("up")
        assert editor.text == "[Görsel 1] old"
        assert not editor.attachments()  # the draft's image does not leak into the old prompt
        editor.move_cursor((0, 10))
        await pilot.press("backspace")  # unbacked label still goes whole
        assert editor.text == " old"
        await pilot.press("down")
        assert editor.text.endswith("new") and len(editor.attachments()) == 1


async def test_undo_after_send_does_not_resurrect_a_chip_without_its_image(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(ComposeInput)
        chip_image(editor, tmp_path)
        await pilot.pause()
        editor.clear()
        editor.clear_attachments()  # what start_turn does on send
        await pilot.press("ctrl+z")
        assert editor.text == ""


def test_history_overflow_in_one_window_keeps_the_other_windows_entries(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    a, b = PromptHistory(path, cap=3), PromptHistory(path, cap=3)
    a.add("a1")
    a.add("a2")
    b.add("b1-important")
    a.add("a3")
    a.add("a4")  # overflow: the rewrite merges the file instead of a's memory

    on_disk = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert on_disk == ["b1-important", "a3", "a4"]
    assert not list(tmp_path.glob("*.tmp"))


def test_a_huge_paste_is_not_written_to_the_history_file(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    history = PromptHistory(path)

    history.add("x" * 10_000)
    history.add("small")

    assert path.read_text(encoding="utf-8").splitlines() == ['"small"']
    assert history.entries[0] == "x" * 10_000


def test_a_rewrite_keeps_long_pastes_that_only_live_in_memory(tmp_path: Path) -> None:
    history = PromptHistory(tmp_path / "h.jsonl", cap=3)
    history.add("a")
    history.add("L" * 5000)
    history.add("b")
    history.add("c")  # cap reached: the file is rewritten

    assert "L" * 5000 in history.entries
    assert history.search("c")[0] == "c"
