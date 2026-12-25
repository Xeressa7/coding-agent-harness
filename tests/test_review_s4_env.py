"""Windows Job Object kurulum hatalarının mantık testleri (ctypes sahte DLL ile)."""

import ctypes
import subprocess
import sys
import types
from typing import Any

import pytest

import openhood.environments.jobs as jobs
import openhood.environments.processes as processes
import openhood.environments.subagents as subagents
from openhood.environments.processes import (  # pyright: ignore[reportPrivateUsage]
    _PROCESS_ACCESS,  # pyright: ignore[reportPrivateUsage]
    _PROCESS_TERMINATE,  # pyright: ignore[reportPrivateUsage]
    _WindowsJob,  # pyright: ignore[reportPrivateUsage]
)


class _FakePopen:
    pid = 1234

    def __init__(self) -> None:
        self.killed = False
        self.waited: list[float | None] = []

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waited.append(timeout)
        return 1


class _FakeFunc:
    def __init__(self, result: Any = 1) -> None:
        self.result = result
        self.calls: list[tuple[Any, ...]] = []
        self.restype: Any = None
        self.argtypes: Any = None

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self.result() if callable(self.result) else self.result


def _sequence(*values: int) -> Any:
    remaining = list(values)

    def next_value() -> int:
        return remaining.pop(0) if remaining else 0

    return next_value


class _FakeBasic(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint32)]  # type: ignore[attr-defined]


class _FakeLimits(ctypes.Structure):
    _fields_ = [("basic", _FakeBasic)]  # type: ignore[attr-defined]


def _fake_win32(
    monkeypatch: pytest.MonkeyPatch,
    *,
    create: int = 101,
    open_process: tuple[int, ...] = (202,),
    set_limits: int = 1,
    assign: int = 1,
    resume: int = 0,
) -> dict[str, _FakeFunc]:
    funcs = {
        "CreateJobObjectW": _FakeFunc(create),
        "OpenProcess": _FakeFunc(_sequence(*open_process)),
        "SetInformationJobObject": _FakeFunc(set_limits),
        "AssignProcessToJobObject": _FakeFunc(assign),
        "QueryInformationJobObject": _FakeFunc(1),
        "TerminateJobObject": _FakeFunc(1),
        "TerminateProcess": _FakeFunc(1),
        "CloseHandle": _FakeFunc(1),
        "NtResumeProcess": _FakeFunc(resume),
    }
    dll = types.SimpleNamespace(**funcs)

    def win_dll(*args: object, **kwargs: object) -> Any:
        return dll

    def last_error() -> int:
        return 5

    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", last_error, raising=False)
    monkeypatch.setattr(processes, "_ExtendedLimits", _FakeLimits, raising=False)
    return funcs


def test_windows_job_success_resumes_the_child_and_keeps_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    funcs = _fake_win32(monkeypatch)

    job = _WindowsJob(1234)
    try:
        assert job._handle == 101  # pyright: ignore[reportPrivateUsage]
        assert funcs["NtResumeProcess"].calls == [(202,)]
        assert funcs["CloseHandle"].calls == [(202,)]  # process handle, job stays open
        assert funcs["TerminateProcess"].calls == []
        assert funcs["TerminateJobObject"].calls == []
    finally:
        job.close()


@pytest.mark.parametrize(
    ("set_limits", "assign"),
    [(0, 1), (1, 0)],
    ids=["set-information-fails", "assign-to-job-fails"],
)
def test_windows_job_setup_failure_terminates_the_suspended_child(
    monkeypatch: pytest.MonkeyPatch, set_limits: int, assign: int
) -> None:
    funcs = _fake_win32(monkeypatch, set_limits=set_limits, assign=assign)

    with pytest.raises(OSError):
        _WindowsJob(1234)

    assert funcs["NtResumeProcess"].calls == []  # askıdaki süreç uyandırılmaz
    assert funcs["TerminateProcess"].calls == [(202, 1)]
    closed = {call[0] for call in funcs["CloseHandle"].calls}
    assert {101, 202} <= closed


