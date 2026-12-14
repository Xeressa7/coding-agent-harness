"""SSE bitmeden metin görünür; tool/reasoning içerikleri terminale sızmaz."""

import asyncio
import json
from collections.abc import AsyncIterator
from io import StringIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.core import agent as agent_module
from openhood.core.agent import Agent
from openhood.core.events import Event, ModelReplied, ModelTextDelta, TaskFinished
from openhood.core.permissions import PermissionManager
from openhood.core.session_log import SessionLogger, read_session
from openhood.llm.responses import ResponsesError, ResponsesLLM
from openhood.messages import AssistantMessage
from openhood.tools.base import ToolRegistry
from openhood.tools.read_file import ReadFile


def sse(kind: str, **data: Any) -> bytes:
    return ("data: " + json.dumps({"type": kind, **data}) + "\n\n").encode()


class FixedToken:
    async def access_token(self) -> str:
        return "test-token"


class GatedResponse(httpx.AsyncByteStream):
    def __init__(self, *, fail: bool = False) -> None:
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.fail = fail

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield sse("response.reasoning_text.delta", delta="HIDDEN_REASONING")
        yield sse("response.function_call_arguments.delta", delta="HIDDEN_ARGUMENTS")
        yield sse("response.output_text.delta", delta="")
        yield sse("response.output_text.delta", delta="Mer")
        self.waiting.set()
        await self.release.wait()
        if self.fail:
            yield sse("response.failed", response={"error": {"code": "stream_failed"}})
            return
        yield sse("response.output_text.delta", delta="haba 🌱")
        yield sse(
            "response.output_item.done",
            item={
                "type": "message",
                "content": [{"type": "output_text", "text": "Merhaba 🌱"}],
            },
        )
        yield sse(
            "response.completed",
            response={
                "output": [],
                "usage": {"input_tokens": 10, "output_tokens": 3},
            },
        )

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.anyio
async def test_model_duration_excludes_time_spent_rendering_chunks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The consumer spends 10 s on each text chunk; only the consumer moves this clock.
    clock = [0.0]
    monkeypatch.setattr(agent_module, "perf_counter", lambda: clock[0])
    upstream = GatedResponse()
    upstream.release.set()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream))
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([])
        agent = Agent(
            ResponsesLLM(FixedToken(), "m", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        events: list[Event] = []
        async for event in agent.run("soru"):
            events.append(event)
            if isinstance(event, ModelTextDelta):
                clock[0] += 10
    (reply,) = [e for e in events if isinstance(e, ModelReplied)]
    assert reply.duration_seconds == 0  # the 20 s are the consumer's, not the model's
    assert isinstance(events[-1], TaskFinished) and events[-1].duration_seconds == 20


@pytest.mark.anyio
@pytest.mark.parametrize("terminal", [False, True])
async def test_first_text_visible_before_http_completion_and_final_not_duplicated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
) -> None:
    output = StringIO()
    monkeypatch.setattr(
        cli,
        "console",
        Console(
            file=output,
            width=100,
            color_system=None,
            force_terminal=terminal,
        ),
    )
    upstream = GatedResponse()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream))
    log = SessionLogger(tmp_path / "stream.jsonl")
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([])
        agent = Agent(
            ResponsesLLM(FixedToken(), "test-model", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        task = asyncio.create_task(cli.run_turn(agent, "selam", log))
        try:
            await asyncio.wait_for(upstream.waiting.wait(), timeout=2)
            assert not task.done()
            assert "Mer" in output.getvalue(), "İlk parça tamamlanmayı beklemeden görünmeli"
            assert "Ajan" in output.getvalue()
            assert "HIDDEN_ARGUMENTS" not in output.getvalue()
            assert "HIDDEN_REASONING" not in output.getvalue()
        finally:
            upstream.release.set()
            await asyncio.wait_for(task, timeout=2)
    shown = output.getvalue()
    assert shown.count("Merhaba 🌱") == 1
    assert upstream.closed
    events = read_session(log.path)
    replies = [event for event in events if isinstance(event, ModelReplied)]
    assert len(replies) == 1 and replies[0].text == "Merhaba 🌱"
    assert replies[0].usage is not None and replies[0].usage.output_tokens == 3
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    assert [e.text for e in events if isinstance(e, ModelTextDelta)] == ["Mer", "haba 🌱"]
    (report,) = tmp_path.glob("*.html")
    html = report.read_text(encoding="utf-8")
    # Cevap iki görünümde: adım kartı ve (kapalı) ham kayıt. Akış parçaları ayrıca basılmaz.
    assert html.count("Merhaba 🌱") == 2
    assert "Kısmi model metni" not in html


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [False, True])
async def test_failure_or_cancellation_after_first_chunk_closes_http_and_keeps_partial_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    output = StringIO()
    monkeypatch.setattr(cli, "console", Console(file=output, width=80, color_system=None))
    upstream = GatedResponse(fail=True)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream))
    log = SessionLogger(tmp_path / "partial.jsonl")
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([])
        agent = Agent(
            ResponsesLLM(FixedToken(), "test-model", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        task = asyncio.create_task(cli.run_turn(agent, "soru", log))
        await asyncio.wait_for(upstream.waiting.wait(), timeout=2)
        if cancel:
            task.cancel()
        else:
            upstream.release.set()
        with pytest.raises(asyncio.CancelledError if cancel else ResponsesError):
            await asyncio.wait_for(task, timeout=2)
    assert upstream.closed
    assert "Mer" in output.getvalue() and copy.PLAIN_PARTIAL_NOTE in output.getvalue()
    events = read_session(log.path)
    assert isinstance(events[-1], TaskFinished)
    assert events[-1].reason == ("cancelled" if cancel else "error")
    assert not any(isinstance(e, ModelReplied) for e in events)
    assert not any(isinstance(message, AssistantMessage) for message in agent.history)
    assert [e.text for e in events if isinstance(e, ModelTextDelta)] == ["Mer"]
    (report,) = tmp_path.glob("*.html")
    html = report.read_text(encoding="utf-8")
    assert "Kısmi model metni" in html and "<pre>Mer</pre>" in html
    assert "Bitti</dd>" not in html


@pytest.mark.anyio
async def test_streamed_tool_turn_hides_raw_arguments_and_results_but_shows_thought(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = StringIO()
    monkeypatch.setattr(cli, "console", Console(file=output, width=100, color_system=None))
    (tmp_path / "secret-file.txt").write_text("HIDDEN_RESULT", encoding="utf-8")
    function = {
        "type": "function_call",
        "call_id": "c1",
        "name": "read_file",
        "arguments": '{"path":"secret-file.txt"}',
    }
    first = b"".join(
        [
            sse("response.output_text.delta", delta="İnceliyorum."),
            sse(
                "response.output_item.done",
                item={
                    "type": "message",
                    "content": [{"type": "output_text", "text": "İnceliyorum."}],
                },
            ),
            sse("response.function_call_arguments.delta", delta="HIDDEN_ARGUMENTS"),
            sse("response.output_item.done", item=function),
            sse("response.completed", response={"output": []}),
        ]
    )
    final = b"".join(
        [
            sse("response.reasoning_summary_text.delta", delta="THOUGHT_SUMMARY"),
            sse("response.output_text.delta", delta="Son "),
            sse("response.output_text.delta", delta="yanıt."),
            sse(
                "response.completed",
                response={
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "Son yanıt."}],
                        }
                    ]
                },
            ),
        ]
    )
    third = sse(
        "response.completed",
        response={
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "Hatırlıyorum."}]}
            ]
        },
    )
    bodies = iter([first, final, third])
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=next(bodies))

    log = SessionLogger(tmp_path / "tools.jsonl")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        tools = ToolRegistry([ReadFile(root=tmp_path)])
        agent = Agent(
            ResponsesLLM(FixedToken(), "m", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        await cli.run_turn(agent, "incele", log)
        await cli.run_turn(agent, "hatırla", log)
    shown = output.getvalue()
    for secret in ["secret-file.txt", "HIDDEN_RESULT", "HIDDEN_ARGUMENTS"]:
        assert secret not in shown
    # Düşünce özeti bir kez, "düşünce" etiketiyle ve cevaptan önce görünür (kullanıcı, 2026-10-26).
    assert shown.count("THOUGHT_SUMMARY") == 1
    assert f"{copy.THOUGHT_PREFIX}THOUGHT_SUMMARY\n" in shown
    assert shown.index("THOUGHT_SUMMARY") < shown.index("Son yanıt.")
    assert shown.count("İnceliyorum.") == 1
    assert shown.count("Son yanıt.") == 1 and shown.count("Hatırlıyorum.") == 1
    history = json.loads(seen[-1].content)["input"]
    assert any(item.get("content") == "hatırla" for item in history)
    assert any(item.get("output", "").endswith("HIDDEN_RESULT") for item in history)
    assert any(item.get("content") == "Son yanıt." for item in history)
    assert len([e for e in read_session(log.path) if isinstance(e, ModelReplied)]) == 3


@pytest.mark.anyio
async def test_consumer_closing_agent_stream_closes_http_before_completion(
    tmp_path: Path,
) -> None:
    upstream = GatedResponse()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream))
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([])
        agent = Agent(
            ResponsesLLM(FixedToken(), "m", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        events = agent.run("soru")
        async for event in events:
            if isinstance(event, ModelTextDelta):
                break
        await events.aclose()
    assert upstream.closed
    assert not any(isinstance(message, AssistantMessage) for message in agent.history)


@pytest.mark.anyio
async def test_tool_call_is_not_executed_if_http_ends_before_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = StringIO()
    monkeypatch.setattr(cli, "console", Console(file=output, width=80, color_system=None))
    body = sse("response.output_text.delta", delta="Kısmi yanıt")
    body += sse(
        "response.output_item.done",
        item={
            "type": "function_call",
            "call_id": "c1",
            "name": "read_file",
            "arguments": '{"path":"must-not-read.txt"}',
        },
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    log = SessionLogger(tmp_path / "cut.jsonl")
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([ReadFile(root=tmp_path)])
        agent = Agent(
            ResponsesLLM(FixedToken(), "m", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        with pytest.raises(ResponsesError, match="tamamlanmadan"):
            await cli.run_turn(agent, "soru", log)
    events = read_session(log.path)
    assert not any(e.kind in {"tool_started", "tool_finished", "model_replied"} for e in events)
    assert "Kısmi yanıt" in output.getvalue() and copy.PLAIN_PARTIAL_NOTE in output.getvalue()
    assert "must-not-read" not in output.getvalue()


@pytest.mark.anyio
@pytest.mark.parametrize("width", [24, 100])
async def test_markup_is_literal_and_missing_final_delta_is_rendered_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
) -> None:
    output = StringIO()
    monkeypatch.setattr(cli, "console", Console(file=output, width=width, color_system=None))
    body = b"".join(
        [
            sse("response.output_text.delta", delta="[bold]"),
            sse("response.output_text.delta", delta="Türkçe[/bold]"),
            sse(
                "response.completed",
                response={
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": "[bold]Türkçe[/bold] tamam."}
                            ],
                        }
                    ]
                },
            ),
        ]
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as http:
        tools = ToolRegistry([])
        agent = Agent(
            ResponsesLLM(FixedToken(), "m", http),
            tools,
            "kural",
            permissions=PermissionManager(tmp_path, tools),
        )
        await cli.run_turn(agent, "soru", SessionLogger(tmp_path / "literal.jsonl"))
    assert output.getvalue().count("[bold]Türkçe[/bold] tamam.") == 1
    assert output.getvalue().count("Ajan") == 1
