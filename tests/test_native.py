"""Native masaüstü penceresi: PySide6/qasync kurulu değilken de import edilebilir
(`cli/native.py` üst düzeyde Qt'ye dokunmaz); günlük satırlarının HTML'i Qt'den
bağımsız, elle doğrulanabilir."""

import sys
import types

import pytest

from openhood.cli import copy
from openhood.cli.native import Block, available, block_html, render_blocks
from openhood.cli.themes import DEFAULT_THEME, PALETTES


def test_available_is_false_without_pyside6_or_qasync(monkeypatch: pytest.MonkeyPatch) -> None:
    # sys.modules[ad] = None: Python'un "bu modül yok" için resmi testi.
    monkeypatch.setitem(sys.modules, "PySide6", None)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", None)
    monkeypatch.setitem(sys.modules, "qasync", None)
    assert available() is False


def test_available_is_true_when_both_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pyside = types.ModuleType("PySide6")
    fake_qtwidgets = types.ModuleType("PySide6.QtWidgets")
    monkeypatch.setitem(sys.modules, "PySide6", fake_pyside)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", fake_qtwidgets)
    monkeypatch.setitem(sys.modules, "qasync", types.ModuleType("qasync"))
    assert available() is True


def test_available_is_false_when_only_one_is_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pyside = types.ModuleType("PySide6")
    fake_qtwidgets = types.ModuleType("PySide6.QtWidgets")
    monkeypatch.setitem(sys.modules, "PySide6", fake_pyside)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", fake_qtwidgets)
    monkeypatch.setitem(sys.modules, "qasync", None)
    assert available() is False


def test_user_and_agent_blocks_show_the_role_and_escape_html() -> None:
    html = block_html(Block("user", "<script>alert(1)</script>"))
    assert copy.NATIVE_ROLES["user"] in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html

    assert copy.NATIVE_ROLES["agent"] in block_html(Block("agent", "merhaba"))
    assert copy.NATIVE_ROLES["question"] in block_html(Block("question", "hangi dosya?"))


def test_note_error_is_visually_distinct_from_a_plain_note() -> None:
    plain = block_html(Block("note", "✓ Okudu a.py"))
    error = block_html(Block("note-error", "✗ Okuyamadı a.py"))
    assert plain != error
    assert PALETTES[DEFAULT_THEME].error in error
    assert "#e2585a" not in plain


def test_native_status_texts_use_the_shared_vocabulary() -> None:
    assert copy.native_task_heading(2) == f"{copy.TASK} 2"
    assert copy.native_finished_status("done", None) == copy.DONE
    assert copy.native_finished_status("step_limit", None) == copy.STEP_LIMIT
    assert copy.native_finished_status("cancelled", None) == copy.STOPPED
    assert copy.native_finished_status("error", None) == copy.FAILED
    assert copy.native_finished_status("error", "boom\nmore") == "boom"
    assert copy.permission_title("edit_file", "a.py") == "Düzenle: a.py"
    assert "_" not in copy.permission_title("write_file", "")
    assert copy.native_intervention("loop_guard", "x") == "Takılma uyarısı · x"


def test_thought_block_is_italic_and_bordered() -> None:
    html = block_html(Block("thought", "düşünüyorum…"))
    assert "italic" in html
    assert "border-left" in html


def test_newlines_become_line_breaks() -> None:
    html = block_html(Block("note", "satır 1\nsatır 2"))
    assert "<br>" in html


def test_render_blocks_concatenates_in_order() -> None:
    heading = copy.native_task_heading(1)
    blocks = [Block("turn", heading), Block("user", "merhaba"), Block("agent", "selam")]
    html = render_blocks(blocks)
    assert html.index(heading) < html.index("merhaba") < html.index("selam")
