"""Everything sent to the model (tool results, errors, guard / finish_check / prune / limit notes)
is English; Turkish stays in what the TUI shows the user."""

import json
from collections import Counter
from pathlib import Path

import pytest

from openhood.core import guards
from openhood.core.anatomy import get_preset
from openhood.core.context import OUTPUT_LIMIT_CHARS, limit_output, spill_output
from openhood.core.finish_check import FinishCheck, note
from openhood.core.guards import GuardVerdict, RepeatGuard
from openhood.core.pruning import prune, stub
from openhood.messages import AssistantMessage, Message, ToolCall, ToolResult, UserMessage
from openhood.tools.ask_user import NO_ANSWER

pytestmark = pytest.mark.anyio

TURKISH = set("çğıöşüÇĞİÖŞÜ")


def assert_english(text: str) -> None:
    found = sorted(TURKISH & set(text))
    assert not found, f"Turkish letters {found} in: {text[:200]}"


def test_output_limit_is_24000_and_its_notes_are_english(tmp_path: Path) -> None:
    assert OUTPUT_LIMIT_CHARS == 24_000
    big = "ab" * 30_000

    cut = limit_output(big)
    spilled = spill_output(big, tmp_path, "call-1")

    assert cut is not None and spilled is not None
    assert "output was 60,000 characters" in cut and "output was 60,000 characters" in spilled
    assert "`.openhood/tool-output/call-1.txt`" in spilled
    for text in (cut, spilled):
        assert_english(text.replace("ab", ""))
    assert len(cut) < OUTPUT_LIMIT_CHARS + 400  # head + tail + one note


def test_spill_keeps_head_and_tail_and_a_path_the_model_can_read(tmp_path: Path) -> None:
    text = "H" * 6000 + "m" * 30_000 + "T" * 6000

    shown = spill_output(text, tmp_path, "c9")

    assert shown is not None and shown.startswith("H" * 6000) and shown.endswith("T" * 6000)
    assert (tmp_path / ".openhood" / "tool-output" / "c9.txt").read_text(encoding="utf-8") == text
    assert "read a range with read_file" in shown


def test_loop_guard_and_test_guard_notes_are_english() -> None:
    call = ToolCall(id="c", name="read_file", arguments="{}")
    guard = RepeatGuard()
    verdicts = [guard.check(call) for _ in range(5)]
    texts = [v.message("read_file") for v in verdicts if isinstance(v, GuardVerdict)]
    texts.append(guards.TestGuardVerdict("a.test.js", ("expect(a).toBe(1);",) * 5, 5).message())
    assert len(texts) == 4

    for text in texts:
        assert_english(text)
    assert "3 times in a row" in texts[0] and "was not run" in texts[2]
    assert 'a "Changed contract: …" line' in texts[3]


def test_finish_check_reasons_and_note_are_english() -> None:
    check = FinishCheck(can_run_commands=True)
    ok = ToolResult(tool_call_id="c", content="ok")
    check.saw(
        ToolCall(id="c", name="update_plan", arguments="{}"),
        ok,
        {"steps": [{"step": "fix", "status": "pending"}]},
    )
    check.saw(ToolCall(id="c", name="edit_file", arguments="{}"), ok, {})
    check.saw(ToolCall(id="c", name="ask_user", arguments="{}"), ok, {"answered": False})
    check.guard_warned()

    summary = check.check("done")

    assert summary is not None
    reminder = note(summary)
    assert_english(reminder)
    assert reminder.startswith("[harness] Check before finishing:\n- ")
    assert reminder.count("\n- ") == 4


def test_finish_check_accepts_the_summary_line_in_either_language() -> None:
    for line in ("Assumption: x", "Varsayım: x"):
        check = FinishCheck(can_run_commands=False)
        check.saw(
            ToolCall(id="c", name="ask_user", arguments="{}"),
            ToolResult(tool_call_id="c", content="no answer"),
            {"answered": False},
        )
        assert check.check(f"Done. {line}") is None
    check = FinishCheck(can_run_commands=False)
    check.guard_warned()
    assert check.check("Done. Değişen sözleşme: hata kodu 422") is None


def test_prune_stub_is_english_and_old_results_are_replaced() -> None:
    history: list[Message] = [UserMessage(text="go")]
    for i in range(7):
        history.append(
            AssistantMessage(tool_calls=(ToolCall(id=f"c{i}", name="read_file", arguments="{}"),))
        )
        history.append(ToolResult(tool_call_id=f"c{i}", content="x" * 9000))

    pruned, count, removed = prune(history, keep_steps=5)

    assert count == 2 and removed > 0
    first = next(m for m in pruned if isinstance(m, ToolResult))
    assert first.content == stub(9000)
    assert first.content == (
        "[harness: this old tool result was removed from the context (9,000 characters). "
        "Call the tool again if you need it.]"
    )
    assert_english(first.content)


async def test_tool_errors_and_results_are_english(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    registry = get_preset("bash").tool_registry(tmp_path)

    def call(name: str, **arguments: object) -> ToolCall:
        return ToolCall(id="c", name=name, arguments=json.dumps(arguments))

    calls = [
        call("read_file", path="nope.py"),
        call("read_file", path="pkg"),
        call("read_file", path="../outside.txt"),
        call("list_dir", path="nope"),
        call("list_dir", path="pkg"),
        call("search", pattern="("),
        call("search", pattern="zzz"),
        call("edit_file", path="a.py", old_text="a", new_text="a"),
        call("edit_file", path="a.py", old_text="x", new_text="y"),  # not read yet
        call("write_file", path="pkg", content="x"),
        call("delete_file", path="pkg"),
        call("delete_file", path="nope.py"),
        call("job_output", job_id="j9"),
        call("job_stop", job_id="j9"),
        call("update_plan", steps=[]),
        call("bash", command=""),
        call("nope"),
    ]
    results = [await registry.call(c) for c in calls]

    assert len(results) == len(calls)
    for result in results:
        assert_english(result.content)
    assert results[1].content == "pkg: is a directory; use list_dir to see its contents."
    assert "empty folder" in results[4].content


def test_the_ask_user_fallback_is_english() -> None:
    assert_english(NO_ANSWER)
    assert counted(NO_ANSWER) == 0


def counted(text: str) -> int:
    return sum(Counter(text)[ch] for ch in TURKISH)
