"""Masaüstü uygulaması: görünüm modeli (olaylardan ekran durumu), görev döngüsü ve pencere.

Görünüm modeli ve döngü Qt'siz sınanır; pencere testi PySide6 kuruluysa ekransız (offscreen) koşar.
"""

import asyncio
import importlib.util
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.qss import stylesheet
from openhood.cli.desktop.runner import PermissionChoice, run_task
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.viewmodel import PermissionAsk, QuestionAsk, SessionView
from openhood.cli.themes import PALETTES
from openhood.core.anatomy import get_preset
from openhood.core.events import (
    ModelReasoningDelta,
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
HAS_QT = importlib.util.find_spec("PySide6") is not None and importlib.util.find_spec("qasync")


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


# ------------------------------------------------------------------ view model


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


def test_question_message_lists_its_options() -> None:
    view = SessionView()
    view.apply(
        QuestionAsked(step=1, call_id="q", question="Hangisi?", options=("a", "b"), timestamp=NOW)
    )
    assert view.messages[-1].text == "Hangisi?\n1. a\n2. b"
    assert view.question is not None


def test_changes_are_announced_to_the_window() -> None:
    seen: list[int] = []
    view = SessionView(changed=lambda: seen.append(1))
    view.add_user("merhaba")
    view.apply(ModelStarted(step=1, timestamp=NOW))
    assert len(seen) == 2


# ------------------------------------------------------------------ run loop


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
    assert [m.kind for m in view.messages if m.kind != "note"] == ["user", "agent"]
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


# ------------------------------------------------------------------ theme


def test_stylesheet_uses_only_palette_colors_and_the_violet_theme_is_registered() -> None:
    palette = PALETTES["violet"]
    css = stylesheet(palette)
    for color in (palette.background, palette.surface, palette.card, palette.button_fill):
        assert color in css
    assert palette.card != palette.surface


# ------------------------------------------------------------------ tabs (isolation)


async def settle(
    check: Callable[[], bool], seconds: float = 5.0, pump: Callable[[], object] | None = None
) -> None:
    """Waits for a condition the event loop produces; never a fixed sleep. `pump` runs Qt's own
    events (its timers), which a plain asyncio loop does not."""
    for _ in range(int(seconds / 0.01)):
        if pump is not None:
            pump()
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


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


# ------------------------------------------------------------------ window (needs PySide6)


@pytest.mark.skipif(not HAS_QT, reason="PySide6 ve qasync kurulu değil (--extra desktop)")
@pytest.mark.anyio
async def test_window_runs_two_sessions_in_two_tabs(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import HOME, WORKSPACE, MainWindow

    app = QApplication.instance() or QApplication([])
    scripts = iter([[AssistantMessage(text="merhaba dünya")], write_script("n.txt")])

    def new_session() -> ChatSession:
        return chat_session(tmp_path, next(scripts))

    window = MainWindow(new_session(), new_session)
    window.show()
    assert window.stack.currentIndex() == HOME and not window.tabs

    window.start_task("selam")  # the first session becomes the first tab
    assert window.stack.currentIndex() == WORKSPACE and len(window.tabs) == 1
    await settle(lambda: not window.running)
    window.pages[0].refresh()
    assert {"selam", "merhaba dünya"} <= set(window.pages[0].message_texts())

    window.show_home()
    window.start_task("not yaz")  # the first tab is used, so this one opens a second tab
    assert len(window.tabs) == 2 and window.bar.currentIndex() == 1
    await settle(lambda: window.tabs[1].state == "waiting")
    waiting = lambda: window.bar.tabText(1).startswith(g.ASK)  # noqa: E731
    await settle(waiting, pump=app.processEvents)  # a waiting tab says so
    window.tabs[1].choose_permission("allow")
    await settle(lambda: not window.running)

    window.open_session(window.tabs[0].log_path)  # already open: its tab comes forward
    assert len(window.tabs) == 2 and window.bar.currentIndex() == 0
    window.close_tab(1)
    assert len(window.tabs) == 1 and (tmp_path / "n.txt").exists()
    window.close_tab(0)
    assert not window.tabs and window.stack.currentIndex() == HOME
    await window.aclose()
    window.close()
    del app


def overwrite_script(path: str, content: str) -> list[AssistantMessage]:
    """An existing file has to be read before it may be overwritten."""
    return [
        AssistantMessage(tool_calls=(call("read_file", path=path),)),
        AssistantMessage(tool_calls=(call("write_file", path=path, content=content),)),
        AssistantMessage(text="bitti"),
    ]


@pytest.mark.anyio
async def test_review_lists_what_the_task_changed_and_accept_hides_it(tmp_path: Path) -> None:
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
    assert tab.review.items == []
    await tab.refresh_review()
    assert tab.review.items == []  # still decided after reading again
    (tmp_path / "eski.txt").write_bytes(b"uc\n")  # changed again: it needs a new look
    await tab.refresh_review()
    assert [c.path for c in tab.review.items] == ["eski.txt"]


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


@pytest.mark.anyio
async def test_review_page_shows_the_diff_and_the_window_counts_changes(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import REVIEW, MainWindow

    app = QApplication.instance() or QApplication([])
    (tmp_path / "eski.txt").write_bytes(b"bir\nortak\n")
    window = MainWindow(
        chat_session(tmp_path, overwrite_script("eski.txt", "iki\nortak\n")),
        lambda: None,  # type: ignore[arg-type,return-value]
    )
    window.show()
    window.show_review()
    await settle(lambda: not window.review_page.empty.isHidden())  # nothing to review yet

    window.start_task("değiştir")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_review()
    await settle(lambda: window.review_page.files.count() == 1)
    assert window.stack.currentIndex() == REVIEW
    assert window.review_page.current_path() == "eski.txt"
    text = window.review_page.diff.toPlainText()
    assert "- bir" in text and "+ iki" in text and "ortak" in text
    assert "(1)" in window._nav.buttons()[REVIEW].text()  # pyright: ignore[reportPrivateUsage]

    window.accept_change("eski.txt")
    assert window.review_page.files.count() == 0
    assert [d.verdict for d in window.tabs[0].review.history] == ["accepted"]
    assert not window.review_page.empty.isHidden()  # the empty state again, with its actions
    await window.aclose()
    window.close()
    del app


def log_line(**record: object) -> str:
    return json.dumps(record, ensure_ascii=False) + "\n"


def test_task_history_reads_outcome_cost_and_cut_off_tasks(tmp_path: Path) -> None:
    from openhood.cli.desktop.tasks import scan_tasks, totals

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
    count = totals(found)
    assert (count.total, count.done, count.stopped, count.problems) == (3, 1, 1, 1)
    assert scan_tasks(tmp_path / "yok") == []


@pytest.mark.anyio
async def test_tasks_page_lists_open_sessions_and_the_history(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import TASKS, MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, write_script("n.txt")), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.show_tasks()
    await settle(lambda: window.tasks_page.history_none.isVisible())
    assert window.stack.currentIndex() == TASKS
    assert window.tasks_page.live_none.isVisible()  # no tab yet

    window.start_task("not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.show_tasks()
    waiting = window.tasks_page.live.item(0).text() if window.tasks_page.live.count() else ""
    assert waiting.startswith(g.ASK) and copy.DESKTOP_TAB_STATE["waiting"] in waiting
    assert window.tasks_page.history.count() == 0  # the running task is not history yet

    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_tasks()
    await settle(lambda: window.tasks_page.history.count() == 1)
    text = window.tasks_page.history.item(0).text()
    assert text.startswith(g.OK) and "not yaz" in text and copy.DONE in text
    assert "1 görev" in window.tasks_page.summary.text()

    window.show_home()
    window.tasks_page._focus(window.tasks_page.live.item(0))  # pyright: ignore[reportPrivateUsage]
    assert window.stack.currentIndex() != TASKS and window.bar.currentIndex() == 0
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_settings_data_comes_from_the_session_and_shows_no_key(tmp_path: Path) -> None:
    from openhood.cli.desktop import settings as settings_data

    session = chat_session(tmp_path, [AssistantMessage(text="x")])
    data = await settings_data.load(session)
    assert "luna" in data.model
    assert "`" not in data.model
    assert data.layers is not None and any(row.name == "loop_guard" for row in data.layers.rows)
    names = {c.name for c in data.connections}
    assert {"chatgpt", "anthropic"} <= names
    secrets = " ".join(f"{c.name} {c.label}" for c in data.connections)
    assert "sk-" not in secrets

    # a layer change goes through the session's own rules and is reported in words
    before = session.anatomy_layers()
    flipped = (
        frozenset(before) - {"loop_guard"}
        if "loop_guard" in before
        else (frozenset(before) | {"loop_guard"})
    )
    text = settings_data.set_layers(session, flipped)
    assert text and ("loop_guard" in session.anatomy_layers()) != ("loop_guard" in before)
    assert settings_data.set_layers(session, flipped) == copy.DESKTOP_SETTINGS_NO_CHANGE


@pytest.mark.anyio
async def test_settings_page_applies_layers_and_is_locked_while_a_task_runs(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import SETTINGS, MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, write_script("n.txt")), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.show_settings()
    page = window.settings_page
    await settle(lambda: "loop_guard" in page._boxes)  # pyright: ignore[reportPrivateUsage]
    assert window.stack.currentIndex() == SETTINGS
    box = page._boxes["loop_guard"]  # pyright: ignore[reportPrivateUsage]
    was = box.isChecked()
    box.setChecked(not was)
    page.layers_apply.click()
    await settle(lambda: page.layers_status.text() != "")
    assert ("loop_guard" in window.tabs_or_spare_layers()) != was

    window.start_task("not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.show_settings()
    await settle(lambda: page.message.text() == copy.DESKTOP_SETTINGS_BUSY)
    assert not page.layers_apply.isEnabled()
    window.tabs[0].choose_permission("deny")
    await settle(lambda: not window.running)
    await window.aclose()
    window.close()
    del app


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


@pytest.mark.anyio
async def test_terminal_page_shows_commands_and_jobs_read_only(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import sys

    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import TERMINAL, MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, bash_script("echo selam"), "bash"), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.show_terminal()
    page = window.terminal_page
    assert window.stack.currentIndex() == TERMINAL and page.empty.isVisible()

    window.start_task("çalıştır")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_terminal()
    assert page.items.count() == 2  # one header, one command
    assert "echo selam" in page.title.text() and "selam" in page.output.toPlainText()

    table = window.tabs[0].session.tools.jobs
    assert table is not None
    code = "import time;print('sunucu',flush=True);time.sleep(30)"
    table.start("dev", [sys.executable, "-c", code], tmp_path, dict(os.environ))
    try:
        await settle(lambda: "sunucu" in window.tabs[0].session.tools.jobs.all()[0].peek().text)  # type: ignore[union-attr]
        window.show_terminal()
        page.items.setCurrentRow(page.items.count() - 1)  # the job row
        assert page.current_key() == "job:j1" and "sunucu" in page.output.toPlainText()
        assert page.stop.isVisibleTo(page)  # a running job can be stopped
    finally:
        table.stop_all()
    await window.aclose()
    window.close()
    del app


def test_the_desktop_keeps_its_own_look_whatever_theme_the_terminal_saved() -> None:
    from openhood.cli.desktop.window import DESKTOP_THEME

    assert DESKTOP_THEME == "violet" and DESKTOP_THEME in PALETTES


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


@pytest.mark.anyio
async def test_memory_page_lists_searches_and_shows_a_note(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MEMORY, MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, [AssistantMessage(text="x")]), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.show_memory()
    page = window.memory_page
    await settle(lambda: page.empty.text() == copy.DESKTOP_MEMORY_NONE)  # no memory yet
    assert window.stack.currentIndex() == MEMORY

    memory_project(tmp_path)
    window.show_memory()
    await settle(lambda: page.items.count() > 0)
    assert page.items.count() == 6  # three notes and three folder headers
    assert page.current_rel() == "decisions/dil.md"  # the first note
    page.search.setText("atomik")
    assert page.current_rel() == "facts/araclar.md"
    assert "Dosya aracı" in page.text.toPlainText()
    assert page.text.openLinks() is False
    page.search.setText("yokböyle")
    assert page.count.text() == copy.DESKTOP_MEMORY_NO_MATCH
    assert page.status.text().startswith(copy.DESKTOP_MEMORY_LAYER_OFF.split(".")[0])
    await window.aclose()
    window.close()
    del app


def test_desktop_theme_is_its_own_setting_and_falls_back_to_violet(tmp_path: Path) -> None:
    from openhood.cli.desktop import settings as settings_data
    from openhood.core.config import Settings, load_settings, save_settings

    path = tmp_path / "settings.json"
    assert settings_data.saved_theme(path) == settings_data.DEFAULT_THEME
    # the terminal chat's theme is a different setting: the desktop never inherits it
    save_settings(Settings(theme="paper"), path)
    assert settings_data.saved_theme(path) == settings_data.DEFAULT_THEME

    assert settings_data.save_theme("paper", path)
    assert settings_data.saved_theme(path) == "paper"
    saved = load_settings(path)
    assert saved.desktop_theme == "paper" and saved.theme == "paper"  # the other fields stay

    assert not settings_data.save_theme("yok-boyle-tema", path)
    assert settings_data.saved_theme(path) == "paper"
    save_settings(saved.model_copy(update={"desktop_theme": "silinmis"}), path)
    assert settings_data.saved_theme(path) == settings_data.DEFAULT_THEME

    options = settings_data.theme_options("paper")
    assert [o.value for o in options if o.current] == ["paper"]
    assert {"violet", "light", "dark"} <= {o.value for o in options}


@pytest.mark.anyio
async def test_picking_a_theme_restyles_the_window_at_once_and_remembers_it(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.qss import stylesheet
    from openhood.cli.desktop.window import MainWindow
    from openhood.cli.themes import palette_for
    from openhood.core.config import load_settings

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    path = tmp_path / "settings.json"
    window = MainWindow(
        chat_session(tmp_path, [AssistantMessage(text="x")]),  # type: ignore[arg-type]
        lambda: None,  # type: ignore[arg-type,return-value]
        settings_path=path,
    )
    window.show()
    window.show_settings()
    page = window.settings_page
    combo = page.theme[0]
    await settle(lambda: combo.count() > 1)
    assert combo.currentData() == "violet"

    light = palette_for("light")
    combo.setCurrentIndex(combo.findData("light"))
    page.theme[1].click()
    await settle(lambda: app.styleSheet() == stylesheet(light))
    assert load_settings(path).desktop_theme == "light"
    assert window.review_page.diff._wash["add"].name() == light.tinted("success")  # pyright: ignore[reportPrivateUsage]

    await window.aclose()
    window.close()
    app.setStyleSheet("")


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

    from openhood.cli.desktop.overview import project_overview, read_git

    plain = tmp_path / "plain"
    plain.mkdir()
    assert read_git(plain) is None  # no git information, not an invented one
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "a.txt").write_text("x", encoding="utf-8")
    info = read_git(repo)
    assert info is not None and info.branch == "main" and info.changed == ("a.txt",)
    from datetime import datetime

    now = datetime.now()
    overview = project_overview(repo, [now, now.replace(year=2020)])
    assert (overview.sessions, overview.last_work) == (2, now)
    assert project_overview(plain, []).last_work is None


@pytest.mark.anyio
async def test_home_shows_real_counts_and_an_empty_state_with_a_way_to_start(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from datetime import datetime

    from PySide6.QtWidgets import QApplication, QListWidget

    from openhood.cli.desktop.tasks import TaskRecord
    from openhood.cli.desktop.widgets import EmptyState
    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    opened: list[Path] = []
    window = MainWindow(chat_session(tmp_path, write_script("n.txt")), lambda: None)  # type: ignore[arg-type,return-value]
    home = window.home
    home._on_open = opened.append  # pyright: ignore[reportPrivateUsage]
    window.show()
    assert home.findChildren(EmptyState)  # no task yet: what to do, not a blank area
    assert [home.stat_open.value.text(), home.stat_done.value.text()] == ["0", "0"]
    assert home.badge.text() == copy.DESKTOP_READY

    home.show_live(2, 2, 1)
    assert home.stat_open.value.text() == "2"
    assert home.badge.text() == copy.desktop_busy(2, 1) and home.badge.property("tone") == "warn"
    home.show_live(1, 1, 0)
    assert home.badge.property("tone") == "active"

    done = TaskRecord(tmp_path / "a.jsonl", "bir iş", "done", 3, 2.0, None, datetime.now())
    bad = TaskRecord(tmp_path / "b.jsonl", "bozuk iş", "error", 1, 1.0, None, datetime.now())
    home.show_activity([done, bad])
    assert (home.stat_done.value.text(), home.stat_problems.value.text()) == ("1", "1")
    assert not home.findChildren(EmptyState)
    rows = home.findChildren(QListWidget)[-1]
    assert rows.count() == 2
    rows.itemClicked.emit(rows.item(0))
    assert opened == [tmp_path / "a.jsonl"]

    label, prompt = copy.DESKTOP_SUGGESTIONS[1]
    chip = next(b for b in home.findChildren(type(home.model)) if b.text() == label)
    chip.click()
    assert home.composer.toPlainText() == prompt  # filled for the user to read, not started
    assert window.tabs == []
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_sidebar_groups_collapses_and_marks_the_state_of_open_sessions(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import (
        HOME,
        NAV_GROUPS,
        REVIEW,
        SIDEBAR_NARROW,
        SIDEBAR_WIDE,
        MainWindow,
    )

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, write_script("n.txt")), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    pages = [page for _, entries in NAV_GROUPS for page, _, _ in entries]
    assert pages == sorted(pages) == list(range(len(pages)))  # the order the stack uses
    buttons = window._nav.buttons()  # pyright: ignore[reportPrivateUsage]
    assert buttons[HOME].text() == copy.DESKTOP_NAV_HOME

    window.toggle_sidebar()
    assert window._sidebar_frame.width() == SIDEBAR_NARROW  # pyright: ignore[reportPrivateUsage]
    assert buttons[HOME].text() != copy.DESKTOP_NAV_HOME and buttons[REVIEW].toolTip()
    assert not window.side_sessions.isVisible()
    window.toggle_sidebar()
    assert window._sidebar_frame.width() == SIDEBAR_WIDE  # pyright: ignore[reportPrivateUsage]
    assert buttons[HOME].text() == copy.DESKTOP_NAV_HOME

    window.start_task("not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    rows = window.side_sessions

    def texts() -> list[str]:
        return [rows.item(i).text() for i in range(rows.count())]

    # the tab's view reaches the window through Qt's own timer, so Qt's events are pumped
    pump = app.processEvents
    await settle(lambda: any(t.startswith("?") and "not yaz" in t for t in texts()), pump=pump)
    assert copy.DESKTOP_SIDE_GROUPS["waiting"] in texts()  # grouped by what it needs from you
    await settle(lambda: window.home.badge.text() == copy.desktop_busy(1, 1), pump=pump)
    window.tabs[0].choose_permission("deny")
    await settle(lambda: not window.running)
    await settle(lambda: window.home.badge.text() == copy.DESKTOP_READY, pump=pump)
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_workspace_panel_closes_and_shows_state_and_git(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.overview import GitInfo
    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    said = AssistantMessage(text="x", usage=TokenUsage(input_tokens=1200, output_tokens=30))
    window = MainWindow(chat_session(tmp_path, [said]), lambda: None)  # type: ignore[arg-type,return-value]
    window.resize(1400, 800)
    window.show()
    window.start_task("selam")
    await settle(lambda: not window.running)
    page = window.pages[0]
    assert not page.usage_chip.isHidden() and "1.230 token" in page.usage_chip.text()
    assert page.panel.isVisible()
    page.toggle_panel()
    assert not page.panel.isVisible() and page.panel_toggle.text() == copy.DESKTOP_PANEL_SHOW
    page.toggle_panel()
    assert page.panel.isVisible()
    window.resize(900, 700)  # narrow: hidden whatever the user chose, and no toggle
    await settle(lambda: not page.panel.isVisible())
    assert not page.panel_toggle.isVisible()

    page.show_git(GitInfo("main", ("a.py", "b.py")))
    texts = [lab.text() for lab in page.git_card.findChildren(type(page.status))]
    assert any("main" in t and "2" in t for t in texts) and "a.py" in texts
    page.show_git(None)
    assert any(
        lab.text() == copy.DESKTOP_NO_GIT for lab in page.git_card.findChildren(type(page.status))
    )
    state = [lab.text() for lab in page.state_card.findChildren(type(page.status))]
    assert copy.label_of(copy.DESKTOP_TAB_STATE, "idle") in state and "selam" in state
    await window.aclose()
    window.close()
    del app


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


@pytest.mark.anyio
async def test_opening_another_project_keeps_its_sessions_apart(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.projects import load_projects
    from openhood.cli.desktop.window import HOME, MainWindow

    app = QApplication.instance() or QApplication([])
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    file = tmp_path / "projects.json"
    window = MainWindow(
        chat_session(one, write_script("n.txt")),  # type: ignore[arg-type]
        lambda: chat_session(one, write_script("n.txt")),
        make_session_in=lambda root: chat_session(root, write_script("n.txt")),
        projects_file=file,
    )
    window.show()
    assert [p.path for p in window.projects] == [one]
    assert not window.open_project(tmp_path / "yok")  # no such folder: nothing changes
    assert window.open_project(two)
    assert window.stack.currentIndex() == HOME
    assert window.home.sub.text() == copy.desktop_home_sub("two")
    assert [p.path.name for p in load_projects(file)] == ["two", "one"]
    assert window.home.stat_projects.value.text() == "2"

    window.start_task("iki icin not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    assert window.tabs[0].session.root == two.resolve()  # the task went to the opened project
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    assert (two / "n.txt").exists() and not (one / "n.txt").exists()

    assert window.open_project(one)  # back to the first one: a new tab there, not the old one
    window.start_task("bir icin not yaz")
    await settle(lambda: window.tabs[1].state == "waiting")
    assert [t.session.root.name for t in window.tabs] == ["two", "one"]
    assert window.tabs[0].session is not window.tabs[1].session
    window.tabs[1].choose_permission("deny")
    await settle(lambda: not window.running)
    assert not (one / "n.txt").exists()  # one denied write did not reach the other's folder
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_projects_page_lists_opens_and_removes_only_unused_projects(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton

    from openhood.cli.desktop.window import PROJECTS, MainWindow

    app = QApplication.instance() or QApplication([])
    one, two, gone = tmp_path / "one", tmp_path / "two", tmp_path / "gone"
    for folder in (one, two, gone):
        folder.mkdir()
    window = MainWindow(
        chat_session(one, [AssistantMessage(text="x")]),  # type: ignore[arg-type]
        lambda: chat_session(one, [AssistantMessage(text="x")]),
        make_session_in=lambda root: chat_session(root, [AssistantMessage(text="x")]),
    )
    window.show()
    window.open_project(gone)
    window.open_project(two)
    gone.rmdir()  # a folder that was deleted since: listed, flagged, cannot be opened
    window.show_projects()
    page = window.projects_page
    await settle(lambda: len(page.cards) == 3)

    def buttons(card: object) -> dict[str, QPushButton]:
        return {b.text(): b for b in card.findChildren(QPushButton)}  # type: ignore[attr-defined]

    from PySide6.QtWidgets import QLabel

    texts = {lab.text() for card in page.cards for lab in card.findChildren(QLabel)}
    assert {
        "one",
        "two",
        "gone",
        copy.DESKTOP_PROJECT_ACTIVE,
        copy.DESKTOP_PROJECT_MISSING,
    } <= texts
    assert window.stack.currentIndex() == PROJECTS
    cards = {c: buttons(c) for c in page.cards}
    removable = [b[copy.DESKTOP_PROJECT_REMOVE] for b in cards.values()]
    assert [r.isEnabled() for r in removable].count(False) == 1  # the active project stays
    openers = [b for b in cards.values() if copy.DESKTOP_PROJECT_OPEN in b]
    assert len(openers) == 1  # the active one has no Open, the deleted one cannot be opened

    window.remove_project(two)  # the active project: refused
    assert any(p.path == two.resolve() for p in window.projects)
    window.remove_project(gone)
    assert not any(p.path == gone for p in window.projects)
    assert gone.parent.exists()  # only the list changed
    await window.aclose()
    window.close()
    del app


def test_tasks_are_grouped_and_searched_by_their_outcome_and_words(tmp_path: Path) -> None:
    from openhood.cli.desktop.tasks import TaskRecord, filter_tasks, kind_of

    def task(text: str, reason: str | None) -> TaskRecord:
        return TaskRecord(tmp_path / f"{text}.jsonl", text, reason, 1, 1.0, None, datetime.now())

    tasks = [
        task("login testi yaz", "done"),
        task("login hatasını düzelt", "error"),
        task("belge çevir", "cancelled"),
        task("yarım iş", None),
        task("adım sınırı", "max_steps"),
    ]
    assert [kind_of(t) for t in tasks] == ["done", "problem", "stopped", "problem", "problem"]
    assert len(filter_tasks(tasks)) == 5
    assert [t.text for t in filter_tasks(tasks, "done")] == ["login testi yaz"]
    assert len(filter_tasks(tasks, "problem")) == 3
    assert [t.text for t in filter_tasks(tasks, "stopped")] == ["belge çevir"]
    assert len(filter_tasks(tasks, "all", "LOGIN")) == 2  # case does not matter
    assert [t.text for t in filter_tasks(tasks, "problem", "login")] == ["login hatasını düzelt"]
    assert filter_tasks(tasks, "all", "yok böyle") == []


@pytest.mark.anyio
async def test_tasks_page_filter_chips_count_and_narrow_the_list(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.tasks import TaskRecord
    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, [AssistantMessage(text="x")]), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    page = window.tasks_page
    done = TaskRecord(tmp_path / "a.jsonl", "bir iş", "done", 3, 2.0, None, datetime.now())
    bad = TaskRecord(tmp_path / "b.jsonl", "bozuk iş", "error", 1, 1.0, None, datetime.now())
    page.show_history([done, bad])
    assert page.history.count() == 2
    assert page.filters["done"].text() == copy.desktop_filter_label("done", 1)
    page.filters["problem"].click()
    assert page.history.count() == 1 and "bozuk iş" in page.history.item(0).text()
    page.search.setText("yokböyle")
    assert page.history.count() == 0 and page.history_none.text() == copy.DESKTOP_TASKS_NO_MATCH
    page.search.setText("")
    page.show_history([])  # nothing at all: the plain empty text, not "no match"
    assert page.history_none.text() == copy.DESKTOP_TASKS_NONE
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_review_remembers_decisions_and_shows_the_repo_state(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.overview import GitInfo
    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    (tmp_path / "a.txt").write_text("bir\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("bir\n", encoding="utf-8")
    window = MainWindow(
        chat_session(tmp_path, overwrite_script("a.txt", "iki\n")),
        lambda: None,  # type: ignore[arg-type,return-value]
    )
    window.show()
    window.show_review()
    page = window.review_page
    page.show_repo(GitInfo("main", ("a.txt", "b.txt")))
    assert "main" in page.repo.text() and page.repo.isVisibleTo(page)
    page.show_repo(None)
    assert not page.repo.isVisibleTo(page)  # no repository: no line
    assert not page.history.isVisibleTo(page)  # nothing decided yet

    window.start_task("değiştir")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_review()
    await settle(lambda: page.files.count() == 1)
    assert "+1" in page.count.text()  # the totals line
    window.accept_change("a.txt")
    assert page.history.isVisibleTo(page) and page.history.count() == 1
    assert copy.DESKTOP_REVIEW_DECISIONS["accepted"] in page.history.item(0).text()
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_terminal_switches_between_sessions_and_memory_and_settings_group_their_cards(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    memory_project(tmp_path)
    window = MainWindow(
        chat_session(tmp_path, bash_script("echo birinci"), "bash"),
        lambda: chat_session(tmp_path, bash_script("echo ikinci"), "bash"),
    )
    window.show()
    window.start_task("ilk")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.start_task("ikinci")
    await settle(lambda: window.tabs[1].state == "waiting")
    window.tabs[1].choose_permission("allow")
    await settle(lambda: not window.running)

    window.show_terminal()
    page = window.terminal_page
    assert page.session_row.count() > 0 and "ikinci" in page.output.toPlainText()  # the front tab
    page._on_pick(0)  # pyright: ignore[reportPrivateUsage]
    assert "birinci" in page.output.toPlainText()  # another session's terminal
    assert window._terminal_target() is window.tabs[0]  # pyright: ignore[reportPrivateUsage]

    window.show_memory()
    await settle(lambda: page_count(window.memory_page) > 0)
    memory = window.memory_page
    assert set(memory.folders.chips) == {"*", "decisions", "facts", "tasks"}
    memory.folders.pick("facts")
    assert [memory.items.item(i).text() for i in range(memory.items.count())][1:] == [
        n.title
        for n in memory._state.notes  # pyright: ignore[reportPrivateUsage]
        if n.folder == "facts"
    ]
    memory.folders.pick("*")
    assert memory.items.count() == 6

    settings = window.settings_page
    assert settings.categories.value == "model" and settings.model[2].isVisibleTo(settings)
    assert not settings.layers_card.isVisibleTo(settings)
    settings.categories.pick("layers")
    assert settings.layers_card.isVisibleTo(settings) and not settings.model[2].isVisibleTo(
        settings
    )
    await window.aclose()
    window.close()
    del app


def page_count(page: object) -> int:
    return page.items.count()  # type: ignore[attr-defined]


def test_a_rebuilt_card_leaves_none_of_its_old_widgets_behind() -> None:
    """`deleteLater` alone keeps a removed label painted over the new one until the next event
    loop turn, which showed as clipped, doubled text in the side panel."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLabel

    from openhood.cli.desktop.pages import _reset  # pyright: ignore[reportPrivateUsage]
    from openhood.cli.desktop.widgets import Card, make_label

    app = QApplication.instance() or QApplication([])
    card = Card()
    _reset(card, "Durum")
    card.box.addWidget(make_label("eski görev metni"))
    _reset(card, "Durum")
    card.box.addWidget(make_label("yeni görev metni"))
    texts = [label.text() for label in card.findChildren(QLabel)]
    assert texts == ["Durum", "yeni görev metni"]  # no old label until the next event loop turn
    del app


@pytest.mark.skipif(not HAS_QT, reason="PySide6 ve qasync kurulu değil (--extra desktop)")
@pytest.mark.anyio
async def test_review_is_busy_while_another_tab_of_the_folder_runs(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    scripts = iter([write_script("a.txt"), write_script("b.txt")])

    def new_session() -> ChatSession:
        return chat_session(tmp_path, next(scripts))

    window = MainWindow(new_session(), new_session)
    window.show()
    window.start_task("bir")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_home()
    window.start_task("iki")  # a second tab on the same folder, left waiting (running)
    await settle(lambda: window.tabs[1].state == "waiting")
    window._focus_tab(0)  # pyright: ignore[reportPrivateUsage]
    window.show_review()
    await settle(lambda: window.review_page.message.text() == copy.DESKTOP_REVIEW_RUNNING)
    assert window.review_page.files.count() == 0
    assert window._folder_busy(window.tabs[0])  # pyright: ignore[reportPrivateUsage]

    window.tabs[1].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_review()
    await settle(lambda: window.review_page.files.count() >= 1)
    await window.aclose()
    window.close()
    del app


def test_repeated_lines_take_the_counts_only_path() -> None:
    from openhood.cli.desktop.review import analyse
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
        tab.send("başla")
        assert not tab.running
    finally:
        Tab._reverting.remove(tmp_path)  # pyright: ignore[reportPrivateUsage]
    tab.send("başla")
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
async def test_terminal_page_runs_what_the_user_types_and_locks_while_a_task_runs(
    tmp_path: Path,
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(chat_session(tmp_path, write_script("n.txt")), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.start_task("not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.show_terminal()
    page = window.terminal_page
    assert not page.line.isEnabled() and page.hint.text() == copy.DESKTOP_TERMINAL_BUSY_TASK

    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    window.show_terminal()
    assert page.line.isEnabled() and not page.hint.isVisibleTo(page)
    history = len(window.tabs[0].session.agent.history)
    log_size = window.tabs[0].log_path.stat().st_size

    page.line.setText("echo selam-kullanici")
    page.line.returnPressed.emit()
    await settle(lambda: any(c.exit_code == 0 for c in window.tabs[0].user_commands))
    await settle(lambda: "selam-kullanici" in page.output.toPlainText(), pump=app.processEvents)
    assert page.line.text() == "" and page.current_key() == "usr:u1"
    assert len(window.tabs[0].session.agent.history) == history  # the model never saw it
    assert window.tabs[0].log_path.stat().st_size == log_size  # nor did the session log
    await window.aclose()
    window.close()
    del app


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
    assert [g_.key for g_ in groups] == ["waiting", "running", "idle", "recent"]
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


@pytest.mark.anyio
async def test_sidebar_search_filters_and_pinning_is_remembered(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    pins = tmp_path / "pins.json"
    window = MainWindow(
        chat_session(tmp_path, write_script("n.txt")),
        lambda: None,  # type: ignore[arg-type,return-value]
        pins_file=pins,
    )
    window.show()
    window.start_task("not yaz")
    await settle(lambda: window.tabs[0].state == "waiting")
    rows = window.side_sessions
    await settle(
        lambda: any("not yaz" in rows.item(i).text() for i in range(rows.count())),
        pump=app.processEvents,
    )
    window.side_search.setText("yokböyle")
    assert rows.count() == 1 and rows.item(0).text() == copy.DESKTOP_SIDE_NO_MATCH
    window.side_search.setText("")
    key = str(window.tabs[0].log_path)
    window.toggle_pin(key)
    assert copy.DESKTOP_SIDE_GROUPS["pinned"] in [rows.item(i).text() for i in range(rows.count())]
    assert key in pins.read_text(encoding="utf-8").replace("\\\\", "\\")
    window.tabs[0].choose_permission("deny")
    await settle(lambda: not window.running)
    await window.aclose()
    window.close()
    del app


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


@pytest.mark.anyio
async def test_files_and_customization_pages_show_the_project(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import CUSTOM, FILES, MainWindow

    app = QApplication.instance() or QApplication([])
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("print('merhaba')\n", encoding="utf-8")
    (tmp_path / "ikili.bin").write_bytes(b"\0\1\2")
    (tmp_path / "AGENTS.md").write_text("Kural", encoding="utf-8")
    window = MainWindow(chat_session(tmp_path, [AssistantMessage(text="x")]), lambda: None)  # type: ignore[arg-type,return-value]
    window.show()
    window.show_files()
    page = window.files_page
    assert window.stack.currentIndex() == FILES and page.tree.topLevelItemCount() == 3
    folder = page.tree.topLevelItem(0)
    assert folder is not None and folder.childCount() == 1  # the placeholder
    folder.setExpanded(True)  # the folder is read when it opens
    child = folder.child(0)
    assert child is not None and child.text(0) == "a.py"
    page.tree.setCurrentItem(child)
    assert "merhaba" in page.preview.toPlainText()
    binary = page.tree.topLevelItem(2)  # src, AGENTS.md, ikili.bin
    assert binary is not None and binary.text(0) == "ikili.bin"
    page.tree.setCurrentItem(binary)
    assert page.preview.toPlainText() == copy.DESKTOP_TREE_BINARY
    await settle(lambda: page.log_note.text() == copy.DESKTOP_TREE_NO_GIT)  # not a repository
    page.tabs.pick("log")
    assert page.pages.currentIndex() == 1

    window.show_custom()
    custom = window.custom_page
    assert window.stack.currentIndex() == CUSTOM
    await settle(lambda: len(custom.instructions_card.findChildren(type(page.name))) > 1)
    texts = [lab.text() for lab in custom.instructions_card.findChildren(type(page.name))]
    assert any(copy.DESKTOP_CUSTOM_INSTRUCTION_KINDS["project"] == t for t in texts)
    await window.aclose()
    window.close()
    del app


@pytest.mark.anyio
async def test_changes_open_beside_the_chat_and_replace_the_side_panel(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.window import MainWindow

    app = QApplication.instance() or QApplication([])
    (tmp_path / "eski.txt").write_bytes(b"bir\nortak\n")
    window = MainWindow(
        chat_session(tmp_path, overwrite_script("eski.txt", "iki\nortak\n")),
        lambda: None,  # type: ignore[arg-type,return-value]
    )
    window.resize(1500, 800)
    window.show()
    window.start_task("değiştir")
    await settle(lambda: window.tabs[0].state == "waiting")
    window.tabs[0].choose_permission("allow")
    await settle(lambda: not window.running)
    page = window.pages[0]
    assert page.diff_pane is not None and page.diff_pane.isHidden() and page.panel.isVisible()
    page.toggle_diff()  # opens the pane and reads the changes
    await settle(lambda: page.diff_pane.files.count() == 1)  # type: ignore[union-attr]
    assert page.diff_pane.isVisibleTo(page) and not page.panel.isVisible()
    assert "- bir" in page.diff_pane.diff.toPlainText()  # type: ignore[union-attr]
    assert page.diff_toggle.text() == copy.desktop_diff_toggle(True, 1)
    window.reject_change("eski.txt")  # the buttons of the pane act on this tab's review
    await settle(lambda: window.tabs[0].review.items == [])
    assert (tmp_path / "eski.txt").read_bytes() == b"bir\nortak\n"
    page.toggle_diff()
    assert page.diff_pane.isHidden() and page.panel.isVisible()
    window.resize(900, 700)  # narrow: no room for it
    await settle(lambda: not page.diff_toggle.isVisible())
    await window.aclose()
    window.close()
    del app


def test_a_wrapping_label_is_always_tall_enough_for_its_text_at_its_width() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from openhood.cli.desktop.widgets import make_label

    app = QApplication.instance() or QApplication([])
    label = make_label("uzun bir görev metni " * 12)
    label.show()
    for width in (400, 230, 150, 320):  # narrower and wider again: it follows both ways
        label.resize(width, 20)
        app.processEvents()
        assert label.height() >= label.heightForWidth(label.width()) > 0
    label.close()
    del app
