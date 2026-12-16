"""Oturum kaydı ve demo komutu: yazılan olay aynen geri okunur, demo uçtan uca çalışır."""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from openhood.cli import copy
from openhood.cli.app import app
from openhood.core.agent import STEP_LIMIT_NOTE
from openhood.core.events import (
    ContextAssembled,
    Event,
    HarnessIntervened,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    Steered,
    TaskFinished,
    TaskStarted,
    ToolFinished,
)
from openhood.core.session_log import SessionLogger, history_from_events, read_session
from openhood.messages import (
    AssistantMessage,
    SystemMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)


def test_events_survive_a_round_trip_through_the_log(tmp_path: Path) -> None:
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    events: list[Event] = [
        TaskStarted(task="görev"),
        ContextAssembled(
            step=1,
            messages=(SystemMessage(text="talimat"), UserMessage(text="görev")),
            tools=(ToolSpec(name="read_file", description="okur", parameters={}),),
        ),
        ModelReplied(step=1, text="okuyorum", tool_calls=(call,)),
        ToolFinished(call=call, result=ToolResult(tool_call_id="c1", content="içerik")),
        TaskFinished(reason="done", steps=2),
    ]
    log = SessionLogger(tmp_path / "kayit" / "oturum.jsonl")

    for event in events:
        log.write(event)

    assert read_session(log.path) == events


def test_demo_runs_end_to_end_and_can_be_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Demo kendi örnek projesini kurar: boş klasörde de aynı cevabı verir.
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(app, ["demo", "--delay", "0"])

    assert result.exit_code == 0, result.output
    assert copy.DONE in result.output
    assert "no such file" in result.output
    assert "requires-python" in result.output and "dosya bulunamadı" not in result.output

    (log_path,) = (tmp_path / "harness-sessions").rglob("*.jsonl")
    replayed = runner.invoke(app, ["replay", str(log_path)])
    assert replayed.exit_code == 0
    assert copy.DONE in replayed.output


def test_replay_shows_unfinished_stream_text_without_duplicating_completed_text(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    partial_log = SessionLogger(tmp_path / "partial.jsonl")
    for event in (
        TaskStarted(task="kesilen görev"),
        ModelStarted(step=1),
        ModelTextDelta(step=1, text="kısmi yanıt"),
        TaskFinished(reason="cancelled", steps=1),
    ):
        partial_log.write(event)

    partial = runner.invoke(app, ["replay", str(partial_log.path)])
    assert partial.exit_code == 0, partial.output
    assert "kısmi yanıt" in partial.output
    assert copy.plain_replay_partial(1) in partial.output

    complete_log = SessionLogger(tmp_path / "complete.jsonl")
    for event in (
        TaskStarted(task="tam görev"),
        ModelStarted(step=1),
        ModelTextDelta(step=1, text="tam yanıt"),
        ModelReplied(step=1, text="tam yanıt"),
        TaskFinished(reason="done", steps=1),
    ):
        complete_log.write(event)

    complete = runner.invoke(app, ["replay", str(complete_log.path)])
    assert complete.exit_code == 0, complete.output
    assert complete.output.count("tam yanıt") == 1
    assert copy.PLAIN_PARTIAL not in complete.output


def growing_contexts() -> list[ContextAssembled]:
    """Konuşma adım adım uzar, sonra baştan bir mesaj değişir (budama gibi), araçlar sabit."""
    tools = (ToolSpec(name="read_file", description="okur", parameters={}),)
    system = SystemMessage(text="talimat")
    history = [UserMessage(text="görev"), UserMessage(text="ek 1"), UserMessage(text="ek 2")]
    pruned = [UserMessage(text="görev (budandı)"), *history[1:], UserMessage(text="ek 3")]
    return [
        ContextAssembled(step=1, messages=(system, *history[:1]), tools=tools),
        ContextAssembled(step=2, messages=(system, *history[:2]), tools=tools),
        ContextAssembled(step=3, messages=(system, *history), tools=tools),
        ContextAssembled(step=4, messages=(system, *pruned), tools=()),
        ContextAssembled(step=5, messages=(system, *pruned), tools=tools),
    ]


def test_context_is_stored_as_difference_and_read_back_exactly(tmp_path: Path) -> None:
    events: list[Event] = [TaskStarted(task="görev"), *growing_contexts()]
    log = SessionLogger(tmp_path / "oturum.jsonl")
    for event in events:
        log.write(event)

    stored = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    contexts = [r for r in stored if r["kind"] == "context_assembled"]
    assert [(len(r["messages"]), r["reused"], r["tools_reused"]) for r in contexts] == [
        (2, 0, False),  # ilk bağlam tam
        (1, 2, True),  # yalnız yeni mesaj
        (1, 3, True),
        (4, 1, False),  # budanan mesajdan sonrası yeniden yazılır; araç yok
        (0, 5, False),  # araçlar boştan geri geldi: tam yazılır
    ]
    assert read_session(log.path) == events


def test_full_context_lines_from_old_logs_still_read(tmp_path: Path) -> None:
    contexts = growing_contexts()
    path = tmp_path / "eski.jsonl"
    old = [c.model_dump_json(exclude={"reused", "tools_reused"}) for c in contexts]
    path.write_text("\n".join(old) + "\n", encoding="utf-8")
    assert read_session(path) == contexts
    # Devam eden oturum aynı dosyaya yeni kaydediciyle ekler: ilk bağlamı tam yazılır.
    log = SessionLogger(path)
    log.write(contexts[-1])
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["reused"] == 0
    assert read_session(path) == [*contexts, contexts[-1]]


def test_context_that_points_to_a_missing_previous_one_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "bozuk.jsonl"
    line = ContextAssembled(step=2, messages=(), reused=3).model_dump_json()
    path.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="önceki bağlam"):
        read_session(path)


