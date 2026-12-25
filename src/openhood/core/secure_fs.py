"""Project-root-bound file access without a path race (dir_fd on POSIX).

Model-facing layers read project files and write harness spill files with paths a project
could turn into symlinks between a check and the open. On POSIX every component is opened
relative to an already-open directory descriptor with O_NOFOLLOW, so a component that is a
link (or becomes one) is refused and the open cannot leave the root. On Windows, which has
neither dir_fd nor O_NOFOLLOW, the earlier containment + lstat/is_file checks are kept as a
fallback.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from pathlib import Path

DIR_FD = (
    os.name == "posix"
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and getattr(os, "supports_dir_fd", None) is not None
    and os.open in os.supports_dir_fd
)

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_READ_FLAGS = os.O_RDONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC | _BINARY


def _root_real(root: Path) -> Path:
    try:
        return root.resolve()
    except OSError:
        return root


def relative_parts(
    root: Path, rel: str | Path, *, allow_absolute: bool = False
) -> tuple[str, ...] | None:
    """Path components of `rel` under `root`; None for absolute (unless allowed), empty,
    escaping (``..``) or anchored paths."""
    path = Path(rel)
    if path.is_absolute():
        if not allow_absolute:
            return None
        try:
            path = path.resolve().relative_to(_root_real(root))
        except (OSError, ValueError):
            return None
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if not parts or path.anchor or any(part == ".." for part in parts):
        return None
    return parts


def _check_regular(descriptor: int, label: Path) -> None:
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        raise OSError(f"refusing non-regular file: {label}")


def _open_child_dir(parent: int, part: str, *, create: bool) -> int:
    flags = os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC
    try:
        return os.open(part, flags, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            raise
    with contextlib.suppress(FileExistsError):
        os.mkdir(part, 0o777, dir_fd=parent)
    return os.open(part, flags, dir_fd=parent)


def _open_dirs(root: Path, parts: tuple[str, ...], *, create: bool) -> int:
    """Descriptor of `root/parts...`; a link at any component is refused (ELOOP/ENOTDIR)."""
    descriptor = os.open(_root_real(root), os.O_RDONLY | _DIRECTORY | _CLOEXEC)
    try:
        for part in parts:
            child = _open_child_dir(descriptor, part, create=create)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_regular(root: Path, parts: tuple[str, ...]) -> int:
    parent = _open_dirs(root, parts[:-1], create=False)
    try:
        descriptor = os.open(parts[-1], _READ_FLAGS, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        _check_regular(descriptor, _root_real(root).joinpath(*parts))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _inside_path(root_real: Path, path: Path) -> bool:
    try:
        return root_real in path.resolve().parents
    except OSError:
        return False


def _fallback_regular(root: Path, parts: tuple[str, ...]) -> Path | None:
    """Containment + is_file (Windows): the file a path-based check would have opened."""
    root_real = _root_real(root)
    path = _root_real(root).joinpath(*parts)
    try:
        resolved = path.resolve()
        if root_real not in resolved.parents or not resolved.is_file():
            return None
        return resolved
    except (OSError, ValueError):
        return None


def read_text(
    root: Path,
    rel: str | Path,
    *,
    errors: str = "replace",
    allow_absolute: bool = False,
) -> str | None:
    """Text of the regular file `rel` inside `root`; None when missing, a link, outside or
    not a regular file."""
    parts = relative_parts(root, rel, allow_absolute=allow_absolute)
    if parts is None:
        return None
    if DIR_FD:
        try:
            descriptor = _open_regular(root, parts)
        except (OSError, ValueError):
            return None
        try:
            handle = os.fdopen(descriptor, "r", encoding="utf-8", errors=errors)
        except (OSError, ValueError):
            os.close(descriptor)
            return None
        try:
            return handle.read()
        except (OSError, ValueError):
            return None
        finally:
            handle.close()
    resolved = _fallback_regular(root, parts)
    if resolved is None:
        return None
    try:
        return resolved.read_text(encoding="utf-8", errors=errors)
    except (OSError, ValueError):
        return None


def is_regular(root: Path, rel: str | Path, *, allow_absolute: bool = False) -> bool:
    """True when `rel` names a regular file inside `root` (no link component on POSIX)."""
    parts = relative_parts(root, rel, allow_absolute=allow_absolute)
    if parts is None:
        return False
    if DIR_FD:
        try:
            descriptor = _open_regular(root, parts)
        except (OSError, ValueError):
            return False
        os.close(descriptor)
        return True
    return _fallback_regular(root, parts) is not None


def _write_descriptor(descriptor: int, text: str, newline: str | None) -> None:
    try:
        handle = os.fdopen(descriptor, "w", encoding="utf-8", newline=newline)
    except BaseException:
        os.close(descriptor)
        raise
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_at(
    parent: int,
    name: str,
    text: str,
    *,
    exclusive: bool,
    mode: int,
    newline: str | None,
    label: Path,
) -> None:
    """Writes `name` under `parent` without truncating an existing inode.

    Content goes to a fresh temp file (mode 0600 by default) in the same directory and the name
    is swapped over with rename: a hard link to the old inode elsewhere keeps its content. An
    existing target that is not a regular file is refused, and O_NONBLOCK keeps a FIFO target
    from blocking.
    """
    flags = os.O_WRONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC | _BINARY
    if exclusive:
        descriptor = os.open(name, flags | os.O_CREAT | os.O_EXCL, mode, dir_fd=parent)
        try:
            try:
                _check_regular(descriptor, label)
            except BaseException:
                os.close(descriptor)
                raise
            _write_descriptor(descriptor, text, newline)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=parent)
            raise
        return
    try:
        info = os.lstat(name, dir_fd=parent)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise OSError(f"refusing non-regular file: {label}")
    temp = f".secure-fs-{secrets.token_hex(8)}.tmp"
    descriptor = os.open(temp, flags | os.O_CREAT | os.O_EXCL, mode, dir_fd=parent)
    try:
        try:
            _check_regular(descriptor, label)
        except BaseException:
            os.close(descriptor)
            raise
        _write_descriptor(descriptor, text, newline)
        os.rename(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=parent)
        raise


def write_text(
    root: Path,
    rel: str | Path,
    text: str,
    *,
    exclusive: bool = False,
    mode: int = 0o600,
    mkdirs: bool = False,
    newline: str | None = "",
) -> None:
    """Writes `text` to the regular file `rel` inside `root`; a non-regular target (a link,
    folder, FIFO) or a link component is refused with OSError."""
    parts = relative_parts(root, rel)
    if parts is None:
        raise OSError(f"path leaves the project root: {rel}")
    if DIR_FD:
        parent = _open_dirs(root, parts[:-1], create=mkdirs)
        try:
            _write_at(
                parent,
                parts[-1],
                text,
                exclusive=exclusive,
                mode=mode,
                newline=newline,
                label=_root_real(root).joinpath(*parts),
            )
        finally:
            os.close(parent)
    else:
        root_real = _root_real(root)
        path = root_real.joinpath(*parts)
        if not _inside_path(root_real, path):
            raise OSError(f"spill path leaves the project root: {path}")
        if mkdirs:
            path.parent.mkdir(parents=True, exist_ok=True)
        if not _inside_path(root_real, path):
            raise OSError(f"spill path leaves the project root: {path}")
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            info = None
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise OSError(f"refusing non-regular file: {path}")
        flags = os.O_WRONLY | _NOFOLLOW | _NONBLOCK | _BINARY
        if exclusive:
            descriptor = os.open(path, flags | os.O_CREAT | os.O_EXCL, mode)
            try:
                try:
                    _check_regular(descriptor, path)
                except BaseException:
                    os.close(descriptor)
                    raise
                _write_descriptor(descriptor, text, newline)
            except BaseException:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
                raise
            return
        temp_path = path.with_name(f".secure-fs-{secrets.token_hex(8)}.tmp")
        descriptor = os.open(temp_path, flags | os.O_CREAT | os.O_EXCL, mode)
        try:
            try:
                _check_regular(descriptor, temp_path)
            except BaseException:
                os.close(descriptor)
                raise
            _write_descriptor(descriptor, text, newline)
            os.replace(temp_path, path)
        except BaseException:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
            raise
