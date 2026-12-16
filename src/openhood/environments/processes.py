# pyright: basic
"""Süreç ağacı: komutun başlattığı her şey birlikte izlenir ve birlikte öldürülür.

Windows'ta süreç askıda başlatılır, bir Job Object'e eklenir, sonra uyandırılır: bash'in
`&` ile bıraktığı torunlar da aynı işin içindedir. İş nesnesi "tutamaç kapanınca öldür"
ayarlıdır; harness kapanınca (tutamaç kendiliğinden kapanır) geride süreç kalmaz.
POSIX'te süreç kendi oturumunda başlar; süreç grubu öldürülür.
"""

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from typing import Any

_CREATE_SUSPENDED = 0x00000004

# Every command the harness starts carries `OPENHOOD_RUN=<environment id>.<command id>`.
# A child that escapes the process group (`setsid`, double fork) keeps the variable, so
# the sweep below still finds and stops it. Linux only; Windows has the Job Object.
# Escape limit: a command can start a process with the variable removed (`env -u OPENHOOD_RUN
# setsid ...`) and no sweep sees it; this guards against accidents, not a hostile command.
# Everything marked dies on shutdown, including what was meant to outlive the command
# (a browser opened with xdg-open, a tmux server, gpg-agent).
RUN_MARKER_ENV = "OPENHOOD_RUN"
_MARKER_KEY = (RUN_MARKER_ENV + "=").encode()


def marked_pids(marker: str) -> list[int]:
    """Live processes whose marker is `marker` or starts with `marker + "."` (Linux)."""
    if not sys.platform.startswith("linux"):
        return []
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


class _WindowsJob:
    """Win32 Job Object: süreç ağacını tek tutamaçla izler ve öldürür (ctypes)."""

    def __init__(self, pid: int) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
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
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        ntdll = ctypes.WinDLL("ntdll")  # pyright: ignore[reportAttributeAccessIssue]
        ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

        self._handle = kernel32.CreateJobObjectW(None, None)
        process = kernel32.OpenProcess(_PROCESS_ACCESS, False, pid)
        try:
            if self._handle:
                limits = _ExtendedLimits()  # pyright: ignore[reportUndefinedVariable]
                limits.basic.flags = _KILL_ON_JOB_CLOSE
                kernel32.SetInformationJobObject(
                    self._handle, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
                )
                if process:
                    kernel32.AssignProcessToJobObject(self._handle, process)
        finally:
            # Ne olursa olsun süreç uyandırılır: askıda unutulan komut sonsuza dek bekler.
            if process:
                ntdll.NtResumeProcess(process)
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
