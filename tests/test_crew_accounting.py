"""Crew accounting: sub-agent token tracking and totals that include every part."""

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.cli.summary import cost_text
from openhood.core.anatomy import get_preset
from openhood.core.crew import crew_view
from openhood.core.events import SubagentPart, TaskStarted
from openhood.core.permissions import PermissionMode
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage, ToolCall
from openhood.tools import subagent_harnesses
from openhood.tools.subagent_progress import PartFeed, PartUpdate, PartWatcher

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]


# ---------------------------------------------------------------- PartWatcher


def test_part_watcher_pushes_token_only_usage_and_takes_max_at_end() -> None:
    feed = PartFeed()
    watcher = PartWatcher(feed, PartUpdate("p1", "c1", "worker", "t", "openhood"))
    watcher.begin()
    feed.drain()

    line = {
        "kind": "model_replied",
        "step": 1,
        "text": "",
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }
    assert watcher.line(json.dumps(line).encode()) is False
    (progress,) = feed.drain()
    assert (progress.tokens, progress.cost_usd) == (110, None)

    compacted = {
        "kind": "context_compacted",
        "usage": {"input_tokens": 20, "output_tokens": 5},
        "cost_usd": 0.25,
    }
    assert watcher.line(json.dumps(compacted).encode()) is False
    (progress,) = feed.drain()
    assert (progress.tokens, progress.cost_usd) == (135, 0.25)

    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "ok",
        "num_turns": 2,
        "total_cost_usd": 0.5,
        "usage": {"input_tokens": 300, "output_tokens": 30},
    }
    watcher.close(json.dumps(result), "", 0, stopped=False)
    (done,) = feed.drain()
    assert (done.phase, done.tokens, done.cost_usd, done.steps) == ("done", 330, 0.5, 2)


def test_part_watcher_leaves_tokens_unknown_when_nothing_reports_them() -> None:
    feed = PartFeed()
    watcher = PartWatcher(feed, PartUpdate("p1", "c1", "worker", "t", "openhood"))
    watcher.close("", "boom", 1, stopped=False)
    (failed,) = feed.drain()
    assert failed.phase == "failed" and failed.tokens is None and failed.cost_usd is None


def test_part_watcher_keeps_a_real_zero_token_result() -> None:
    feed = PartFeed()
    watcher = PartWatcher(feed, PartUpdate("p1", "c1", "worker", "t", "openhood"))
    watcher.close(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "ok",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        ),
        "",
        0,
        stopped=False,
    )
    (done,) = feed.drain()
    assert done.phase == "done" and done.tokens == 0


def test_work_summary_remembers_a_reply_without_usage_after_one_with_usage() -> None:
    from openhood.cli.summary import WorkSummary
    from openhood.core.events import ModelReplied
    from openhood.messages import TokenUsage

    summary = WorkSummary()
    summary.update(
        ModelReplied(
            step=1,
            text="",
            usage=TokenUsage(input_tokens=10, output_tokens=2),
            cost_usd=0.01,
        )
    )
    assert summary.usage_seen and not summary.usage_missing and not summary.cost_missing
    summary.update(ModelReplied(step=2, text="", usage=None, cost_usd=None))
    assert summary.usage_missing and summary.cost_missing


def test_usage_sums_known_values_and_marks_partial_totals() -> None:
    from types import SimpleNamespace

    from openhood.cli.desktop.service import DesktopService
    summary = SimpleNamespace(
        model_calls=1,
        usage_seen=True,
        usage_missing=False,
        input_tokens=100,
        output_tokens=10,
        cost=0.10,
        cost_missing=False,
    )
    parts = [
        {"steps": 2, "tokens": 50, "cost_usd": 0.01},
        {"steps": 1, "tokens": None, "cost_usd": None},
    ]
    crew = SimpleNamespace(view=lambda: {"parts": parts})
    view = SimpleNamespace(summary=summary, crew=crew)
    entry = SimpleNamespace(tab=SimpleNamespace(view=view))  # duck-typed Open for _usage
    usage = DesktopService._usage(entry)  # type: ignore[arg-type]
    assert (usage.leader_steps, usage.leader_tokens, usage.leader_cost) == (1, 110, 0.10)
    assert (usage.crew_parts, usage.crew_steps, usage.crew_tokens, usage.crew_cost) == (
        2,
        3,
        50,
        0.01,
    )
    assert (usage.steps, usage.tokens, usage.cost) == (4, 160, 0.11)
    assert usage.tokens_partial is True and usage.cost_partial is True


# ---------------------------------------------------------------- crew view


def at(seconds: int) -> datetime:
    return datetime(2026, 12, 27, tzinfo=UTC) + timedelta(seconds=seconds)


