"""Canlı panel: kayıt klasörünü yerelde sunar, kaydı baştan oynatıp yeni satırları akıtır."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.watch import WatchServer, list_logs
from openhood.core.anatomy import get_preset
from openhood.core.events import TaskFinished, TaskStarted
from openhood.core.session_log import SessionLogger
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage


@pytest.fixture
def panel(tmp_path: Path) -> Iterator[tuple[WatchServer, Path]]:
    folder = tmp_path / "kayitlar"
    log = SessionLogger(folder / "proje" / "20261029-1.jsonl")
    log.write(TaskStarted(task="ilk görev", model="glm-5.3"))
    log.write(TaskFinished(reason="done", steps=1))
    log.release()  # the next logger (another window) may take the log over
    server = WatchServer(folder)
    server.start()
    yield server, log.path
    server.close()


def cookie_for(server: WatchServer) -> dict[str, str]:
    port = server.base.rsplit(":", 1)[1].strip("/")
    return {f"openhood_watch_{port}": server.token}


def client_for(server: WatchServer) -> httpx.Client:
    """A client that holds the cookie the page sets on first load."""
    return httpx.Client(base_url=server.base, cookies=cookie_for(server), timeout=5)


def events_from(lines: Iterator[str], count: int) -> list[tuple[int, dict[str, object]]]:
    """SSE satırlarından `count` olay okur: (satır numarası, olay)."""
    found: list[tuple[int, dict[str, object]]] = []
    event_id = 0
    for line in lines:
        if line.startswith("id: "):
            event_id = int(line[4:])
        elif line.startswith("data: "):
            found.append((event_id, json.loads(line[6:])))
            if len(found) == count:
                break
    return found


def test_lists_logs_newest_first_with_their_first_task(panel: tuple[WatchServer, Path]) -> None:
    server, log = panel
    (log.parent / "results.jsonl").write_text("{}\n", encoding="utf-8")  # deney özeti listelenmez
    response = client_for(server).get("api/sessions")
    assert response.status_code == 200
    (item,) = response.json()
    assert item["path"] == "proje/20261029-1.jsonl" and item["task"] == "ilk görev"
    assert list_logs(server.folder) == response.json()
    assert "Openhood · canlı panel" in client_for(server).get("/").text


def test_stream_replays_then_follows_new_lines_and_resumes_after_an_id(
    panel: tuple[WatchServer, Path],
) -> None:
    server, log = panel
    url = "api/stream?path=proje/20261029-1.jsonl"
    with client_for(server) as client, client.stream("GET", url) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        replayed = events_from(lines, 2)
        assert [(i, e["kind"]) for i, e in replayed] == [(1, "task_started"), (2, "task_finished")]
        SessionLogger(log).write(TaskStarted(task="ikinci tur"))
        ((number, event),) = events_from(lines, 1)
        assert (number, event["task"]) == (3, "ikinci tur")

    # Kopan tarayıcı kaldığı satırı söyler; yalnız sonrası gelir.
    headers = {"Last-Event-ID": "2"}
    with client_for(server) as client, client.stream("GET", url, headers=headers) as response:
        ((number, event),) = events_from(response.iter_lines(), 1)
        assert (number, event["task"]) == (3, "ikinci tur")


def test_only_logs_inside_the_folder_are_served(
    panel: tuple[WatchServer, Path], tmp_path: Path
) -> None:
    server, _ = panel
    (tmp_path / "gizli.jsonl").write_text("{}\n", encoding="utf-8")
    base = "api/stream?path="
    for path in ["../gizli.jsonl", "proje/yok.jsonl", "", "proje"]:
        assert client_for(server).get(base + path).status_code == 404
    assert client_for(server).get("baska").status_code == 404


def test_url_for_a_log_opens_that_log(panel: tuple[WatchServer, Path], tmp_path: Path) -> None:
    server, log = panel
    assert server.url_for(log).endswith(f"/?token={server.token}&path=proje/20261029-1.jsonl")
    assert server.url_for(tmp_path / "dışarıda.jsonl") == server.start()
    assert server.url_for(None) == server.start()


@pytest.mark.anyio
async def test_watch_command_starts_the_panel_once_and_opens_the_browser(tmp_path: Path) -> None:
    opened: list[str] = []
    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([AssistantMessage(text="ok")]),
        load_models=lambda provider: _no_models(),
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        open_url=opened.append,
    )
    try:
        first = (await session.run("/watch")).text
        await session.run("/watch")
        assert first == copy.watch_open(opened[0])
        assert first.startswith(copy.watch_open("http://127.0.0.1:"))
        assert opened[0] == opened[1]  # aynı sunucu, ikinci kez kurulmaz
        assert httpx.get(opened[0].replace("/?", "/api/sessions?")).json() == []
    finally:
        session.close()


async def _no_models() -> list[ModelInfo]:
    return []


def test_a_request_without_the_token_gets_nothing(panel: tuple[WatchServer, Path]) -> None:
    server, _ = panel
    assert httpx.get(server.base + "api/sessions").status_code == 403
    assert httpx.get(server.base).status_code == 403
    assert httpx.get(server.base + "api/sessions?token=yanlis").status_code == 403
    assert httpx.get(server.base + f"api/sessions?token={server.token}").status_code == 200


def test_the_first_page_load_sets_the_cookie_the_page_then_uses(
    panel: tuple[WatchServer, Path],
) -> None:
    server, _ = panel
    with httpx.Client(base_url=server.base) as client:
        assert client.get(f"/?token={server.token}").status_code == 200
        assert client.get("/api/sessions").status_code == 200  # the cookie carries it now


def test_a_rebound_host_name_or_a_foreign_origin_is_refused(
    panel: tuple[WatchServer, Path],
) -> None:
    server, _ = panel
    with client_for(server) as client:
        assert client.get("api/sessions", headers={"Host": "attacker.example"}).status_code == 403
        assert (
            client.get("api/sessions", headers={"Origin": "http://evil.example"}).status_code == 403
        )
        assert client.get("api/sessions").status_code == 200


@pytest.mark.parametrize("bad", ["a=;", "a=x y", 'a={"x":1}', "a=ä", "=;;", "broken"])
def test_a_malformed_cookie_from_another_port_does_not_hide_ours(
    panel: tuple[WatchServer, Path], bad: str
) -> None:
    server, _ = panel
    name, token = next(iter(cookie_for(server).items()))
    headers = {"Cookie": f"{bad}; {name}={token}".encode()}
    assert httpx.get(server.base + "api/sessions", headers=headers).status_code == 200
    headers = {"Cookie": f"{name}={token}; {bad}".encode()}
    assert httpx.get(server.base + "api/sessions", headers=headers).status_code == 200


def test_the_panel_page_drops_the_token_from_the_address_bar() -> None:
    page = (Path(__file__).parents[1] / "src/openhood/cli/watch.html").read_text(encoding="utf-8")
    assert 'searchParams.delete("token")' in page
