"""Masaüstü arka ucunun Qt'siz mantığı: görünüm modeli (olaylardan ekran durumu), görev döngüsü,
sekmeler, inceleme, terminal, hafıza, projeler, kenar çubuğu, dosyalar ve özelleştirmeler.

Pencere (Electron) bunları `DesktopService` üzerinden görür, testi `test_desktop_service.py`'de."""

import asyncio
import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.inside import context_marks
from openhood.cli.desktop.opened import MAX_TEXT, Opened
from openhood.cli.desktop.review import analyse
from openhood.cli.desktop.runner import PermissionChoice, run_task
from openhood.cli.desktop.service import _message_json
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.viewmodel import PermissionAsk, QuestionAsk, SessionView
from openhood.cli.diff_view import diff_lines
from openhood.core.anatomy import Anatomy, get_preset
from openhood.core.checkpoints import FileChange
from openhood.core.events import (
    ContextCompacted,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage, ToolCall, ToolResult

NOW = datetime.now(UTC)


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id=f"{name}-1", name=name, arguments=json.dumps(arguments))


def started(name: str, category: str, **arguments: object) -> ToolStarted:
    return ToolStarted(call=call(name, **arguments), category=category, timestamp=NOW)


def finished(name: str, *, error: bool = False, **arguments: object) -> ToolFinished:
    c = call(name, **arguments)
    return ToolFinished(
        call=c,
        result=ToolResult(tool_call_id=c.id, content="x", is_error=error),
        timestamp=NOW,
    )


def test_a_long_diff_is_cut_to_the_row_limit() -> None:
    from openhood.cli.desktop.review import MAX_ROWS, analyse
    from openhood.core.checkpoints import FileChange

    new = "".join(f"b{i}\n" for i in range(MAX_ROWS * 2))
    found = analyse(FileChange("x.txt", "A", "", new, "id"))
    assert len(found.rows) == MAX_ROWS and found.cut > 0 and not found.too_long
    assert found.stat == (MAX_ROWS * 2, 0)  # the numbers count the whole diff


def test_a_huge_file_gets_counts_without_a_line_diff() -> None:
    from openhood.cli.desktop.review import MAX_DIFF_LINES, analyse
    from openhood.core.checkpoints import FileChange

    old = "".join(f"a{i}\n" for i in range(MAX_DIFF_LINES))
    found = analyse(FileChange("x.txt", "M", old, old + "yeni\n", "id"))
    assert found.too_long and found.rows == [] and found.stat == (1, 0)


def test_stages_follow_what_the_agent_really_does() -> None:
    view = SessionView()
    view.apply(TaskStarted(task="t", timestamp=NOW))
    view.apply(started("read_file", "read", path="a.py"))
    view.apply(started("search", "search", pattern="x"))  # search is reading: same stage
    view.apply(started("edit_file", "write", path="a.py"))
    assert [(s.key, s.count) for s in view.stages] == [("analyze", 0), ("read", 2), ("write", 1)]
    assert [s.status for s in view.stages] == ["done", "done", "running"]
    assert view.stages[1].label == "Dosya okuma"

    view.apply(TaskFinished(reason="done", steps=2, timestamp=NOW))
    assert view.stages[-1].key == "done" and view.stages[-1].status == "done"
    assert not view.running
    assert view.status == copy.DONE


def test_a_failed_tool_marks_its_stage_and_an_error_ends_the_task_failed() -> None:
    view = SessionView()
    view.apply(TaskStarted(task="t", timestamp=NOW))
    view.apply(started("bash", "exec", command="pytest"))
    view.apply(finished("bash", error=True, command="pytest"))
    assert view.stages[-1].status == "failed"
    view.apply(TaskFinished(reason="error", steps=1, error="boom", timestamp=NOW))
    assert view.stages[-1].status == "failed"
    assert view.messages[-1].kind == "error"


def test_streamed_text_grows_one_message_and_reasoning_is_never_shown() -> None:
    view = SessionView()
    view.apply(ModelStarted(step=1, timestamp=NOW))
    view.apply(ModelReasoningDelta(step=1, text="gizli düşünce", timestamp=NOW))
    view.apply(ModelTextDelta(step=1, text="mer", timestamp=NOW))
    view.apply(ModelTextDelta(step=1, text="haba", timestamp=NOW))
    assert [(m.kind, m.text) for m in view.messages] == [("agent", "merhaba")]
    assert "gizli" not in " ".join(m.text for m in view.messages)


def test_touched_files_plan_and_the_permission_request_come_from_events() -> None:
    view = SessionView()
    view.apply(started("read_file", "read", path="a.py"))
    view.apply(finished("read_file", path="a.py"))
    view.apply(finished("write_file", path="b.py"))
    assert view.summary.files == {"a.py": "r", "b.py": "w"}
    asked = call("write_file", path="b.py", content="x")
    view.apply(PermissionRequested(call=asked, summary="b.py", timestamp=NOW))
    assert view.permission is not None and view.permission.summary == "b.py"
    view.apply(started("write_file", "write", path="b.py"))
    assert view.permission is None


def test_a_plan_call_keeps_its_own_steps_in_the_chat() -> None:
    view = SessionView()
    first = [{"step": "Bak", "status": "in_progress"}, {"step": "Yaz", "status": "pending"}]
    second = [{"step": "Bak", "status": "completed"}, {"step": "Yaz", "status": "completed"}]
    for i, steps in enumerate((first, second)):
        plan = ToolCall(id=f"p{i}", name="update_plan", arguments="{}")
        view.apply(ToolStarted(call=plan, category="plan", timestamp=NOW))
        assert view.messages[-1].tool is not None and view.messages[-1].tool.plan == []
        view.apply(
            ToolFinished(
                call=plan,
                result=ToolResult(tool_call_id=plan.id, content="ok"),
                duration_seconds=0.1,
                details={"steps": steps},
                timestamp=NOW,
            )
        )
    plans = [m.tool.plan for m in view.messages if m.tool]
    assert plans[0] == [("Bak", "in_progress"), ("Yaz", "pending")]  # an old row stays as it was
    assert plans[1] == [("Bak", "completed"), ("Yaz", "completed")]
    row = _message_json(view.messages[0], 0)
    assert row["plan"]["text"] == "0 / 2 iş bitti"
    assert row["plan"]["steps"][0] == {"step": "Bak", "status": "in_progress"}
    assert _message_json(view.messages[1], 0)["plan"]["text"] == "2 işin hepsi bitti"


def _opened(name: str, details: dict[str, object], content: str = "ok", **more: Any) -> Opened:
    """The row of one finished call, opened."""
    view = SessionView()
    asked = ToolCall(id="c", name=name, arguments=json.dumps(more.get("args", {})))
    view.apply(ToolStarted(call=asked, category="write", timestamp=NOW))
    row = view.messages[-1].tool
    assert row is not None and row.open() is None  # nothing to show while it runs
    result = ToolResult(tool_call_id="c", content=content, is_error=more.get("error", False))
    full = more.get("full")
    view.apply(
        ToolFinished(call=asked, result=result, details=details, full_content=full, timestamp=NOW)
    )
    shown = row.open()
    assert shown is not None
    return shown


def test_an_opened_edit_shows_its_diff_with_the_lines_of_the_file() -> None:
    args = {"path": "a.py", "old_text": "a\nb\nc", "new_text": "a\nB\nc"}
    shown = _opened("edit_file", {"line": 40, "replaced": 3}, args=args)
    assert [(r.kind, r.number, r.text) for r in shown.rows] == [
        ("ctx", 40, "a"),
        ("del", 41, "b"),
        ("add", 41, "B"),
        ("ctx", 42, "c"),
    ]
    assert shown.notes == (copy.desktop_row_places(3),)
    failed = _opened("edit_file", {}, "old_text not found", args=args, error=True)
    assert failed.rows == [] and failed.text == "old_text not found"  # no change was made


def test_an_edit_row_counts_the_lines_that_changed_not_the_text_it_sent() -> None:
    view = SessionView()
    args = {"path": "a.py", "old_text": "a\nc", "new_text": "a\nb\nc"}
    asked = ToolCall(id="c", name="edit_file", arguments=json.dumps(args))
    view.apply(ToolStarted(call=asked, category="write", timestamp=NOW))
    details = {"line": 1, "added": 6, "removed": 4, "replaced": 2}  # what the tool reports
    result = ToolResult(tool_call_id="c", content="ok")
    view.apply(ToolFinished(call=asked, result=result, details=details, timestamp=NOW))
    row = view.messages[-1].tool
    assert row is not None and (row.added, row.removed) == (2, 0)


def test_an_opened_write_is_a_diff_only_for_a_new_file() -> None:
    args = {"path": "a.py", "content": "x\ny\n"}
    new = _opened("write_file", {"created": True}, args=args)
    assert [(r.kind, r.number, r.text) for r in new.rows] == [("add", 1, "x"), ("add", 2, "y")]
    over = _opened("write_file", {"created": False}, args=args)  # the old text is not in the event
    assert over.rows == [] and over.text == "x\ny\n"
    assert over.notes == (copy.DESKTOP_ROW_REWRITTEN,)


def test_a_long_result_keeps_the_end_of_a_command_and_the_start_of_the_rest() -> None:
    long = "baş" + "x" * MAX_TEXT + "son"
    ran = _opened("bash", {"exit_code": 1}, "kısa", full=long)
    assert ran.text.endswith("son") and len(ran.text) == MAX_TEXT
    assert ran.notes == (copy.DESKTOP_ROW_CUT_START,)
    read = _opened("read_file", {}, long)
    assert read.text.startswith("baş") and read.notes == (copy.DESKTOP_ROW_CUT_END,)
    assert _opened("read_file", {}, "kısa").notes == ()


def test_tool_rows_are_numbered_even_when_call_ids_repeat() -> None:
    view = SessionView()
    for text in ("bir", "iki"):
        same = ToolCall(id="call_0", name="read_file", arguments="{}")
        view.apply(ToolStarted(call=same, category="read", timestamp=NOW))
        result = ToolResult(tool_call_id="call_0", content=text)
        view.apply(ToolFinished(call=same, result=result, timestamp=NOW))
    rows = [m.tool for m in view.messages if m.tool]
    assert [(r.n, r.text) for r in rows] == [(1, "bir"), (2, "iki")]


def test_question_message_lists_its_options() -> None:
    view = SessionView()
    view.apply(
        QuestionAsked(step=1, call_id="q", question="Hangisi?", options=("a", "b"), timestamp=NOW)
    )
    assert view.messages[-1].text == "Hangisi?\n1. a\n2. b"
    assert view.question is not None


