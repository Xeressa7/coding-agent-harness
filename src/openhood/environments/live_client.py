"""Live sessions: registry of open interactive chats and the client side of their channel.

Protocol: newline-delimited JSON over TCP on 127.0.0.1. Every request carries the session's
`token` (from its registry file). Requests: `status`, `message` (text, from, wait).
Replies: `status`; `queued` (position), then `accepted` or `rejected` (reason); then, when
the request waited, `result` (the `-p --output-format json` object); or `error`."""

import asyncio
import contextlib
import json
import os
import re
import secrets
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

RUN_DIR = Path.home() / ".openhood" / "run"
REQUEST_LIMIT = 1024 * 1024  # a request line; the server refuses more before the token check
LINE_LIMIT = 16 * 1024 * 1024  # one JSON line; results can carry long answers
CONNECT_SECONDS = 2.0


class LiveError(Exception):
    """User-facing failure: no such session, ambiguous id, unreachable."""


@dataclass(frozen=True)
class LiveEntry:
    live_id: str
    pid: int
    port: int
    token: str
    root: str
    session_id: str
    label: str
    started: float

    @staticmethod
    def parse(raw: object) -> "LiveEntry | None":
        if not isinstance(raw, dict):
            return None
        data = cast(dict[str, Any], raw)
        try:
            return LiveEntry(
                live_id=str(data["live_id"]),
                pid=int(data["pid"]),
                port=int(data["port"]),
                token=str(data["token"]),
                root=str(data.get("root", "")),
                session_id=str(data.get("session_id", "")),
                label=str(data.get("label", "")),
                started=float(data.get("started", 0)),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True)
class LiveReply:
    """Outcome of a message: result | accepted | queued | rejected | error."""

    kind: str
    result: dict[str, Any] | None = None
    reason: str = ""


def run_dir() -> Path:
    return RUN_DIR  # read at call time so tests can redirect it


def new_live_id(root: Path) -> str:
    """Short and readable: project folder name + 4 hex."""
    name = re.sub(r"[^a-z0-9]+", "-", root.name.lower()).strip("-")[:24] or "oturum"
    return f"{name}-{secrets.token_hex(2)}"


def write_entry(entry: LiveEntry, folder: Path | None = None) -> Path:
    """Registry file, private to the user where the OS supports it; replaced atomically."""
    folder = folder or run_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f"{entry.live_id}.json"
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(asdict(entry), f, ensure_ascii=False)
    os.replace(temp, path)
    return path


def remove_entry(live_id: str, folder: Path | None = None) -> None:
    with contextlib.suppress(OSError):
        ((folder or run_dir()) / f"{live_id}.json").unlink()


def read_entries(folder: Path | None = None) -> list[LiveEntry]:
    """Every registry file, without checking that the session is still alive."""
    found: list[LiveEntry] = []
    for path in sorted((folder or run_dir()).glob("*.json")):
        try:
            entry = LiveEntry.parse(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if entry is not None:
            found.append(entry)
    return found


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        return True  # os.kill(pid, 0) would terminate the process there; the port probe decides
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, owned by someone else
    return True


async def exchange(entry: LiveEntry, request: dict[str, Any]) -> AsyncGenerator[dict[str, Any]]:
    """Sends one request and yields the reply lines until the server closes."""
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection("127.0.0.1", entry.port, limit=LINE_LIMIT), CONNECT_SECONDS
    )
    try:
        line = json.dumps({**request, "token": entry.token}, ensure_ascii=False)
        writer.write(line.encode("utf-8") + b"\n")
        await writer.drain()
        while raw := await reader.readline():
            reply = json.loads(raw)
            if isinstance(reply, dict):
                yield cast(dict[str, Any], reply)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


async def fetch_status(entry: LiveEntry) -> dict[str, Any] | None:
    """The session's status, or None when it does not answer (stale registry file)."""
    try:
        async with (
            asyncio.timeout(CONNECT_SECONDS),
            aclosing(exchange(entry, {"type": "status"})) as replies,
        ):
            async for reply in replies:
                return reply if reply.get("type") == "status" else None
    except (OSError, ValueError, TimeoutError):
        return None
    return None