def test_windows_job_create_failure_terminates_the_suspended_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    funcs = _fake_win32(monkeypatch, create=0, open_process=(404,))

    with pytest.raises(OSError):
        _WindowsJob(1234)

    assert funcs["OpenProcess"].calls == [(_PROCESS_TERMINATE, False, 1234)]
    assert funcs["TerminateProcess"].calls == [(404, 1)]
    assert funcs["CloseHandle"].calls == [(404,)]
    assert funcs["NtResumeProcess"].calls == []


def test_windows_job_open_process_failure_raises_when_the_fallback_handle_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both OpenProcess calls failed: the job has no handle to kill with and must raise so the
    caller that owns the Popen/process handle can terminate and reap the suspended child."""
    funcs = _fake_win32(monkeypatch, open_process=(0, 0))

    with pytest.raises(OSError):
        _WindowsJob(1234)

    assert funcs["OpenProcess"].calls == [
        (_PROCESS_ACCESS, False, 1234),
        (_PROCESS_TERMINATE, False, 1234),
    ]
    assert funcs["TerminateProcess"].calls == []
    assert funcs["CloseHandle"].calls == [(101,)]
    assert funcs["NtResumeProcess"].calls == []


def test_process_tree_setup_failure_kills_and_reaps_through_the_callers_popen_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sahte Win32 DLL hatası + gerçek Popen: kurulum hatasında çağıranın kendi tutamacıyla
    süreç sonlandırılır ve beklenir (askıda çocuk bırakılmaz)."""
    from openhood.environments.processes import tree_for_process

    funcs = _fake_win32(monkeypatch, open_process=(0, 0))
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="win32"))

        with pytest.raises(OSError):
            tree_for_process(process, "marker")

        assert process.returncode is not None  # killed and waited/reaped
        assert funcs["NtResumeProcess"].calls == []
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_background_job_tree_setup_failure_kills_and_reaps_its_popen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from openhood.environments.jobs import BackgroundJob

    funcs = _fake_win32(monkeypatch, open_process=(0, 0))
    started: list[_FakePopen] = []

    def fake_popen(*args: Any, **kwargs: Any) -> "_FakePopen":
        child = _FakePopen()
        started.append(child)
        return child

    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(jobs, "spawn_options", lambda: {})
    monkeypatch.setattr(jobs.subprocess, "Popen", fake_popen)

    with pytest.raises(OSError):
        BackgroundJob("j1", "x", ["x"], tmp_path, {})

    assert len(started) == 1
    assert started[0].killed and started[0].waited
    assert funcs["NtResumeProcess"].calls == []


def test_subagent_process_tree_setup_failure_kills_and_reaps_its_popen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from openhood.environments.subagents import SubagentProcess

    funcs = _fake_win32(monkeypatch, open_process=(0, 0))
    started: list[_FakePopen] = []

    def fake_popen(*args: Any, **kwargs: Any) -> "_FakePopen":
        child = _FakePopen()
        started.append(child)
        return child

    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(subagents, "spawn_options", lambda: {})
    monkeypatch.setattr(subagents.subprocess, "Popen", fake_popen)

    with pytest.raises(OSError):
        SubagentProcess("a1", "openhood", "x", ["x"], tmp_path, {}, background=True)

    assert len(started) == 1
    assert started[0].killed and started[0].waited
    assert funcs["NtResumeProcess"].calls == []


def test_windows_job_open_process_failure_terminates_with_a_fallback_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    funcs = _fake_win32(monkeypatch, open_process=(0, 303))

    with pytest.raises(OSError):
        _WindowsJob(1234)

    assert funcs["TerminateProcess"].calls == [(303, 1)]
    assert {101, 303} <= {call[0] for call in funcs["CloseHandle"].calls}
    assert funcs["NtResumeProcess"].calls == []


def test_windows_job_resume_failure_terminates_the_job_and_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    funcs = _fake_win32(monkeypatch, resume=5)

    with pytest.raises(OSError):
        _WindowsJob(1234)

    assert funcs["NtResumeProcess"].calls == [(202,)]
    assert funcs["TerminateJobObject"].calls == [(101, 1)]
    assert funcs["TerminateProcess"].calls == [(202, 1)]
    closed = {call[0] for call in funcs["CloseHandle"].calls}
    assert {101, 202} <= closed