def test_the_why_of_a_question_is_its_own_field_and_paragraph() -> None:
    view = SessionView()
    view.apply(
        QuestionAsked(
            step=1, call_id="q", question="Kim kullanır?", why="Kod söylemez.", timestamp=NOW
        )
    )
    assert view.messages[-1].text == "Kim kullanır?\n\nKod söylemez."
    assert view.question is not None and view.question.why == "Kod söylemez."


def test_changes_are_announced_to_the_window() -> None:
    seen: list[int] = []
    view = SessionView(changed=lambda: seen.append(1))
    view.add_user("merhaba")
    view.apply(ModelStarted(step=1, timestamp=NOW))
    assert len(seen) == 2


class Prompts:
    def __init__(self, choice: PermissionChoice = "allow", answer: str | None = "1") -> None:
        self.choice: PermissionChoice = choice
        self.answer = answer
        self.permissions: list[str] = []

    async def ask_permission(self, ask: PermissionAsk) -> PermissionChoice:
        self.permissions.append(ask.call.name)
        return self.choice

    async def ask_question(self, ask: QuestionAsk) -> str | None:
        return self.answer


def chat_session(
    tmp_path: Path, script: list[AssistantMessage], anatomy: str = "files"
) -> ChatSession:
    async def no_models(provider: object) -> list[ModelInfo]:
        return []

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(script),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path.with_name(tmp_path.name + "-logs"),  # outside the project folder
    )


async def settle(check: Callable[[], bool], seconds: float = 5.0) -> None:
    """Waits for a condition the event loop produces; never a fixed sleep."""
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def write_script(path: str) -> list[AssistantMessage]:
    return [
        AssistantMessage(
            tool_calls=(call("write_file", path=path, content="içerik"),),
        ),
        AssistantMessage(text="bitti"),
    ]


@pytest.mark.anyio
async def test_allowed_write_runs_and_the_view_shows_the_whole_task(tmp_path: Path) -> None:
    session = chat_session(tmp_path, write_script("notes.txt"))
    view, prompts = SessionView(), Prompts("allow")
    await run_task(session, view, "not yaz", prompts)
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "içerik"
    assert prompts.permissions == ["write_file"]
    assert [m.kind for m in view.messages if m.kind not in ("note", "tool")] == ["user", "agent"]
    assert [s.key for s in view.stages] == ["analyze", "write", "done"]
    assert view.summary.files == {"notes.txt": "w"}
    assert not view.running and view.permission is None


@pytest.mark.anyio
async def test_denied_write_leaves_the_file_alone(tmp_path: Path) -> None:
    session = chat_session(tmp_path, write_script("notes.txt"))
    view = SessionView()
    await run_task(session, view, "not yaz", Prompts("deny"))
    assert not (tmp_path / "notes.txt").exists()


@pytest.mark.anyio
async def test_always_grants_the_tool_for_the_session(tmp_path: Path) -> None:
    script = [*write_script("a.txt")[:1], *write_script("b.txt")]
    session = chat_session(tmp_path, script)
    prompts = Prompts("always")
    await run_task(session, SessionView(), "iki dosya", prompts)
    assert prompts.permissions == ["write_file"]  # asked once, the second write ran on the grant
    assert (tmp_path / "b.txt").exists()


@pytest.mark.anyio
async def test_stopping_a_task_ends_it_in_the_log_and_the_view(tmp_path: Path) -> None:
    session = chat_session(tmp_path, write_script("notes.txt"))
    view = SessionView()

    class Slow(Prompts):
        async def ask_permission(self, ask: PermissionAsk) -> PermissionChoice:
            await asyncio.sleep(60)
            return "allow"

    task = asyncio.ensure_future(run_task(session, view, "not yaz", Slow()))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if view.permission is not None:
            break
    task.cancel()
    await task  # the loop absorbs the cancellation and finishes cleanly
    assert not view.running and view.status == copy.STOPPED
    log = session.log.path.read_text(encoding="utf-8")
    assert '"task_started"' in log and '"cancelled"' in log


@pytest.mark.anyio
async def test_a_tab_waiting_for_permission_does_not_hold_another_tab_back(tmp_path: Path) -> None:
    a = Tab(chat_session(tmp_path, write_script("a.txt")))
    b = Tab(chat_session(tmp_path, [AssistantMessage(text="selam b")]))
    a.send("a yaz")
    await settle(lambda: a.state == "waiting")
    b.send("b selam")
    await settle(lambda: not b.running)
    assert a.state == "waiting" and not (tmp_path / "a.txt").exists()
    assert [m.text for m in b.view.messages if m.kind == "agent"] == ["selam b"]

    a.choose_permission("allow")
    await settle(lambda: not a.running)
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "içerik"


@pytest.mark.anyio
async def test_tabs_keep_their_own_history_log_and_files_touched(tmp_path: Path) -> None:
    a = Tab(chat_session(tmp_path, [AssistantMessage(text="cevap a")]))
    b = Tab(chat_session(tmp_path, [AssistantMessage(text="cevap b")]))
    a.send("soru a")
    b.send("soru b")
    await settle(lambda: not a.running and not b.running)
    assert a.log_path != b.log_path
    for tab, mine, other in ((a, "a", "b"), (b, "b", "a")):
        texts = " ".join(m.text for m in tab.view.messages)
        assert f"soru {mine}" in texts and f"soru {other}" not in texts
        assert f"soru {other}" not in " ".join(str(m) for m in tab.session.agent.history)
        assert f"soru {other}" not in tab.log_path.read_text(encoding="utf-8")
    assert a.title == "soru a" and Tab(chat_session(tmp_path, [])).title == copy.DESKTOP_NEW_SESSION


@pytest.mark.anyio
async def test_tab_send_reports_whether_the_message_was_taken(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, write_script("a.txt")))
    assert tab.send("a yaz") is True
    await settle(lambda: tab.state == "waiting")
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    Tab._reverting.append(tmp_path)  # pyright: ignore[reportPrivateUsage]
    try:
        assert tab.send("geri alınırken") is False
        assert not tab.running
    finally:
        Tab._reverting.remove(tmp_path)  # pyright: ignore[reportPrivateUsage]


def said(tab: Tab) -> list[str]:
    return [m.text for m in tab.view.messages if m.kind == "user"]


@pytest.mark.anyio
async def test_a_message_sent_mid_task_reaches_the_agent_at_its_next_step(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, write_script("a.txt")))
    tab.send("a yaz")
    await settle(lambda: tab.state == "waiting")
    assert tab.send("kısa tut") is True
    assert tab.view.queued == ["kısa tut"] and said(tab) == ["a yaz"]  # not read yet
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    assert tab.view.queued == [] and said(tab) == ["a yaz", "kısa tut"]
    assert tab.view.task == 1  # the same task, not a second one
    assert "kısa tut" in str(tab.session.agent.history)
    assert '"steered"' in tab.log_path.read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_messages_the_task_ended_without_reading_become_the_next_tasks(
    tmp_path: Path,
) -> None:
    script = [AssistantMessage(text=f"cevap {n}") for n in (1, 2, 3)]
    ends: list[bool] = []
    tab = Tab(chat_session(tmp_path, script), lambda: ends.append(tab.running))
    tab.send("bir")
    tab.view.queued += ["iki", "üç"]  # written after the agent's last step
    await settle(lambda: not tab.running)
    assert said(tab) == ["bir", "iki", "üç"] and tab.view.queued == []
    assert tab.view.task == 3
    assert ends == [True, True, False]  # the window never sees the session idle in between


@pytest.mark.anyio
async def test_after_a_stop_the_queue_waits_for_the_next_task(tmp_path: Path) -> None:
    script = [*write_script("a.txt")[:1], *(AssistantMessage(text="tamam") for _ in range(2))]
    tab = Tab(chat_session(tmp_path, script))
    tab.send("a yaz")
    await settle(lambda: tab.state == "waiting")
    tab.send("sonra bunu yap")
    tab.stop()
    await settle(lambda: not tab.running)
    assert tab.view.queued == ["sonra bunu yap"] and said(tab) == ["a yaz"]
    tab.send("devam")
    await settle(lambda: not tab.running)
    assert said(tab) == ["a yaz", "devam", "sonra bunu yap"] and tab.view.queued == []


@pytest.mark.anyio
async def test_after_an_error_the_queue_waits(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, write_script("a.txt")[:1]))  # no reply is left for step 2
    tab.send("a yaz")
    await settle(lambda: tab.state == "waiting")
    tab.view.queued.append("sıradaki")  # came too late for the agent to read
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    assert tab.view.messages[-1].kind == "error"
    assert tab.view.queued == ["sıradaki"] and said(tab) == ["a yaz"]


@pytest.mark.anyio
async def test_a_queued_message_can_be_taken_back_until_the_agent_reads_it(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, write_script("a.txt")))
    tab.send("a yaz")
    await settle(lambda: tab.state == "waiting")
    tab.send("vazgeçtim")
    tab.send("bunu oku")
    assert tab.take_back("vazgeçtim") is True and tab.view.queued == ["bunu oku"]
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    assert said(tab) == ["a yaz", "bunu oku"]
    assert tab.take_back("bunu oku") is False
    assert "vazgeçtim" not in str(tab.session.agent.history)


@pytest.mark.anyio
async def test_closing_a_tab_does_not_start_its_queue(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, write_script("a.txt")))
    tab.send("a yaz")
    await settle(lambda: tab.state == "waiting")
    tab.send("sıradaki")
    await tab.aclose()
    assert not tab.running and said(tab) == ["a yaz"]


@pytest.mark.anyio
async def test_answering_a_question_counts_as_taken(tmp_path: Path) -> None:
    ask = AssistantMessage(tool_calls=(call("ask_user", question="Hangisi?", options=["x", "y"]),))
    tab = Tab(chat_session(tmp_path, [ask, AssistantMessage(text="tamam")], "files+ask_user"))
    assert tab.send("sor") is True
    await settle(lambda: tab.state == "waiting")
    assert tab.send("2") is True
    await settle(lambda: not tab.running)
    assert tab.view.messages[-1].text == "tamam"


@pytest.mark.anyio
async def test_send_refuses_a_done_or_cancelled_question_future_without_adding_a_message(
    tmp_path: Path,
) -> None:
    loop = asyncio.get_running_loop()
    for finish in ("result", "cancel"):
        tab = Tab(chat_session(tmp_path, [AssistantMessage(text="x")]))
        future: asyncio.Future[str | None] = loop.create_future()
        if finish == "result":
            future.set_result("1")
        else:
            future.cancel()
        tab._answer, tab._options = future, ("a", "b")  # pyright: ignore[reportPrivateUsage]
        before = [(m.kind, m.text) for m in tab.view.messages]
        assert tab.send("1") is False
        assert [(m.kind, m.text) for m in tab.view.messages] == before
        assert not tab.running
        tab._answer, tab._options = None, ()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.anyio
