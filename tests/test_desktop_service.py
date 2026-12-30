"""Masaüstü arka ucu (`DesktopService` + HTTP API): Qt'siz, gerçek oturum ve betikli modelle.

Pencere (Electron) yalnız bu API'yi çizer. Burada sınananlar: belirteç, oturum yalıtımı, görev ve
izin akışı, inceleme, terminal, dosya sınırı, ayarlarda anahtar çıkmaması, itme (push) mesajları.
"""

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import (
    JSON,
    DesktopService,
    _harness_share,  # pyright: ignore[reportPrivateUsage]
)
from openhood.cli.desktop.tab import Tab
from openhood.cli.desktop.viewmodel import SessionView
from openhood.core.anatomy import get_preset
from openhood.core.checkpoints import FileChange
from openhood.core.events import ContextCompacted, HarnessIntervened, ModelStarted, TaskStarted
from openhood.environments.links import remove_link
from openhood.llm.base import LLMError, ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

TOKEN = "belirtec"


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id=f"{name}-1", name=name, arguments=json.dumps(arguments))


def write_script(path: str) -> list[AssistantMessage]:
    return [
        AssistantMessage(tool_calls=(call("write_file", path=path, content="içerik\n"),)),
        AssistantMessage(text="bitti"),
    ]


def make_session(
    root: Path,
    script: list[AssistantMessage],
    *,
    login: Callable[[Callable[[str], None]], Awaitable[str | None]] | None = None,
    load_models: Callable[[Provider], Awaitable[list[ModelInfo]]] | None = None,
    save_choice: Callable[[ChatSession], None] | None = None,
) -> ChatSession:
    async def no_models(provider: object) -> list[ModelInfo]:
        return []

    return ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(script),
        load_models=load_models or no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root.with_name(root.name + "-logs"),
        login=login,
        save_choice=save_choice,
    )


