"""The HTTP side of the desktop service: what the Electron window talks to.

Plain REST for reading and acting, and one WebSocket (`/api/events`) that pushes small change
messages. The server listens on a loopback port only, and every request and the socket must carry
the token the shell made for this run: a program that is not our own window gets a 403 (or a closed
socket) and nothing else. Nothing here ever returns an API key; a provider is only "connected".
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from openhood.cli.desktop.service import JSON, DesktopService
from openhood.cli.netguard import host_ok, origin_ok, same_token

# The window is a local file: fetch sends the opaque origin "null", a WebSocket "file://".
WINDOW_ORIGINS = frozenset({"null", "file://"})

Text = Annotated[str, Body(embed=True)]


def create_desktop_app(service: DesktopService, token: str, port: int | None = None) -> FastAPI:
    """`token` is required: without it any web page could drive the agent through this loopback
    port. `Host` must name the loopback address on `port` (None: any port) and a browser's
    `Origin` must be the window's own."""
    if not token:
        raise ValueError("the sidecar needs a token")
    app = FastAPI()

    def allowed(given: str | None) -> bool:
        return same_token(given, token)

    def ours(headers: Any) -> bool:
        return host_ok(headers.get("host"), port) and origin_ok(
            headers.get("origin"), port, WINDOW_ORIGINS
        )

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not ours(request.headers) or not allowed(request.query_params.get("token")):
            return Response(status_code=403)
        return await call_next(request)

    def found(value: Any) -> Any:
        if value is None:
            raise HTTPException(status_code=404)
        return value

    @app.get("/health")
    async def health() -> JSON:
        return {"status": "ok"}

    @app.get("/theme.css")
    async def theme() -> Response:
        return Response(service.theme_css(), media_type="text/css")

    @app.get("/api/texts")
    async def texts() -> JSON:
        return service.texts()

    # ---------------------------------------------------------------- sessions

    @app.get("/api/sidebar")
    async def sidebar(q: str = "") -> JSON:
        return service.sidebar(q)

    @app.get("/api/home")
    async def home() -> JSON:
        return service.home()

    @app.post("/api/sessions")
    async def start(text: Text) -> JSON:
        return {"id": service.start(text)}  # None when the message was not taken

    @app.post("/api/sessions/open")
    async def open_saved(key: Text) -> JSON:
        return {"id": found(service.open_saved(key))}

    @app.get("/api/sessions/{session_id}")
    async def session(session_id: str) -> JSON:
        return found(service.session(session_id))

    @app.get("/api/sessions/{session_id}/tool/{n}")
    async def tool_row(session_id: str, n: int) -> JSON:
        return found(service.tool_row(session_id, n))

    @app.post("/api/sessions/{session_id}/send")
    async def send(session_id: str, text: Text) -> JSON:
        return {"ok": service.send(session_id, text)}

    @app.post("/api/sessions/{session_id}/take-back")
    async def take_back(session_id: str, text: Text) -> JSON:
        return {"ok": service.take_back(session_id, text)}

    @app.post("/api/sessions/{session_id}/stop")
    async def stop(session_id: str) -> JSON:
        return {"ok": service.stop(session_id)}

    @app.post("/api/sessions/{session_id}/permission")
    async def permission(session_id: str, choice: Text) -> JSON:
        return {"ok": service.decide(session_id, choice)}

    @app.delete("/api/sessions/{session_id}")
    async def close(session_id: str) -> JSON:
        return {"ok": await service.close(session_id)}

    @app.post("/api/pins")
    async def pin(key: Text) -> JSON:
        return {"pinned": service.toggle_pin(key)}

    # ---------------------------------------------------------------- review

    @app.get("/api/sessions/{session_id}/timeline")
    async def timeline(session_id: str) -> Any:
        return found(await service.timeline(session_id))

    @app.get("/api/sessions/{session_id}/timeline/file")
    async def timeline_file(session_id: str, index: int, path: str) -> Any:
        return found(await service.timeline_file(session_id, index, path))

    @app.post("/api/sessions/{session_id}/timeline/restore")
    async def restore(session_id: str, index: Annotated[int, Body(embed=True)]) -> JSON:
        return await service.restore(session_id, index)

    @app.get("/api/sessions/{session_id}/inside")
    async def inside(session_id: str) -> Any:
        return found(await service.inside(session_id))

    @app.get("/api/sessions/{session_id}/meter")
    async def meter(session_id: str) -> Any:
        return found(await service.meter(session_id))

    @app.get("/api/sessions/{session_id}/review")
    async def review(session_id: str) -> JSON:
        return found(await service.review(session_id))

    @app.get("/api/sessions/{session_id}/review/file")
    async def review_file(session_id: str, path: str) -> JSON:
        return found(service.review_file(session_id, path))

    @app.post("/api/sessions/{session_id}/review/accept")
    async def accept(
        session_id: str,
        path: Annotated[str | None, Body()] = None,
        keep: Annotated[bool, Body()] = True,
        hunk: Annotated[str | None, Body()] = None,
    ) -> JSON:
        return found(service.accept(session_id, path, keep, hunk))

    @app.post("/api/sessions/{session_id}/review/reject")
    async def reject(
        session_id: str, path: Text, hunk: Annotated[str | None, Body()] = None
    ) -> JSON:
        return {"error": await service.reject(session_id, path, None if hunk is None else [hunk])}

    @app.post("/api/sessions/{session_id}/review/reject-rest")
    async def reject_rest(session_id: str) -> JSON:
        return {"error": await service.reject_rest(session_id)}

    # ---------------------------------------------------------------- terminal

    @app.get("/api/sessions/{session_id}/terminal")
    async def terminal(session_id: str) -> JSON:
        return found(service.terminal(session_id))

    @app.post("/api/sessions/{session_id}/terminal/run")
    async def run(
        session_id: str, text: Text, background: Annotated[bool, Body(embed=True)] = False
    ) -> JSON:
        return {"ok": await service.run_command(session_id, text, background=background)}

    @app.post("/api/sessions/{session_id}/terminal/stop")
    async def stop_command(
        session_id: str,
        scope: Annotated[str, Body(embed=True)],
        target: Annotated[str, Body(embed=True)],
    ) -> JSON:
        return {"ok": await service.stop_command(session_id, scope, target)}

    @app.delete("/api/sessions/{session_id}/terminal/yours/{command_id}")
    async def remove_command(session_id: str, command_id: str) -> JSON:
        return {"ok": service.remove_command(session_id, command_id)}

    @app.delete("/api/sessions/{session_id}/terminal/yours")
    async def clear_commands(session_id: str) -> JSON:
        return {"removed": service.clear_commands(session_id)}

    # ---------------------------------------------------------------- projects, files

    @app.get("/api/projects")
    async def projects() -> JSON:
        return await service.projects_view()

    @app.post("/api/projects/open")
    async def open_project(path: Text) -> JSON:
        return {"ok": service.open_project(path)}

    @app.post("/api/projects/remove")
    async def remove_project(path: Text) -> JSON:
        return {"ok": service.remove_project(path)}

    @app.get("/api/files")
    async def files(path: str = "") -> JSON:
        return service.files(path)

    @app.get("/api/file")
    async def file(path: str) -> JSON:
        return service.file_text(path)

    @app.get("/api/gitlog")
    async def gitlog() -> JSON:
        return await service.git_log()

    # ---------------------------------------------------------------- tasks, memory, custom

    @app.get("/api/tasks")
    async def tasks() -> JSON:
        return service.tasks()

    @app.get("/api/memory")
    async def memory(q: str = "") -> JSON:
        return await service.memory(q)

    @app.get("/api/memory/note")
    async def memory_note(rel: str) -> JSON:
        return {"text": found(await service.memory_note(rel))}

    @app.get("/api/customizations")
    async def customizations() -> JSON:
        return await service.customizations()

    # ---------------------------------------------------------------- settings

    @app.get("/api/settings")
    async def settings(session: str | None = None) -> JSON:
        return await service.settings(session)

    @app.post("/api/settings/model")
    async def set_model(value: Text, session: str | None = None) -> JSON:
        return {"text": await service.set_model(session, value)}

    @app.post("/api/settings/effort")
    async def set_effort(value: Text, session: str | None = None) -> JSON:
        return {"text": await service.set_effort(session, value)}

    @app.post("/api/settings/layers")
    async def set_layers(
        on: Annotated[list[str], Body()],
        pack: Annotated[str | None, Body()] = None,
        session: str | None = None,
    ) -> JSON:
        return await service.set_layers(session, on, pack)

    @app.get("/api/layers")
    async def layers(session: str | None = None) -> JSON:
        return await service.layers(session)

    @app.post("/api/settings/theme")
    async def set_theme(value: Text) -> JSON:
        return {"ok": service.set_theme(value)}

    # ---------------------------------------------------------------- crew

    @app.get("/api/sessions/{session_id}/crew")
    async def crew_view(session_id: str, task: int | None = None) -> Any:
        return found(service.crew_view(session_id, task))

    @app.get("/api/crew")
    async def crew(session: str | None = None) -> JSON:
        return await service.crew(session)

    @app.get("/api/crew/advise")
    async def crew_advise(session: str | None = None, include_main: bool = False) -> JSON:
        return await service.advise(session, include_main)

    @app.post("/api/crew/advise/draft")
    async def crew_advise_draft(role: Text, value: Text, session: str | None = None) -> Any:
        return found(await service.advise_draft(session, role, value))

    @app.post("/api/crew/advise/fallback")
    async def crew_advise_fallback(role: Text, value: Text, session: str | None = None) -> Any:
        return found(await service.advise_fallback(session, role, value))

    @app.post("/api/crew/advise/clear")
    async def crew_advise_clear(role: Text, session: str | None = None) -> Any:
        return found(await service.advise_clear(session, role))

    @app.post("/api/crew/advise/refresh")
    async def crew_advise_refresh(session: str | None = None) -> JSON:
        return await service.advise_refresh(session)

    @app.post("/api/crew/advise/reset")
    async def crew_advise_reset(session: str | None = None) -> Any:
        return found(await service.advise_reset(session))

    @app.post("/api/crew/advise/apply")
    async def crew_advise_apply(
        include_main: Annotated[bool, Body(embed=True)] = False,
        session: str | None = None,
    ) -> Any:
        return found(await service.advise_apply(session, include_main))

    @app.get("/api/crew/candidates")
    async def crew_candidates(role: str, session: str | None = None) -> Any:
        return found(await service.crew_candidates(session, role))

    @app.post("/api/crew/role")
    async def set_role(role: Text, value: Text, session: str | None = None) -> Any:
        return found(await service.set_role(session, role, value))

    @app.post("/api/crew/propose")
    async def propose_crew(session: str | None = None) -> Any:
        return found(await service.propose_crew(session))

    @app.post("/api/crew/plan")
    async def set_plan(
        provider: Text,
        plan: Annotated[str | None, Body(embed=True)] = None,
        session: str | None = None,
    ) -> Any:
        return found(await service.set_plan(session, provider, plan))

    @app.post("/api/crew/apply")
    async def apply_crew(session: str | None = None) -> Any:
        return found(await service.apply_crew(session))

    @app.post("/api/crew/dismiss")
    async def dismiss_crew(session: str | None = None) -> Any:
        return found(await service.dismiss_crew(session))

    @app.post("/api/crew/off")
    async def crew_off(session: str | None = None) -> Any:
        return found(await service.crew_off(session))

    # ---------------------------------------------------------------- layer experiment

    @app.post("/api/sessions/{session_id}/compare")
    async def start_compare(
        session_id: str,
        task: Text,
        layers: Annotated[list[str], Body(embed=True)],
        check: Annotated[str, Body(embed=True)] = "",
    ) -> JSON:
        return service.start_compare(session_id, task, layers, check)

    @app.get("/api/compare/{comparison_id}")
    async def compare(comparison_id: str) -> Any:
        return found(service.compare(comparison_id))

    @app.get("/api/compare/{comparison_id}/file")
    async def compare_file(comparison_id: str, arm: str, path: str) -> Any:
        return found(service.compare_file(comparison_id, arm, path))

    @app.post("/api/compare/{comparison_id}/stop")
    async def stop_compare(comparison_id: str) -> JSON:
        return {"ok": service.stop_compare(comparison_id)}

    @app.delete("/api/compare/{comparison_id}")
    async def close_compare(comparison_id: str) -> JSON:
        return {"ok": await service.close_compare(comparison_id)}

    # ---------------------------------------------------------------- connections

    @app.get("/api/connections")
    async def connections() -> JSON:
        return service.connections()

    @app.post("/api/connections/{name}/key")
    async def connect_key(name: str, key: Text) -> JSON:
        return await service.connect_key(name, key)

    @app.post("/api/connections/{name}/disconnect")
    async def disconnect(name: str) -> JSON:
        return await service.disconnect(name)

    @app.post("/api/connections/{name}/check")
    async def check_local(name: str) -> JSON:
        return await service.check_local(name)

    @app.post("/api/connections/chatgpt/login")
    async def login() -> JSON:
        return service.start_login()

    # ---------------------------------------------------------------- push

    @app.websocket("/api/events")
    async def events(websocket: WebSocket) -> None:
        if not ours(websocket.headers) or not allowed(websocket.query_params.get("token")):
            await websocket.close(code=1008)  # policy violation: not our own window
            return
        await websocket.accept()
        queue = service.subscribe()

        async def pump() -> None:
            while True:
                await websocket.send_json(await queue.get())

        sender = asyncio.ensure_future(pump())
        try:
            while True:
                await websocket.receive_text()  # the window sends nothing; this notices a close
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender
            service.unsubscribe(queue)

    @app.exception_handler(ValueError)
    async def bad_value(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"error": "bad request"}, status_code=400)

    # Only the window's origin may read answers. Added last, so it answers the preflight (which
    # carries no token) before the guard does.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(WINDOW_ORIGINS),
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["content-type"],
    )
    return app