async def test_a_question_is_answered_in_its_own_tab_only(tmp_path: Path) -> None:
    ask = AssistantMessage(
        tool_calls=(call("ask_user", question="Hangisi?", options=["x", "y"]),),
    )
    a = Tab(chat_session(tmp_path, [ask, AssistantMessage(text="tamam")], "files+ask_user"))
    b = Tab(chat_session(tmp_path, [AssistantMessage(text="b")]))
    a.send("sor")
    await settle(lambda: a.state == "waiting")
    b.send("normal")  # a plain task in b is not taken as the answer
    await settle(lambda: not b.running)
    assert a.state == "waiting"
    a.send("2")  # the answer
    await settle(lambda: not a.running)
    assert a.view.messages[-1].text == "tamam"


@pytest.mark.anyio
async def test_closing_a_tab_stops_its_task_and_leaves_the_others_running(tmp_path: Path) -> None:
    a = Tab(chat_session(tmp_path, write_script("a.txt")))
    b = Tab(chat_session(tmp_path, write_script("b.txt")))
    a.send("a")
    b.send("b")
    await settle(lambda: a.state == "waiting" and b.state == "waiting")
    await a.aclose()
    assert not a.running and not (tmp_path / "a.txt").exists()
    assert b.state == "waiting"  # untouched
    b.choose_permission("allow")
    await settle(lambda: not b.running)
    assert (tmp_path / "b.txt").exists()
    await b.aclose()


@pytest.mark.anyio
async def test_a_saved_session_resumes_in_a_tab(tmp_path: Path) -> None:
    first = Tab(chat_session(tmp_path, [AssistantMessage(text="eski cevap")]))
    first.send("eski soru")
    await settle(lambda: not first.running)
    other = Tab(chat_session(tmp_path, []))
    assert other.resume(first.log_path)
    assert [m.text for m in other.view.messages][:2] == ["eski soru", "eski cevap"]


@pytest.mark.anyio
async def test_closing_one_chat_does_not_shut_down_every_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli import commands

    everywhere: list[int] = []
    monkeypatch.setattr(commands, "shutdown_all", lambda: everywhere.append(1))
    one, two = chat_session(tmp_path, []), chat_session(tmp_path, [])
    stopped: list[str] = []
    one.tools._shutdown = lambda: stopped.append("one")  # type: ignore[reportPrivateUsage]
    two.tools._shutdown = lambda: stopped.append("two")  # type: ignore[reportPrivateUsage]
    await one.aclose(own_only=True)
    assert stopped == ["one"] and everywhere == []
    await two.aclose()  # the default is the old behaviour: everything in the process
    assert everywhere == [1]


def overwrite_script(path: str, content: str) -> list[AssistantMessage]:
    """An existing file has to be read before it may be overwritten."""
    return [
        AssistantMessage(tool_calls=(call("read_file", path=path),)),
        AssistantMessage(tool_calls=(call("write_file", path=path, content=content),)),
        AssistantMessage(text="bitti"),
    ]


@pytest.mark.anyio
async def test_review_lists_what_the_task_changed_and_keeps_the_decision(tmp_path: Path) -> None:
    (tmp_path / "eski.txt").write_bytes(b"bir\n")
    tab = Tab(chat_session(tmp_path, overwrite_script("eski.txt", "iki\n")))
    await tab.refresh_review()
    assert tab.review.items == []  # nothing before the first task

    tab.send("değiştir")
    await settle(lambda: tab.state == "waiting")
    await tab.refresh_review()
    assert tab.review.items == []  # a running task is not reviewed
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)

    await tab.refresh_review()
    assert [(c.path, c.status) for c in tab.review.items] == [("eski.txt", "M")]
    assert tab.review.items[0].old == "bir\n"

    tab.review.accept("eski.txt")
    assert tab.review.items == [] and [c.path for c in tab.review.kept] == ["eski.txt"]
    await tab.refresh_review()
    assert tab.review.items == []  # still decided after reading again
    assert tab.review.get("eski.txt") is not None  # and its diff can still be read
    tab.review.undecide("eski.txt")
    assert [c.path for c in tab.review.items] == ["eski.txt"] and tab.review.kept == []
    tab.review.accept("eski.txt")
    (tmp_path / "eski.txt").write_bytes(b"uc\n")  # changed again: it needs a new look
    await tab.refresh_review()
    assert [c.path for c in tab.review.items] == ["eski.txt"] and tab.review.kept == []


