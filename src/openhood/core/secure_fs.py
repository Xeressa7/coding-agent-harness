"""Project-root-bound file access without a path race (dir_fd on POSIX).

Model-facing layers read project files and write harness spill files with paths a project
could turn into symlinks between a check and the open. On POSIX every component is opened
relative to an already-open directory descriptor with O_NOFOLLOW, so a component that is a
link (or becomes one) is refused and the open cannot leave the root. Windows has neither dir_fd
nor O_NOFOLLOW: there the real location of the opened file is read from its handle before the
file is used, and a write holds its folders open, so none of them can be swapped meanwhile.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

from openhood.environments import links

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


_SHARE = 0x3  # FILE_SHARE_READ | FILE_SHARE_WRITE; without DELETE a held folder cannot be renamed

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _KERNEL.CreateFileW.restype = wintypes.HANDLE
    _KERNEL.CloseHandle.argtypes = [wintypes.HANDLE]
    _KERNEL.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _KERNEL.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _MAX_PATH_CHARS = 32768
    _FILE_LIST_DIRECTORY = 0x1
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000  # needed to open a folder

    def _handle_path(handle: int) -> Path:
        """Where the open file or folder really is, after every link on the way."""
        buffer = ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
        length = _KERNEL.GetFinalPathNameByHandleW(handle, buffer, _MAX_PATH_CHARS, 0)
        if not 0 < length < _MAX_PATH_CHARS:
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(links.plain_path(buffer.value))

    def _real_location(descriptor: int, path: Path) -> Path:
        return _handle_path(msvcrt.get_osfhandle(descriptor))

    @contextlib.contextmanager
    def _held(folder: Path) -> Iterator[Path]:
        """Keeps `folder` open, so it cannot be renamed or removed; yields its real location."""
        handle = _KERNEL.CreateFileW(
            links.long_path(folder),
            _FILE_LIST_DIRECTORY,
            _SHARE,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield _handle_path(handle)
        finally:
            _KERNEL.CloseHandle(handle)

else:

    def _real_location(descriptor: int, path: Path) -> Path:
        return path.resolve()

    @contextlib.contextmanager
    def _held(folder: Path) -> Iterator[Path]:
        yield folder.resolve(strict=True)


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


def _check_inside(root_real: Path, real: Path) -> None:
    if real == root_real or not links.within(str(real), str(root_real)):
        raise OSError(f"path leaves the project root: {real}")


def _fallback_regular(root: Path, parts: tuple[str, ...]) -> Path | None:
    """Containment + is_file (Windows): a first check by path; `_open_checked` decides."""
    root_real = _root_real(root)
    path = _root_real(root).joinpath(*parts)
    try:
        resolved = path.resolve()
        if root_real not in resolved.parents or not os.path.isfile(links.long_path(resolved)):
            return None
        return resolved
    except (OSError, ValueError):
        return None


def _open_checked(root: Path, parts: tuple[str, ...]) -> int:
    """Windows: opens the file, then makes sure the opened one is a plain file inside `root`."""
    resolved = _fallback_regular(root, parts)
    if resolved is None:
        raise FileNotFoundError(root.joinpath(*parts))
    descriptor = os.open(links.long_path(resolved), _READ_FLAGS | getattr(os, "O_NOINHERIT", 0))
    try:
        _check_regular(descriptor, resolved)
        _check_inside(_root_real(root), _real_location(descriptor, resolved))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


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
    try:
        descriptor = _open_regular(root, parts) if DIR_FD else _open_checked(root, parts)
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


@contextlib.contextmanager
def _held_parent(root_real: Path, parts: tuple[str, ...], *, create: bool) -> Iterator[Path]:
    """The real folder `root/parts...` with every folder down to it held open and checked."""
    with contextlib.ExitStack() as held:
        folder = held.enter_context(_held(root_real))
        for part in parts:
            place = folder / part
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(links.long_path(place))
            folder = held.enter_context(_held(place))
            _check_inside(root_real, folder)
        yield folder


def _write_in(
    folder: Path,
    name: str,
    text: str,
    *,
    root_real: Path,
    exclusive: bool,
    mode: int,
    newline: str | None,
) -> None:
    """`_write_at` for a held folder (Windows): nothing is written before the new file's real
    location is known to be inside the root."""
    target = folder / name
    if links.kind(target) not in ("missing", "file"):
        raise OSError(f"refusing non-regular file: {target}")
    created = target if exclusive else folder / f".secure-fs-{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY
    descriptor = os.open(links.long_path(created), flags | getattr(os, "O_NOINHERIT", 0), mode)
    try:
        try:
            created = _real_location(descriptor, created)  # also what a failure removes
            _check_regular(descriptor, created)
            _check_inside(root_real, created)
        except BaseException:
            os.close(descriptor)
            raise
        _write_descriptor(descriptor, text, newline)
        if not exclusive:
            os.replace(links.long_path(created), links.long_path(created.with_name(name)))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(links.long_path(created))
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
        with _held_parent(root_real, parts[:-1], create=mkdirs) as folder:
            _write_in(
                folder,
                parts[-1],
                text,
                root_real=root_real,
                exclusive=exclusive,
                mode=mode,
                newline=newline,
            )
