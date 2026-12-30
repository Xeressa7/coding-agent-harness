"""`-p --output-format json|stream-json` and `--session`: machine-readable single turns."""

import asyncio
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.headless import result_object
from openhood.core.events import (
    ContextCompacted,
    Event,
    ModelReplied,
    SubagentPart,
    ToolFinished,
)
from openhood.core.session_log import read_session
from openhood.llm.responses import ResponsesError
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall, ToolResult, UserMessage
from openhood.tools import subagent_harnesses


def install_model(monkeypatch: pytest.MonkeyPatch, model: object) -> None:
    def factory(*args: object) -> object:
        return model

    monkeypatch.setattr(cli, "make_llm", factory)


class FailingModel:
    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        raise ResponsesError("MODEL_FAILED")


def run(*args: str):
    return CliRunner().invoke(cli.app, list(args))


def test_json_prints_exactly_one_result_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path":"a.txt"}')
    install_model(
        monkeypatch,
        ScriptedLLM(
            [AssistantMessage(text="ara", tool_calls=(call,)), AssistantMessage(text="42")]
        ),
    )

    result = run("-p", "kaç?", "--output-format", "json")

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)  # whole stdout is one object
    assert data["type"] == "result" and data["subtype"] == "success"
    assert data["is_error"] is False and data["result"] == "42"
    assert data["num_turns"] == 2 and data["total_cost_usd"] is None
    assert data["permission_denials"] == []
    assert set(data["usage"]) == {
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "reasoning_tokens",
    }
    assert Path(data["log_path"]).stem == data["session_id"]
    assert data["duration_ms"] >= 0


def test_stream_json_lines_end_with_the_result_without_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="merhaba")]))

    result = run("-p", "selam", "--output-format", "stream-json")

    assert result.exit_code == 0, result.output
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert lines[-1]["type"] == "result" and lines[-1]["result"] == "merhaba"
    kinds = [line["kind"] for line in lines[:-1]]
    assert "context_assembled" not in kinds
    assert kinds[0] == "task_started" and kinds[-1] == "task_finished"


def test_json_step_limit_subtype(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path":"a.txt"}')
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(tool_calls=(call,))] * 3))

    result = run("-p", "oku", "--output-format", "json", "--max-steps", "1")

    assert result.exit_code == 3, result.output  # step limit has its own exit code
    data = json.loads(result.stdout)
    assert data["subtype"] == "step_limit" and data["is_error"] is True
    assert data["stop_reason"] == "step_limit"


def test_json_records_permission_denials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    call = ToolCall(id="w", name="write_file", arguments='{"path":"b.txt","content":"x"}')
    install_model(
        monkeypatch,
        ScriptedLLM([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="ok")]),
    )

    result = run("-p", "yaz", "--output-format", "json")

    data = json.loads(result.stdout)
    assert data["permission_denials"] == ["write_file"]
    assert data["permission_denied"] is True and data["is_error"] is True
    assert data["stop_reason"] == "completed" and result.exit_code == 4
    assert not (tmp_path / "b.txt").exists()


def test_text_mode_exits_four_when_a_permission_was_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    call = ToolCall(id="w", name="write_file", arguments='{"path":"b.txt","content":"x"}')
    install_model(
        monkeypatch,
        ScriptedLLM([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="yazamadım")]),
    )

    result = run("-p", "yaz")

    assert result.exit_code == 4 and "yazamadım" in result.stdout
    assert "--allow write_file" in result.stderr


class Raises:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        raise self.exc


@pytest.mark.parametrize("fmt", ["json", "stream-json"])
def test_an_unexpected_exception_still_prints_one_result_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, Raises(ZeroDivisionError("bozuk")))

    result = run("-p", "x", "--output-format", fmt)

    assert result.exit_code == 1
    data = json.loads(result.stdout.splitlines()[-1])
    assert data["is_error"] and data["stop_reason"] == "error" and "bozuk" in data["error"]


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_ctrl_c_exits_130_and_json_still_has_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, Raises(KeyboardInterrupt()))

    result = run("-p", "x", "--output-format", fmt)

    assert result.exit_code == 130
    if fmt == "json":
        data = json.loads(result.stdout)
        assert data["stop_reason"] == "cancelled" and data["subtype"] == "cancelled"
        assert data["error"] is None and data["is_error"] is True