def test_steered_message_survives_the_log_and_rebuilds_the_history(tmp_path: Path) -> None:
    (call,) = (ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}'),)
    events: list[Event] = [
        TaskStarted(task="oku"),
        ModelReplied(step=1, text="", tool_calls=(call,)),
        ToolFinished(call=call, result=ToolResult(tool_call_id="c1", content="içerik")),
        Steered(step=2, text="bir de b.txt'ye bak"),
        ModelReplied(step=2, text="baktım"),
        TaskFinished(reason="done", steps=2),
    ]
    log = SessionLogger(tmp_path / "araya.jsonl")
    for event in events:
        log.write(event)

    assert read_session(log.path) == events
    history = history_from_events(events)
    texts: list[tuple[str, str]] = []
    for message in history:
        if isinstance(message, (UserMessage, AssistantMessage)):
            texts.append((type(message).__name__, message.text))
        elif isinstance(message, ToolResult):
            texts.append((type(message).__name__, message.content))
    assert texts == [
        ("UserMessage", "oku"),
        ("AssistantMessage", ""),
        ("ToolResult", "içerik"),
        ("UserMessage", "bir de b.txt'ye bak"),
        ("AssistantMessage", "baktım"),
    ]


def test_step_limit_note_rebuilds_the_final_report_history(tmp_path: Path) -> None:
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    events: list[Event] = [
        TaskStarted(task="uzun iş"),
        ModelReplied(step=1, text="", tool_calls=(call,)),
        ToolFinished(call=call, result=ToolResult(tool_call_id="c1", content="içerik")),
        HarnessIntervened(step=1, layer="step_limit", action="warn", summary=STEP_LIMIT_NOTE),
        ModelReplied(step=1, text="Kapanış raporu"),
        TaskFinished(reason="step_limit", steps=1),
    ]
    log = SessionLogger(tmp_path / "sinir.jsonl")
    for event in events:
        log.write(event)

    assert read_session(log.path) == events
    history = history_from_events(events)
    texts: list[tuple[str, str]] = []
    for message in history:
        if isinstance(message, (UserMessage, AssistantMessage)):
            texts.append((type(message).__name__, message.text))
        elif isinstance(message, ToolResult):
            texts.append((type(message).__name__, message.content))
    assert texts == [
        ("UserMessage", "uzun iş"),
        ("AssistantMessage", ""),
        ("ToolResult", "içerik"),
        ("UserMessage", STEP_LIMIT_NOTE),
        ("AssistantMessage", "Kapanış raporu"),
    ]


def test_resume_restores_provider_data_reasoning_and_pruning_stubs(tmp_path: Path) -> None:
    from openhood.core.pruning import stub
    from openhood.llm.chat_completions import build_request

    source = "https://api.deepseek.com"
    echo = {"source": source, "fields": {"reasoning_content": "önce dosyayı okurum"}}
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    system, task = SystemMessage(text="talimat"), UserMessage(text="görev")
    asked = AssistantMessage(
        tool_calls=(call,), reasoning="önce dosyayı okurum", provider_data=echo
    )
    pruned = ToolResult(tool_call_id="c1", content=stub(9_000))  # modelin gördüğü budanmış hâl
    log = SessionLogger(tmp_path / "kayit.jsonl")
    for event in (
        TaskStarted(task="görev"),
        ContextAssembled(step=1, messages=(system, task)),
        ModelReplied(step=1, text="", tool_calls=(call,), reasoning="önce dosyayı okurum"),
        ToolFinished(call=call, result=ToolResult(tool_call_id="c1", content="tam içerik")),
        ContextAssembled(step=2, messages=(system, task, asked, pruned)),
        ModelReplied(step=2, text="bitti", reasoning="son düşünce"),
        TaskFinished(reason="done", steps=2),
    ):
        log.write(event)

    history = history_from_events(read_session(log.path))

    assert history == [task, asked, pruned, AssistantMessage(text="bitti", reasoning="son düşünce")]
    sent = build_request("m", [system, *history], source=source)["messages"]
    assert sent[2]["reasoning_content"] == "önce dosyayı okurum"  # DeepSeek geri ister
    assert "removed from the context" in sent[3]["content"]  # budama notu tam metne dönmedi


