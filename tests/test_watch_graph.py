"""Diyagram görünümünün JS hesabı (watch_graph.js → build): Model ↔ kategori düğüm/ok sayımı."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

CLI = Path(__file__).resolve().parent.parent / "src" / "openhood" / "cli"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node kurulu değil")


def build(events: list[dict[str, Any]]) -> dict[str, Any]:
    script = (
        "globalThis.window = globalThis;"
        f"require({json.dumps(str(CLI / 'watch_ledger.js'))});"
        f"require({json.dumps(str(CLI / 'watch_graph.js'))});"
        "let data = '';"
        "process.stdin.on('data', (c) => data += c);"
        "process.stdin.on('end', () => {"
        "  const model = window.HarnessLedger.compile(JSON.parse(data));"
        "  process.stdout.write(JSON.stringify(window.HarnessGraph.build(model)));"
        "});"
    )
    done = subprocess.run(
        ["node", "-e", script],
        input=json.dumps(events),
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


second = 0.0


def ev(kind: str, **fields: object) -> dict[str, object]:
    global second
    second += 0.5
    return {"kind": kind, "timestamp": f"2026-11-16T10:00:{second:06.3f}+00:00", **fields}


def tool(call_id: str, name: str, category: str, **extra: Any) -> dict[str, object]:
    call = {"id": call_id, "name": name, "arguments": "{}"}
    error = extra.pop("error", False)
    result = {"tool_call_id": call_id, "content": extra.pop("content", "ok"), "is_error": error}
    return ev("tool_finished", call=call, result=result, category=category, **extra)


def step(n: int) -> list[dict[str, object]]:
    return [
        ev("context_assembled", step=n, messages=[], tools=[]),
        ev("model_started", step=n),
        ev("model_replied", step=n, text="", tool_calls=[]),
    ]


def nodes_by_id(out: dict[str, Any]) -> dict[str, Any]:
    return {n["id"]: n for n in out["nodes"]}


def edges_by_key(out: dict[str, Any]) -> dict[str, Any]:
    return {f"{e['from']}>{e['to']}": e for e in out["edges"]}


def test_single_tool_call_counts_one_round_trip_through_its_category() -> None:
    events = [
        ev("task_started", task="oku", root="C:\\proje"),
        *step(1),
        tool("r1", "read_file", "read"),
        ev("task_finished", reason="done", steps=1),
    ]
    out = build(events)

    nodes, edges = nodes_by_id(out), edges_by_key(out)
    assert nodes["read"]["count"] == 1
    assert edges["model>read"]["count"] == 1
    assert edges["read>model"]["count"] == 1
    assert "network" not in nodes  # hiç görülmedi: sabit yedili değil, yalnız görülenler


def test_two_calls_of_the_same_category_add_up_without_new_nodes_or_edges() -> None:
    events = [
        ev("task_started", task="oku", root="C:\\proje"),
        *step(1),
        tool("r1", "read_file", "read"),
        tool("r2", "read_file", "read"),
        ev("task_finished", reason="done", steps=1),
    ]
    out = build(events)

    model_to_read = [e for e in out["edges"] if e["from"] == "model" and e["to"] == "read"]
    assert len([n for n in out["nodes"] if n["id"] == "read"]) == 1  # tek düğüm
    assert len(model_to_read) == 1  # tek ok
    nodes, edges = nodes_by_id(out), edges_by_key(out)
    assert nodes["read"]["count"] == 2
    assert edges["model>read"]["count"] == 2
    assert edges["read>model"]["count"] == 2


def test_task_finished_marks_the_end_node_active() -> None:
    events = [
        ev("task_started", task="oku", root="C:\\proje"),
        *step(1),
        tool("r1", "read_file", "read"),
        ev("task_finished", reason="done", steps=1),
    ]
    out = build(events)

    nodes = nodes_by_id(out)
    assert nodes["end"]["active"]
    assert out["status"] == "done"
    assert not nodes["model"]["active"]


def test_without_a_task_finished_the_run_is_still_marked_running() -> None:
    events = [
        ev("task_started", task="oku", root="C:\\proje"),
        *step(1),
        tool("r1", "read_file", "read"),
    ]
    out = build(events)

    nodes = nodes_by_id(out)
    assert "end" not in nodes
    assert out["status"] == "running"


def test_a_failed_call_does_not_count_on_its_category_node() -> None:
    events = [
        ev("task_started", task="yaz", root="C:\\proje"),
        *step(1),
        tool("w1", "write_file", "write", error=True),
        tool("w2", "write_file", "write"),
        ev("task_finished", reason="done", steps=1),
    ]
    assert nodes_by_id(build(events))["write"]["count"] == 1
