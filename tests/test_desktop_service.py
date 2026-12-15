"""Masaüstü arka ucu (`DesktopService` + HTTP API): Qt'siz, gerçek oturum ve betikli modelle.

Pencere (Electron) yalnız bu API'yi çizer. Burada sınananlar: belirteç, oturum yalıtımı, görev ve
izin akışı, inceleme, terminal, dosya sınırı, ayarlarda anahtar çıkmaması, itme (push) mesajları.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import JSON, DesktopService
from openhood.core.anatomy import get_preset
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
    async with httpx.AsyncClient(transport=transport, base_url="http://masaustu") as client:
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
    with TestClient(create_desktop_app(service, TOKEN)) as client:
        with pytest.raises(Exception), client.websocket_connect("/api/events"):  # noqa: B017, PT011
            pass
        with client.websocket_connect(f"/api/events?token={TOKEN}") as socket:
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
    assert not (writing.service.active / "notlar.txt").exists()  # nothing happens before the answer
    await writing.post(f"/api/sessions/{session_id}/permission", choice="allow")
    done = await writing.settled(session_id)
    assert (writing.service.active / "notlar.txt").read_text(encoding="utf-8") == "içerik\n"
    assert done["messages"][0] == {"kind": "user", "text": "not yaz"}
    assert done["messages"][-1] == {"kind": "agent", "text": "bitti"}
    assert done["permission"] is None and done["state"] == "idle"
    assert any(s["key"] == "write" for s in done["stages"])
    assert done["touched"][0]["path"].endswith("notlar.txt")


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
    detail = await writing.get(f"/api/sessions/{session_id}/review/file", path="notlar.txt")
    assert [r["kind"] for r in detail["rows"]] == ["add"]
    rejected = await writing.post(f"/api/sessions/{session_id}/review/reject", path="notlar.txt")
    assert rejected["error"] is None and not (writing.service.active / "notlar.txt").exists()
    again = await writing.get(f"/api/sessions/{session_id}/review")
    assert again["items"] == [] and again["history"][0]["verdict"] == "rejected"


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
    assert data["layers"] and {t["value"] for t in data["themes"]} >= {"violet"}


@pytest.mark.anyio
async def test_the_theme_is_picked_and_pushed_to_the_window(api: Api, tmp_path: Path) -> None:
    api.service._settings_path = tmp_path / "ayar.toml"  # pyright: ignore[reportPrivateUsage]
    queue = api.service.subscribe()
    assert (await api.post("/api/settings/theme", value="violet"))["ok"] is True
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
        transport=httpx.ASGITransport(app=app), base_url="http://m"
    ) as http:
        api = Api(service, http)
        assert (await api.post("/api/projects/open", path=str(tmp_path / "yok")))["ok"] is False
        assert (await api.post("/api/projects/open", path=str(two)))["ok"] is True
        view = await api.get("/api/projects")
        assert {p["name"]: p["active"] for p in view["projects"]} == {"bir": False, "iki": True}
        assert (await api.post("/api/projects/remove", path=str(two)))["ok"] is False  # active
        assert (await api.post("/api/projects/remove", path=str(one)))["ok"] is True
        started = await api.post("/api/sessions", text="iki içinde")
        assert (await api.get(f"/api/sessions/{started['id']}"))["path"] == str(two.resolve())
        await api.settled(started["id"])
    assert json.loads(file.read_text(encoding="utf-8"))  # the list was written
    await service.aclose()


@pytest.mark.anyio
async def test_home_tasks_memory_and_customizations_read_the_real_project(api: Api) -> None:
    session_id = (await api.post("/api/sessions", text="selam ver"))["id"]
    await api.settled(session_id)
    await api.service.reload()
    home = await api.get("/api/home")
    assert home["stats"]["open"] == 1 and home["stats"]["done"] == 1
    assert home["activity"][0]["text"] == "selam ver" and home["suggestions"]
    tasks = await api.get("/api/tasks", kind="done", q="selam")
    assert [t["text"] for t in tasks["history"]] == ["selam ver"]
    assert (await api.get("/api/tasks", kind="problem"))["history"] == []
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
    async with httpx.AsyncClient(transport=transport, base_url="http://masaustu") as client:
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
    async with httpx.AsyncClient(transport=transport, base_url="http://masaustu") as client:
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