def test_resume_closes_calls_a_cancelled_turn_left_open() -> None:
    call = ToolCall(id="c1", name="bash", arguments="{}")
    asked = AssistantMessage(tool_calls=(call,))
    events: list[Event] = [
        TaskStarted(task="ilk"),
        ContextAssembled(step=1, messages=(SystemMessage(text="t"), UserMessage(text="ilk"))),
        ModelReplied(step=1, text="", tool_calls=(call,)),
        TaskFinished(reason="cancelled", steps=1),
        TaskStarted(task="ikinci"),
        # eski kayıt: iptalden sonraki bağlam sonuçsuz çağrıyı taşıyor
        ContextAssembled(
            step=1,
            messages=(
                SystemMessage(text="t"),
                UserMessage(text="ilk"),
                asked,
                UserMessage(text="ikinci"),
            ),
        ),
    ]

    history = history_from_events(events)

    assert [type(m).__name__ for m in history] == [
        "UserMessage",
        "AssistantMessage",
        "ToolResult",
        "UserMessage",
    ]
    assert isinstance(history[2], ToolResult) and history[2].tool_call_id == "c1"


def test_resume_keeps_the_signed_blocks_of_a_cancelled_tool_turn(tmp_path: Path) -> None:
    call = ToolCall(id="c1", name="bash", arguments="{}")
    blocks: list[dict[str, Any]] = [
        {"type": "thinking", "thinking": "plan", "signature": "sig-1"},
        {"type": "tool_use", "id": "c1", "name": "bash", "input": {}},
    ]
    signed: dict[str, Any] = {"source": "anthropic-messages", "content": blocks}
    log = SessionLogger(tmp_path / "iptal.jsonl")
    events: list[Event] = [
        TaskStarted(task="uzun iş"),
        ContextAssembled(step=1, messages=(SystemMessage(text="t"), UserMessage(text="uzun iş"))),
        ModelReplied(step=1, text="", tool_calls=(call,), provider_data=signed),
        ToolFinished(
            call=call, result=ToolResult(tool_call_id="c1", content="iptal", is_error=True)
        ),
        TaskFinished(reason="cancelled", steps=1),
    ]
    for event in events:
        log.write(event)

    history = history_from_events(read_session(log.path))

    assistant = history[1]
    assert isinstance(assistant, AssistantMessage)
    # The signed thinking blocks must go back on the next request: Anthropic rejects a
    # tool-use turn whose thinking blocks were dropped.
    assert assistant.provider_data == signed


def test_a_torn_last_line_does_not_hide_the_events_before_it(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "yarim.jsonl")
    first = TaskStarted(task="ilk")
    log.write(first)
    # kill -9 mid-write: the last line has no newline and no closing brace.
    log.path.write_text(
        log.path.read_text(encoding="utf-8") + '{"kind": "task_started", "tas', encoding="utf-8"
    )

    assert read_session(log.path) == [first]


def test_a_broken_line_in_the_middle_is_still_an_error(tmp_path: Path) -> None:
    path = tmp_path / "orta.jsonl"
    path.write_text(
        '{"kind": "task_started", "task": "a"}\nbozuk\n{"kind": "task_started", "task": "b"}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        read_session(path)


def test_a_second_logger_cannot_take_a_log_the_first_holds(tmp_path: Path) -> None:
    first, second = SessionLogger(tmp_path / "s.jsonl"), SessionLogger(tmp_path / "s.jsonl")

    assert first.lock() and first.lock()
    assert not second.lock()
    del first
    assert second.lock()


def test_the_lock_creates_the_log_owner_only_and_a_fork_is_cut_at_the_last_newline(
    tmp_path: Path,
) -> None:
    import stat
    import sys

    from openhood.core.session_log import fork_session

    path = tmp_path / "s.jsonl"
    logger = SessionLogger(path)
    assert logger.lock()
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_bytes(b'{"a": 1}\n{"half"')

    forked = fork_session(path)

    assert forked.read_bytes() == b'{"a": 1}\n'
    if sys.platform != "win32":
        assert stat.S_IMODE(forked.stat().st_mode) == 0o600


def test_a_lock_error_other_than_busy_carries_on_unlocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import sys

    if sys.platform == "win32":
        pytest.skip("flock is POSIX")
    import fcntl

    def no_locks(*_: object) -> None:
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(fcntl, "flock", no_locks)

    assert SessionLogger(tmp_path / "s.jsonl").lock()