async def live_sessions(folder: Path | None = None) -> list[tuple[LiveEntry, dict[str, Any]]]:
    """Registered sessions that answer; stale registry files are deleted."""
    alive: list[tuple[LiveEntry, dict[str, Any]]] = []
    for entry in read_entries(folder):
        status = await fetch_status(entry) if pid_alive(entry.pid) else None
        if status is None:
            remove_entry(entry.live_id, folder)
        else:
            alive.append((entry, status))
    return sorted(alive, key=lambda pair: pair[0].started)


async def find_live(live_id: str, folder: Path | None = None) -> LiveEntry:
    """Live session by id or unique id prefix."""
    live_id = live_id.strip()
    if not live_id:
        raise LiveError("Canlı oturum kimliği boş.")
    entries = [entry for entry, _ in await live_sessions(folder)]
    exact = [e for e in entries if e.live_id == live_id]
    matches = exact or [e for e in entries if e.live_id.startswith(live_id)]
    if not matches:
        raise LiveError(f"'{live_id}' kimlikli canlı oturum yok. Liste: openhood sessions --live")
    if len(matches) > 1:
        names = ", ".join(e.live_id for e in matches)
        raise LiveError(f"'{live_id}' birden çok oturuma uyuyor: {names}")
    return matches[0]


async def send_message(
    entry: LiveEntry, text: str, *, sender: str = "", wait: bool = True
) -> LiveReply:
    """Sends a message into a live session.

    wait=False returns at the first queued/accepted/rejected reply; wait=True returns the
    turn's result object once the turn that processed the message has finished."""
    request: dict[str, Any] = {"type": "message", "text": text, "wait": wait}
    if sender:
        request["from"] = sender
    if len(json.dumps(request, ensure_ascii=False).encode("utf-8")) > REQUEST_LIMIT - 1024:
        return LiveReply("error", reason="Mesaj çok büyük: en çok 1 MB gönderilebilir.")
    try:
        async with aclosing(exchange(entry, request)) as replies:
            async for reply in replies:
                match reply.get("type"):
                    case "queued" if not wait:
                        return LiveReply("queued")
                    case "accepted" if not wait:
                        return LiveReply("accepted")
                    case "rejected":
                        return LiveReply("rejected", reason=str(reply.get("reason") or ""))
                    case "result":
                        return LiveReply("result", result=reply)
                    case "error":
                        return LiveReply("error", reason=str(reply.get("error") or ""))
                    case _:
                        continue
    except (OSError, ValueError, TimeoutError) as exc:
        return LiveReply("error", reason=f"Canlı oturuma ulaşılamadı: {exc}")
    return LiveReply("error", reason="Bağlantı koptu; oturum kapanmış olabilir.")


def failed_result(reply: LiveReply, *, session_id: str, duration_ms: int) -> dict[str, Any]:
    """A result-shaped object for replies that carry none (rejected, error, no-wait)."""
    ok = reply.kind in {"accepted", "queued"}
    return {
        "type": "result",
        "subtype": "success" if ok else reply.kind,
        "is_error": not ok,
        "result": "Mesaj iletildi; cevap beklenmedi." if ok else "",
        "error": None if ok else reply.reason or reply.kind,
        "session_id": session_id,
        "num_turns": 0,
        "duration_ms": duration_ms,
        "permission_denials": [],
    }


async def deliver(entry: LiveEntry, text: str, *, sender: str, wait: bool = True) -> dict[str, Any]:
    """`send_message` as one result object, whatever the outcome."""
    started = time.monotonic()
    reply = await send_message(entry, text, sender=sender, wait=wait)
    if reply.result is not None:
        return reply.result
    return failed_result(
        reply, session_id=entry.session_id, duration_ms=round((time.monotonic() - started) * 1000)
    )
