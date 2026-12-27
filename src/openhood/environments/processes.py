# pyright: basic
"""Süreç ağacı: komutun başlattığı her şey birlikte izlenir ve birlikte öldürülür.

Windows'ta süreç askıda başlatılır, bir Job Object'e eklenir, sonra uyandırılır: bash'in
`&` ile bıraktığı torunlar da aynı işin içindedir. İş nesnesi "tutamaç kapanınca öldür"
ayarlıdır; harness kapanınca (tutamaç kendiliğinden kapanır) geride süreç kalmaz.
POSIX'te süreç kendi oturumunda başlar; süreç grubu öldürülür.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any

_CREATE_SUSPENDED = 0x00000004

# Every command the harness starts carries `OPENHOOD_RUN=<parent marker>.<id>...`.
# A child that escapes the process group (`setsid`, double fork) keeps the variable, so
# the sweep below still finds and stops it by prefix. Windows has the Job Object instead.
# The sweep reads `/proc/<pid>/environ`, which only Linux exposes unprivileged; on other
# POSIX systems (macOS) markers are not collected, so only the process group is killed and
# a detached descendant that left the group (`setsid`) survives (documented platform limit).
# Escape limit: a command can start a process with the variable removed (`env -u OPENHOOD_RUN
# setsid ...`) and no sweep sees it; this guards against accidents, not a hostile command.
# Everything marked dies on shutdown, including what was meant to outlive the command
# (a browser opened with xdg-open, a tmux server, gpg-agent).
RUN_MARKER_ENV = "OPENHOOD_RUN"
_MARKER_KEY = (RUN_MARKER_ENV + "=").encode()


# Windows programs look for a bare name (`ruff`) in the current folder before PATH, and that
# folder is the project. With this in its environment a child, and what it starts, does not.
NO_CURRENT_FOLDER: dict[str, str] = (
    {"NODEFAULTCURRENTDIRECTORYINEXEPATH": "1"} if sys.platform == "win32" else {}
)


def find_program(name: str, path: str | None = None) -> str | None:
    """A helper program's full path; `path`: folders to search instead of PATH.

    On Windows `shutil.which` looks in the current folder first. That folder is the project, so a
    file the agent wrote there (`rg.cmd`) would run without anybody being asked. Only absolute
    PATH entries count here."""
    folders = (os.environ.get("PATH", os.defpath) if path is None else path).split(os.pathsep)
    for folder in folders:
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        # A name with a folder is looked up there and nowhere else.
        if found := shutil.which(os.path.join(folder, name)):
            return found
    return None


def marked_pids(marker: str) -> list[int]:
    """Live processes whose marker is `marker` or starts with `marker + "."` (Linux only)."""
    if not sys.platform.startswith("linux"):  # macOS has no unprivileged way to read another
        return []  # process's environment; only the process group is killed there.
    found: list[int] = []
    me = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit() or int(entry) == me:
            continue
        try:
            with open(f"/proc/{entry}/environ", "rb") as handle:
                data = handle.read()
        except OSError:  # gone, or not ours
            continue
        for item in data.split(b"\0"):
            if item.startswith(_MARKER_KEY):
                value = item[len(_MARKER_KEY) :].decode("utf-8", "replace")
                if value == marker or value.startswith(marker + "."):
                    found.append(int(entry))
                break
    return found


def kill_marked(marker: str) -> None:
    for pid in marked_pids(marker):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


def spawn_options() -> dict[str, Any]:
    """`Popen`/`create_subprocess_exec`'e verilecek ayarlar: süreç ağacı izlenebilsin."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED}
    return {"start_new_session": True}


class ProcessTree:
    """`spawn_options` ile başlatılmış bir sürecin ağacı; Windows'ta süreci uyandırır."""

    def __init__(self, pid: int, marker: str | None = None) -> None:
        self.pid = pid
        self._marker = marker
        self._job = _WindowsJob(pid) if sys.platform == "win32" else None
        self._lock = threading.Lock()  # the UI thread may stop a job while the agent polls it

    def alive(self) -> int:
        """Ağaçta yaşayan süreç sayısı (POSIX'te grup yaşıyorsa 1); kapatılmış ağaç 0."""
        if sys.platform == "win32":
            with self._lock:
                return self._job.active_processes() if self._job is not None else 0
        try:
            os.killpg(self.pid, 0)
        except (ProcessLookupError, PermissionError):
            return 0
        return 1

    def escaped(self) -> bool:
        """True when a marked process outlives the group (`setsid`, double fork). Only kill and
        shutdown look at this; a job's end is decided by `alive()` (the group) alone."""
        return bool(self._marker and marked_pids(self._marker))

    def kill(self) -> None:
        if sys.platform == "win32":
            with self._lock:
                if self._job is not None:
                    self._job.terminate()
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)
            if self._marker:
                kill_marked(self._marker)

    def stop(self, wait_seconds: float = 1.0) -> bool:
        """Kills the tree and waits until nothing of it is left; False when something survived."""
        self.kill()
        deadline = time.monotonic() + wait_seconds
        while self.alive() or self.escaped():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    def close(self) -> None:
        """Windows'ta tutamacı bırakır; işte hâlâ süreç varsa onlar da ölür."""
        with self._lock:
            job, self._job = self._job, None
        if job is not None:
            job.close()