@pytest.mark.anyio
async def test_review_leaves_pythons_cache_files_out(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, overwrite_script("a.txt", "a\n")))
    tab.send("yaz")
    await settle(lambda: tab.state == "waiting")
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    for name in (
        "__pycache__/a.cpython-312.pyc",
        "src/__pycache__/b.pyc",
        "__pycache__/not.txt",
        "c.pyc",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0x")
    await tab.refresh_review()
    assert {c.path for c in tab.review.items} == {"a.txt", "__pycache__/not.txt", "c.pyc"}


@pytest.mark.anyio
async def test_reject_puts_one_file_back_and_never_while_a_task_runs(tmp_path: Path) -> None:
    (tmp_path / "eski.txt").write_bytes(b"bir\n")
    script = [
        *overwrite_script("eski.txt", "iki\n")[:-1],
        AssistantMessage(tool_calls=(call("write_file", path="yeni.txt", content="y\n"),)),
        AssistantMessage(text="bitti"),
    ]
    tab = Tab(chat_session(tmp_path, script))
    tab.send("iki dosya")
    await settle(lambda: tab.state == "waiting")
    assert await tab.reject("eski.txt") == copy.DESKTOP_REVIEW_RUNNING
    tab.choose_permission("always")
    await settle(lambda: not tab.running)
    await tab.refresh_review()
    assert {c.path for c in tab.review.items} == {"eski.txt", "yeni.txt"}

    assert await tab.reject("eski.txt") is None
    assert (tmp_path / "eski.txt").read_bytes() == b"bir\n"
    assert (tmp_path / "yeni.txt").exists()  # the other change is untouched
    assert [c.path for c in tab.review.items] == ["yeni.txt"]
    assert await tab.reject("../baska.txt") is not None  # not a listed change: refused


def marks(old: str, new: str) -> list[tuple[str, list[str]]]:
    """Each changed line's sign and its marked words; the pieces always make up the line."""
    from openhood.cli.desktop.words import changed_words

    rows = tuple(diff_lines(old, new))
    words = changed_words(rows)
    assert all("".join(text for text, _ in words[i]) == rows[i].text for i in words)
    return [
        (row.kind, [text for text, changed in words.get(i, ()) if changed])
        for i, row in enumerate(rows)
        if row.kind in {"add", "del"}
    ]


def test_only_the_changed_words_of_a_replaced_line_are_marked() -> None:
    assert marks("    return 1\n", "    return 100\n") == [("del", ["1"]), ("add", ["100"])]
    assert marks("f(a, b)\n", "f(a, b, c=1)\n") == [("del", []), ("add", [", c=1"])]
    assert marks("ağaç çiz\n", "ağaç sil 🌳\n") == [("del", ["çiz"]), ("add", ["sil 🌳"])]
    # the space between two words that stayed is not marked
    assert marks("alfa beta\n", "alfa, (beta\n") == [("del", []), ("add", [", ("])]
    assert marks("  a = b\n", "    a = b\n") == [("del", ["  "]), ("add", ["    "])]


def test_a_line_is_compared_with_the_one_that_replaced_it() -> None:
    # an added line stands before the replacement, and one without a likeness gets no marks
    assert marks("    return 6\n", "    # altıncı\n    return 600\n") == [
        ("del", ["6"]),
        ("add", []),
        ("add", ["600"]),
    ]
    assert marks("import os\n", "class Kutu:\n") == [("del", []), ("add", [])]
    assert marks("", "yeni\n") == [("add", [])]


def test_a_rewritten_block_or_a_huge_line_is_not_compared() -> None:
    from openhood.cli.desktop.words import MAX_LINE

    many = "".join(f"x = {n}\n" for n in range(40))
    assert all(not words for _, words in marks(many, many.replace("x", "y")))
    line = "a " * MAX_LINE
    assert marks(f"{line}1\n", f"{line}2\n") == [("del", []), ("add", [])]


PLACES = [f"satir {n}\n" for n in range(40)]


def change_of(old: str, new: str, status: str = "M") -> FileChange:
    return FileChange("a.txt", status, old, new, "id")


def with_lines(lines: list[str], **changed: str) -> str:
    """The lines with some of them replaced: `n3="uc\\n"`."""
    return "".join(changed.get(f"n{n}", line) for n, line in enumerate(lines))


def test_taking_one_place_back_leaves_the_others_byte_for_byte() -> None:
    from openhood.cli.desktop.hunks import without

    old = "".join(PLACES)
    new = with_lines(PLACES, n2="", n20="yirmi\nek\n", n39="son")
    first, middle, last = analyse(change_of(old, new)).hunks
    assert without(change_of(old, new), [first]) == with_lines(PLACES, n20="yirmi\nek\n", n39="son")
    assert without(change_of(old, new), [middle]) == with_lines(PLACES, n2="", n39="son")
    assert without(change_of(old, new), [last, first]) == with_lines(PLACES, n20="yirmi\nek\n")
    assert without(change_of(old, new), [first, middle, last]) == old
    after = analyse(change_of(old, without(change_of(old, new), [first]))).hunks
    assert [h.key for h in after] == [middle.key, last.key]  # decisions about them stay valid


def test_taking_a_place_back_keeps_the_line_endings_of_the_file() -> None:
    from openhood.cli.desktop.hunks import without

    windows = [line.replace("\n", "\r\n") for line in PLACES]
    old, new = "".join(windows), with_lines(windows, n2="iki\r\n", n20="yirmi\r\n")
    change = change_of(old, new)
    assert without(change, analyse(change).hunks[:1]) == with_lines(windows, n20="yirmi\r\n")
    # the whole file became \\n: the line that returns does not bring \\r\\n into it
    change = change_of(old, new.replace("\r\n", "\n"))
    assert without(change, analyse(change).hunks[:1]) == with_lines(PLACES, n20="yirmi\n")


def test_a_line_returning_after_an_unended_last_line_does_not_join_it() -> None:
    from openhood.cli.desktop.hunks import without

    change = change_of("".join(PLACES), with_lines(PLACES, n2="iki\n", n38="satir 38", n39=""))
    last = analyse(change).hunks[-1]
    assert without(change, [last]) == with_lines(PLACES, n2="iki\n")


def test_a_file_that_cannot_be_written_back_exactly_has_no_places() -> None:
    from openhood.cli.desktop.review import MAX_ROWS

    old = "".join(PLACES)
    broken = with_lines(PLACES, n2="\ufffd\n", n20="yirmi\n")
    assert analyse(change_of(old, broken)).hunks == () and analyse(change_of(old, broken)).rows
    assert analyse(change_of(old, broken, "T")).hunks == ()
    long = with_lines(PLACES, n2="iki\n", n20="".join(f"b{n}\n" for n in range(MAX_ROWS)))
    found = analyse(change_of(old, long))
    assert [found.shown(i) for i in range(len(found.hunks))] == [True, False]  # the second is cut


@pytest.mark.anyio
async def test_the_places_of_a_file_are_kept_and_put_back_one_by_one(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_bytes("".join(PLACES).encode())
    new = with_lines(PLACES, n2="iki\n", n20="yirmi\n", n37="otuz yedi\n")
    tab = Tab(chat_session(tmp_path, overwrite_script("a.txt", new)))
    tab.send("üç yeri değiştir")
    await settle(lambda: tab.state == "waiting")
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    await tab.refresh_review()
    review = tab.review
    first, middle, last = (h.key for h in analyse(review.items[0]).hunks)

    review.accept("a.txt", first)
    await tab.refresh_review()
    assert review.kept == [] and review.kept_hunks(review.items[0]) == {first}
    review.accept("a.txt", "yok")  # an unknown place changes nothing
    assert review.kept_hunks(review.items[0]) == {first}

    assert await tab.reject("a.txt", [middle]) is None
    assert file.read_bytes().decode() == with_lines(PLACES, n2="iki\n", n37="otuz yedi\n")
    assert review.kept_hunks(review.items[0]) == {first}  # the decision stays
    assert await tab.reject("a.txt", [middle]) is not None  # gone: nothing to put back

    review.accept("a.txt", last)
    assert review.items == [] and [c.path for c in review.kept] == ["a.txt"]
    review.undecide("a.txt", last)
    assert [c.path for c in review.items] == ["a.txt"] and review.kept == []

    seen = file.read_bytes()
    file.write_bytes(seen + b"elle\n")  # the user wrote into it meanwhile
    failed = await tab.reject("a.txt", [last])
    assert failed == copy.desktop_reject_failed(copy.DESKTOP_REJECT_STALE)
    assert file.read_bytes() == seen + b"elle\n"
    file.write_bytes(seen)
    assert await tab.reject("a.txt", [last]) is None
    assert await tab.reject("a.txt", [first]) is None  # the last one: the file is as it was
    assert file.read_bytes() == "".join(PLACES).encode()
    assert review.items == [] and review.kept == []
    assert [d.verdict for d in review.history] == ["rejected", "part", "accepted", "part"]


@pytest.mark.anyio
async def test_a_decision_made_while_the_folder_is_read_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_bytes(b"bir\n")
    tab = Tab(chat_session(tmp_path, overwrite_script("a.txt", "iki\n")))
    tab.send("yaz")
    await settle(lambda: tab.state == "waiting")
    tab.choose_permission("allow")
    await settle(lambda: not tab.running)
    await tab.refresh_review()
    points = tab.session.checkpoints
    assert points is not None
    read, reading, go = points.changes, threading.Event(), threading.Event()

    def slow() -> list[FileChange]:
        found = read()
        reading.set()
        go.wait(5)
        return found

    monkeypatch.setattr(points, "changes", slow)
    again = asyncio.create_task(tab.refresh_review())
    await settle(reading.is_set)
    tab.review.accept("a.txt")
    go.set()
    await again
    assert tab.review.items == [] and [c.path for c in tab.review.kept] == ["a.txt"]


@pytest.mark.anyio
async def test_each_tab_reviews_only_its_own_session(tmp_path: Path) -> None:
    a = Tab(chat_session(tmp_path, overwrite_script("a.txt", "a\n")))
    (tmp_path / "b").mkdir()
    b = Tab(chat_session(tmp_path / "b", overwrite_script("b.txt", "b\n")))
    for tab in (a, b):
        tab.send("yaz")
        await settle(lambda tab=tab: tab.state == "waiting")
        tab.choose_permission("allow")
        await settle(lambda tab=tab: not tab.running)
        await tab.refresh_review()
    assert [c.path for c in a.review.items] == ["a.txt"]
    assert [c.path for c in b.review.items] == ["b.txt"]


def log_line(**record: object) -> str:
    return json.dumps(record, ensure_ascii=False) + "\n"


def test_task_history_reads_outcome_cost_and_cut_off_tasks(tmp_path: Path) -> None:
    from openhood.cli.desktop.tasks import kind_of, scan_tasks

    started = {"kind": "task_started", "timestamp": "2026-12-15T10:00:00"}
    lines = [
        log_line(**started, task="birinci"),
        log_line(kind="model_replied", step=1, text="x", cost_usd=0.01),
        log_line(kind="model_replied", step=2, text="y", cost_usd=0.02),
        log_line(kind="task_finished", reason="done", steps=2, duration_seconds=4.5),
        log_line(**started, task="ikinci", request="ikinci (düzeltilmiş)"),
        log_line(kind="task_finished", reason="cancelled", steps=1, duration_seconds=1.0),
        log_line(**started, task="üçüncü"),  # no end: the process was killed
        '{"kind": "model_replied", "step": 1, "te',  # half-written last line
    ]
    (tmp_path / "a.jsonl").write_text("".join(lines), encoding="utf-8")
    (tmp_path / "bos.jsonl").write_text("", encoding="utf-8")
    found = scan_tasks(tmp_path)
    by_text = {t.text: t for t in found}
    assert set(by_text) == {"birinci", "ikinci (düzeltilmiş)", "üçüncü"}
    first = by_text["birinci"]
    assert (first.reason, first.steps, first.seconds) == ("done", 2, 4.5)
    assert first.cost == pytest.approx(0.03)
    assert by_text["ikinci (düzeltilmiş)"].cost is None  # no price known
    assert by_text["üçüncü"].reason is None
    assert sorted(kind_of(t) for t in found) == ["done", "problem", "stopped"]
    assert scan_tasks(tmp_path / "yok") == []


def test_task_history_marks_the_steps_where_the_harness_came_in_or_a_tool_failed(
    tmp_path: Path,
) -> None:
    from openhood.cli.desktop.tasks import scan_tasks

    def tool(name: str, path: str, *, error: bool = False, **details: object) -> str:
        made = {"id": "c", "name": name, "arguments": json.dumps({"path": path})}
        result = {"call_id": "c", "content": "x", "is_error": error}
        return log_line(kind="tool_finished", call=made, result=result, details=details)

    log = tmp_path / "a.jsonl"
    lines = [
        log_line(kind="task_started", timestamp="2026-12-15T10:00:00", task="iş"),
        log_line(kind="harness_intervened", step=0, layer="checkpoint", action="save"),
        log_line(kind="harness_intervened", step=0, layer="agents_md", action="add"),
        log_line(kind="model_started", step=1),
        tool("edit_file", "a.py"),
        tool("write_file", "a.py"),
        log_line(kind="model_started", step=2),
        tool("edit_file", "b.py", error=True),
        log_line(kind="model_started", step=3),
        tool("bash", "", exit_code=1),
        tool("read_file", "c.py"),
        log_line(kind="harness_intervened", step=3, layer="loop_guard", action="warn"),
        # a part's own events are inside one record: they are not the task's
        log_line(kind="subagent_part", step=3, event={"kind": "task_finished", "reason": "error"}),
    ]
    log.write_text("".join(lines), encoding="utf-8")
    (task,) = scan_tasks(tmp_path)
    assert (task.reason, task.steps, task.files) == (None, 3, 1)  # still open: the last step seen
    assert (task.harness, task.failed) == ((0, 3), (2, 3))
    assert dict(task.layers) == {"agents_md": 1, "loop_guard": 1}  # a checkpoint is no layer

    with log.open("a", encoding="utf-8") as stream:  # the log grew: it is read again
        stream.write(log_line(kind="task_finished", reason="done", steps=4, duration_seconds=2))
    (task,) = scan_tasks(tmp_path)
    assert (task.reason, task.steps, task.seconds) == ("done", 4, 2.0)


def test_a_task_that_ended_says_when_and_how() -> None:
    now = datetime(2026, 1, 1, 9, 0)
    assert copy.desktop_day(datetime(2026, 1, 1, 1, 0), now) == "bugün"
    assert copy.desktop_day(datetime(2025, 12, 31, 23, 0), now) == "dün"
    assert copy.desktop_day(datetime(2025, 12, 12), now) == "12 Aralık 2025"
    assert copy.desktop_day(datetime(2026, 3, 5), datetime(2026, 3, 9)) == "5 Mart"
    today = datetime.now()
    assert copy.desktop_task_sub("done", today, 4, 3) == "bugün · 3 dosya düzenlendi"
    assert copy.desktop_task_sub("done", today, 4, 0) == "bugün"
    assert copy.desktop_task_sub("cancelled", today, 13, 3) == "bugün · 13. adımda sen durdurdun"
    assert copy.desktop_task_sub(None, today, 0, 0) == "bugün · yarım kaldı"
    assert copy.desktop_task_line(8, 2, 0) == "8 adım, harness 2 adımda araya girdi"


@pytest.mark.anyio
async def test_settings_data_comes_from_the_session_and_shows_no_key(tmp_path: Path) -> None:
    from openhood.cli.desktop import settings as settings_data

    session = chat_session(tmp_path, [AssistantMessage(text="x")])
    data = await settings_data.load(session)
    assert "luna" in data.model
    assert "`" not in data.model
    names = {c.name for c in data.connections}
    assert {"chatgpt", "anthropic"} <= names
    secrets = " ".join(f"{c.name} {c.label}" for c in data.connections)
    assert "sk-" not in secrets


def bash_script(command: str) -> list[AssistantMessage]:
    return [
        AssistantMessage(tool_calls=(call("bash", command=command),)),
        AssistantMessage(text="bitti"),
    ]


@pytest.mark.anyio
async def test_the_view_records_the_commands_the_agent_ran(tmp_path: Path) -> None:
    session = chat_session(tmp_path, bash_script("echo merhaba"), "bash")
    view, prompts = SessionView(), Prompts("allow")
    await run_task(session, view, "çalıştır", prompts)
    assert [c.command for c in view.commands] == ["echo merhaba"]
    run = view.commands[0]
    assert not run.running and not run.failed and "merhaba" in run.output
    view.reset()
    assert view.commands == []

    session = chat_session(tmp_path, bash_script("exit 3"), "bash")
    await run_task(session, view, "hata ver", prompts)
    assert view.commands[0].failed and "3" in view.commands[0].outcome


@pytest.mark.anyio
async def test_reading_a_job_for_display_leaves_its_output_to_the_model(tmp_path: Path) -> None:
    import sys

    from openhood.cli.desktop.terminal import job_rows, stop_job

    session = chat_session(tmp_path, [AssistantMessage(text="x")], "bash")
    table = session.tools.jobs
    assert table is not None
    code = "import time;print('ilk',flush=True);time.sleep(30)"
    job = table.start("uzun", [sys.executable, "-c", code], tmp_path, dict(os.environ))
    try:
        await settle(lambda: "ilk" in job_rows(session)[0].output)
        assert job_rows(session)[0].running
        assert "ilk" in job.take().text  # the model still gets what the page already showed
        assert await stop_job(session, job.job_id)
        await settle(lambda: not job_rows(session)[0].running)
        assert not await stop_job(session, job.job_id)  # already ended
        assert not await stop_job(session, "j99")  # no such job
    finally:
        table.stop_all()


@pytest.mark.anyio
async def test_stopping_a_job_keeps_the_output_the_model_has_not_read(tmp_path: Path) -> None:
    import sys

    from openhood.cli.desktop.terminal import stop_job

    session = chat_session(tmp_path, [AssistantMessage(text="x")], "bash")
    table = session.tools.jobs
    assert table is not None
    code = "import time;print('okunmamis',flush=True);time.sleep(30)"
    job = table.start("uzun", [sys.executable, "-c", code], tmp_path, dict(os.environ))
    try:
        await settle(lambda: "okunmamis" in job.peek().text)
        assert await stop_job(session, job.job_id)
        assert "okunmamis" in job.take().text
    finally:
        table.stop_all()


def memory_project(root: Path) -> Path:
    (root / "context.yaml").write_text("version: 1\nmemory_path: .memory\n", encoding="utf-8")
    base = root / ".memory"
    (base / "facts").mkdir(parents=True)
    (base / "decisions").mkdir()
    (base / "tasks").mkdir()
    (base / ".git").mkdir()
    (base / ".git" / "gizli.md").write_text("# git içi", encoding="utf-8")
    (base / "facts" / "araclar.md").write_text(
        "---\ntitle: Araçlar\ndescription: Araçların davranışı\n---\n# Araçlar\n\n"
        "Dosya aracı **atomik** yazar. [bağ](http://example.com)\n",
        encoding="utf-8",
    )
    (base / "decisions" / "dil.md").write_text(
        "# Dil Python\n\nHarness Python ile yazılır.\n", encoding="utf-8"
    )
    (base / "tasks" / "OPEN.md").write_text("---\n: bozuk: [\n---\nAçık işler\n", encoding="utf-8")
    return base


def test_memory_reads_the_notes_as_files_and_searches_titles_and_text(tmp_path: Path) -> None:
    from openhood.cli.desktop.memory import load_memory, read_note, search

    memory_project(tmp_path)
    state = load_memory(tmp_path, layer_on=True)
    assert state.memory_dir is not None and state.configured
    by_rel = {n.rel: n for n in state.notes}
    assert set(by_rel) == {"facts/araclar.md", "decisions/dil.md", "tasks/OPEN.md"}  # no .git
    assert by_rel["facts/araclar.md"].title == "Araçlar"
    assert by_rel["facts/araclar.md"].summary == "Araçların davranışı"
    assert by_rel["decisions/dil.md"].title == "Dil Python"  # no front matter: the heading
    assert by_rel["tasks/OPEN.md"].title == "OPEN"  # broken front matter is not an error
    assert "atomik" in read_note(by_rel["facts/araclar.md"])
    assert "title:" not in read_note(by_rel["facts/araclar.md"])  # front matter is not shown

    assert [n.rel for n in search(state.notes, "python")] == ["decisions/dil.md"]
    assert [n.rel for n in search(state.notes, "atomik yazar")] == ["facts/araclar.md"]  # body
    assert search(state.notes, "yokböyle") == []
    assert len(search(state.notes, "  ")) == 3


def test_memory_folder_has_to_be_inside_the_project(tmp_path: Path) -> None:
    from openhood.cli.desktop.memory import load_memory

    project = tmp_path / "proje"
    project.mkdir()
    (tmp_path / "dis").mkdir()
    (tmp_path / "dis" / "not.md").write_text("# dışarıda", encoding="utf-8")
    (project / "context.yaml").write_text("memory_path: ../dis\n", encoding="utf-8")
    state = load_memory(project, layer_on=False)
    assert state.memory_dir is None and state.notes == []
    assert load_memory(tmp_path / "yok", layer_on=False).memory_dir is None


def test_desktop_theme_is_its_own_setting_in_two_versions(tmp_path: Path) -> None:
    from openhood.cli.desktop import settings as settings_data
    from openhood.core.config import Settings, load_settings, save_settings

    path = tmp_path / "settings.json"
    assert settings_data.saved_theme(path) == "dark"
    # the terminal chat's theme is a different setting: the desktop never inherits it
    save_settings(Settings(theme="paper"), path)
    assert settings_data.saved_theme(path) == "dark"

    assert settings_data.save_theme("light", path)
    saved = load_settings(path)
    assert saved.desktop_theme == "light" and saved.theme == "paper"  # the other fields stay
    assert not settings_data.save_theme("violet", path)
    assert settings_data.saved_theme(path) == "light"

    options = settings_data.theme_options("light")
    assert [(o.value, o.current) for o in options] == [("dark", False), ("light", True)]


@pytest.mark.parametrize(
    ("old", "now"),
    [("violet", "dark"), ("night", "dark"), ("paper", "light"), ("silinmis", "dark")],
)
def test_a_theme_of_an_older_release_becomes_dark_or_light(
    tmp_path: Path, old: str, now: str
) -> None:
    from openhood.cli.desktop import settings as settings_data
    from openhood.core.config import Settings, save_settings

    path = tmp_path / "settings.json"
    save_settings(Settings(desktop_theme=old), path)
    assert settings_data.saved_theme(path) == now


def test_git_status_is_read_into_branch_and_changed_files() -> None:
    from openhood.cli.desktop.overview import parse_status

    info = parse_status("## main...origin/main [ahead 1]\0 M a.py\0?? b.py\0R  new.py\0old.py\0")
    assert (info.branch, info.detached, info.clean) == ("main", False, False)
    assert info.changed == ("a.py", "b.py", "new.py")  # a rename names the file once
    assert parse_status("## No commits yet on dev\0").branch == "dev"
    assert parse_status("## HEAD (no branch)\0").detached
    assert parse_status("## main\0").clean


def test_read_git_of_a_real_folder_and_of_one_that_is_no_repository(tmp_path: Path) -> None:
    import subprocess

    from openhood.cli.desktop.overview import read_git

    plain = tmp_path / "plain"
    plain.mkdir()
    assert read_git(plain) is None  # no git information, not an invented one
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "a.txt").write_text("x", encoding="utf-8")
    info = read_git(repo)
    assert info is not None and info.branch == "main" and info.changed == ("a.txt",)


def test_project_list_remembers_forgets_and_survives_a_broken_file(tmp_path: Path) -> None:
    from datetime import datetime, timedelta

    from openhood.cli.desktop.projects import (
        MAX_PROJECTS,
        Project,
        forget,
        load_projects,
        remember,
        same_folder,
        save_projects,
    )

    (tmp_path / "x").mkdir()
    assert same_folder(tmp_path / "x", tmp_path / "x" / ".." / "x")  # one folder, two spellings
    assert not same_folder(tmp_path / "x", tmp_path)
    file = tmp_path / "projects.json"
    assert load_projects(file) == []  # no file yet
    now = datetime(2026, 12, 15, 12, 0)
    a, b = tmp_path / "a", tmp_path / "b"
    listed = remember(remember([], a, now), b, now + timedelta(minutes=1))
    assert [p.path for p in listed] == [b, a]  # the last one opened first
    listed = remember(listed, a, now + timedelta(minutes=2))
    assert [p.path for p in listed] == [a, b] and len(listed) == 2  # no duplicate
    save_projects(listed, file)
    assert [p.path for p in load_projects(file)] == [a, b]
    assert [p.path for p in forget(listed, a)] == [b]
    many = [remember([], tmp_path / str(i), now + timedelta(seconds=i))[0] for i in range(60)]
    kept: list[Project] = []
    for project in many:
        kept = remember(kept, project.path, project.opened)
    assert len(kept) == MAX_PROJECTS
    file.write_text("{ not json", encoding="utf-8")
    assert load_projects(file) == []  # the app still starts
    file.write_text('[{"path": 3}]', encoding="utf-8")
    assert load_projects(file) == []


def test_tasks_are_grouped_by_their_outcome(tmp_path: Path) -> None:
    from openhood.cli.desktop.tasks import TaskRecord, kind_of

    def kind(reason: str | None) -> str:
        return kind_of(TaskRecord(tmp_path, "iş", reason, 1, 1.0, None, datetime.now()))

    assert [kind(r) for r in ("done", "cancelled")] == ["done", "stopped"]
    assert {kind(r) for r in ("error", "step_limit", None)} == {"problem"}


def page_count(page: object) -> int:
    return page.items.count()  # type: ignore[attr-defined]


def test_repeated_lines_take_the_counts_only_path() -> None:
    from openhood.core.checkpoints import FileChange

    def lines(prefix: str) -> str:
        return "".join(f"}}\n{prefix}{i}\n" for i in range(1000))

    found = analyse(FileChange("x.c", "M", lines("a"), lines("b"), "id"))
    assert found.too_long and found.rows == [] and found.stat == (1000, 1000)


@pytest.mark.anyio
async def test_no_task_starts_in_a_folder_while_a_file_is_being_put_back(tmp_path: Path) -> None:
    tab = Tab(chat_session(tmp_path, [AssistantMessage(text="x")]))
    Tab._reverting.append(tmp_path)  # pyright: ignore[reportPrivateUsage]
    try:
        assert tab.send("başla") is False
        assert not tab.running
    finally:
        Tab._reverting.remove(tmp_path)  # pyright: ignore[reportPrivateUsage]
    assert tab.send("başla") is True
    await settle(lambda: tab.state == "idle")


@pytest.mark.anyio
async def test_user_shell_runs_commands_apart_from_the_agent_and_hides_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli.desktop.usershell import UserShell
    from openhood.environments.local import LocalEnvironment

    monkeypatch.setenv("DENEME_API_KEY", "gizli-deger")
    shell = UserShell(LocalEnvironment(tmp_path))
    try:
        assert await shell.run("   ") is None  # an empty line runs nothing
        first = await shell.run("echo merhaba && pwd && echo anahtar=$DENEME_API_KEY")
        assert first is not None and not first.running and first.exit_code == 0
        assert "merhaba" in first.output and "gizli-deger" not in first.output
        assert tmp_path.name in first.output  # the project folder
        second = await shell.run("exit 3")
        assert second is not None and second.failed and second.exit_code == 3
        assert [c.command_id for c in shell.commands] == ["u1", "u2"]
    finally:
        shell.shutdown()


@pytest.mark.anyio
async def test_user_shell_deletes_only_finished_commands(tmp_path: Path) -> None:
    from openhood.cli.desktop.usershell import UserShell
    from openhood.environments.local import LocalEnvironment

    shell = UserShell(LocalEnvironment(tmp_path))
    try:
        await shell.run("echo bir")
        await shell.run("echo iki")
        running = shell.start("sleep 30")
        assert running is not None and running.running
        assert shell.remove(running.command_id) is False  # a running one is stopped, not deleted
        assert shell.remove("u1") is True and shell.remove("u1") is False
        assert shell.clear() == 1  # "u2" goes, the running one stays
        assert [c.command_id for c in shell.commands] == [running.command_id]
        assert shell.next_id == "u4"
        await shell.stop(running.command_id)
        assert shell.clear() == 1 and shell.commands == []
    finally:
        shell.shutdown()


def test_sidebar_groups_by_need_pins_first_and_search_narrows(tmp_path: Path) -> None:
    from openhood.cli.desktop.sidebar import SessionRow, build_groups, load_pins, save_pins

    def row(key: str, title: str, state: str, index: int | None = None) -> SessionRow:
        return SessionRow(key, title, title, state, "proje", index=index)

    opened = [
        row("a", "login testi", "idle", 0),
        row("b", "rapor yaz", "running", 1),
        row("c", "izin bekliyor", "waiting", 2),
    ]
    saved = [row("d", "eski oturum", ""), row("e", "login hatası", "")]
    groups = build_groups(opened, saved, set())
    assert [g_.key for g_ in groups] == ["running", "waiting", "idle", "recent"]
    pinned = build_groups(opened, saved, {"e", "a"})
    assert [g_.key for g_ in pinned][0] == "pinned"
    assert [r.key for r in pinned[0].rows] == ["a", "e"]  # open ones first, then saved
    assert all(r.key not in {"a", "e"} for g_ in pinned[1:] for r in g_.rows)
    found = build_groups(opened, saved, set(), "LOGIN")
    assert [r.key for g_ in found for r in g_.rows] == ["a", "e"]  # case does not matter
    assert build_groups(opened, saved, set(), "yokböyle") == []

    file = tmp_path / "pins.json"
    assert load_pins(file) == set()
    assert save_pins({"x", "y"}, file) and load_pins(file) == {"x", "y"}
    file.write_text("{bozuk", encoding="utf-8")
    assert load_pins(file) == set()


def test_customizations_read_skills_instructions_and_hooks_from_real_files(
    tmp_path: Path,
) -> None:
    from openhood.cli.desktop.customizations import load_customizations

    root, home = tmp_path / "proje", tmp_path / "ev" / ".openhood"
    skill = root / ".agents" / "skills" / "kendi-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: kendi-skill\ndescription: Bir iş için hazır talimat.\n---\ngövde\n",
        encoding="utf-8",
    )
    broken = root / ".agents" / "skills" / "bozuk"
    broken.mkdir()
    (broken / "SKILL.md").write_text("ön bilgi yok", encoding="utf-8")
    (root / "AGENTS.md").write_text("Proje kuralları", encoding="utf-8")
    (root / "CLAUDE.md").write_text("ikincisi okunmaz", encoding="utf-8")
    home.mkdir(parents=True)
    (home / "AGENTS.md").write_text("Benim kurallarım", encoding="utf-8")
    (root / ".openhood").mkdir()
    (root / ".openhood" / "settings.json").write_text(
        '{"hooks": {"PreToolUse": [{"matcher": "bash", "hooks": '
        '[{"type": "command", "command": "echo kontrol"}]}]}}',
        encoding="utf-8",
    )

    untrusted = load_customizations(root, home)
    assert untrusted.hooks == [] and untrusted.hook_problems == 1  # not yet allowed

    from openhood.core.hooks import trust_project_hooks

    assert trust_project_hooks(root, home)
    data = load_customizations(root, home)
    mine = next(s for s in data.skills if s.name == "kendi-skill")
    assert mine.source == "project" and "hazır talimat" in mine.description
    assert data.skill_problems == 1  # the broken one is counted, not hidden
    assert [(i.kind, i.path.name) for i in data.instructions] == [
        ("user", "AGENTS.md"),
        ("project", "AGENTS.md"),  # one project file: AGENTS.md wins over CLAUDE.md
    ]
    assert [(h.event, h.matcher, h.command) for h in data.hooks] == [
        ("pre", "bash", "echo kontrol")
    ]
    empty = load_customizations(tmp_path / "bos", tmp_path / "yok")
    assert not empty.instructions and not empty.hooks