def test_a_slash_command_is_refused_in_print_mode_but_a_path_is_a_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="tamam")]))

    refused = run("-p", "/compact")
    assert refused.exit_code == 2 and "/compact" in refused.output
    assert "-p kipinde" in refused.output

    task = run("-p", "/etc/hosts dosyasını oku")
    assert task.exit_code == 0 and "tamam" in task.stdout


def test_json_error_still_prints_result_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, FailingModel())

    result = run("-p", "soru", "--output-format", "json")

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["subtype"] == "error" and data["is_error"] is True
    assert "MODEL_FAILED" in data["error"]


def test_session_continues_the_given_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="Adın Ada.")]))
    first = json.loads(run("-p", "Benim adım Ada.", "--output-format", "json").stdout)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="başka")]))
    run("-p", "araya giren oturum", "--output-format", "json")  # newer session exists

    model = ScriptedLLM([AssistantMessage(text="Ada")])
    install_model(monkeypatch, model)
    second = json.loads(
        run("-p", "Adım ne?", "--session", first["session_id"], "--output-format", "json").stdout
    )

    users = [m.text for m in model.received[0] if isinstance(m, UserMessage)]
    assert users == ["Benim adım Ada.", "Adım ne?"]
    assert second["session_id"] == first["session_id"]


def test_unknown_session_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="x")]))

    result = run("-p", "x", "--session", "yok-boyle-bir-sey")

    assert result.exit_code == 1
    assert "yok-boyle-bir-sey" in result.stderr


def test_option_combinations_are_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    install_model(monkeypatch, ScriptedLLM([AssistantMessage(text="x")]))

    assert run("-p", "x", "--session", "a", "--continue").exit_code == 2
    assert run("--output-format", "json").exit_code == 2
    assert run("--session", "a").exit_code == 2
    assert run("-p", "x", "--output-format", "xml").exit_code == 2


def outside_write_model() -> ScriptedLLM:
    call = ToolCall(id="w", name="write_file", arguments='{"path":"../dışarı.txt","content":"x"}')
    return ScriptedLLM([AssistantMessage(tool_calls=(call,)), AssistantMessage(text="ok")])


def test_bypass_writes_outside_the_project_and_records_no_denials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "proje"
    project.mkdir()
    monkeypatch.chdir(project)
    install_model(monkeypatch, outside_write_model())

    result = run("-p", "yaz", "--output-format", "json", "--dangerously-skip-permissions")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["permission_denials"] == []
    assert (tmp_path / "dışarı.txt").read_text(encoding="utf-8") == "x"


def test_default_mode_still_refuses_the_same_outside_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "proje"
    project.mkdir()
    monkeypatch.chdir(project)
    install_model(monkeypatch, outside_write_model())

    result = run("-p", "yaz", "--output-format", "json", "--permission-mode", "default")

    assert result.exit_code == 0, result.output
    assert not (tmp_path / "dışarı.txt").exists()


def test_permission_mode_flag_precedence_validation_and_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    saved = cli.Settings(permission_mode="bypassPermissions")
    monkeypatch.setattr(cli, "load_settings", lambda: saved)

    assert cli.resolve_config(None, None, None).permission_mode == "bypassPermissions"
    assert cli.resolve_config(None, None, None, "default").permission_mode == "default"
    assert cli.permission_flag(None, True) == "bypassPermissions"
    with pytest.raises(typer.BadParameter):
        cli.resolve_config(None, None, None, "yolo")
    with pytest.raises(typer.BadParameter):
        cli.permission_flag("default", True)

    bad = run("-p", "x", "--permission-mode", "yolo")
    assert bad.exit_code == 2 and "bypassPermissions" in bad.output


def test_a_run_cut_before_its_finish_event_says_so() -> None:
    result = result_object([], session_id=None, log_path=None, duration_ms=0)
    assert result["is_error"] and result["error"] == copy.HEADLESS_CUT
    assert result["subtype"] == "error" and result["num_turns"] == 0