def tree_for_process(process: Any, marker: str | None = None) -> ProcessTree:
    """Builds the tree for a freshly spawned `Popen`; if setup fails, stops the child through
    the caller's own handle (on Windows the job's OpenProcess fallback may also fail, and a
    suspended child would otherwise hang forever)."""
    try:
        return ProcessTree(process.pid, marker)
    except BaseException:
        with contextlib.suppress(OSError):
            process.kill()
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            process.wait(timeout=5)
        raise


class _WindowsJob:
    """Win32 Job Object: süreç ağacını tek tutamaçla izler ve öldürür (ctypes)."""

    def __init__(self, pid: int) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._handle: int | None = None
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
        self._kernel32 = kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        kernel32.QueryInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
        )
        kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        ntdll = ctypes.WinDLL("ntdll")  # pyright: ignore[reportAttributeAccessIssue]
        ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

        def terminate_suspended() -> None:
            """A child left suspended because its job could not be set up must not hang."""
            handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
            if handle:
                kernel32.TerminateProcess(handle, 1)
                kernel32.CloseHandle(handle)

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            error = ctypes.get_last_error()  # pyright: ignore[reportAttributeAccessIssue]
            terminate_suspended()
            raise OSError(error, f"CreateJobObjectW failed for child process {pid}")
        process = kernel32.OpenProcess(_PROCESS_ACCESS, False, pid)
        if not process:
            error = ctypes.get_last_error()  # pyright: ignore[reportAttributeAccessIssue]
            kernel32.CloseHandle(job)
            terminate_suspended()
            raise OSError(error, f"OpenProcess failed for child process {pid}")
        self._handle = job
        try:
            limits = _ExtendedLimits()  # pyright: ignore[reportUndefinedVariable]
            limits.basic.flags = _KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(
                job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                error = ctypes.get_last_error()  # pyright: ignore[reportAttributeAccessIssue]
                raise OSError(error, "SetInformationJobObject failed")
            if not kernel32.AssignProcessToJobObject(job, process):
                error = ctypes.get_last_error()  # pyright: ignore[reportAttributeAccessIssue]
                raise OSError(error, "AssignProcessToJobObject failed")
            status = ntdll.NtResumeProcess(process)
            if status != 0:
                raise OSError(status, "NtResumeProcess failed")
        except BaseException:
            # Never resume (or leave suspended) a child whose job could not be set up.
            self._handle = None
            kernel32.TerminateJobObject(job, 1)
            kernel32.TerminateProcess(process, 1)
            kernel32.CloseHandle(job)
            raise
        finally:
            kernel32.CloseHandle(process)

    def active_processes(self) -> int:
        if not self._handle:
            return 0
        info = _Accounting()  # pyright: ignore[reportUndefinedVariable]
        ok = self._kernel32.QueryInformationJobObject(
            self._handle,
            _BASIC_ACCOUNTING,
            self._ctypes.byref(info),
            self._ctypes.sizeof(info),
            None,
        )
        return int(info.active) if ok else 0

    def terminate(self) -> None:
        if self._handle:
            self._kernel32.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


# Win32 sabitleri ve yapıları (winnt.h). Yalnız Windows'ta kullanılır.
_PROCESS_TERMINATE = 0x0001
_PROCESS_ACCESS = 0x0001 | 0x0100 | 0x0200 | 0x0800  # TERMINATE, SET_QUOTA, SUSPEND_RESUME
_KILL_ON_JOB_CLOSE = 0x00002000
_BASIC_ACCOUNTING = 1
_EXTENDED_LIMITS = 9

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = (
            ("per_process_user_time", ctypes.c_int64),
            ("per_job_user_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        )

    class _IoCounters(ctypes.Structure):
        _fields_ = tuple((name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob"))

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("basic", _BasicLimits),
            ("io", _IoCounters),
            ("process_memory_limit", ctypes.c_size_t),
            ("job_memory_limit", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        )

    class _Accounting(ctypes.Structure):
        _fields_ = (
            ("user_time", ctypes.c_int64),
            ("kernel_time", ctypes.c_int64),
            ("period_user_time", ctypes.c_int64),
            ("period_kernel_time", ctypes.c_int64),
            ("page_faults", wintypes.DWORD),
            ("total", wintypes.DWORD),
            ("active", wintypes.DWORD),
            ("terminated", wintypes.DWORD),
        )
