"""Özet paneli: olaylardan "şu an ne durumda?" cevabı; hiçbir şey yürütmez."""

import re
from datetime import UTC, datetime

import pytest

from openhood.cli.summary import WorkSummary, elapsed, fit_path
from openhood.core.events import ModelReplied, TaskFinished, TaskStarted, ToolFinished
from openhood.messages import TokenUsage, ToolCall, ToolResult

NOW = datetime(2026, 11, 23, tzinfo=UTC)


def finished(name: str, path: str, *, error: bool = False) -> ToolFinished:
    call = ToolCall(id=f"{name}-{path}", name=name, arguments=f'{{"path": "{path}"}}')
    return ToolFinished(
        call=call,
        result=ToolResult(tool_call_id=call.id, content="", is_error=error),
        timestamp=NOW,
    )


def test_files_keep_what_was_done_and_changed_ones_come_first() -> None:
    summary = WorkSummary()
    summary.update(TaskStarted(task="t", model="m", timestamp=NOW))
    for event in (
        finished("read_file", "okunan.py"),
        finished("read_file", "degisen.py"),
        finished("edit_file", "degisen.py"),
        finished("write_file", "hatali.py", error=True),
    ):
        summary.update(event)
    assert summary.files == {"okunan.py": "r", "degisen.py": "re"}
    assert summary.tool_calls == 4 and summary.tool_errors == 1
    shown = summary.render(30).plain
    assert shown.index("degisen.py") < shown.index("okunan.py")
    assert "✎ degisen.py" in shown and "hatali.py" not in shown and "harf" not in shown


def test_usage_and_turn_result() -> None:
    summary = WorkSummary()
    assert "Henüz görev yok" in summary.render().plain
    summary.update(TaskStarted(task="t", model="m", timestamp=NOW))
    usage = TokenUsage(input_tokens=12_300, output_tokens=800)
    summary.update(ModelReplied(step=1, text="", usage=usage, timestamp=NOW))
    summary.update(TaskFinished(reason="done", steps=1, timestamp=NOW))
    shown = summary.render().plain
    assert "Görev 1 · Bitti" in shown
    assert re.search(r"girdi token\s+12,3k", shown) and re.search(r"çıktı token\s+800", shown)
    assert re.search(r"bağlam\s+12,3k", shown)
    assert "maliyet" not in shown  # no price known: no row, no made-up number
    summary.update(ModelReplied(step=2, text="", cost_usd=0.4, timestamp=NOW))
    summary.update(ModelReplied(step=3, text="", cost_usd=0.0213, timestamp=NOW))
    assert summary.cost == pytest.approx(0.4213) and "$0.42" in summary.render().plain
    summary.reset()
    assert summary.turn == 0 and not summary.files


def test_fit_path_keeps_the_file_name_and_elapsed_is_short() -> None:
    assert fit_path("src/harness/cli/summary.py", 12) == "…/summary.py"
    assert fit_path("kisa.py", 12) == "kisa.py"
    assert elapsed(4.24) == "4,2 sn" and elapsed(37.4) == "37 sn" and elapsed(125) == "2 dk 05 sn"


def test_header_that_does_not_fit_moves_the_duration_to_its_own_line() -> None:
    summary = WorkSummary()
    summary.update(TaskStarted(task="t", model="m", timestamp=NOW))
    summary.update(TaskFinished(reason="cancelled", steps=1, timestamp=NOW))
    summary.last_duration = 5.0
    lines = summary.render(25).plain.splitlines()
    assert lines[0] == "Görev 1 · Durduruldu" and lines[1] == "5,0 sn"
    assert summary.render(40).plain.splitlines()[0] == "Görev 1 · Durduruldu · 5,0 sn"
