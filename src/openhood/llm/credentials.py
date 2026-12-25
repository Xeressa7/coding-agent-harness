"""Kayıtlı API anahtarları: sohbette `/connect` ile bir kez girilen anahtar diskte durur.

Anahtar ortam değişkeninin adıyla saklanır (`OPENCODE_API_KEY` gibi); bu yüzden
aynı anahtarı kullanan sağlayıcılar (OpenCode Zen ve Go) bir kez bağlanır. Ortam
değişkeni tanımlıysa o kazanır: geçici bir deneme dosyaya dokunmadan başka anahtar
kullanabilir. Dosya yalnız sahibinin okuyacağı izinle yazılır (0600, geçici dosya +
`os.replace`; klasör yeni açılıyorsa 0700); değer hiçbir yerde gösterilmez.

Dosya bozuksa okuma boş döner ama yazma reddedilir: yoksa tek bir anahtar kaydı, dosyadaki
bütün diğer anahtarları silerdi.
"""

import contextlib
import errno
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, cast

from openhood.llm.base import LLMError

AUTH_PATH = Path.home() / ".openhood" / "auth.json"

KeySource = Literal["env", "file"]
_LOCK_WAIT_SECONDS = 30.0
_UPDATE_LOCK = threading.Lock()  # threads of one process also take turns


class CredentialsError(LLMError):
    """The key file exists but cannot be read safely; nothing was written."""


def load_keys(path: Path | None = None) -> dict[str, str]:
    """Kayıtlı anahtarlar; dosya yoksa ya da okunamıyorsa boş."""
    try:
        raw: Any = json.loads((path or AUTH_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    keys = cast(dict[str, Any], raw)
    return {name: value for name, value in keys.items() if isinstance(value, str) and value}


def save_key(name: str, value: str, path: Path | None = None) -> None:
    path = path or AUTH_PATH
    with _UPDATE_LOCK, _file_lock(path):
        entries = _read_for_update(path)
        entries[name] = value
        _write(entries, path)


def remove_key(name: str, path: Path | None = None) -> bool:
    """Kayıtlı anahtarı siler; silinecek bir şey varsa True."""
    path = path or AUTH_PATH
    with _UPDATE_LOCK, _file_lock(path):
        entries = _read_for_update(path)
        if entries.pop(name, None) is None:
            return False
        _write(entries, path)
        return True


def _try_lock(descriptor: int) -> bool | None:
    busy = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK}
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        return False if e.errno in busy else None
    return True


def _unlock(descriptor: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def _file_lock(path: Path) -> Generator[None]:
    """Cross-process lock next to the key file; removed again so no extra file is left.

    A missing lock file or an unavailable lock is an error: writing keys unprotected could
    lose another process's key."""
    lock_path = path.with_name(path.name + ".lock")
    try:
        ensure_private_dir(lock_path.parent)
    except OSError as e:
        raise CredentialsError(
            f"Cannot create the key folder for {lock_path}: {e}. Nothing was changed."
        ) from e
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    descriptor: int | None = None
    try:
        while True:
            try:
                if descriptor is None:
                    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            except OSError as e:
                raise CredentialsError(
                    f"Cannot open the key file lock {lock_path}: {e}. Nothing was changed."
                ) from e
            held = _try_lock(descriptor)
            if held is None:
                raise CredentialsError(
                    f"Cannot lock {lock_path}: file locking is unavailable. Nothing was changed."
                )
            while held is False:
                if time.monotonic() > deadline:
                    raise CredentialsError(f"Timed out waiting for the key file lock: {lock_path}")
                time.sleep(0.01)
                held = _try_lock(descriptor)
                if held is None:
                    raise CredentialsError(
                        f"Cannot lock {lock_path}: file locking is unavailable. "
                        "Nothing was changed."
                    )
            try:
                here = os.fstat(descriptor)
                there = os.stat(lock_path)
            except FileNotFoundError:
                _unlock(descriptor)
                os.close(descriptor)
                descriptor = None
                continue
            if (here.st_dev, here.st_ino) != (there.st_dev, there.st_ino):
                _unlock(descriptor)  # an earlier holder unlinked the file; take the new one
                os.close(descriptor)
                descriptor = None
                continue
            break
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                lock_path.unlink(missing_ok=True)
            _unlock(descriptor)
    finally:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)


def environment(path: Path | None = None) -> dict[str, str]:
    """Sağlayıcıların okuduğu ortam: kayıtlı anahtarlar, üstünde gerçek ortam değişkenleri."""
    return {**load_keys(path), **os.environ}


def key_source(
    name: str, env: Mapping[str, str] | None = None, path: Path | None = None
) -> KeySource | None:
    """Anahtar nereden geliyor: ortam değişkeni, kayıtlı dosya ya da hiçbir yerden (None)."""
    if (os.environ if env is None else env).get(name):
        return "env"
    return "file" if name in load_keys(path) else None


def _read_for_update(path: Path) -> dict[str, Any]:
    """The whole file as it is (other entries kept); a missing file is empty, a corrupt one
    raises instead of being overwritten."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise CredentialsError(f"Cannot read {path}: {e}. Nothing was changed.") from e
    if not text.strip():
        return {}
    try:
        raw: Any = json.loads(text)
    except ValueError as e:
        raise CredentialsError(
            f"{path} is not valid JSON ({e}). Fix or delete it; nothing was changed."
        ) from e
    if not isinstance(raw, dict):
        raise CredentialsError(f"{path} does not hold a JSON object. Nothing was changed.")
    return cast(dict[str, Any], raw)


def _write(entries: dict[str, Any], path: Path) -> None:
    write_private(path, json.dumps(entries, indent=2))


def ensure_private_dir(path: Path) -> None:
    """Creates the folder 0700 (the umask masks mkdir's mode) and repairs an older, wider one.

    Repairing matters for installs made before the folder was created private: the next
    credential write tightens it instead of leaving it world-readable forever.
    """
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):  # a file system without POSIX modes (network shares)
        path.chmod(0o700)


def write_private(path: Path, text: str) -> None:
    """Writes a secret file: created 0600 (never briefly wider), then moved over `path`
    atomically, so a crash leaves either the old file or the new one."""
    ensure_private_dir(path.parent)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
