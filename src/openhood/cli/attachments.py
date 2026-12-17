"""Image attachments: from the clipboard, a dropped path or `--image`.

Each image is written under `~/.openhood/attachments/` named by its content hash (`sha256`);
the message carries only that path, and the same image added twice is one file. The type comes
from the first bytes, not the file name (a wrongly named file still goes through).
"""

import hashlib
import os
import shlex
from pathlib import Path
from urllib.parse import unquote, urlparse

from openhood.cli import copy
from openhood.core.config import OPENHOOD_HOME
from openhood.core.private_files import write_private_bytes
from openhood.messages import ImageAttachment

ATTACHMENTS_HOME = OPENHOOD_HOME / "attachments"
# The Anthropic API accepts 5 MB per image: a safe limit for every provider.
MAX_BYTES = 5 * 1024 * 1024
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}


class AttachmentError(ValueError):
    """An image could not be added; the message is shown to the user as it is."""


def sniff(data: bytes) -> str | None:
    """Image type from the first bytes; None for an unknown format."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{copy.decimal(size / (1024 * 1024))} MB"
    return f"{max(size // 1024, 1)} KB"


def store(data: bytes, name: str, folder: Path | None = None) -> ImageAttachment:
    """Writes the bytes to the store; AttachmentError for an unknown type or too large a file."""
    media_type = sniff(data)
    if media_type is None:
        raise AttachmentError(copy.attach_unsupported(name))
    if len(data) > MAX_BYTES:
        raise AttachmentError(
            copy.attach_too_big(name, human_size(len(data)), human_size(MAX_BYTES))
        )
    digest = hashlib.sha256(data).hexdigest()[:24]
    folder = folder or ATTACHMENTS_HOME  # read at call time (tests pass another folder)
    path = folder / f"{digest}.{_EXTENSIONS[media_type]}"
    if not path.exists():
        write_private_bytes(path, data)
    return ImageAttachment(path=str(path), media_type=media_type, name=name, size=len(data))


def from_file(path: Path, folder: Path | None = None) -> ImageAttachment:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AttachmentError(copy.attach_unreadable(path.name)) from exc
    return store(data, path.name, folder)


def _uri_path(uri: str) -> str:
    """file: URI to path. On Windows /C:/... becomes C:/... (url2pathname is deprecated in 3.14)."""
    path = unquote(urlparse(uri).path)
    if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return path


def split_pasted_paths(text: str, *, windows: bool) -> list[str]:
    """Splits pasted text into paths. POSIX mode treats `\\` as an escape; on Windows the
    quotes are stripped by hand so paths (`C:\\Users\\...`) stay intact."""
    if not windows:
        return shlex.split(text)
    parts = shlex.split(text, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def dropped_paths(text: str) -> list[Path] | None:
    """Files dragged onto the terminal arrive as pasted paths (quoted, file:// or with escaped
    spaces). Returns the paths when everything pasted is an existing image file; otherwise None
    (the text is pasted as text)."""
    text = text.strip()
    if not text:
        return None
    try:
        parts = split_pasted_paths(text, windows=os.name == "nt")
    except ValueError:
        return None
    paths: list[Path] = []
    for part in parts:
        if part.startswith("file:"):
            part = _uri_path(part)
        path = Path(part).expanduser()
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
            return None
        if not path.is_file():
            return None
        paths.append(path)
    return paths or None
