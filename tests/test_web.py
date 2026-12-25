"""Web ön yüzü: tek sayfa + WebSocket'in CLI/TUI ile aynı çekirdeği sürdüğünü doğrular."""

import json
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from openhood.cli.web import create_app
from openhood.core.anatomy import get_preset
from openhood.core.events import TaskStarted
from openhood.core.session_log import read_session
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    ReasoningDelta,
    TextDelta,
    ToolCall,
    ToolSpec,
)
from openhood.tools.ask_user import NO_ANSWER


def write_call(call_id: str, path: str, content: str) -> AssistantMessage:
    arguments = json.dumps({"path": path, "content": content})
    return AssistantMessage(
        tool_calls=(ToolCall(id=call_id, name="write_file", arguments=arguments),)
    )


def ask_call(call_id: str, question: str) -> AssistantMessage:
    arguments = json.dumps({"question": question, "options": []})
    return AssistantMessage(
        tool_calls=(ToolCall(id=call_id, name="ask_user", arguments=arguments),)
    )


class StreamingModel:
    """Metni ve düşünceyi parça parça akıtan basit bir sahte model."""

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        raise AssertionError("Streaming capability should be used")

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        yield ReasoningDelta(text="düşünüyorum")
        yield TextDelta(text="me")
        yield TextDelta(text="rhaba")
        yield AssistantMessage(text="merhaba", reasoning="düşünüyorum")


def recv(ws: WebSocketTestSession) -> dict[str, Any]:
    text: str = ws.receive_text()
    return json.loads(text)


def test_index_page_is_served(tmp_path: Path) -> None:
    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: ScriptedLLM([]))
    client = TestClient(app, base_url="http://127.0.0.1")

    # starlette.testclient bu httpx sürümüyle tip ipucu veremiyor (bilinen uyumluluk boşluğu).
    response: httpx.Response = client.get("/")  # type: ignore[reportUnknownVariableType]

    assert response.status_code == 200  # type: ignore[reportUnknownMemberType]
    assert "Openhood" in response.text  # type: ignore[reportUnknownMemberType]
    assert "Birlikte ne yapalım?" in response.text  # type: ignore[reportUnknownMemberType]


def test_events_stream_and_task_finishes(tmp_path: Path) -> None:
    model = ScriptedLLM([AssistantMessage(text="merhaba")])
    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "selam"})
        kinds: list[str] = []
        while True:
            event = recv(ws)
            kinds.append(event["kind"])
            if event["kind"] == "task_finished":
                assert event["reason"] == "done"
                break

    assert kinds[0] == "task_started"
    assert "model_replied" in kinds


def test_streaming_text_and_reasoning_arrive_as_separate_events(tmp_path: Path) -> None:
    app = create_app(get_preset("raw"), tmp_path, "kural", StreamingModel)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "selam"})
        text_deltas: list[str] = []
        reasoning_deltas: list[str] = []
        while True:
            event = recv(ws)
            if event["kind"] == "model_text_delta":
                text_deltas.append(event["text"])
            if event["kind"] == "model_reasoning_delta":
                reasoning_deltas.append(event["text"])
            if event["kind"] == "task_finished":
                break

    assert "".join(text_deltas) == "merhaba"
    assert "".join(reasoning_deltas) == "düşünüyorum"


