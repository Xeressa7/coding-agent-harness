"""Live channel of an interactive chat: other processes send it messages (see
environments/live_client.py for the protocol and the client).

The server runs in its own thread and event loop, so a blocked front end (the plain loop
waiting at its prompt) still answers. The front end owns approval, queueing and the turn:
it gets each message as an `Incoming` through `on_message` (called in the server thread;
bridge into your own loop) and answers with `decide` and `finish`."""

import asyncio
import atexit
import contextlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from openhood.cli import copy
from openhood.cli.headless import result_object
from openhood.core.events import Event, TaskFinished
from openhood.environments.live_client import (
    LiveEntry,
    new_live_id,
    remove_entry,
    run_dir,
    write_entry,
)

REQUEST_SECONDS = 10.0  # a connection must send its request line within this time
REFRESH_SECONDS = 1.0  # registry file follows /new and /resume
FLUSH_SECONDS = 0.15  # last replies leave before the loop stops
SENDER_LIMIT = 40
REQUEST_LIMIT = 64 * 1024  # the request line is read before the token is checked
MAX_CONNECTIONS = 32
_SENDER_JUNK = re.compile(r"[^\w .-]")


def clean_sender(raw: object) -> str:
    """A name safe to show and to put in a header line: no line breaks, brackets or markup."""
    name = _SENDER_JUNK.sub("", str(raw or "")).strip()[:SENDER_LIMIT].strip()
    return name or copy.LIVE_UNKNOWN_SENDER


class Incoming:
    """A message from another process: waits for the human's verdict, then for its turn."""

    def __init__(self, text: str, sender: str, wait: bool, loop: asyncio.AbstractEventLoop) -> None:
        self.text = text
        self.sender = sender
        self.wait = wait
        self.withdrawn = False  # the sender disconnected before the verdict
        self._loop = loop
        self.verdict: asyncio.Future[tuple[bool, str]] = loop.create_future()  # allowed, reason
        self.result: asyncio.Future[dict[str, Any]] = loop.create_future()

    def decide(self, allowed: bool, reason: str = "") -> None:
        """Approve or reject; thread-safe."""
        self._set(self.verdict, (allowed, reason))

    def finish(self, result: dict[str, Any]) -> None:
        """The turn's result object, for senders that wait; thread-safe."""
        self._set(self.result, result)

    def _set[T](self, future: "asyncio.Future[T]", value: T) -> None:
        def apply() -> None:
            if not future.done():
                future.set_result(value)

        with contextlib.suppress(RuntimeError):  # server loop already closed
            self._loop.call_soon_threadsafe(apply)


class _Withdrawn(Exception):
    """The sender left before the answer was ready."""


async def _gone(reader: asyncio.StreamReader) -> None:
    """Returns when the peer closes its end."""
    with contextlib.suppress(OSError, ValueError):
        while await reader.read(1024):
            pass


