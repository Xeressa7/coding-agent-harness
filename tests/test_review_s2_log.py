"""S2 oturum kaydı: rakip kilit, yırtık son satır onarımı ve UTF-8 kesilmesi."""

from pathlib import Path

import pytest

from openhood.core.events import ContextAssembled, TaskStarted
from openhood.core.session_log import (
    SessionLogger,
    fork_session,
    list_sessions,
    read_session,
)
from openhood.messages import UserMessage


def test_write_does_not_append_when_a_rival_holds_the_log(tmp_path: Path) -> None:
    first = SessionLogger(tmp_path / "s.jsonl")
    assert first.lock()
    first.write(TaskStarted(task="ilk"))
    second = SessionLogger(first.path)

    second.write(TaskStarted(task="rakip"))

    events = read_session(first.path)
    assert events == [TaskStarted(task="ilk")]


def test_write_after_a_torn_line_keeps_the_new_event_and_earlier_ones(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "yarim.jsonl")
    first, second = TaskStarted(task="ilk"), TaskStarted(task="ikinci")
    log.write(first)
    with log.path.open("ab") as stream:
        stream.write(b'{"kind": "task_started", "tas')

    log.write(second)

    assert read_session(log.path) == [first, second]


def test_a_torn_multibyte_last_line_does_not_hide_earlier_events(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "utf8.jsonl")
    first = TaskStarted(task="görev")
    log.write(first)
    with log.path.open("ab") as stream:
        stream.write(b'{"kind": "task_started", "task": "T\xc3')

    assert read_session(log.path) == [first]


def test_a_corrupt_multibyte_line_in_the_middle_still_raises(tmp_path: Path) -> None:
    path = tmp_path / "orta.jsonl"
    first = TaskStarted(task="a").model_dump_json().encode("utf-8")
    path.write_bytes(
        first + b"\n" + b'{"kind": "task_started", "task": "\xc3\x28"}\n' + first + b"\n"
    )

    with pytest.raises(ValueError):
        read_session(path)


def test_a_valid_last_line_without_a_newline_is_kept_when_appending(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "ayrilmaz.jsonl")
    first, second = TaskStarted(task="ilk"), TaskStarted(task="ikinci")
    log.path.write_bytes(first.model_dump_json().encode("utf-8"))  # valid, no trailing newline

    log.write(second)

    assert read_session(log.path) == [first, second]
    assert log.path.read_bytes().endswith(b"\n")


def test_release_forgets_the_previous_context_for_the_next_holder(tmp_path: Path) -> None:
    path = tmp_path / "devir.jsonl"
    first, second = SessionLogger(path), SessionLogger(path)
    one = ContextAssembled(step=1, messages=(UserMessage(text="a"),))
    two = ContextAssembled(step=2, messages=(UserMessage(text="b"), UserMessage(text="c")))
    three = ContextAssembled(step=3, messages=(UserMessage(text="a"), UserMessage(text="d")))

    first.write(one)
    first.release()
    second.write(two)
    second.release()
    first.write(three)

    assert read_session(path) == [one, two, three]


def test_fork_keeps_a_valid_final_line_without_a_newline(tmp_path: Path) -> None:
    path = tmp_path / "tek.jsonl"
    event = TaskStarted(task="newline'sız")
    path.write_bytes(event.model_dump_json().encode("utf-8"))

    forked = fork_session(path)

    assert read_session(forked) == [event]
    assert forked.read_bytes().endswith(b"\n")


def test_fork_still_drops_a_torn_final_line_without_a_newline(tmp_path: Path) -> None:
    path = tmp_path / "yarim.jsonl"
    event = TaskStarted(task="tam")
    path.write_bytes(
        event.model_dump_json().encode("utf-8") + b"\n" + b'{"kind": "task_started", "tas'
    )

    forked = fork_session(path)

    assert read_session(forked) == [event]


def test_list_sessions_tolerates_a_torn_multibyte_last_line(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "s.jsonl")
    log.write(TaskStarted(task="görev"))
    with log.path.open("ab") as stream:
        stream.write(b'{"kind": "task_started", "task": "T\xc3')

    (summary,) = list_sessions(tmp_path)

    assert summary.first_task == "görev"


def test_list_sessions_raises_for_corruption_in_the_middle(tmp_path: Path) -> None:
    path = tmp_path / "bozuk.jsonl"
    first = TaskStarted(task="a").model_dump_json().encode("utf-8") + b"\n"
    path.write_bytes(first + b'{"kind": "task_started", "task": "\xc3\x28"}\n' + first)

    with pytest.raises(ValueError):
        list_sessions(tmp_path)