def test_browser_answer_to_ask_user_reaches_the_tool(tmp_path: Path) -> None:
    model = ScriptedLLM([ask_call("c1", "Hangi dosya?"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("bash"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "sor"})
        tool_content = None
        while True:
            event = recv(ws)
            if event["kind"] == "question_asked":
                assert event["question"] == "Hangi dosya?"
                ws.send_json({"answer": "a.py"})
            if event["kind"] == "tool_finished":
                tool_content = event["result"]["content"]
            if event["kind"] == "task_finished":
                break

    assert tool_content == "The user answered: a.py"


def test_no_answer_to_ask_user_falls_back_to_the_assumption_note(tmp_path: Path) -> None:
    model = ScriptedLLM([ask_call("c1", "Hangi dosya?"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("bash"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "sor"})
        tool_content = None
        while True:
            event = recv(ws)
            if event["kind"] == "question_asked":
                ws.send_json({"answer": ""})
            if event["kind"] == "tool_finished":
                tool_content = event["result"]["content"]
            if event["kind"] == "task_finished":
                break

    assert tool_content == NO_ANSWER


def test_allow_choice_lets_the_tool_run(tmp_path: Path) -> None:
    model = ScriptedLLM([write_call("c1", "a.txt", "merhaba"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("files"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "yaz"})
        while True:
            event = recv(ws)
            if event["kind"] == "permission_requested":
                ws.send_json({"choice": "allow"})
            if event["kind"] == "task_finished":
                break

    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "merhaba"


def test_deny_choice_skips_the_tool(tmp_path: Path) -> None:
    model = ScriptedLLM([write_call("c1", "a.txt", "x"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("files"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "yaz"})
        while True:
            event = recv(ws)
            if event["kind"] == "permission_requested":
                ws.send_json({"choice": "deny"})
            if event["kind"] == "task_finished":
                break

    assert not (tmp_path / "a.txt").exists()


def test_always_choice_grants_for_the_rest_of_the_connection(tmp_path: Path) -> None:
    model = ScriptedLLM(
        [
            write_call("c1", "a.txt", "bir"),
            AssistantMessage(text="tamam"),
            write_call("c2", "b.txt", "iki"),
            AssistantMessage(text="tamam"),
        ]
    )
    app = create_app(get_preset("files"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "ilk görev"})
        permission_requests = 0
        while True:
            event = recv(ws)
            if event["kind"] == "permission_requested":
                permission_requests += 1
                ws.send_json({"choice": "always"})
            if event["kind"] == "task_finished":
                break

        ws.send_json({"task": "ikinci görev"})
        while True:
            event = recv(ws)
            if event["kind"] == "permission_requested":
                permission_requests += 1
                ws.send_json({"choice": "allow"})
            if event["kind"] == "task_finished":
                break

    assert permission_requests == 1
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "bir"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "iki"


def test_each_connection_gets_its_own_agent_and_history(tmp_path: Path) -> None:
    model_a = ScriptedLLM([AssistantMessage(text="birinci bağlantı")])
    model_b = ScriptedLLM([AssistantMessage(text="ikinci bağlantı")])
    calls = iter([model_a, model_b])
    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: next(calls))
    client = TestClient(app, base_url="http://127.0.0.1")

    def last_reply_text(ws: WebSocketTestSession) -> str:
        text = ""
        while True:
            event = recv(ws)
            if event["kind"] == "model_replied":
                text = event["text"]
            if event["kind"] == "task_finished":
                return text

    with client.websocket_connect("ws://127.0.0.1/ws") as ws1:
        ws1.send_json({"task": "x"})
        assert last_reply_text(ws1) == "birinci bağlantı"

    with client.websocket_connect("ws://127.0.0.1/ws") as ws2:
        ws2.send_json({"task": "x"})
        assert last_reply_text(ws2) == "ikinci bağlantı"


def test_each_connection_writes_its_own_session_log(tmp_path: Path) -> None:
    # Tarayıcı sohbeti de kayda geçer: canlı panel, harita ve inspect onu görür.
    project, logs = tmp_path / "proje", tmp_path / "kayit"
    project.mkdir()
    app = create_app(
        get_preset("files"),
        project,
        "kural",
        lambda: ScriptedLLM([AssistantMessage(text="merhaba")]),
        log_dir=logs,
        provider="opencode-go",
        model="glm-5.3",
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    for _ in range(2):
        with client.websocket_connect("ws://127.0.0.1/ws") as ws:
            ws.send_json({"task": "selam"})
            while recv(ws)["kind"] != "task_finished":
                pass

    files = sorted(logs.glob("*.jsonl"))
    assert len(files) == 2  # her bağlantı ayrı oturum
    events = read_session(files[0])
    first = events[0]
    assert isinstance(first, TaskStarted)
    assert (first.provider, first.model, first.root) == ("opencode-go", "glm-5.3", str(project))
    assert events[-1].kind == "task_finished"


def test_with_a_token_only_the_holder_can_reach_the_page_the_health_check_and_the_socket(
    tmp_path: Path,
) -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect

    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: ScriptedLLM([]), token="gizli")
    client = TestClient(app, base_url="http://127.0.0.1")

    assert client.get("/health").status_code == 403
    assert client.get("/").status_code == 200  # the page is static: it reads the token itself
    assert client.get("/health", params={"token": "yanlis"}).status_code == 403
    assert client.get("/health", params={"token": "gizli"}).json() == {"status": "ok"}
    assert client.get("/", params={"token": "gizli"}).status_code == 200
    assert client.get("/api/yok").status_code == 403

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "selam"})
        ws.receive_json()
    with client.websocket_connect("ws://127.0.0.1/ws?token=gizli") as ws:  # the holder gets through
        ws.send_json({"task": "  "})  # an empty task is ignored, the socket stays open


def test_without_a_token_the_server_stays_open_as_before(tmp_path: Path) -> None:
    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: ScriptedLLM([]))
    assert TestClient(app, base_url="http://127.0.0.1").get("/health").status_code == 200


def test_theme_css_serves_the_palette_variables(tmp_path: Path) -> None:
    app = create_app(get_preset("raw"), tmp_path, "kural", lambda: ScriptedLLM([]), token="t")
    reply = TestClient(app, base_url="http://127.0.0.1").get("/theme.css", params={"token": "t"})
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/css")
    assert "--accent" in reply.text and "--bg" in reply.text


def test_a_foreign_origin_or_rebound_host_never_reaches_the_agent(tmp_path: Path) -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect

    app = create_app(
        get_preset("raw"), tmp_path, "kural", lambda: ScriptedLLM([]), token="t", port=8765
    )
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    good = {"origin": "http://127.0.0.1:8765"}

    assert client.get("/health", params={"token": "t"}, headers=good).status_code == 200
    for host in ("attacker.example", "attacker.example:8765", "127.0.0.1:9999"):
        reply = client.get("/health", params={"token": "t"}, headers={"host": host})
        assert reply.status_code == 403
    reply = client.get("/", headers={"origin": "http://evil.example"})
    assert reply.status_code == 403
    assert client.get("/", headers={"host": "localhost:8765"}).status_code == 200
    assert client.get("/", headers={"host": "[::1]:8765"}).status_code == 200

    for headers in ({"origin": "https://evil.example"}, {"origin": "null"}):
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("ws://127.0.0.1:8765/ws?token=t", headers=headers),
        ):
            pass
    with client.websocket_connect("ws://127.0.0.1:8765/ws?token=t", headers=good) as ws:
        ws.send_json({"task": "  "})


def test_the_page_passes_the_fragment_token_to_the_socket() -> None:
    page = (Path(__file__).parents[1] / "src/openhood/cli/web_static/index.html").read_text(
        encoding="utf-8"
    )
    assert 'location.hash.slice(1)).get("token")' in page and "/ws" in page


def test_the_page_tells_a_tokenless_visitor_where_the_address_is() -> None:
    page = (Path(__file__).parents[1] / "src/openhood/cli/web_static/index.html").read_text(
        encoding="utf-8"
    )
    assert "Terminalde basılan #token= adresini aç" in page


def test_a_task_sent_while_a_permission_waits_is_not_taken_as_the_answer(
    tmp_path: Path,
) -> None:
    model = ScriptedLLM([write_call("c1", "a.txt", "merhaba"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("files"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "yaz"})
        starts = 0
        while True:
            event = recv(ws)
            if event["kind"] == "task_started":
                starts += 1
            if event["kind"] == "permission_requested":
                ws.send_json({"task": "izinsiz ikinci görev"})
                ws.send_json({"choice": "allow"})
            if event["kind"] == "task_finished":
                break

    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "merhaba"
    assert starts == 1


def test_a_task_sent_while_a_question_waits_is_not_taken_as_the_answer(tmp_path: Path) -> None:
    model = ScriptedLLM([ask_call("c1", "Hangi dosya?"), AssistantMessage(text="tamam")])
    app = create_app(get_preset("bash"), tmp_path, "kural", lambda: model)
    client = TestClient(app, base_url="http://127.0.0.1")

    with client.websocket_connect("ws://127.0.0.1/ws") as ws:
        ws.send_json({"task": "sor"})
        tool_content = None
        while True:
            event = recv(ws)
            if event["kind"] == "question_asked":
                ws.send_json({"task": "izinsiz ikinci görev"})
                ws.send_json({"answer": "a.py"})
            if event["kind"] == "tool_finished":
                tool_content = event["result"]["content"]
            if event["kind"] == "task_finished":
                break

    assert tool_content == "The user answered: a.py"


def test_the_page_blocks_submit_while_a_task_or_prompt_is_active() -> None:
    page = (Path(__file__).parents[1] / "src/openhood/cli/web_static/index.html").read_text(
        encoding="utf-8"
    )
    assert "let busy" in page
    assert "busy = true" in page and "busy = false" in page
    assert "if (!text || busy" in page
    assert "sendButton.disabled" in page