def test_file_tree_lists_one_folder_and_skips_generated_ones(tmp_path: Path) -> None:
    from openhood.cli.desktop.files import list_dir

    (tmp_path / "src").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "A.txt").write_text("a", encoding="utf-8")
    listing = list_dir(tmp_path)
    assert [e.name for e in listing.entries] == ["src", "A.txt", "b.txt"]  # folders first
    assert list_dir(tmp_path / "yok").entries == []  # unreadable: empty, no error


def test_git_log_of_a_real_repository_and_of_a_plain_folder(tmp_path: Path) -> None:
    import subprocess

    from openhood.cli.desktop.files import read_log

    assert read_log(tmp_path) is None  # no repository
    repo = tmp_path / "depo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-b", "main")
    assert read_log(repo) == []  # a repository with no commit yet
    git("config", "user.email", "a@b.c")
    git("config", "user.name", "Deneme")
    (repo / "a.txt").write_text("1", encoding="utf-8")
    git("add", "-A")
    git("commit", "-m", "ilk commit")
    commits = read_log(repo)
    assert commits is not None and len(commits) == 1
    assert commits[0].subject == "ilk commit" and commits[0].author == "Deneme"


def test_what_the_memory_layer_did_is_listed_apart_from_other_layer_notes() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    view.apply(
        HarnessIntervened(
            step=0,
            layer="memory",
            action="inject",
            summary="not haritası · 120 karakter",
            timestamp=now,
        )
    )
    view.apply(
        HarnessIntervened(
            step=1, layer="memory", action="recall", summary="app.py → 2 not", timestamp=now
        )
    )
    view.apply(
        HarnessIntervened(
            step=0, layer="checkpoint", action="save", summary="görüntü", timestamp=now
        )
    )
    assert view.memory == [
        copy.desktop_memory_line("inject", "not haritası · 120 karakter"),
        copy.desktop_memory_line("recall", "app.py → 2 not"),
    ]
    assert view.messages == []  # memory and checkpoint do not change the flow: the side list only
    assert [(i.step, i.layer) for i in view.interventions] == [
        (0, "memory"),
        (1, "memory"),
        (0, "checkpoint"),
    ]
    view.reset()
    assert view.memory == [] and view.interventions == []


