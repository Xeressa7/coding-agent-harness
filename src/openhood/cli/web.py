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

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import TypeAdapter

from openhood.cli import copy
from openhood.cli.commands import new_session_log
from openhood.cli.netguard import host_ok, origin_ok, same_token
from openhood.cli.themes import web_css
from openhood.core.agent import Agent
from openhood.core.anatomy import Anatomy
from openhood.core.events import (
    Event,
    ModelStarted,
    PermissionRequested,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
)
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
        inbox = _Inbox(websocket)
        try:
            while not inbox.closed.is_set():
                message = await inbox.message()
                if message is None:
                    break
                task = message.get("task")
                if not isinstance(task, str) or not task.strip():
                    continue
                await _run_turn(websocket, agent, task, log, inbox, model)
        except WebSocketDisconnect:
            pass
        finally:
            try:
                await inbox.close()
            finally:
                # No sub-agent/job outlives the connection; shield scheduling on cancellation.
                await asyncio.shield(asyncio.to_thread(tools.shutdown))

    return app


class _Closed(Exception):
    """The browser closed its socket while the turn was waiting for input."""


class _Inbox:
    """Browser messages plus a disconnect signal, readable while the agent works."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.closed = asyncio.Event()
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            while True:
                self._queue.put_nowait(await self._websocket.receive_json())
        except WebSocketDisconnect:
            pass
        finally:
            self.closed.set()
            self._queue.put_nowait(None)

    async def message(self) -> dict[str, Any] | None:
        return await self._queue.get()

    async def close(self) -> None:
        if not self._reader.done():
            self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)


async def _receive_choice(inbox: _Inbox) -> str:
    """The next permission answer; a message of another shape (e.g. a task) is ignored."""
    while True:
        answer: Any = await inbox.message()
        if answer is None:
            raise _Closed
        if isinstance(answer, dict):
            choice = cast(dict[str, Any], answer).get("choice")
            if choice in ("allow", "always", "deny"):
                return choice


async def _receive_answer(inbox: _Inbox) -> str | None:
    """The next question answer; a message without an `answer` field is ignored."""
    while True:
        reply: Any = await inbox.message()
        if reply is None:
            raise _Closed
        if isinstance(reply, dict) and "answer" in reply:
            given = cast(dict[str, Any], reply).get("answer")
            if isinstance(given, str) or given is None:
                return given


async def _run_turn(
    websocket: WebSocket,
    agent: Agent,
    task: str,
    log: SessionLogger | None,
    inbox: _Inbox,
    model: str | None = None,
) -> None:
    stream = agent.run(task)
    send: bool | str | None = None
    started = finished = False
    steps = 0

    def record(event: Event) -> bool:
        """Record one event; False for a repeated finish once the turn already ended."""
        nonlocal started, finished, steps
        if isinstance(event, TaskStarted):
            started = True
        elif isinstance(event, ModelStarted):
            steps = max(steps, event.step)
        elif isinstance(event, TaskFinished):
            if finished:  # one turn has one end; a late cancellation cannot add another
                return False
            finished = True
        if log is not None:
            log.write(event)
        return True

    def finish_cancelled() -> None:
        nonlocal started, finished
        if finished:
            return
        if not started:
            started = True
            if log is not None:
                log.write(TaskStarted(task=task, model=model, timestamp=datetime.now(UTC)))
        finished = True
        if log is not None:
            log.write(TaskFinished(reason="cancelled", steps=steps, timestamp=datetime.now(UTC)))

    async def cancel_turn(pending: asyncio.Task[Event] | None) -> None:
        """Cancel the turn and log the events its cancellation yields."""
        if finished:
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            return
        if pending is None:  # the generator is paused at a yield (e.g. permission wait)
            pending = asyncio.create_task(stream.athrow(asyncio.CancelledError()))
        else:
            pending.cancel()
        try:
            while True:
                try:
                    event = await pending
                except (StopAsyncIteration, asyncio.CancelledError):
                    break
                except BaseException:
                    break
                if not record(event):
                    break
                pending = asyncio.create_task(stream.asend(None))
        finally:
            finish_cancelled()
            with contextlib.suppress(Exception):
                await stream.aclose()

    active: asyncio.Task[Event] | None = None
    try:
        while True:
            active = asyncio.create_task(stream.asend(send))
            send = None
            closed = asyncio.create_task(inbox.closed.wait())
            try:
                done, _ = await asyncio.wait((active, closed), return_when=asyncio.FIRST_COMPLETED)
            finally:
                closed.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.gather(closed, return_exceptions=True)
            if active in done:
                try:
                    event = active.result()
                except StopAsyncIteration:
                    break
                if not record(event):
                    break
                if inbox.closed.is_set():
                    if not finished:
                        await cancel_turn(None)
                    break
                try:
                    await websocket.send_text(_EVENT.dump_json(event).decode())
                except (WebSocketDisconnect, RuntimeError):
                    if not finished:
                        await cancel_turn(None)
                    break
                if isinstance(event, PermissionRequested):
                    try:
                        choice = await _receive_choice(inbox)
                    except _Closed:
                        await cancel_turn(None)
                        break
                    if choice == "always":
                        agent.permissions.grant(event.call.name)
                    send = choice in ("allow", "always")
                elif isinstance(event, QuestionAsked):
                    try:
                        send = await _receive_answer(inbox)
                    except _Closed:
                        await cancel_turn(None)
                        break
            else:
                await cancel_turn(active)
                break
    except asyncio.CancelledError:
        if active is not None and not active.done():
            active.cancel()
        finish_cancelled()
        raise
    except StopAsyncIteration:
        pass
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()
