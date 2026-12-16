"""Request checks shared by every loopback server: only our own host names and origins pass.

A page in any browser tab can reach `127.0.0.1` (and a rebinding DNS name can resolve to it), so
the token alone is not the only gate: the `Host` header must name the loopback address and a
browser's `Origin` must be our own page (or one of the explicitly allowed ones).
"""

import secrets
from collections.abc import Collection
from urllib.parse import urlsplit

LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "[::1]"})


def is_loopback(host: str) -> bool:
    return host.strip("[]") in {"127.0.0.1", "localhost", "::1"}


def new_token() -> str:
    return secrets.token_urlsafe(24)


def same_token(given: str | None, token: str) -> bool:
    return given is not None and secrets.compare_digest(given.encode(), token.encode())


def host_ok(header: str | None, port: int | None) -> bool:
    """`Host` must be a loopback name on our port (any port when `port` is None)."""
    if not header:
        return False
    try:
        parts = urlsplit(f"//{header}")
        name, given = parts.hostname, parts.port
    except ValueError:
        return False
    if name is None:
        return False
    shown = f"[{name}]" if ":" in name else name
    return shown in LOOPBACK_NAMES and (port is None or given == port)


def origin_ok(origin: str | None, port: int | None, extra: Collection[str] = ()) -> bool:
    """No `Origin` (a non-browser client) passes; a browser's must be ours or in `extra`."""
    if origin is None:
        return True
    if origin in extra:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme != "http" or parts.path or parts.query or not parts.netloc:
        return False
    return host_ok(parts.netloc, port)