def test_only_layers_that_change_the_flow_leave_a_note_in_the_conversation() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    for step, layer in enumerate(("loop_guard", "context_prune", "compaction", "output_limit")):
        view.apply(
            HarnessIntervened(
                step=step, layer=layer, action="warn", summary="bir cümle", timestamp=now
            )
        )
    assert [m.kind for m in view.messages] == ["note", "note"]  # loop guard and the summary cut
    assert [i.layer for i in view.interventions] == [
        "loop_guard",
        "context_prune",
        "compaction",
        "output_limit",
    ]


def test_a_failed_summary_is_a_plain_note_not_a_cut() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    for action in ("start", "skip"):
        view.apply(
            HarnessIntervened(
                step=1, layer="compaction", action=action, summary="özet", timestamp=now
            )
        )
    assert [m.layer for m in view.messages] == ["compaction", ""]


def test_a_summary_fills_in_the_compaction_row_that_opened_it() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    view.apply(
        HarnessIntervened(
            step=2, layer="compaction", action="start", summary="~90k token", timestamp=now
        )
    )
    assert view.interventions[0].compacted is None  # the summary is not written yet
    view.apply(
        ContextCompacted(
            step=2,
            trigger="auto",
            tokens_before=90_000,
            tokens_after=12_000,
            summary="özet",
            duration_seconds=3.0,
            cost_usd=0.02,
            provider="chatgpt",
            model="luna",
            timestamp=now,
        )
    )
    facts = view.interventions[0].compacted
    assert facts is not None
    assert (facts.tokens_before, facts.tokens_after, facts.model) == (
        90_000,
        12_000,
        "chatgpt · luna",
    )
    assert view.models == {
        "chatgpt · luna": 1
    }  # the summary writer counts as a model that answered


def test_a_manual_summary_does_not_fill_in_an_older_failed_row() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    view.apply(
        HarnessIntervened(step=3, layer="compaction", action="skip", summary="x", timestamp=now)
    )
    view.apply(
        ContextCompacted(
            step=0, trigger="manual", tokens_before=9, tokens_after=3, summary="özet", timestamp=now
        )
    )
    assert view.interventions[0].compacted is None
    assert [i.n for i in view.interventions] == [1]


def test_the_review_texts_count_files_commands_and_steps() -> None:
    assert copy.desktop_review_decided(5, 3) == "5 dosyadan 3 tanesi kalıyor"
    assert copy.desktop_review_decided(5, 0) == "5 dosya karar bekliyor"
    assert copy.desktop_review_decided(5, 5) == "5 dosyanın hepsi kalıyor"
    assert "Kalsın dediklerine" in copy.desktop_reject_rest_text(2, 1)
    assert "Kalsın dediklerine" not in copy.desktop_reject_rest_text(2, 0)
    assert copy.desktop_review_commands(3, 1) == "3 komut çalıştı, 1 tanesi hata koduyla bitti"
    assert copy.desktop_harness_share(26, 9) == "Son görevin 26 adımından 9 tanesinde araya girdi."


def test_models_and_checkpoints_are_counted_from_the_events() -> None:
    view = SessionView()
    now = datetime.now(UTC)
    for model in ("luna", "luna", "terra"):
        view.apply(ModelReplied(step=1, text="x", provider="chatgpt", model=model, timestamp=now))
    view.apply(
        ModelReplied(step=2, text="x", timestamp=now)
    )  # an old record: no model, not counted
    view.apply(
        HarnessIntervened(step=0, layer="checkpoint", action="start", summary="k", timestamp=now)
    )
    assert view.models == {"chatgpt · luna": 2, "chatgpt · terra": 1}
    assert view.checkpoints == 1
    view.reset()
    assert view.models == {} and view.checkpoints == 0