class LiveServer:
    def __init__(
        self,
        *,
        root: Path,
        label: Callable[[], str],
        session_id: Callable[[], str],
        state: Callable[[], tuple[bool, int]],
        on_message: Callable[["Incoming"], None],
        folder: Path | None = None,
    ) -> None:
        """state: (a turn is running, messages waiting ahead of a new one)."""
        self.live_id = new_live_id(root)
        self.trusted = False  # "allow for this session": later messages skip the question
        self._root = root
        self._label = label
        self._session_id = session_id
        self._state = state
        self._on_message = on_message
        self._folder = folder or run_dir()
        self._token = secrets.token_hex(16)
        self._started = time.time()
        self._entry: LiveEntry | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._connections = 0

    def _make_entry(self, port: int) -> LiveEntry:
        return LiveEntry(
            live_id=self.live_id,
            pid=os.getpid(),
            port=port,
            token=self._token,
            root=self._root.as_posix(),
            session_id=self._session_id(),
            label=self._label(),
            started=self._started,
        )

    def start(self) -> LiveEntry:
        """Opens the port and writes the registry file; OSError when that is impossible."""
        self._thread = threading.Thread(target=self._run, name="live-channel", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)
        if self._entry is None:
            raise self._failure or OSError(copy.LIVE_OPEN_FAILED)
        atexit.register(self.close)
        return self._entry

    def close(self) -> None:
        if self._thread is None:
            return
        thread, self._thread = self._thread, None
        if self._loop is not None and self._stop is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._stop.set)
        thread.join(timeout=2)
        remove_entry(self.live_id, self._folder)
        atexit.unregister(self.close)

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException as exc:  # reported to start() when it never became ready
            self._failure = exc
        finally:
            self._ready.set()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=REQUEST_LIMIT)
        port = server.sockets[0].getsockname()[1]
        self._entry = self._make_entry(port)
        write_entry(self._entry, self._folder)
        self._ready.set()
        refresher = asyncio.create_task(self._refresh())
        try:
            await self._stop.wait()
            await asyncio.sleep(FLUSH_SECONDS)
        finally:
            refresher.cancel()
            server.close()

    async def _refresh(self) -> None:
        """Keeps session_id and label in the registry file current."""
        while True:
            await asyncio.sleep(REFRESH_SECONDS)
            fresh = self._make_entry(self._entry.port if self._entry else 0)
            if self._entry is not None and fresh != self._entry:
                self._entry = fresh
                with contextlib.suppress(OSError):
                    write_entry(fresh, self._folder)

    # ---------------------------------------------------------------- connection

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def reply(payload: dict[str, Any]) -> None:
            writer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            await writer.drain()

        if self._connections >= MAX_CONNECTIONS:
            writer.close()
            return
        self._connections += 1
        try:
            raw = await asyncio.wait_for(reader.readline(), REQUEST_SECONDS)
            request: object = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            fields = cast(dict[str, Any], request)
            sent = str(fields.get("token") or "")
            if not hmac.compare_digest(sent.encode("utf-8"), self._token.encode("utf-8")):
                await reply({"type": "error", "error": copy.LIVE_BAD_TOKEN})
                return
            match fields.get("type"):
                case "status":
                    busy, queued = self._state()
                    await reply(
                        {
                            "type": "status",
                            "busy": busy,
                            "queued": queued,
                            "root": self._root.as_posix(),
                            "session_id": self._session_id(),
                            "label": self._label(),
                        }
                    )
                case "message":
                    await self._message(fields, reader, reply)
                case other:
                    await reply({"type": "error", "error": f"{copy.LIVE_UNKNOWN_REQUEST}: {other}"})
        except (ValueError, TimeoutError, OSError):
            with contextlib.suppress(OSError):
                await reply({"type": "error", "error": copy.LIVE_BAD_REQUEST})
        finally:
            self._connections -= 1
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _message(
        self,
        fields: dict[str, Any],
        reader: asyncio.StreamReader,
        reply: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        text = fields.get("text")
        if not isinstance(text, str) or not text.strip():
            await reply({"type": "error", "error": copy.LIVE_EMPTY_MESSAGE})
            return
        sender = clean_sender(fields.get("from"))
        wait = fields.get("wait", True) is not False
        assert self._loop is not None
        incoming = Incoming(text, sender, wait, self._loop)
        busy, ahead = self._state()
        self._on_message(incoming)
        if busy or ahead:
            try:
                await reply({"type": "queued", "position": ahead + 1})
            except OSError:
                incoming.withdrawn = True
                raise
            if not wait:
                return
        gone = asyncio.create_task(_gone(reader))
        try:
            allowed, reason = await self._first(incoming.verdict, gone, incoming)
            if not allowed:
                await reply({"type": "rejected", "reason": reason or copy.DENIED})
                return
            await reply({"type": "accepted"})
            if not wait:
                return
            result = await self._first(incoming.result, gone, incoming)
            await reply(result)
        except _Withdrawn:
            return
        finally:
            gone.cancel()

    async def _first[T](
        self, future: "asyncio.Future[T]", gone: "asyncio.Task[None]", incoming: Incoming
    ) -> T:
        """The future's value, unless the sender disconnects first (then it is withdrawn)."""
        await asyncio.wait({future, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not future.done():
            incoming.withdrawn = True
            raise _Withdrawn
        return future.result()


def turn_result(
    events: Sequence[Event],
    log_path: Path,
    started: float,
    *,
    failure: str | None = None,
    cancelled: bool = False,
) -> dict[str, Any]:
    """Result object of one turn (same shape as `-p --output-format json`).

    cancelled: the turn was stopped; a missing finish event is recorded as `cancelled`.
    started: time.monotonic() at the turn start."""
    seen = list(events)
    if cancelled and not any(isinstance(e, TaskFinished) for e in seen):
        seen.append(TaskFinished(reason="cancelled", steps=0, timestamp=datetime.now(UTC)))
    return result_object(
        seen,
        session_id=log_path.stem,
        log_path=str(log_path),
        duration_ms=round((time.monotonic() - started) * 1000),
        failure=failure,
    )


def agent_task(incoming: Incoming) -> str:
    """What the model is told: the message, marked as coming from another harness."""
    return f"[Message from another harness: {incoming.sender}]\n{incoming.text}"