async def until(check: Callable[[], bool], seconds: float = 5.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


class Api:
    """The service behind its HTTP app, called the way the window calls it."""

    def __init__(self, service: DesktopService, client: httpx.AsyncClient) -> None:
        self.service, self.client = service, client

    async def get(self, url: str, **params: str) -> JSON:
        reply = await self.client.get(url, params={"token": TOKEN, **params})
        assert reply.status_code == 200, (url, reply.status_code)
        return reply.json()

    async def post(self, url: str, **body: object) -> JSON:
        reply = await self.client.post(url, params={"token": TOKEN}, json=body)
        assert reply.status_code == 200, (url, reply.status_code, reply.text)
        return reply.json()

    async def settled(self, session_id: str) -> JSON:
        await until(lambda: not self.service.session(session_id)["running"])  # type: ignore[index]
        return await self.get(f"/api/sessions/{session_id}")


async def _serve(tmp_path: Path, first: list[AssistantMessage]) -> AsyncIterator[Api]:
    project = tmp_path / "proje"
    project.mkdir()
    scripts = iter([first] + [[AssistantMessage(text="selam")]] * 5)
    service = DesktopService(
        make_session(project, next(scripts)), lambda: make_session(project, next(scripts))
    )
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        yield Api(service, client)
    await service.aclose()


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[Api]:
    """Every task just answers 'selam'."""
    async for api in _serve(tmp_path, [AssistantMessage(text="selam")]):
        yield api


@pytest.fixture
async def writing(tmp_path: Path) -> AsyncIterator[Api]:
    """The first task asks to write `notlar.txt` (so it waits for permission), later ones answer."""
    async for api in _serve(tmp_path, write_script("notlar.txt")):
        yield api


@pytest.mark.anyio
async def test_every_request_needs_the_shells_token(api: Api) -> None:
    assert (await api.client.get("/api/home")).status_code == 403
    assert (await api.client.get("/api/home", params={"token": "yanlis"})).status_code == 403
    assert (await api.client.get("/health", params={"token": TOKEN})).status_code == 200


def test_the_socket_refuses_a_stranger_and_accepts_the_shell(tmp_path: Path) -> None:
    project = tmp_path / "proje"
    project.mkdir()
    service = DesktopService(make_session(project, []), lambda: make_session(project, []))
    with TestClient(create_desktop_app(service, TOKEN), base_url="http://127.0.0.1") as client:
        with pytest.raises(Exception), client.websocket_connect("ws://127.0.0.1/api/events"):  # noqa: B017, PT011
            pass
        with client.websocket_connect(f"ws://127.0.0.1/api/events?token={TOKEN}") as socket:
            service.publish({"type": "sidebar"})
            assert socket.receive_json() == {"type": "sidebar"}


@pytest.mark.anyio
async def test_texts_come_from_the_copy_catalog_and_the_palette_from_the_theme(api: Api) -> None:
    texts = await api.get("/api/texts")
    assert texts["DESKTOP_NAV_HOME"] == copy.DESKTOP_NAV_HOME
    assert texts["DESKTOP_STAGE_LABELS"] == copy.DESKTOP_STAGE_LABELS
    css = (await api.client.get("/theme.css", params={"token": TOKEN})).text
    assert "--accent:" in css and "--add-bg:" in css and "--fill:" in css


@pytest.mark.anyio
async def test_a_task_waits_for_permission_then_writes_and_shows_its_work(writing: Api) -> None:
    started = await writing.post("/api/sessions", text="not yaz")
    session_id = started["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    waiting = await writing.get(f"/api/sessions/{session_id}")
    assert waiting["permission"]["name"] == "write_file"
    assert waiting["permission"]["id"] == 1  # the page answers one card once, by this number
    assert not (writing.service.active / "notlar.txt").exists()  # nothing happens before the answer
    await writing.post(f"/api/sessions/{session_id}/permission", choice="allow")
    done = await writing.settled(session_id)
    assert (writing.service.active / "notlar.txt").read_text(encoding="utf-8") == "içerik\n"
    assert done["messages"][0] == {"kind": "user", "text": "not yaz"}
    assert done["messages"][-1] == {"kind": "agent", "text": "bitti", "step": 2}
    assert [s["n"] for s in done["strip"]] == [0, 1, 2]
    assert done["permission"] is None and done["state"] == "idle"
    assert any(s["key"] == "write" for s in done["stages"])
    assert done["touched"][0]["path"].endswith("notlar.txt")
    # the work shows up as a conversation row that closed with the tool's own outcome
    rows = [m for m in done["messages"] if m["kind"] == "tool"]
    assert len(rows) == 1 and rows[0]["tool"]["target"].endswith("notlar.txt")
    assert rows[0]["tool"]["status"] != "running"
    # opened, the row shows the new file's lines; the snapshot itself carries only its number
    n = rows[0]["tool"]["opens"]
    shown = await writing.get(f"/api/sessions/{session_id}/tool/{n}")
    assert shown["rows"] == [{"kind": "add", "number": 1, "text": "içerik"}]
    gone = await writing.client.get(f"/api/sessions/{session_id}/tool/99", params={"token": TOKEN})
    assert gone.status_code == 404
    assert done["steps"] == len(done["strip"]) - 1 >= 1 and "duration" in done
    assert isinstance(done["interventions"], list)


@pytest.mark.anyio
async def test_a_message_sent_mid_task_is_shown_as_queued_and_can_be_taken_back(
    writing: Api,
) -> None:
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    path = f"/api/sessions/{session_id}"
    assert (await writing.post(f"{path}/send", text="ikinci"))["ok"] is True
    shown = await writing.get(path)
    assert shown["queued"] == ["ikinci"] and shown["task"] == 1
    assert [m["text"] for m in shown["messages"] if m["kind"] == "user"] == ["not yaz"]
    assert (await writing.post(f"{path}/take-back", text="ikinci"))["ok"] is True
    assert (await writing.post(f"{path}/take-back", text="ikinci"))["ok"] is False
    assert (await writing.get(path))["queued"] == []
    await writing.post(f"{path}/permission", choice="deny")
    await writing.settled(session_id)


@pytest.mark.anyio
async def test_start_and_send_report_when_a_message_is_refused(writing: Api) -> None:
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    await writing.post(f"/api/sessions/{session_id}/permission", choice="deny")
    await writing.settled(session_id)

    Tab._reverting.append(writing.service.active)  # pyright: ignore[reportPrivateUsage]
    try:
        assert (await writing.post("/api/sessions", text="geri alınırken"))["id"] is None
        assert (await writing.post(f"/api/sessions/{session_id}/send", text="o da olmaz"))[
            "ok"
        ] is False
    finally:
        Tab._reverting.remove(writing.service.active)  # pyright: ignore[reportPrivateUsage]
    resumed = await writing.post("/api/sessions", text="şimdi")
    assert resumed["id"] is not None
    await writing.settled(resumed["id"])


@pytest.mark.anyio
async def test_start_during_a_revert_does_not_leave_empty_tabs(api: Api) -> None:
    first = (await api.post("/api/sessions", text="ilk görev"))["id"]
    await api.settled(first)
    before = len(api.service.opened)
    Tab._reverting.append(api.service.active)  # pyright: ignore[reportPrivateUsage]
    try:
        for _ in range(3):
            assert (await api.post("/api/sessions", text="geri alınırken"))["id"] is None
        assert len(api.service.opened) == before
        assert all(not entry.tab.blank for entry in api.service.opened)
    finally:
        Tab._reverting.remove(api.service.active)  # pyright: ignore[reportPrivateUsage]
    resumed = (await api.post("/api/sessions", text="şimdi"))["id"]
    assert resumed is not None
    await api.settled(resumed)
    assert len(api.service.opened) == before + 1


@pytest.mark.anyio
async def test_denying_a_permission_leaves_the_file_alone(writing: Api) -> None:
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    await writing.post(f"/api/sessions/{session_id}/permission", choice="deny")
    await writing.settled(session_id)
    assert not (writing.service.active / "notlar.txt").exists()


@pytest.mark.anyio
async def test_sessions_never_see_each_others_context(writing: Api) -> None:
    first = (await writing.post("/api/sessions", text="soru bir"))["id"]
    await until(lambda: writing.service.session(first)["state"] == "waiting")  # type: ignore[index]
    second = (await writing.post("/api/sessions", text="soru iki"))[
        "id"
    ]  # first is busy: a new tab
    assert first != second
    await writing.post(f"/api/sessions/{first}/permission", choice="deny")
    one, two = await writing.settled(first), await writing.settled(second)
    assert "soru iki" not in json.dumps(one) and "soru bir" not in json.dumps(two)
    assert one["logPath"] != two["logPath"]
    assert (
        await writing.client.get("/api/sessions/yok", params={"token": TOKEN})
    ).status_code == 404
    assert (
        await writing.client.get("/api/sessions/yok/review", params={"token": TOKEN})
    ).status_code == 404


@pytest.mark.anyio
async def test_review_lists_the_change_accepts_it_or_puts_the_file_back(writing: Api) -> None:
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    await writing.post(f"/api/sessions/{session_id}/permission", choice="allow")
    await writing.settled(session_id)
    review = await writing.get(f"/api/sessions/{session_id}/review")
    assert [i["path"] for i in review["items"]] == ["notlar.txt"] and review["items"][0][
        "added"
    ] == 1
    assert review["commands"] == "" and review["items"][0]["kept"] is False
    detail = await writing.get(f"/api/sessions/{session_id}/review/file", path="notlar.txt")
    assert [r["kind"] for r in detail["rows"]] == ["add"]
    for keep in (True, False):  # "keep" only marks the file, and can be taken back
        await writing.post(
            f"/api/sessions/{session_id}/review/accept", path="notlar.txt", keep=keep
        )
        again = await writing.get(f"/api/sessions/{session_id}/review")
        assert [i["kept"] for i in again["items"]] == [keep]
        assert writing.service.session(session_id)["changes"] == (0 if keep else 1)  # type: ignore[index]
    rejected = await writing.post(f"/api/sessions/{session_id}/review/reject", path="notlar.txt")
    assert rejected["error"] is None and not (writing.service.active / "notlar.txt").exists()
    again = await writing.get(f"/api/sessions/{session_id}/review")
    assert again["items"] == [] and again["history"][0]["verdict"] == "rejected"


@pytest.mark.anyio
async def test_putting_the_rest_back_spares_the_kept_place_of_a_file(writing: Api) -> None:
    lines = [f"satir {n}\n" for n in range(30)]
    file = writing.service.active / "uzun.txt"
    file.write_bytes("".join(lines).encode())
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    first, second = [*lines], [*lines]
    first[2] = second[2] = "iki\n"
    second[25] = "yirmi bes\n"
    file.write_bytes("".join(second).encode())  # as a shell command of the task would
    await writing.post(f"/api/sessions/{session_id}/permission", choice="allow")
    await writing.settled(session_id)
    url = f"/api/sessions/{session_id}/review"
    item = next(i for i in (await writing.get(url))["items"] if i["path"] == "uzun.txt")
    assert item["hunks"] == 2 and item["keptHunks"] == []
    hunks = (await writing.get(f"{url}/file", path="uzun.txt"))["hunks"]
    await writing.post(f"{url}/accept", path="uzun.txt", hunk=hunks[0])
    item = next(i for i in (await writing.get(url))["items"] if i["path"] == "uzun.txt")
    assert item["keptHunks"] == hunks[:1] and item["kept"] is False
    stale = await writing.post(f"{url}/reject", path="uzun.txt", hunk="yok")
    assert stale["error"] == copy.desktop_reject_failed(copy.DESKTOP_REJECT_STALE)

    assert (await writing.post(f"{url}/reject-rest"))["error"] is None
    assert file.read_bytes() == "".join(first).encode()
    assert not (writing.service.active / "notlar.txt").exists()
    left = (await writing.get(url))["items"]
    assert [(i["path"], i["kept"]) for i in left] == [("uzun.txt", True)]


@pytest.mark.anyio
async def test_the_terminal_runs_the_users_command_and_locks_while_a_task_runs(api: Api) -> None:
    session_id = (await api.post("/api/sessions", text="merhaba"))["id"]
    await api.settled(session_id)
    ran = await api.post(f"/api/sessions/{session_id}/terminal/run", text="echo selam-terminal")
    assert ran["ok"] is True
    await until(lambda: not api.service.terminal(session_id)["yours"][0]["running"])  # type: ignore[index]
    shown = await api.get(f"/api/sessions/{session_id}/terminal")
    assert "selam-terminal" in shown["yours"][0]["output"] and shown["canRun"] is True
    stopped = await api.post(
        f"/api/sessions/{session_id}/terminal/stop", scope="yours", target="u1"
    )
    assert stopped["ok"] in (True, False)  # an ended command has nothing to stop


@pytest.mark.anyio
async def test_the_user_can_delete_finished_terminal_commands_and_ids_are_not_reused(
    api: Api,
) -> None:
    session_id = (await api.post("/api/sessions", text="merhaba"))["id"]
    await api.settled(session_id)
    url = f"/api/sessions/{session_id}/terminal"
    for word in ("bir", "iki", "uc"):
        await api.post(f"{url}/run", text=f"echo {word}")
        await until(lambda: not api.service.terminal(session_id)["yours"][-1]["running"])  # type: ignore[index]
    ids = [c["id"] for c in (await api.get(url))["yours"]]
    assert ids == ["u1", "u2", "u3"]

    deleted = await api.client.delete(f"{url}/yours/u2", params={"token": TOKEN})
    assert deleted.json() == {"ok": True}
    again = await api.client.delete(f"{url}/yours/u2", params={"token": TOKEN})
    assert again.json() == {"ok": False}  # already gone
    shown = await api.get(url)
    assert [c["id"] for c in shown["yours"]] == ["u1", "u3"]
    assert shown["nextId"] == "u4"  # a deleted id is never handed out again

    cleared = await api.client.delete(f"{url}/yours", params={"token": TOKEN})
    assert cleared.json() == {"removed": 2}
    assert (await api.get(url))["yours"] == []
    # the agent's own commands are part of the session log, there is no route that deletes them
    missing = await api.client.delete(f"{url}/yours/c1", params={"token": TOKEN})
    assert missing.json() == {"ok": False}


@pytest.mark.anyio
async def test_the_file_view_stays_inside_the_project(api: Api, tmp_path: Path) -> None:
    (api.service.active / "a.txt").write_text("merhaba", encoding="utf-8")
    (tmp_path / "gizli.txt").write_text("dışarıda", encoding="utf-8")
    (api.service.active / "ikili.bin").write_bytes(b"\0\1\2")
    listing = await api.get("/api/files")
    assert {e["name"] for e in listing["entries"]} >= {"a.txt", "ikili.bin"}
    assert (await api.get("/api/file", path="a.txt"))["text"] == "merhaba"
    assert (await api.get("/api/file", path="ikili.bin"))["text"] is None
    for escape in ("../gizli.txt", "..\\gizli.txt", str(tmp_path / "gizli.txt")):
        assert (await api.get("/api/file", path=escape))["text"] is None
    assert (await api.get("/api/files", path=".."))["entries"] == []


@pytest.mark.anyio
async def test_settings_show_connections_but_never_a_key(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-cok-gizli-anahtar")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-cok-gizli")
    data = await api.get("/api/settings")
    text = json.dumps(data)
    assert "cok-gizli" not in text
    assert all(set(c) == {"name", "label", "ready"} for c in data["connections"])
    assert [t["value"] for t in data["themes"]] == ["dark", "light"]


@pytest.mark.anyio
async def test_the_theme_is_picked_and_pushed_to_the_window(api: Api, tmp_path: Path) -> None:
    api.service._settings_path = tmp_path / "ayar.toml"  # pyright: ignore[reportPrivateUsage]
    queue = api.service.subscribe()
    assert (await api.post("/api/settings/theme", value="light"))["ok"] is True
    assert (await api.post("/api/settings/theme", value="yok-boyle-tema"))["ok"] is False
    assert queue.get_nowait() == {"type": "theme"}
    css = (await api.client.get("/theme.css", params={"token": TOKEN})).text
    assert "color-scheme" in css


@pytest.mark.anyio
async def test_changes_are_pushed_and_the_sidebar_groups_by_state(writing: Api) -> None:
    queue = writing.service.subscribe()
    session_id = (await writing.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    seen: list[JSON] = []
    await until(lambda: seen.extend(_drain(queue)) or any(m.get("type") == "session" for m in seen))
    assert any(m["type"] == "sidebar" for m in seen)
    groups = (await writing.get("/api/sidebar"))["groups"]
    assert [g["key"] for g in groups] == ["waiting"]
    row = groups[0]["rows"][0]
    assert row["id"] == session_id and row["title"] == "not yaz"
    assert (await writing.post("/api/pins", key=row["key"]))["pinned"] is True
    assert (await writing.get("/api/sidebar"))["groups"][0]["key"] == "pinned"
    assert (await writing.get("/api/sidebar", q="olmayan-kelime"))["groups"] == []
    await writing.post(f"/api/sessions/{session_id}/permission", choice="deny")
    await writing.settled(session_id)


def _drain(queue: asyncio.Queue[JSON]) -> list[JSON]:
    out: list[JSON] = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


@pytest.mark.anyio
async def test_a_saved_session_resumes_once_and_a_closed_one_leaves_the_list(api: Api) -> None:
    session_id = (await api.post("/api/sessions", text="ilk görev"))["id"]
    await api.settled(session_id)
    await api.service.reload()
    key = str(api.service.session(session_id)["logPath"])  # type: ignore[index]
    assert (await api.post("/api/sessions/open", key=key))["id"] == session_id  # open: same tab
    closed = await api.client.delete(f"/api/sessions/{session_id}", params={"token": TOKEN})
    assert closed.json() == {"ok": True}
    assert api.service.opened == []
    saved = (await api.get("/api/sidebar"))["groups"]
    assert saved and saved[0]["key"] == "recent"
    resumed = (await api.post("/api/sessions/open", key=saved[0]["rows"][0]["key"]))["id"]
    assert (await api.get(f"/api/sessions/{resumed}"))["messages"][0]["text"] == "ilk görev"
    stranger = await api.client.post(
        "/api/sessions/open", params={"token": TOKEN}, json={"key": "C:/baska/yer.jsonl"}
    )
    assert stranger.status_code == 404


@pytest.mark.anyio
async def test_projects_open_only_where_the_window_can_and_never_remove_one_in_use(
    tmp_path: Path,
) -> None:
    one, two = tmp_path / "bir", tmp_path / "iki"
    one.mkdir()
    two.mkdir()
    file = tmp_path / "projeler.json"
    service = DesktopService(
        make_session(one, []),
        lambda: make_session(one, []),
        make_session_in=lambda root: make_session(root, [AssistantMessage(text="selam")]),
        projects_file=file,
    )
    app = create_desktop_app(service, TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:35355"
    ) as http:
        api = Api(service, http)
        assert (await api.post("/api/projects/open", path=str(tmp_path / "yok")))["ok"] is False
        assert (await api.post("/api/projects/open", path=str(two)))["ok"] is True
        view = await api.get("/api/projects")
        assert {p["name"]: p["active"] for p in view["projects"]} == {"bir": False, "iki": True}
        assert {p["meta"] for p in view["projects"]} == {"henüz görev yok"}
        assert (await api.post("/api/projects/remove", path=str(two)))["ok"] is False  # active
        assert (await api.post("/api/projects/remove", path=str(one)))["ok"] is True
        started = await api.post("/api/sessions", text="iki içinde")
        assert (await api.get(f"/api/sessions/{started['id']}"))["path"] == str(two.resolve())
        await api.settled(started["id"])
    assert json.loads(file.read_text(encoding="utf-8"))  # the list was written
    await service.aclose()


@pytest.mark.anyio
async def test_an_open_task_is_listed_while_it_wants_something(writing: Api) -> None:
    session_id = (await writing.post("/api/sessions", text="notlar yaz"))["id"]
    await until(lambda: writing.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    (row,) = (await writing.get("/api/tasks"))["open"]
    assert (row["id"], row["state"], row["text"]) == (session_id, "ask", "notlar yaz")
    assert "notlar.txt" in row["sub"] and row["time"]

    await writing.post(f"/api/sessions/{session_id}/permission", choice="allow")
    await writing.settled(session_id)
    await writing.service.reload()
    review = writing.service.opened[0].tab.review  # this session keeps no checkpoints: made here
    review.items = [FileChange("notlar.txt", "A", None, "içerik")]
    tasks = writing.service.tasks()
    (row,) = tasks["open"]
    assert (row["state"], row["sub"]) == ("review", "1 dosya bakmanı bekliyor")
    assert row["steps"] >= 2
    assert tasks["done"] == []  # the same task is not listed twice

    review.items = []  # decided
    tasks = await writing.get("/api/tasks")
    assert tasks["open"] == [] and [t["state"] for t in tasks["done"]] == ["done"]


@pytest.mark.anyio
async def test_home_tasks_memory_and_customizations_read_the_real_project(api: Api) -> None:
    session_id = (await api.post("/api/sessions", text="selam ver"))["id"]
    await api.settled(session_id)
    await api.service.reload()
    home = await api.get("/api/home")
    assert home["permission"] == copy.PERM_ASK and home["layers"] and "luna" in home["model"]
    assert home["project"]["path"] == str(api.service.active)
    tasks = await api.get("/api/tasks")
    assert tasks["open"] == []  # an open session that wants nothing is only in the sidebar
    (done,) = tasks["done"]
    assert (done["text"], done["state"], done["id"]) == ("selam ver", "done", None)
    assert done["sub"].startswith("bugün") and done["steps"] == 1 and done["time"]
    (here,) = (await api.get("/api/projects"))["projects"]
    assert here["active"] and here["meta"] == "1 görev · son bugün"
    memory = await api.get("/api/memory")
    assert memory["notes"] == [] and memory["note"]
    custom = await api.get("/api/customizations")
    assert set(custom) >= {"skills", "instructions", "hooks"}


# ------------------------------------------------------------------ connections (provider sign-in)

SECRET = "sk-deneme-0123456789abcdef"  # a made-up key: never a real one


@pytest.fixture
def credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keys and the ChatGPT login go to a folder of the test, never to the user's own files."""
    from openhood.llm import providers
    from openhood.llm.providers import PROVIDERS

    auth = tmp_path / "auth.json"
    monkeypatch.setattr("openhood.llm.credentials.AUTH_PATH", auth)
    monkeypatch.setattr(providers, "CHATGPT_CREDENTIALS", tmp_path / "chatgpt.json")
    monkeypatch.setattr("openhood.cli.commands.CHATGPT_CREDENTIALS", tmp_path / "chatgpt.json")
    for provider in PROVIDERS.values():
        if provider.api_key_env:
            monkeypatch.delenv(provider.api_key_env, raising=False)
    return auth


def link_of(data: JSON, name: str) -> JSON:
    return next(item for item in data["items"] if item["name"] == name)


@pytest.mark.anyio
async def test_a_key_is_saved_and_the_window_only_ever_sees_that_it_is_connected(
    api: Api, credentials: Path
) -> None:
    assert link_of(await api.get("/api/connections"), "deepseek")["source"] == ""
    reply = await api.post("/api/connections/deepseek/key", key=f"  {SECRET}  ")
    assert reply["ok"] is True
    after = await api.get("/api/connections")
    assert link_of(after, "deepseek") == {
        "name": "deepseek",
        "label": link_of(after, "deepseek")["label"],
        "title": copy.DESKTOP_CONN_NAMES["deepseek"],
        "blurb": copy.DESKTOP_CONN_BLURBS["deepseek"],
        "kind": "key",
        "ready": True,
        "source": "file",
    }
    assert SECRET in credentials.read_text(encoding="utf-8")  # kept on this computer
    for text in (json.dumps(reply), json.dumps(after), json.dumps(await api.get("/api/settings"))):
        assert SECRET not in text  # and never sent to the window


@pytest.mark.anyio
async def test_a_wrong_key_is_not_kept_and_bad_input_changes_nothing(
    tmp_path: Path, credentials: Path
) -> None:
    async def rejecting(provider: Provider) -> list[ModelInfo]:
        raise LLMError("401 Unauthorized", status=401)

    project = tmp_path / "proje"
    project.mkdir()
    session = make_session(project, [], load_models=rejecting)
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        api = Api(service, client)
        refused = await api.post("/api/connections/deepseek/key", key=SECRET)
        assert refused["ok"] is False and SECRET not in json.dumps(refused)
        assert not credentials.exists() or SECRET not in credentials.read_text(encoding="utf-8")
        assert link_of(await api.get("/api/connections"), "deepseek")["ready"] is False
        for bad in ("", "   ", "iki parca anahtar"):
            assert (await api.post("/api/connections/deepseek/key", key=bad))["ok"] is False
        assert (await api.post("/api/connections/yok-boyle/key", key=SECRET))["ok"] is False
        assert (await api.post("/api/connections/ollama/key", key=SECRET))[
            "ok"
        ] is False  # no key kind
        assert (await api.post("/api/connections/chatgpt/key", key=SECRET))["ok"] is False
    await service.aclose()


@pytest.mark.anyio
async def test_disconnecting_removes_the_key_and_tells_the_window(
    api: Api, credentials: Path
) -> None:
    await api.post("/api/connections/deepseek/key", key=SECRET)
    queue = api.service.subscribe()
    assert (await api.post("/api/connections/deepseek/disconnect"))["ok"] is True
    assert link_of(await api.get("/api/connections"), "deepseek")["ready"] is False
    assert SECRET not in credentials.read_text(encoding="utf-8")
    assert {"type": "connections"} in [queue.get_nowait() for _ in range(queue.qsize())]
    assert (await api.post("/api/connections/yok-boyle/disconnect"))["ok"] is False


@pytest.mark.anyio
async def test_the_chatgpt_login_waits_in_the_background_and_reports_when_it_is_done(
    tmp_path: Path, credentials: Path
) -> None:
    release = asyncio.Event()

    async def browser_login(on_url: Callable[[str], None]) -> str | None:
        await release.wait()
        (tmp_path / "chatgpt.json").write_text("{}", encoding="utf-8")
        return "ben@ornek.com"

    project = tmp_path / "proje"
    project.mkdir()
    session = make_session(project, [], login=browser_login)
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        api = Api(service, client)
        queue = service.subscribe()
        assert (await api.post("/api/connections/chatgpt/login"))["ok"] is True  # returns at once
        waiting = await api.get("/api/connections")
        assert waiting["login"]["state"] == "waiting" and waiting["login"]["message"]
        assert (await api.post("/api/connections/chatgpt/login"))["ok"] is False  # one at a time
        release.set()
        await until(lambda: service.connections()["login"]["state"] == "idle")
        done = await api.get("/api/connections")
        assert "ben@ornek.com" in done["login"]["message"]
        assert link_of(done, "chatgpt")["ready"] is True
        assert {"type": "connections"} in [queue.get_nowait() for _ in range(queue.qsize())]
    await service.aclose()


@pytest.mark.anyio
async def test_a_failed_login_leaves_a_plain_message_and_the_window_unblocked(
    tmp_path: Path, credentials: Path
) -> None:
    async def broken(on_url: Callable[[str], None]) -> str | None:
        raise TimeoutError("bekleme bitti")

    project = tmp_path / "proje"
    project.mkdir()
    session = make_session(project, [], login=broken)
    service = DesktopService(session, lambda: session)
    service.start_login()
    await until(lambda: service.connections()["login"]["state"] == "idle")
    assert service.connections()["login"]["message"]
    assert link_of(service.connections(), "chatgpt")["ready"] is False
    assert service.start_login()["ok"] is True  # and it can be tried again
    await service.aclose()


@pytest.mark.anyio
async def test_connections_need_the_token(api: Api) -> None:
    for method, url in (
        ("GET", "/api/connections"),
        ("POST", "/api/connections/deepseek/key"),
        ("POST", "/api/connections/deepseek/disconnect"),
        ("POST", "/api/connections/chatgpt/login"),
    ):
        reply = await api.client.request(method, url, json={"key": SECRET})
        assert reply.status_code == 403


# ------------------------------------------------------------------ inside and meter


async def started(api: Api) -> str:
    return (await api.post("/api/sessions", text="merhaba"))["id"]


@pytest.mark.anyio
async def test_inside_lists_what_the_model_gets_with_a_token_estimate_for_each_part(
    api: Api,
) -> None:
    session_id = await started(api)
    await api.settled(session_id)
    inside = await api.get(f"/api/sessions/{session_id}/inside")
    assert inside["sections"], "the instruction sections are listed"
    assert all(s["tokens"] >= 0 and s["label"] and s["name"] for s in inside["sections"])
    assert inside["tools"] and all("name" in t and t["tokens"] > 0 for t in inside["tools"])
    parts = sum(s["tokens"] for s in inside["sections"]) + sum(t["tokens"] for t in inside["tools"])
    assert inside["fixed"] == parts
    assert inside["layers"] and {"name", "title", "on"} <= set(inside["layers"][0])
    assert inside["context"] is not None  # at least the estimate: the fixed load is never zero
    assert inside["estimated"] is True  # the scripted model reports no token count


@pytest.mark.anyio
async def test_closing_a_layer_makes_the_fixed_load_smaller(api: Api) -> None:
    session_id = await started(api)
    await api.settled(session_id)
    before = await api.get(f"/api/sessions/{session_id}/inside")
    on = [layer["name"] for layer in before["layers"] if layer["on"]]
    assert on, "the files preset has an open layer"
    changed = await api.client.post(
        "/api/settings/layers", params={"token": TOKEN, "session": session_id}, json={"on": on[1:]}
    )
    assert changed.status_code == 200
    after = await api.get(f"/api/sessions/{session_id}/inside")
    assert {layer["name"]: layer["on"] for layer in after["layers"]}[on[0]] is False
    assert after["fixed"] <= before["fixed"]


@pytest.mark.anyio
async def test_the_meter_gives_tokens_cost_and_never_blocks_on_missing_limits(api: Api) -> None:
    session_id = await started(api)
    await api.settled(session_id)
    meter = await api.get(f"/api/sessions/{session_id}/meter")
    assert set(meter) == {
        "context",
        "marks",
        "tokens",
        "cost",
        "tokensPartial",
        "costPartial",
        "leader",
        "crew",
        "limits",
    }
    assert isinstance(meter["limits"], list)  # empty is fine: the plan is unknown


@pytest.mark.anyio
async def test_the_meter_and_inside_need_a_known_session_and_the_token(api: Api) -> None:
    for part in ("inside", "meter"):
        reply = await api.client.get(f"/api/sessions/yok/{part}", params={"token": TOKEN})
        assert reply.status_code == 404
        reply = await api.client.get(f"/api/sessions/yok/{part}")
        assert reply.status_code == 403


# ------------------------------------------------------------------ timeline


async def written(api: Api) -> str:
    session_id = (await api.post("/api/sessions", text="not yaz"))["id"]
    await until(lambda: api.service.session(session_id)["state"] == "waiting")  # type: ignore[index]
    await api.post(f"/api/sessions/{session_id}/permission", choice="allow")
    await api.settled(session_id)
    return session_id


@pytest.mark.anyio
async def test_the_timeline_shows_the_task_its_file_and_its_diff(writing: Api) -> None:
    session_id = await written(writing)
    timeline = await writing.get(f"/api/sessions/{session_id}/timeline")
    assert timeline["available"] is True and timeline["busy"] is False
    step = timeline["steps"][0]
    assert (step["index"], step["label"], step["latest"]) == (0, "not yaz", True)
    assert step["files"] == [
        {"path": "notlar.txt", "code": "A", "status": step["files"][0]["status"]}
    ]
    assert step["restoreText"] and step["time"]
    detail = await writing.get(
        f"/api/sessions/{session_id}/timeline/file", index="0", path="notlar.txt"
    )
    assert detail["path"] == "notlar.txt" and detail["rows"]
    assert timeline["note"] == ""  # nothing was lost: no explanation


@pytest.mark.anyio
async def test_the_timeline_says_in_one_sentence_why_a_resumed_one_is_short(writing: Api) -> None:
    session_id = await written(writing)
    points = writing.service._entry(session_id).tab.session.checkpoints  # type: ignore[union-attr]  # pyright: ignore[reportPrivateUsage]
    assert points is not None
    for problem, text in copy.DESKTOP_TIMELINE_RESTORE_PROBLEMS.items():
        points.restore_problem = problem
        timeline = await writing.get(f"/api/sessions/{session_id}/timeline")
        assert timeline["note"] == text and text.count(".") == 1


@pytest.mark.anyio
async def test_putting_the_rest_back_leaves_what_the_user_kept(writing: Api) -> None:
    session_id = await written(writing)
    folder, base = writing.service.active, f"/api/sessions/{session_id}/review"
    (folder / "diger.txt").write_text("x", encoding="utf-8")
    assert len((await writing.get(base))["items"]) == 2
    await writing.post(f"{base}/accept", path="notlar.txt")
    assert (await writing.post(f"{base}/reject-rest"))["error"] is None
    assert (folder / "notlar.txt").exists() and not (folder / "diger.txt").exists()
    assert [(i["path"], i["kept"]) for i in (await writing.get(base))["items"]] == [
        ("notlar.txt", True)
    ]


def test_the_harness_share_counts_layers_and_saved_tokens() -> None:
    view, now = SessionView(), datetime.now(UTC)
    assert _harness_share(view) is None
    view.apply(TaskStarted(task="a", timestamp=now))
    view.apply(ModelStarted(step=1, timestamp=now))
    for layer in ("loop_guard", "loop_guard", "compaction"):
        view.apply(
            HarnessIntervened(step=1, layer=layer, action="start", summary="s", timestamp=now)
        )
    view.apply(
        ContextCompacted(
            step=1,
            trigger="auto",
            tokens_before=90_000,
            tokens_after=12_000,
            summary="s",
            timestamp=now,
        )
    )
    share = _harness_share(view)
    assert share is not None and "1 adımından 1" in share["text"]
    assert [(r["layer"], r["count"], r["effect"]) for r in share["layers"]] == [
        ("loop_guard", 2, ""),
        ("compaction", 1, "−78 bin token"),
    ]


@pytest.mark.anyio
async def test_going_back_to_a_task_removes_its_files_and_tells_the_model(writing: Api) -> None:
    session_id = await written(writing)
    folder = writing.service.active
    assert (folder / "notlar.txt").exists()
    reply = await writing.post(f"/api/sessions/{session_id}/timeline/restore", index=0)
    assert reply["ok"] is True and reply["text"]
    assert not (folder / "notlar.txt").exists()
    assert (await writing.get(f"/api/sessions/{session_id}/timeline"))["steps"] == []
    notes = writing.service._entry(session_id).tab.session.agent.notes  # type: ignore[union-attr]  # pyright: ignore[reportPrivateUsage]
    assert any("rolled the project folder back" in note for note in notes)
    assert (await writing.get(f"/api/sessions/{session_id}/review"))["items"] == []


@pytest.mark.anyio
async def test_going_back_says_what_stayed_and_keeps_the_task(
    writing: Api, tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    folder, outside = writing.service.active, tmp_path / "disarida"
    outside.mkdir()
    (folder / ".gitignore").write_text("*.db\n", encoding="utf-8")
    dir_link(outside, folder / "veri")
    dir_link(outside, folder / "ortak")
    session_id = await written(writing)
    remove_link(folder / "veri")
    (folder / "veri").mkdir()
    (folder / "veri" / "tek-kopya.db").write_text("x", encoding="utf-8")

    reply = await writing.post(f"/api/sessions/{session_id}/timeline/restore", index=0)

    assert reply["ok"] is False
    assert copy.undo_skipped([("veri", "occupied")]) in reply["text"]
    assert copy.undo_uncovered(["ortak"]) in reply["text"]
    assert not (folder / "notlar.txt").exists()  # the rest went back
    assert (folder / "veri" / "tek-kopya.db").exists()
    assert len((await writing.get(f"/api/sessions/{session_id}/timeline"))["steps"]) == 1
    notes = writing.service._entry(session_id).tab.session.agent.notes  # type: ignore[union-attr]  # pyright: ignore[reportPrivateUsage]
    assert any("could NOT be put back" in note and "`veri`" in note for note in notes)

    again = await writing.post(f"/api/sessions/{session_id}/timeline/restore", index=0)
    assert again["ok"] is False
    assert again["text"].startswith(copy.undo_dropped([("veri", "occupied")]))
    assert (await writing.get(f"/api/sessions/{session_id}/timeline"))["steps"] == []


@pytest.mark.anyio
@pytest.mark.skipif(sys.platform != "win32", reason="open files can be deleted elsewhere")
async def test_going_back_waits_for_a_file_that_a_program_has_open(writing: Api) -> None:
    session_id = await written(writing)
    note = writing.service.active / "notlar.txt"
    url = f"/api/sessions/{session_id}/timeline"
    with note.open(encoding="utf-8"):
        for _ in range(2):
            reply = await writing.post(f"{url}/restore", index=0)
            assert reply["ok"] is False
            assert copy.undo_skipped([("notlar.txt", "in_use")]) in reply["text"]
            assert "kapatınca" in reply["text"] and len((await writing.get(url))["steps"]) == 1
    assert (await writing.post(f"{url}/restore", index=0))["ok"] is True
    assert not note.exists() and (await writing.get(url))["steps"] == []


@pytest.mark.anyio
async def test_going_back_to_an_unknown_task_changes_nothing(writing: Api) -> None:
    session_id = await written(writing)
    reply = await writing.post(f"/api/sessions/{session_id}/timeline/restore", index=9)
    assert reply["ok"] is False
    assert (writing.service.active / "notlar.txt").exists()
    other = await writing.post("/api/sessions/yok/timeline/restore", index=0)
    assert other["ok"] is False
    for url in ("timeline", "timeline/file"):
        got = await writing.client.get(
            f"/api/sessions/yok/{url}", params={"token": TOKEN, "index": 0, "path": "x"}
        )
        assert got.status_code == 404


# ------------------------------------------------------------------ layer experiment


@pytest.fixture
async def comparing(tmp_path: Path) -> AsyncIterator[Api]:
    """A service that can build a session in any folder, as the real one does."""
    project = tmp_path / "proje"
    project.mkdir()
    (project / "a.txt").write_text("asıl", encoding="utf-8")
    service = DesktopService(
        make_session(project, [AssistantMessage(text="selam")]),
        lambda: make_session(project, [AssistantMessage(text="selam")]),
        make_session_in=lambda root: make_session(root, write_script("x.txt")),
    )
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        yield Api(service, client)
    await service.aclose()


async def open_inside(api: Api) -> tuple[str, list[str]]:
    session_id = await started(api)
    await api.settled(session_id)
    inside = await api.get(f"/api/sessions/{session_id}/inside")
    return session_id, [layer["name"] for layer in inside["layers"] if layer["on"]]


@pytest.mark.anyio
async def test_a_comparison_runs_both_arms_in_copies_and_leaves_the_project_alone(
    comparing: Api,
) -> None:
    session_id, on = await open_inside(comparing)
    project = comparing.service.active
    started_ = await comparing.post(
        f"/api/sessions/{session_id}/compare", task="x yaz", layers=on[1:], check="exit 0"
    )
    assert started_["ok"] is True
    cid = started_["id"]
    await until(lambda: not comparing.service.compare(cid)["running"], seconds=20)  # type: ignore[index]
    done = await comparing.get(f"/api/compare/{cid}")
    a, b = done["arms"]
    assert (a["key"], b["key"]) == ("a", "b") and a["state"] == b["state"] == "done"
    assert a["steps"] >= 1 and b["steps"] >= 1
    assert [f["path"] for f in a["files"]] == ["x.txt"] == [f["path"] for f in b["files"]]
    assert a["check"] == {"ok": True, "output": ""} == b["check"]
    assert done["layerDiff"] == {"onlyA": [on[0]], "onlyB": []}
    assert not (project / "x.txt").exists()  # the project itself was never touched
    assert (project / "a.txt").read_text(encoding="utf-8") == "asıl"
    detail = await comparing.get(f"/api/compare/{cid}/file", arm="b", path="x.txt")
    assert detail["rows"]
    assert (
        await comparing.client.get(
            f"/api/compare/{cid}/file", params={"token": TOKEN, "arm": "b", "path": "yok"}
        )
    ).status_code == 404


@pytest.mark.anyio
async def test_a_comparison_pushes_its_progress_and_says_whether_the_setups_differ(
    comparing: Api,
) -> None:
    session_id, on = await open_inside(comparing)
    queue = comparing.service.subscribe()
    cid = (
        await comparing.post(
            f"/api/sessions/{session_id}/compare", task="x yaz", layers=on[1:], check=""
        )
    )["id"]
    await until(lambda: not comparing.service.compare(cid)["running"], seconds=20)  # type: ignore[index]
    await asyncio.sleep(0.5)  # the last push is held back a moment
    pushed: list[dict[str, object]] = []
    while not queue.empty():
        pushed.append(queue.get_nowait())
    assert {"type": "compare", "id": cid} in pushed
    view = await comparing.get(f"/api/compare/{cid}")
    assert isinstance(view["sameSetup"], bool)  # both arms were built, so it is known


@pytest.mark.anyio
async def test_closing_a_comparison_deletes_its_copies(comparing: Api) -> None:
    session_id, on = await open_inside(comparing)
    cid = (
        await comparing.post(
            f"/api/sessions/{session_id}/compare", task="x yaz", layers=on[1:], check=""
        )
    )["id"]
    await until(lambda: not comparing.service.compare(cid)["running"], seconds=20)  # type: ignore[index]
    roots = [arm.root for arm in comparing.service._comparisons[cid].arms]  # pyright: ignore[reportPrivateUsage]
    assert all(root.exists() for root in roots)
    reply = await comparing.client.delete(f"/api/compare/{cid}", params={"token": TOKEN})
    assert reply.json() == {"ok": True}
    assert not any(root.exists() for root in roots)
    assert (
        await comparing.client.delete(f"/api/compare/{cid}", params={"token": TOKEN})
    ).json() == {"ok": False}


@pytest.mark.anyio
async def test_a_comparison_refuses_what_it_cannot_run(comparing: Api) -> None:
    session_id, on = await open_inside(comparing)
    url = f"/api/sessions/{session_id}/compare"
    for body in (
        {"task": "x yaz", "layers": on},  # same layers on both arms
        {"task": "x yaz", "layers": ["yok-boyle-katman"]},
        {"task": "   ", "layers": on[1:]},
    ):
        assert (await comparing.post(url, **body))["ok"] is False
    assert (await comparing.post("/api/sessions/yok/compare", task="x", layers=on[1:]))[
        "ok"
    ] is False
    assert comparing.service.compare("yok") is None
    assert comparing.service.stop_compare("yok") is False


@pytest.mark.anyio
async def test_a_project_too_large_to_copy_leaves_a_plain_reason(
    comparing: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.cli.desktop.compare.MAX_COPY_BYTES", 3)
    session_id, on = await open_inside(comparing)
    cid = (
        await comparing.post(
            f"/api/sessions/{session_id}/compare", task="x yaz", layers=on[1:], check=""
        )
    )["id"]
    await until(lambda: not comparing.service.compare(cid)["running"], seconds=10)  # type: ignore[index]
    arms = (await comparing.get(f"/api/compare/{cid}"))["arms"]
    assert [arm["state"] for arm in arms] == ["error", "error"]
    assert arms[0]["problem"] == copy.DESKTOP_COMPARE_TOO_LARGE


@pytest.mark.anyio
async def test_comparison_endpoints_need_the_token(comparing: Api) -> None:
    for method, url in (
        ("POST", "/api/sessions/x/compare"),
        ("GET", "/api/compare/x"),
        ("GET", "/api/compare/x/file"),
        ("POST", "/api/compare/x/stop"),
        ("DELETE", "/api/compare/x"),
    ):
        reply = await comparing.client.request(method, url, json={"task": "x", "layers": []})
        assert reply.status_code == 403


@pytest.mark.anyio
async def test_an_isolated_session_never_writes_the_users_saved_choices(tmp_path: Path) -> None:
    saved: list[ChatSession] = []
    project = tmp_path / "proje"
    project.mkdir()
    session = make_session(project, [], save_choice=saved.append)
    await session.run("/effort default")
    assert len(saved) == 1  # a normal session saves its choice
    session.isolate()
    await session.run("/effort default")
    assert len(saved) == 1


@pytest.mark.anyio
async def test_a_service_that_cannot_build_sessions_elsewhere_refuses_a_comparison(
    api: Api,
) -> None:
    session_id = await started(api)
    reply = await api.post(f"/api/sessions/{session_id}/compare", task="x", layers=[])
    assert reply["ok"] is False and reply["text"] == copy.DESKTOP_COMPARE_UNAVAILABLE


def test_every_provider_has_a_card_name_and_a_one_line_description() -> None:
    from openhood.llm.providers import PROVIDERS

    for name in PROVIDERS:
        assert copy.DESKTOP_CONN_NAMES.get(name), name
        assert copy.DESKTOP_CONN_BLURBS.get(name), name


def test_the_step_line_uses_cost_then_tokens_and_marks_one_clear_peak() -> None:
    from openhood.cli.desktop.inside import step_series

    by_cost = step_series([(1, 0.01, 100), (2, 0.05, 900), (3, 0.02, 300)])
    assert by_cost["basis"] == "cost"
    assert by_cost["peak"] == {
        "n": 2,
        "text": "$0.05",
        "label": copy.desktop_peak_text("cost", 2, "$0.05"),
    }
    assert [p["value"] for p in by_cost["points"]] == [0.01, 0.05, 0.02]  # type: ignore[attr-defined,index]

    # No price anywhere (or all zero): tokens decide, and the line says so by its basis.
    by_tokens = step_series([(1, None, 1200), (2, 0.0, 3400)])
    assert by_tokens["basis"] == "tokens"
    assert by_tokens["peak"] == {
        "n": 2,
        "text": "3.400",
        "label": copy.desktop_peak_text("tokens", 2, "3.400"),
    }

    # Nothing known: nothing drawn and nothing marked.
    assert step_series([(1, None, None), (2, 0.0, None)]) == {
        "basis": None,
        "points": [],
        "peak": None,
    }
    assert step_series([]) == {"basis": None, "points": [], "peak": None}

    # One step, or a tie at the top, marks nobody.
    assert step_series([(1, 0.02, None)])["peak"] is None
    assert step_series([(1, 0.02, None), (2, 0.02, None)])["peak"] is None


@pytest.mark.anyio
async def test_a_comparison_arm_that_asks_a_question_is_not_left_waiting(tmp_path: Path) -> None:
    """Nobody can answer inside a comparison: the arm gets the no-answer reply and goes on."""
    project = tmp_path / "proje"
    project.mkdir()
    ask = ToolCall(id="q1", name="ask_user", arguments=json.dumps({"question": "B nedir?"}))
    script = [AssistantMessage(tool_calls=(ask,)), AssistantMessage(text="varsayımla bitirdim")]
    service = DesktopService(
        make_session(project, [AssistantMessage(text="selam")]),
        lambda: make_session(project, [AssistantMessage(text="selam")]),
        make_session_in=lambda root: make_session(root, list(script)),
    )
    transport = httpx.ASGITransport(app=create_desktop_app(service, TOKEN))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        api = Api(service, client)
        session_id, on = await open_inside(api)
        cid = (
            await api.post(
                f"/api/sessions/{session_id}/compare",
                task="belirsiz",
                layers=[*on, "ask_user"],
                check="",
            )
        )["id"]
        await until(lambda: not service.compare(cid)["running"], seconds=15)  # type: ignore[index]
        arms = (await api.get(f"/api/compare/{cid}"))["arms"]
        assert [arm["state"] for arm in arms] == ["done", "done"]
        assert all("varsayımla bitirdim" in arm["answer"] for arm in arms)
    await service.aclose()


def test_the_sidecar_app_cannot_be_built_without_a_token(tmp_path: Path) -> None:
    service = _bare_service(tmp_path)
    with pytest.raises(ValueError):
        create_desktop_app(service, "")


@pytest.mark.anyio
async def test_a_web_page_cannot_drive_the_sidecar(tmp_path: Path) -> None:
    service = _bare_service(tmp_path)
    app = create_desktop_app(service, TOKEN, 35355)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        window = {"origin": "null"}
        assert (
            await client.get("/health", params={"token": TOKEN}, headers=window)
        ).status_code == 200
        web = {"origin": "http://evil.example"}
        assert (
            await client.get("/health", params={"token": TOKEN}, headers=web)
        ).status_code == 403
        rebound = {"host": "evil.example:35355"}
        assert (
            await client.get("/health", params={"token": TOKEN}, headers=rebound)
        ).status_code == 403
        # the preflight of a foreign page is not answered with permission
        asked = {
            "origin": "http://evil.example",
            "access-control-request-method": "POST",
            "access-control-request-headers": "content-type",
        }
        reply = await client.options("/api/sessions", headers=asked)
        assert reply.headers.get("access-control-allow-origin") is None
        mine = {**asked, "origin": "null"}
        reply = await client.options("/api/sessions", headers=mine)
        assert reply.headers.get("access-control-allow-origin") == "null"


def test_the_event_socket_refuses_a_foreign_origin(tmp_path: Path) -> None:
    from starlette.websockets import WebSocketDisconnect

    service = _bare_service(tmp_path)
    app = create_desktop_app(service, TOKEN)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for origin in ("http://evil.example", "https://evil.example"):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(
                    f"ws://127.0.0.1/api/events?token={TOKEN}", headers={"origin": origin}
                ),
            ):
                pass
        with client.websocket_connect(
            f"ws://127.0.0.1/api/events?token={TOKEN}", headers={"origin": "file://"}
        ):
            pass


def _bare_service(tmp_path: Path) -> DesktopService:
    project = tmp_path / "proje"
    project.mkdir(exist_ok=True)
    return DesktopService(make_session(project, []), lambda: make_session(project, []))


def test_the_file_view_never_shows_secret_files_and_a_home_or_root_is_no_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))
    (tmp_path / "ev").mkdir()
    service = _bare_service(tmp_path)
    project = tmp_path / "proje"
    (project / ".ssh").mkdir()
    (project / ".ssh" / "config").write_text("Host x", encoding="utf-8")
    (project / ".env").write_text("KEY=1", encoding="utf-8")
    (project / ".env.local").write_text("KEY=2", encoding="utf-8")
    (project / ".env.example").write_text("KEY=", encoding="utf-8")
    (project / "sunucu.pem").write_text("-----BEGIN", encoding="utf-8")
    (project / "notlar.txt").write_text("selam", encoding="utf-8")
    for secret in (".ssh/config", ".env", ".env.local", "sunucu.pem"):
        assert service.file_text(secret) == {"text": None, "note": copy.DESKTOP_TREE_SECRET}
    assert service.file_text("notlar.txt")["text"] == "selam"
    assert service.file_text(".env.example")["text"] == "KEY="

    assert service.open_project("/") is False
    assert service.open_project(str(tmp_path / "ev")) is False


@pytest.mark.anyio
async def test_a_slow_window_drops_stale_session_snapshots_not_the_queue(tmp_path: Path) -> None:
    service = _bare_service(tmp_path)
    queue = service.subscribe()
    for number in range(queue.maxsize * 3):
        service.publish({"type": "session", "id": "a", "data": number})
    assert queue.qsize() <= queue.maxsize
    service.publish({"type": "sidebar"})
    last: JSON = {}
    while not queue.empty():
        last = queue.get_nowait()
    assert last == {"type": "sidebar"}