def test_an_unnamed_reply_counts_for_the_main_model_of_its_task() -> None:
    """Without routing the core leaves the model out of each reply: the task's start names it."""
    view = SessionView()
    now = datetime.now(UTC)
    for model, replies in (("glm", 3), ("luna", 1)):  # the model was changed between two tasks
        view.apply(TaskStarted(task="x", provider="go", model=model, timestamp=now))
        for step in range(replies):
            view.apply(ModelReplied(step=step, text="x", timestamp=now))
    assert view.models == {"go · glm": 3, "go · luna": 1}


def test_the_strip_has_a_notch_per_step_of_the_last_task_only() -> None:
    view = SessionView()
    now = datetime.now(UTC)

    def stepped_in(step: int, layer: str) -> HarnessIntervened:
        return HarnessIntervened(step=step, layer=layer, action="warn", summary="x", timestamp=now)

    view.apply(TaskStarted(task="a", timestamp=now))
    view.apply(stepped_in(0, "checkpoint"))  # not in the harness list, so not on the strip
    view.apply(stepped_in(0, "agents_md"))
    for step in (1, 2):
        view.apply(ModelStarted(step=step, timestamp=now))
    view.apply(stepped_in(3, "compaction"))  # comes before the model call of its step
    view.apply(ModelStarted(step=3, timestamp=now))
    view.apply(ModelReplied(step=3, text="bitti", timestamp=now))
    assert [(s.n, s.marks) for s in view.strip] == [(0, [2]), (1, []), (2, []), (3, [3])]
    assert [(m.kind, m.step, m.n) for m in view.messages] == [("note", 3, 3), ("agent", 3, 0)]

    view.apply(TaskStarted(task="b", timestamp=now))
    view.apply(ModelStarted(step=1, timestamp=now))
    assert [s.n for s in view.strip] == [0, 1]
    assert {m.task for m in view.messages} == {1} and view.task == 2  # old rows: another task


def test_a_step_of_the_strip_is_named_in_words() -> None:
    assert copy.desktop_step_label(0, []) == "Görevin başı"
    text = copy.desktop_step_label(5, ["Döngü koruması", "Döngü koruması"])
    assert text == "Adım 5, harness 2 kez araya girdi: Döngü koruması"
    assert (
        copy.desktop_step_label(2, [], 9.84, 26_100)
        == "Adım 2 · model 9,8 sn · bağlam 26 bin token"
    )


def test_a_step_keeps_what_the_open_strip_draws() -> None:
    view = SessionView()
    view.apply(TaskStarted(task="a", provider="openai", model="ana", timestamp=NOW))
    view.apply(ModelStarted(step=1, timestamp=NOW))
    usage = TokenUsage(input_tokens=900, output_tokens=100)
    reply = ModelReplied(
        step=1, text="", usage=usage, duration_seconds=2.5, cost_usd=0.25, timestamp=NOW
    )
    view.apply(reply)
    job = TokenUsage(input_tokens=5, output_tokens=5)
    side = {"provider": "x", "model": "ucuz", "side": True}
    view.apply(reply.model_copy(update={**side, "usage": job, "duration_seconds": 9.0}))
    ran = call("bash", command="false")
    view.apply(ToolStarted(call=ran, category="exec", timestamp=NOW))
    assert not view.strip[1].tools[0].bad
    result = ToolResult(tool_call_id=ran.id, content="exit code: 1")
    details = {"exit_code": 1}
    view.apply(ToolFinished(call=ran, result=result, details=details, timestamp=NOW))
    step = view.strip[1]
    assert (step.seconds, step.context) == (2.5, 1000)  # a side job is not the step's own call
    assert [(t.verb, t.status, t.bad) for t in step.tools] == [("exec", "done", True)]
    assert view.model_costs == {"openai · ana": 0.25, "x · ucuz": 0.25}


def test_the_window_marks_only_the_layers_that_are_open() -> None:
    both = Anatomy(name="x", context_prune=True, compaction=True)
    marks = context_marks(both, 200_000)
    assert [(m["layer"], m["percent"]) for m in marks] == [
        ("context_prune", 30),
        ("compaction", 85),
    ]
    assert context_marks(Anatomy(name="x", context_prune=False, compaction=False), 200_000) == []
    assert context_marks(both, None) == []
    assert [m["layer"] for m in context_marks(both, 32_000)] == ["compaction"]  # past the window


def test_the_context_gauge_is_short_and_never_says_zero_for_a_little() -> None:
    assert copy.desktop_context_short(47_200, 200_000) == "47 / 200 bin"
    assert copy.desktop_context_short(4_341, 1_000_000) == "4,3 / 1.000 bin"
    assert copy.desktop_context_short(4_000, None) == "4 bin"
    assert "%1'den az" in copy.desktop_ring_text(0.4) and "%47" in copy.desktop_ring_text(47.2)


def test_a_tool_call_is_a_conversation_row_that_closes_with_its_outcome() -> None:
    call = ToolCall(id="c1", name="read_file", arguments=json.dumps({"path": "a.py"}))
    view = SessionView()
    view.apply(TaskStarted(task="oku", timestamp=datetime.now(UTC)))
    view.apply(ToolStarted(call=call, category="read", summary="a.py", timestamp=datetime.now(UTC)))
    row = view.messages[-1]
    assert row.kind == "tool" and row.tool is not None
    assert (row.tool.verb, row.tool.target, row.tool.status) == ("read", "a.py", "running")
    view.apply(
        ToolFinished(
            call=call,
            result=ToolResult(tool_call_id="c1", content="x = 1"),
            outcome="1 satır",
            duration_seconds=0.4,
            details={"added": 3, "removed": 1},
            timestamp=datetime.now(UTC),
        )
    )
    assert row.tool.status == "done" and row.tool.outcome == "1 satır"
    assert (row.tool.added, row.tool.removed) == (3, 1)
    ask = ToolCall(id="c2", name="ask_user", arguments="{}")
    view.apply(ToolStarted(call=ask, category="plan", timestamp=datetime.now(UTC)))
    assert len([m for m in view.messages if m.kind == "tool"]) == 1  # a question is a card


def test_inside_names_the_sections_the_code_names_in_english() -> None:
    from openhood.cli.desktop.inside import section_rows

    rows = section_rows(
        [
            ("base", "system.md", "prompts/system.md", 400),
            ("env", "environment", "runtime", 40),
            ("language", "user's language", "default", 8),
            ("layer", "narrow_scope", "prompts/narrow_scope.md", 40),
            ("project", "AGENTS.md", "AGENTS.md · 84 karakter", 84),
        ]
    )
    assert [r.name for r in rows] == [
        "Ana talimat",
        "Ortam bilgisi",
        "Yanıt dili",
        copy.label_of(copy.LAYER_TITLES, "narrow_scope"),
        "AGENTS.md",  # a file keeps its own name
    ]
    assert rows[1].source == copy.SECTION_SOURCES["runtime"]
    assert rows[0].source == "prompts/system.md"


def test_the_flow_lists_each_step_with_what_the_events_carry_and_no_more() -> None:
    view = SessionView()
    view.apply(TaskStarted(task="t", timestamp=NOW))
    view.apply(
        HarnessIntervened(
            step=0, layer="loop_guard", action="warn", summary="aynı çağrı", timestamp=NOW
        )
    )
    read = call("read_file", path="a.py")
    view.apply(ToolStarted(call=read, category="read", summary="a.py · satır 1–40", timestamp=NOW))
    assert [(f.kind, f.key, f.status) for f in view.flow] == [
        ("note", "", "running"),
        ("step", "read", "running"),
    ]
    view.apply(
        ToolFinished(
            call=read,
            result=ToolResult(tool_call_id=read.id, content="x"),
            duration_seconds=1.24,
            outcome="40 satır",
            timestamp=NOW,
        )
    )
    step = view.flow[1]
    assert (step.detail, step.outcome, step.seconds, step.status) == (
        "a.py · satır 1–40",
        "40 satır",
        1.24,
        "done",
    )

    ask = call("ask_user", question="hangisi")
    view.apply(ToolStarted(call=ask, category="plan", timestamp=NOW))
    assert view.flow[-1].key == "ask"  # a plan-category tool, but it is a question
    view.apply(started("bash", "exec", command="pytest"))
    view.apply(TaskFinished(reason="error", steps=1, error="boom", timestamp=NOW))
    assert [f.status for f in view.flow[2:]] == ["failed", "failed"]  # nothing is left running
    view.apply(TaskStarted(task="u", timestamp=NOW))
    assert view.flow == []  # the flow is the current task's


def test_the_flow_keeps_only_the_latest_steps() -> None:
    from openhood.cli.desktop.viewmodel import MAX_FLOW

    view = SessionView()
    view.apply(TaskStarted(task="t", timestamp=NOW))
    for i in range(MAX_FLOW + 20):
        view.apply(started("read_file", "read", path=f"f{i}.py"))
    assert len(view.flow) == MAX_FLOW
    assert view.flow[-1].detail == f"f{MAX_FLOW + 19}.py"


def test_each_model_call_leaves_its_cost_and_tokens_for_the_step_line() -> None:
    from openhood.cli.desktop.viewmodel import MAX_CALLS
    from openhood.messages import TokenUsage

    view = SessionView()
    view.apply(TaskStarted(task="t", timestamp=NOW))
    view.apply(
        ModelReplied(
            step=1,
            text="a",
            usage=TokenUsage(input_tokens=100, output_tokens=20),
            cost_usd=0.003,
            timestamp=NOW,
        )
    )
    view.apply(ModelReplied(step=1, text="b", timestamp=NOW))  # no usage, no price
    assert [(c.n, c.cost, c.tokens) for c in view.calls] == [(1, 0.003, 120), (2, None, None)]
    for _ in range(MAX_CALLS + 5):
        view.apply(ModelReplied(step=1, text="c", timestamp=NOW))
    assert len(view.calls) == MAX_CALLS
    view.reset()
    assert view.calls == []