def test_an_allowed_tool_finished_is_not_a_permission_denial() -> None:
    from openhood.core.events import PermissionRequested, TaskFinished, ToolFinished
    from openhood.messages import ToolResult

    call_ = ToolCall(id="c1", name="write_file", arguments='{"path":"a.txt","content":"x"}')
    events = [
        PermissionRequested(call=call_, summary="a.txt"),
        ToolFinished(
            call=call_,
            result=ToolResult(tool_call_id="c1", content="yazıldı", is_error=False),
            outcome="yazıldı",
        ),
        TaskFinished(reason="done", steps=1),
    ]
    result = result_object(events, session_id=None, log_path=None, duration_ms=1)
    assert result["permission_denied"] is False
    assert result["permission_denials"] == []
    assert result["is_error"] is False


@pytest.mark.parametrize(
    "content,outcome",
    [
        ("Permission denied; the tool was not run.", "izin verilmedi"),
        ("Permission denied; the tool was not run.", ""),
        ("başka bir metin", "izin verilmedi"),
    ],
)
def test_a_refused_tool_finished_is_a_permission_denial(content: str, outcome: str) -> None:
    from openhood.core.events import TaskFinished, ToolFinished
    from openhood.messages import ToolResult

    call_ = ToolCall(id="c1", name="write_file", arguments='{"path":"a.txt","content":"x"}')
    events = [
        ToolFinished(
            call=call_,
            result=ToolResult(tool_call_id="c1", content=content, is_error=True),
            outcome=outcome,
        ),
        TaskFinished(reason="done", steps=1),
    ]
    result = result_object(events, session_id=None, log_path=None, duration_ms=1)
    assert result["permission_denied"] is True
    assert result["permission_denials"] == ["write_file"]
    assert result["is_error"] is True


def part(phase: str, cost: float | None, part_id: str = "p1") -> SubagentPart:
    return SubagentPart(
        step=1,
        part_id=part_id,
        call_id=f"c-{part_id}",
        phase=phase,  # type: ignore[arg-type]
        role="worker",
        title="parça",
        harness="openhood",
        cost_usd=cost,
    )


def total(events: Sequence[Event]) -> float | None:
    result = result_object(events, session_id=None, log_path=None, duration_ms=1)
    return result["total_cost_usd"]


def test_total_cost_adds_the_final_child_cost_and_ignores_progress_snapshots() -> None:
    events = [
        ModelReplied(step=1, text="", cost_usd=0.30),
        part("progress", 0.20),
        part("done", 0.50),
    ]
    assert total(events) == pytest.approx(0.80)


def test_total_cost_counts_failed_and_stopped_parts_once_without_duplicate_finals() -> None:
    events = [
        ModelReplied(step=1, text="", cost_usd=0.10),
        part("progress", 0.90, "p1"),
        part("failed", 0.30, "p1"),
        part("failed", 0.30, "p1"),  # repeated final record
        part("progress", 0.70, "p2"),
        part("stopped", 0.20, "p2"),
        part("stopped", 0.20, "p2"),
    ]
    assert total(events) == pytest.approx(0.60)


def test_total_cost_includes_a_priced_context_compaction() -> None:
    events = [
        ModelReplied(step=1, text="", cost_usd=0.30),
        ContextCompacted(
            step=1,
            trigger="auto",
            tokens_before=1000,
            tokens_after=200,
            summary="özet",
            cost_usd=0.25,
        ),
        part("done", 0.45),
    ]
    assert total(events) == pytest.approx(1.0)


def test_total_cost_sums_known_pieces_and_skips_unknown_ones() -> None:
    assert total([]) is None
    assert (
        total(
            [
                ModelReplied(step=1, text="", cost_usd=None),
                ContextCompacted(
                    step=1,
                    trigger="auto",
                    tokens_before=10,
                    tokens_after=5,
                    summary="özet",
                    cost_usd=None,
                ),
                part("done", None),
            ]
        )
        is None
    )
    assert total([ModelReplied(step=1, text="", cost_usd=0.30), part("done", None)]) == (
        pytest.approx(0.30)
    )
    assert total([ModelReplied(step=1, text="", cost_usd=None), part("done", 0.50)]) == (
        pytest.approx(0.50)
    )
    assert total(
        [
            ModelReplied(step=1, text="", cost_usd=0.30),
            ContextCompacted(
                step=1,
                trigger="auto",
                tokens_before=10,
                tokens_after=5,
                summary="özet",
                cost_usd=None,
            ),
            part("done", None, "p1"),
            part("failed", 0.25, "p2"),
        ]
    ) == pytest.approx(0.55)


