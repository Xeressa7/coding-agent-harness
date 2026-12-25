"""Web front end: one page plus a WebSocket; does in the browser what the CLI/TUI does.

The core knows nothing about it: Agent.run() produces the same events (events.py), which are
turned into JSON and streamed over the socket. An "ask" decision uses the same asend protocol:
PermissionRequested is sent, the browser's answer (allow/deny/always) goes back to the agent
with asend; the ask_user tool's QuestionAsked works the same way, answered with the free text
the browser sends (or, when empty, with the "nobody is there" assumption). Every WebSocket
connection gets its own Agent (and permission memory); the LLM client is shared.

With `log_dir` each connection writes its own session log (same format as the TUI and the plain
flow): the live panel, the map, `openhood inspect` and `-c` see browser chats too.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import TypeAdapter

from openhood.cli import copy
from openhood.cli.commands import new_session_log
from openhood.cli.netguard import host_ok, origin_ok, same_token
from openhood.cli.themes import web_css
from openhood.core.agent import Agent
from openhood.core.anatomy import Anatomy
from openhood.core.events import Event, PermissionRequested, QuestionAsked
from openhood.core.instructions import Instructions
from openhood.core.permissions import PermissionManager, PermissionMode
from openhood.core.session_log import SessionLogger
from openhood.llm.base import LLMClient

_STATIC_DIR = Path(__file__).parent / "web_static"
# Static and secret-free: the page must load before it can read the token from its fragment.
_OPEN_PATHS = frozenset({"/", "/theme.css"})
_EVENT = TypeAdapter[Event](Event)


def create_app(
    anatomy: Anatomy,
    root: Path,
    system_prompt: str | Instructions,
    llm_factory: Callable[[], LLMClient],
    max_steps: int = 20,
    *,
    log_dir: Path | None = None,
    provider: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    permission_mode: PermissionMode = PermissionMode.DEFAULT,
    token: str | None = None,
    port: int | None = None,
    loopback_only: bool = True,
) -> FastAPI:
    """`llm_factory` is called once per WebSocket connection (it yields a fresh client, e.g.
    for a ScriptedLLM that can run out).

    With `token` every request and socket must carry it (`?token=` in the address), except the
    static page and its colours: the page reads the token from the address fragment (`#token=`,
    which the browser never sends anywhere) and passes it on the socket. Whatever the token,
    `Host` and `Origin` must name the loopback address and `port` (any port when None) unless
    `loopback_only` is off (a deliberate non-loopback `--host`): another web page, or a DNS name
    rebound to 127.0.0.1, is then turned away before it reaches the agent."""
    app = FastAPI()

    def allowed(given: str | None) -> bool:
        return token is None or same_token(given, token)

    def origin_allowed(headers: Any) -> bool:
        if not loopback_only:
            return True
        return host_ok(headers.get("host"), port) and origin_ok(headers.get("origin"), port)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not origin_allowed(request.headers):
            return Response(status_code=403)
        if request.url.path not in _OPEN_PATHS and not allowed(request.query_params.get("token")):
            return Response(status_code=403)
        return await call_next(request)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/theme.css")
    async def theme() -> Response:
        """The colours as CSS variables, from `themes.py`: the desktop window's own style files
        hold none, so the palette stays defined in one place."""
        return Response(web_css(), media_type="text/css")

    @app.get("/")
    async def index() -> HTMLResponse:
        page = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(page.replace("/*OPENHOOD_CSS*/", web_css()))

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        if not origin_allowed(websocket.headers) or not allowed(
            websocket.query_params.get("token")
        ):
            await websocket.close(code=1008)  # policy violation: not our own window
            return
        await websocket.accept()
        tools = anatomy.tool_registry(root)
        permissions = PermissionManager(root, tools, permission_mode)
        agent = Agent(
            llm_factory(),
            tools,
            system_prompt,
            permissions=permissions,
            anatomy=anatomy,
            max_steps=max_steps,
            root=root,  # level-0 code blocks are written here; they enter the log too
            provider=provider,
            model_label=model,
            effort=effort,
            design_texts=copy.DESIGN_TEXTS,
        )
        log = new_session_log(log_dir) if log_dir is not None else None
        try:
            while True:
                message: dict[str, Any] = await websocket.receive_json()
                task = message.get("task")
                if not isinstance(task, str) or not task.strip():
                    continue
                await _run_turn(websocket, agent, task, log)
        except WebSocketDisconnect:
            pass

    return app


async def _receive_choice(websocket: WebSocket) -> str:
    """The next permission answer; a message of another shape (e.g. a task) is ignored."""
    while True:
        answer: Any = await websocket.receive_json()
        if isinstance(answer, dict):
            choice = answer.get("choice")
            if choice in ("allow", "always", "deny"):
                return choice


async def _receive_answer(websocket: WebSocket) -> str | None:
    """The next question answer; a message without an `answer` field is ignored."""
    while True:
        reply: Any = await websocket.receive_json()
        if isinstance(reply, dict) and "answer" in reply:
            given = reply.get("answer")
            if isinstance(given, str) or given is None:
                return given


async def _run_turn(
    websocket: WebSocket, agent: Agent, task: str, log: SessionLogger | None
) -> None:
    stream = agent.run(task)
    send: bool | str | None = None
    try:
        while True:
            event = await stream.asend(send)
            if log is not None:
                log.write(event)
            await websocket.send_text(_EVENT.dump_json(event).decode())
            send = None
            if isinstance(event, PermissionRequested):
                choice = await _receive_choice(websocket)
                if choice == "always":
                    agent.permissions.grant(event.call.name)
                send = choice in ("allow", "always")
            elif isinstance(event, QuestionAsked):
                send = await _receive_answer(websocket)
    except StopAsyncIteration:
        pass