def test_memory_drops_a_symlink_that_points_outside_the_memory_folder(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.cli.desktop.memory import Note, load_memory, read_note

    base = memory_project(tmp_path)
    outside = tmp_path / "dis-not.md"
    outside.write_text("# dışarıdaki not\n\nGİZLİ\n", encoding="utf-8")
    link = base / "harici.md"
    symlink(outside, link)

    state = load_memory(tmp_path, layer_on=True)
    rels = {note.rel for note in state.notes}
    assert "harici.md" not in rels
    assert {"facts/araclar.md", "decisions/dil.md", "tasks/OPEN.md"} == rels
    forged = Note(link, "harici.md", "", "dış", "")
    assert read_note(forged) == ""


def test_compare_copy_skips_symlinks_that_leave_the_project(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.cli.desktop.compare import copy_project, project_files

    project = tmp_path / "proje"
    project.mkdir()
    (project / "normal.txt").write_text("normal içerik", encoding="utf-8")
    outside = tmp_path / "gizli.txt"
    outside.write_text("proje dışı gizli", encoding="utf-8")
    symlink(outside, project / "link.txt")

    listed = project_files(project)
    assert [path.name for path, _ in listed] == ["normal.txt"]
    target = tmp_path / "kopya"
    target.mkdir()
    copy_project(project, target)
    assert (target / "normal.txt").read_text(encoding="utf-8") == "normal içerik"
    assert not (target / "link.txt").exists()


def test_compare_copy_rejects_a_file_swapped_for_a_symlink_after_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import copy_project

    project = tmp_path / "proje"
    project.mkdir()
    outside = tmp_path / "gizli.txt"
    outside.write_text("proje dışı gizli", encoding="utf-8")
    swapped = project / "degisen.txt"
    symlink(outside, swapped)
    # The listing saw a regular file; by copy time the entry is a symlink to outside.
    monkeypatch.setattr(compare_module, "project_files", lambda root: [(swapped, 10)])
    target = tmp_path / "kopya"
    target.mkdir()
    copy_project(project, target)
    assert not (target / "degisen.txt").exists()


def test_memory_read_does_not_follow_a_folder_swapped_for_a_symlink(
    tmp_path: Path,
    dir_link: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openhood.cli.desktop.memory import load_memory, read_note

    base = memory_project(tmp_path)
    state = load_memory(tmp_path, layer_on=True)
    note = next(n for n in state.notes if n.rel == "facts/araclar.md")
    outside = tmp_path / "dis-bellek"
    outside.mkdir()
    (outside / "araclar.md").write_text("# dış\n\nDIŞARIDAKİ\n", encoding="utf-8")
    facts, moved = base / "facts", base / "facts-eski"
    original_open, original_os_open = Path.open, os.open
    swapped = {"done": False}

    def swap_once() -> None:
        if not swapped["done"]:
            swapped["done"] = True
            facts.rename(moved)
            dir_link(outside, facts)

    def swap_then_open(handle: Path, *args: object, **kwargs: object):
        if handle.name == "araclar.md":
            swap_once()
        return original_open(handle, *args, **kwargs)  # type: ignore[arg-type]

    def swapping_os_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        swap_once()
        return original_os_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", swap_then_open)
    monkeypatch.setattr(os, "open", swapping_os_open)
    assert read_note(note) == ""


def test_compare_copy_refuses_a_folder_swapped_for_a_symlink_after_listing(
    tmp_path: Path,
    dir_link: Callable[[Path, Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import copy_project

    project = tmp_path / "proje"
    (project / "alt").mkdir(parents=True)
    source = project / "alt" / "degisen.txt"
    source.write_text("proje içi", encoding="utf-8")
    outside = tmp_path / "dis"
    outside.mkdir()
    (outside / "degisen.txt").write_text("proje dışı gizli", encoding="utf-8")
    monkeypatch.setattr(compare_module, "project_files", lambda root: [(source, 8)])
    shutil.rmtree(project / "alt")
    dir_link(outside, project / "alt")
    target = tmp_path / "kopya"
    target.mkdir()
    copy_project(project, target)
    assert not (target / "alt" / "degisen.txt").exists()


def test_compare_copy_does_not_block_on_a_fifo_swapped_after_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import copy_project

    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are POSIX only")
    project = tmp_path / "proje"
    project.mkdir()
    swapped = project / "boru.txt"
    swapped.write_text("x", encoding="utf-8")
    monkeypatch.setattr(compare_module, "project_files", lambda root: [(swapped, 1)])
    target = tmp_path / "kopya"
    target.mkdir()
    swapped.unlink()
    os.mkfifo(swapped)
    thread = threading.Thread(target=copy_project, args=(project, target), daemon=True)
    thread.start()
    thread.join(2)
    alive = thread.is_alive()
    if alive:
        # Pair with the path-based open so the old reader does not stay stuck inside the process.
        def unblock() -> None:
            try:
                writer = os.open(swapped, os.O_WRONLY)
            except OSError:
                return
            os.close(writer)

        helper = threading.Thread(target=unblock, daemon=True)
        helper.start()
        helper.join(1)
        thread.join(1)
    assert not alive
    assert not (target / "boru.txt").exists()


@pytest.mark.anyio
async def test_one_arm_failing_stops_the_other_arm_and_cleans_the_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli.desktop import tab as tab_module
    from openhood.cli.desktop.compare import Comparison

    project = tmp_path / "proje"
    project.mkdir()
    (project / "a.txt").write_text("x", encoding="utf-8")
    base = chat_session(project, [AssistantMessage(text="ok")])
    real_run_task = tab_module.run_task

    async def slow_b(session: ChatSession, view: SessionView, text: str, prompts: object) -> None:
        if session.root.name == "b":
            await asyncio.sleep(60)
            return
        await real_run_task(session, view, text, prompts)  # type: ignore[arg-type]

    async def collect(comparison: Comparison, arm: object) -> None:
        if arm.key == "a":  # type: ignore[attr-defined]
            raise RuntimeError("a kolu patladı")

    closed: list[Path] = []
    real_aclose = tab_module.Tab.aclose

    async def tracking_aclose(tab: Tab) -> None:
        closed.append(tab.session.root)
        await real_aclose(tab)

    monkeypatch.setattr(tab_module, "run_task", slow_b)
    monkeypatch.setattr(Comparison, "_collect", collect)
    monkeypatch.setattr(tab_module.Tab, "aclose", tracking_aclose)
    comparison = Comparison(
        base,
        lambda root: chat_session(root, [AssistantMessage(text="ok")]),
        "görev",
        frozenset(),
        "",
        lambda: None,
    )
    work = comparison._work  # pyright: ignore[reportPrivateUsage]
    comparison.start()
    try:
        if comparison._runner is not None:  # pyright: ignore[reportPrivateUsage]
            await asyncio.wait_for(comparison._runner, timeout=5)  # pyright: ignore[reportPrivateUsage]
        assert [arm.state for arm in comparison.arms] == ["error", "error"]
        assert all(arm.tab is None or not arm.tab.running for arm in comparison.arms)
        assert all(arm.problem for arm in comparison.arms)
        assert {path for path in closed} == {arm.root for arm in comparison.arms}
        assert not work.exists()
    finally:
        await comparison.close()


@pytest.mark.anyio
async def test_failed_preparation_cleans_copies_and_marks_arms_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import CompareRefused, Comparison

    project = tmp_path / "proje"
    project.mkdir()
    (project / "a.txt").write_text("x", encoding="utf-8")
    base = chat_session(project, [AssistantMessage(text="ok")])
    built: list[Path] = []

    def make_session(root: Path) -> ChatSession:
        built.append(root)
        return chat_session(root, [AssistantMessage(text="ok")])

    def refuse(source: Path, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "parca.txt").write_text("yarım", encoding="utf-8")
        raise CompareRefused("kopyalanamadı")

    monkeypatch.setattr(compare_module, "copy_project", refuse)
    comparison = Comparison(base, make_session, "görev", frozenset(), "", lambda: None)
    work = comparison._work  # pyright: ignore[reportPrivateUsage]
    comparison.start()
    if comparison._runner is not None:  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait_for(comparison._runner, timeout=5)  # pyright: ignore[reportPrivateUsage]

    assert [arm.state for arm in comparison.arms] == ["error", "error"]
    assert all(arm.problem == "kopyalanamadı" for arm in comparison.arms)
    assert not work.exists()
    assert built == []
    await comparison.close()


@pytest.mark.anyio
async def test_stopping_then_failing_preparation_cleans_copies_and_stays_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import CompareRefused, Comparison

    project = tmp_path / "proje"
    project.mkdir()
    (project / "a.txt").write_text("x", encoding="utf-8")
    base = chat_session(project, [AssistantMessage(text="ok")])
    built: list[Path] = []

    def make_session(root: Path) -> ChatSession:
        built.append(root)
        return chat_session(root, [AssistantMessage(text="ok")])

    started, release = threading.Event(), threading.Event()

    def fail_after_stop(source: Path, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "parca.txt").write_text("yarım", encoding="utf-8")
        started.set()
        release.wait(5)
        raise CompareRefused("iptal edildi")

    monkeypatch.setattr(compare_module, "copy_project", fail_after_stop)
    comparison = Comparison(base, make_session, "görev", frozenset(), "", lambda: None)
    work = comparison._work  # pyright: ignore[reportPrivateUsage]
    comparison.start()
    await asyncio.to_thread(started.wait, 5)
    assert started.is_set()
    comparison.stop()
    release.set()
    if comparison._runner is not None:  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait_for(comparison._runner, timeout=5)  # pyright: ignore[reportPrivateUsage]

    assert [arm.state for arm in comparison.arms] == ["stopped", "stopped"]
    assert all(arm.by_user for arm in comparison.arms)
    assert not work.exists()
    assert built == []
    await comparison.close()


@pytest.mark.anyio
async def test_stopping_a_comparison_during_preparation_starts_no_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from openhood.cli.desktop import compare as compare_module
    from openhood.cli.desktop.compare import Comparison

    project = tmp_path / "proje"
    project.mkdir()
    (project / "a.txt").write_text("x", encoding="utf-8")
    base = chat_session(project, [AssistantMessage(text="ok")])
    built: list[Path] = []

    def make_session(root: Path) -> ChatSession:
        built.append(root)
        return chat_session(root, [AssistantMessage(text="ok")])

    started, release = threading.Event(), threading.Event()

    def slow_copy(source: Path, target: Path) -> None:
        started.set()
        release.wait(5)
        target.mkdir(parents=True, exist_ok=True)
        (target / "a.txt").write_text("x", encoding="utf-8")

    monkeypatch.setattr(compare_module, "copy_project", slow_copy)
    comparison = Comparison(base, make_session, "görev", frozenset(), "", lambda: None)
    comparison.start()
    await asyncio.to_thread(started.wait, 5)
    assert started.is_set()
    comparison.stop()
    release.set()
    if comparison._runner is not None:  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait_for(comparison._runner, timeout=5)  # pyright: ignore[reportPrivateUsage]

    assert [arm.state for arm in comparison.arms] == ["stopped", "stopped"]
    assert built == []
    assert all(arm.session is None and arm.tab is None for arm in comparison.arms)
    await comparison.close()


def test_compare_copy_does_not_walk_into_a_folder_link(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    from openhood.cli.desktop.compare import project_files

    project, outside = tmp_path / "proje", tmp_path / "disarida"
    project.mkdir()
    outside.mkdir()
    (project / "normal.txt").write_text("x", encoding="utf-8")
    (outside / "gizli.txt").write_text("gizli", encoding="utf-8")
    dir_link(outside, project / "bag")

    assert [path.name for path, _ in project_files(project)] == ["normal.txt"]