def test_total_cost_does_not_count_a_progress_only_child_cost() -> None:
    events = [
        ModelReplied(step=1, text="", cost_usd=0.30),
        part("progress", 0.20),
        part("done", 0.50),
        part("progress", 0.90),
    ]
    assert total(events) == pytest.approx(0.80)


def finished_agent(call_id: str, details: dict[str, object]) -> ToolFinished:
    return ToolFinished(
        call=ToolCall(id=call_id, name="agent", arguments="{}"),
        result=ToolResult(tool_call_id=call_id, content="", is_error=False),
        details=details,
    )


def test_total_cost_includes_live_agent_results_once_without_regular_subagent_details() -> None:
    events = [
        finished_agent(
            "c1",
            {"harness": "openhood-live:live-1", "agent_id": "a1", "total_cost_usd": 0.40},
        ),
        finished_agent(  # agent_output read again: same agent, counted once
            "c2",
            {"harness": "openhood-live:live-1", "agent_id": "a1", "total_cost_usd": 0.40},
        ),
        finished_agent(  # regular sub-agent cost is carried by SubagentPart
            "c3",
            {"harness": "openhood", "agent_id": "a2", "total_cost_usd": 9.0},
        ),
        finished_agent(
            "c4",
            {"harness": "openhood-live:live-2", "total_cost_usd": 0.15},  # foreground has no id
        ),
    ]
    assert total(events) == pytest.approx(0.55)


def test_live_agent_cost_is_not_erased_by_a_later_costless_stop_or_output_read() -> None:
    events = [
        finished_agent(
            "c1",
            {"harness": "openhood-live:live-1", "agent_id": "a1", "total_cost_usd": 0.40},
        ),
        finished_agent(  # agent_stop: harness carries no total_cost_usd
            "c2",
            {"harness": "openhood-live:live-1", "agent_id": "a1"},
        ),
        finished_agent(  # a second costless output read must not erase it either
            "c3",
            {"harness": "openhood-live:live-1", "agent_id": "a1"},
        ),
    ]
    assert total(events) == pytest.approx(0.40)
    assert total(list(reversed(events))) == pytest.approx(0.40)


COST_CHILD = """\
import json, os, time
from pathlib import Path

def say(**fields):
    print(json.dumps(fields), flush=True)

say(kind="task_started", task="wait", provider="openai", model="gpt-6-luna", effort="low")
say(kind="model_started", step=1)
say(kind="model_replied", step=1, text="", cost_usd=0.25,
    usage={"input_tokens": 100, "output_tokens": 10})
Path(os.environ["FAKE_READY"]).write_text("go", encoding="utf-8")
time.sleep(60)
"""


class CostChildModel:
    """Starts a background child that reports cost and stays unfinished until the turn ends."""

    def __init__(self, ready: Path) -> None:
        self.ready = ready
        self.calls = 0

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        self.calls += 1
        if self.calls == 1:
            arguments = json.dumps({"harness": "openhood", "prompt": "wait", "background": True})
            return AssistantMessage(
                tool_calls=(ToolCall(id="c1", name="agent", arguments=arguments),)
            )
        deadline = time.monotonic() + 10
        while not self.ready.exists():
            assert time.monotonic() < deadline, "background child did not report its cost"
            await asyncio.sleep(0.02)
        return AssistantMessage(text="bitti")


def test_print_json_counts_a_background_child_stopped_when_the_turn_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "cost_child.py"
    script.write_text(COST_CHILD, encoding="utf-8")
    ready = tmp_path / "ready"
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", [sys.executable, str(script)])
    monkeypatch.setenv("FAKE_READY", str(ready))
    install_model(monkeypatch, CostChildModel(ready))

    result = run(
        "-p",
        "iş",
        "--output-format",
        "json",
        "--anatomy",
        "files+subagents",
        "--allow",
        "agent",
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["result"] == "bitti"
    assert data["total_cost_usd"] == pytest.approx(0.25)
    events = read_session(Path(data["log_path"]))
    stopped = [e for e in events if isinstance(e, SubagentPart) and e.phase == "stopped"]
    assert stopped and stopped[-1].cost_usd == pytest.approx(0.25)