def test_crew_view_totals_sum_part_steps_and_known_tokens() -> None:
    def part(part_id: str, role: str, **more: object) -> SubagentPart:
        return SubagentPart(
            step=1,
            part_id=part_id,
            call_id=f"c-{part_id}",
            phase="done",
            role=role,
            title=part_id,
            harness="openhood",
            timestamp=at(2),
            **more,  # type: ignore[arg-type]
        )

    events = [
        TaskStarted(task="iş", timestamp=at(0)),
        part("p1", "worker", steps=2, tokens=330, cost_usd=0.5),
        part("p2", "researcher", steps=1, tokens=70, cost_usd=0.25),
        part("p3", "reviewer", steps=1, cost_usd=0.1),
    ]
    view = crew_view(events, now=at(5))
    assert [(p["steps"], p["tokens"]) for p in view["parts"]] == [
        (2, 330),
        (1, 70),
        (1, None),
    ]
    assert (view["totals"]["steps"], view["totals"]["tokens"]) == (4, 400)
    assert (view["totals"]["parts"], view["totals"]["done"]) == (3, 3)


# ---------------------------------------------------------------- desktop totals


CHILD = """\
import json, sys

def say(**fields):
    print(json.dumps(fields), flush=True)

say(kind="task_started", task="çocuk", provider="openai", model="gpt-6-luna", effort="low")
say(kind="model_started", step=1)
say(kind="model_replied", step=1, text="", cost_usd=0.25,
    usage={"input_tokens": 100, "output_tokens": 10})
say(kind="model_started", step=2)
say(kind="model_replied", step=2, text="x", cost_usd=0.25,
    usage={"input_tokens": 50, "output_tokens": 5})
say(type="result", subtype="success", is_error=False, result="bitti", num_turns=2,
    total_cost_usd=0.5, usage={"input_tokens": 300, "output_tokens": 30})
"""

TOKEN = "belirtec"


def agent_call(prompt: str) -> ToolCall:
    arguments = {"harness": "openhood", "prompt": prompt}
    return ToolCall(id="c-1", name="agent", arguments=json.dumps(arguments))


async def test_snapshot_and_meter_totals_include_leader_and_crew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", [sys.executable, str(script)])
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    project = tmp_path / "proje"
    project.mkdir()
    parent_script = [
        AssistantMessage(
            tool_calls=(agent_call("çocuk"),),
            usage=TokenUsage(input_tokens=100_000, output_tokens=10_000),
        ),
        AssistantMessage(
            text="bitti", usage=TokenUsage(input_tokens=100_000, output_tokens=10_000)
        ),
    ]

    async def served(provider: object) -> list[ModelInfo]:
        return [ModelInfo(slug="gpt-6.3-astra", display_name="gpt-6.3-astra")]

    session = ChatSession(
        root=project,
        anatomy=get_preset("files+subagents"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(parent_script),
        load_models=served,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (name == "openai", "anahtar yok"),
        permission_mode=PermissionMode.BYPASS,
    )
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:35355"
        ) as client:
            reply = await client.post("/api/sessions", params={"token": TOKEN}, json={"text": "iş"})
            assert reply.status_code == 200
            session_id = reply.json()["id"]
            for _ in range(1000):
                if not service.session(session_id)["running"]:  # type: ignore[index]
                    break
                await asyncio.sleep(0.02)
            else:
                raise AssertionError("task did not finish")

            entry = service.opened[0]
            summary = entry.tab.view.summary
            assert summary.usage_seen and summary.model_calls == 2
            leader_cost = cost_text(summary.cost)  # type: ignore[arg-type]
            snap = service.session(session_id)
            assert snap is not None
            assert snap["leader"] == {
                "steps": 2,
                "tokens": copy.desktop_tokens(220_000),
                "cost": leader_cost,
            }
            assert snap["crew"] == {
                "parts": 1,
                "steps": 2,
                "tokens": copy.desktop_tokens(330),
                "cost": "$0.50",
            }
            assert snap["steps"] == 4
            assert snap["tokens"] == copy.desktop_tokens(220_330)
            assert snap["cost"] == cost_text(summary.cost + 0.5)  # type: ignore[operator]
            assert snap["tokensPartial"] is False and snap["costPartial"] is False
            assert snap["stepsTitle"] == copy.desktop_head_breakdown(2, 2)

            meter = await service.meter(session_id)
            assert meter is not None
            assert meter["leader"] == {"steps": 2, "tokens": 220_000, "cost": leader_cost}
            assert meter["crew"] == {
                "parts": 1,
                "steps": 2,
                "tokens": 330,
                "cost": "$0.50",
            }
            assert meter["tokens"] == 220_330
            assert meter["cost"] == cost_text(summary.cost + 0.5)  # type: ignore[operator]
            assert meter["tokensPartial"] is False and meter["costPartial"] is False
    finally:
        await service.aclose()
