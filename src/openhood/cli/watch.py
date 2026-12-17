"""Live panel: a local server that shows session logs (JSONL) in the browser as they grow.

The chat itself runs in the TUI or the plain flow; the panel only reads the log. Front ends
write every event (streamed text chunks included) to the log at once, so nothing is lost: a
page replays the log from the start, then follows new lines. After a dropped connection the
browser resumes at its last line (SSE `Last-Event-ID` = line number).

It never touches the core or the front end and is read-only (approvals happen in the TUI). It
runs in its own thread, so the stream continues while the front end waits for the user. It binds
to 127.0.0.1 only, answers only its own Host/Origin and a random token (address query, then a
cookie), and opens only .jsonl files under the given folder.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from openhood.cli import copy
from openhood.cli.glyphs import glyphs_json
from openhood.cli.netguard import host_ok, new_token, origin_ok, same_token
from openhood.cli.themes import web_css, web_themes_json

_POLL_SECONDS = 0.25
_HEARTBEAT_SECONDS = 10.0
_STATIC = {
    "/ledger.js": ("watch_ledger.js", "text/javascript; charset=utf-8"),
    "/files.js": ("watch_files.js", "text/javascript; charset=utf-8"),
    "/graph.js": ("watch_graph.js", "text/javascript; charset=utf-8"),
}


def list_logs(folder: Path) -> list[dict[str, Any]]:
    """Logs under the folder, newest first; the first task text is the display name."""
    found: list[dict[str, Any]] = []
    for path in folder.rglob("*.jsonl"):
        if path.name == "results.jsonl":  # eval summary, not a session log
            continue
        try:
            stat = path.stat()
            with path.open(encoding="utf-8") as f:
                first = json.loads(f.readline() or "{}")
        except (OSError, ValueError):
            continue
        found.append(
            {
                "path": path.relative_to(folder).as_posix(),
                "modified": stat.st_mtime,
                "size": stat.st_size,
                "task": str(first.get("task") or "")[:120],
                "model": first.get("model"),
            }
        )
    return sorted(found, key=lambda item: item["modified"], reverse=True)


class WatchServer:
    """`start()` returns the address; the server runs in a background thread until `close()`."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder.resolve()
        self._server: ThreadingHTTPServer | None = None
        self.token = new_token()

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def base(self) -> str:
        """The address without the token: what a request must still prove its right to use."""
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/"

    def start(self, port: int = 0) -> str:
        """Address to open: carries the token, which the page turns into a cookie on first load."""
        if self._server is None:
            self.folder.mkdir(parents=True, exist_ok=True)
            server = ThreadingHTTPServer(("127.0.0.1", port), _handler(self.folder, self.token))
            server.daemon_threads = True
            threading.Thread(
                target=server.serve_forever, name="openhood-watch", daemon=True
            ).start()
            self._server = server
        return f"{self.base}?token={self.token}"

    def url_for(self, log: Path | None) -> str:
        """Page address: opens the given log, or follows the newest when none is given."""
        base = self.start()
        if log is None:
            return base
        try:
            relative = log.resolve().relative_to(self.folder).as_posix()
        except ValueError:
            return base
        return f"{base}&path={quote(relative)}"

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _handler(folder: Path, token: str) -> type[BaseHTTPRequestHandler]:
    page = (
        files("openhood.cli")
        .joinpath("watch.html")
        .read_text(encoding="utf-8")
        .replace("/*OPENHOOD_CSS*/", web_css())
        .replace("/*OPENHOOD_THEMES*/", web_themes_json())
        .replace("/*OPENHOOD_GLYPHS*/", glyphs_json())
        .replace("/*OPENHOOD_SECTIONS*/", copy.section_texts_json())
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass  # request lines must not reach the chat screen

        def _cookie_name(self) -> str:
            return f"openhood_watch_{self.server.server_address[1]}"

        def _authorized(self, query: dict[str, list[str]]) -> bool:
            """Our own host name, then the token from the address or the cookie it set."""
            port = self.server.server_address[1]
            if not (
                host_ok(self.headers.get("Host"), port)
                and origin_ok(self.headers.get("Origin"), port)
            ):
                return False
            given = (query.get("token") or [None])[0] or _cookie_value(
                self.headers.get("Cookie", ""), self._cookie_name()
            )
            return same_token(given, token)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._authorized(query):
                self._send(403, "text/plain; charset=utf-8", b"")
                return
            match url.path:
                case "/":
                    cookie = f"{self._cookie_name()}={token}; Path=/; HttpOnly; SameSite=Strict"
                    self._send(200, "text/html; charset=utf-8", page.encode(), cookie)
                case "/api/sessions":
                    body = json.dumps(list_logs(folder), ensure_ascii=False).encode()
                    self._send(200, "application/json; charset=utf-8", body)
                case path if path in _STATIC:
                    name, content_type = _STATIC[path]
                    body = files("openhood.cli").joinpath(name).read_text(encoding="utf-8")
                    self._send(200, content_type, body.encode())
                case "/api/stream":
                    log = _inside(folder, (query.get("path") or [""])[0])
                    if log is None:
                        self._send(404, "text/plain; charset=utf-8", copy.WATCH_NO_LOG.encode())
                        return
                    after = self.headers.get("Last-Event-ID") or (query.get("after") or ["0"])[0]
                    self._stream(log, int(after) if after.isdigit() else 0)
                case _:
                    self._send(404, "text/plain; charset=utf-8", copy.WATCH_NOT_FOUND.encode())

        def _send(
            self, status: int, content_type: str, body: bytes, cookie: str | None = None
        ) -> None:
            self.send_response(status)
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _stream(self, log: Path, after: int) -> None:
            """Sends the log after line `after`, then waits for new lines."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            line_number = 0
            last_beat = time.monotonic()
            try:
                with log.open(encoding="utf-8") as f:
                    while True:
                        position = f.tell()
                        line = f.readline()
                        if line.endswith("\n"):
                            line_number += 1
                            if line_number > after and line.strip():
                                message = f"id: {line_number}\ndata: {line.strip()}\n\n"
                                self.wfile.write(message.encode())
                                self.wfile.flush()
                            continue
                        f.seek(position)  # half a line: wait until the writer finishes it
                        if time.monotonic() - last_beat > _HEARTBEAT_SECONDS:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_beat = time.monotonic()
                        time.sleep(_POLL_SECONDS)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return  # the tab closed

    return Handler


def _cookie_value(header: str, name: str) -> str | None:
    """One cookie by name. Parsed by hand: every cookie 127.0.0.1 ever got (from any port) is in
    this header, and a malformed one must not hide ours."""
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


def _inside(folder: Path, relative: str) -> Path | None:
    """A path outside the folder, or not a .jsonl file, is rejected."""
    if not relative:
        return None
    path = (folder / relative).resolve()
    if path.suffix != ".jsonl" or not path.is_file() or not path.is_relative_to(folder):
        return None
    return path
