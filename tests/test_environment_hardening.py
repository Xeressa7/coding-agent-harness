"""Environment hardening: bounded output, children killed with their job, exit cleanup."""

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from openhood.environments.capture import HeadTail
from openhood.environments.local import LocalEnvironment, find_bash
from openhood.tools.bash import Bash, BashParams
from openhood.tools.jobs import JobStop, JobStopParams

pytestmark = pytest.mark.anyio

posix_bash = pytest.mark.skipif(
    find_bash() is None or sys.platform == "win32", reason="needs bash and POSIX process groups"
)
linux_bash = pytest.mark.skipif(
    find_bash() is None or sys.platform != "linux",
    reason="marker sweep reads /proc and is Linux-only",
)


def _alive(marker: str) -> bool:
    found = subprocess.run(["pgrep", "-f", f"^{marker}$"], capture_output=True).stdout
    return bool(found.strip())


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_head_tail_keeps_the_ends_on_line_boundaries_and_counts_the_rest() -> None:
    buffer = HeadTail(head=30, tail=30)
    for number in range(100):
        buffer.write(f"line {number:03}\n".encode())

    head, tail, dropped = buffer.parts()
    text = buffer.text()

    assert head.endswith(b"\n") and tail.startswith(b"line ") and tail.endswith(b"line 099\n")
    assert dropped == 100 * 9 - len(head) - len(tail)
    assert f"{dropped:,} bytes of output were dropped" in text
    assert text.startswith("line 000\n") and text.rstrip().endswith("line 099")


def test_head_tail_keeps_everything_that_fits() -> None:
    buffer = HeadTail(head=10, tail=10)
    buffer.write(b"0123456789abcdefghij")

    assert buffer.parts()[2] == 0 and buffer.text() == "0123456789abcdefghij"


@posix_bash
async def test_a_command_with_endless_output_is_held_to_a_bounded_buffer(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)

    result = await env.run("yes 'some repeated log line'", timeout_seconds=1)

    assert result.timed_out
    assert len(result.stdout) < 500_000
    assert result.dropped_bytes > 0 and "bytes of output were dropped" in result.stdout


@posix_bash
async def test_job_stop_kills_children_even_when_the_shell_already_exited(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)
    bash = Bash(env, root=tmp_path)

    await bash.run(BashParams(command="sleep 6101 &\nsleep 6101 &", background=True))
    job = env.jobs.get("j1")
    assert job is not None
    time.sleep(0.3)

    assert job.exit_code is None  # the shell is gone, its children are not
    assert _alive("sleep 6101")
    stopped = await JobStop(env.jobs).run(JobStopParams(job_id="j1"))

    assert stopped.content.startswith("j1 stopped.")
    assert not _alive("sleep 6101")


@posix_bash
async def test_stop_all_kills_the_children_of_a_finished_shell(tmp_path: Path) -> None:
    env = LocalEnvironment(tmp_path)
    Bash(env, root=tmp_path)

    env.start("sleep 6102 &")
    time.sleep(0.3)
    assert _alive("sleep 6102")
    env.jobs.stop_all()

    assert not _alive("sleep 6102")


@posix_bash
async def test_shutdown_kills_a_running_foreground_command_and_jobs(tmp_path: Path) -> None:
    import asyncio

    env = LocalEnvironment(tmp_path)
    env.start("sleep 6103")
    running = asyncio.create_task(env.run("sleep 6104", timeout_seconds=30))
    await asyncio.sleep(0.5)

    env.shutdown()
    result = await running

    assert not _alive("sleep 6103") and not _alive("sleep 6104")
    assert result.exit_code != 0


@posix_bash
async def test_shutdown_stops_a_running_background_subagent(tmp_path: Path) -> None:
    pid_file = tmp_path / "subchild.pid"
    script = tmp_path / "subagent.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    env = LocalEnvironment(tmp_path)
    agent = env.subagents.start(
        "openhood",
        "x",
        [sys.executable, str(script)],
        tmp_path,
        dict(os.environ),
        background=True,
    )
    deadline = time.monotonic() + 10
    while not pid_file.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert pid_file.exists()
    child = int(pid_file.read_text())
    assert _pid_alive(child) and not agent.finished

    env.shutdown()

    deadline = time.monotonic() + 5
    while _pid_alive(child) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not _pid_alive(child)
    assert agent.finished


@posix_bash
async def test_a_failed_process_tree_setup_kills_and_reaps_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openhood.environments.local as local_module

    spawned: list[Any] = []
    real_exec = local_module.asyncio.create_subprocess_exec

    async def capture(*args: Any, **kwargs: Any) -> Any:
        process = await real_exec(*args, **kwargs)
        spawned.append(process)
        return process

    def fail_tree(*args: Any, **kwargs: Any) -> Any:
        raise OSError("job object failed")

    monkeypatch.setattr(local_module, "ProcessTree", fail_tree)
    monkeypatch.setattr(local_module.asyncio, "create_subprocess_exec", capture)
    env = LocalEnvironment(tmp_path)
    with pytest.raises(OSError):
        await env.run("sleep 6107", timeout_seconds=30)

    assert len(spawned) == 1
    assert spawned[0].returncode is not None  # killed and waited/reaped


@linux_bash
async def test_a_nested_environment_extends_the_parent_marker_and_parent_sweep_kills_detached_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENHOOD_RUN", raising=False)
    root = tmp_path / "work"
    root.mkdir()
    parent_marker_file = tmp_path / "parent.marker"
    nested_marker_file = tmp_path / "nested.marker"
    pid_file = tmp_path / "detached.pid"
    script = tmp_path / "nested_openhood.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import asyncio, os
            from pathlib import Path
            from openhood.environments.local import LocalEnvironment
            from openhood.environments.processes import RUN_MARKER_ENV

            async def main():
                Path({str(parent_marker_file)!r}).write_text(
                    os.environ.get(RUN_MARKER_ENV, ""), encoding="utf-8"
                )
                env = LocalEnvironment(Path({str(root)!r}))
                result = await env.run(
                    "setsid sleep 7421 >/dev/null 2>&1 < /dev/null & echo $!", 10
                )
                assert result.exit_code == 0, result.stderr
                Path({str(pid_file)!r}).write_text(result.stdout.strip(), encoding="utf-8")
                Path({str(nested_marker_file)!r}).write_text(env._run_id, encoding="utf-8")
                os._exit(0)  # an abruptly ended nested run: no atexit cleanup

            asyncio.run(main())
            """
        ),
        encoding="utf-8",
    )
    parent = LocalEnvironment(root)
    result = await parent.run(f"{sys.executable} {script}", 15)
    assert result.exit_code == 0, result.stderr

    parent_marker = parent_marker_file.read_text(encoding="utf-8").strip()
    nested_marker = nested_marker_file.read_text(encoding="utf-8").strip()
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    try:
        assert parent_marker.startswith(parent._run_id + ".")
        assert nested_marker.startswith(parent_marker + ".")
        assert _pid_alive(pid)
        assert os.getsid(pid) == pid  # its own session: killpg cannot reach it
        entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        item = next(e for e in entries if e.startswith(b"OPENHOOD_RUN="))
        assert item.decode().removeprefix("OPENHOOD_RUN=").startswith(parent_marker + ".")

        parent.shutdown()
        deadline = time.monotonic() + 5
        while _pid_alive(pid) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not _pid_alive(pid)
    finally:
        if _pid_alive(pid):
            os.kill(pid, signal.SIGKILL)


@posix_bash
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_a_terminating_signal_cleans_up_jobs_and_foreground_commands(
    tmp_path: Path, name: str
) -> None:
    script = textwrap.dedent(
        f"""
        import asyncio, os, signal
        from pathlib import Path
        from openhood.environments.local import LocalEnvironment

        async def main():
            env = LocalEnvironment(Path({str(tmp_path)!r}))
            env.start("sleep 6105")
            task = asyncio.create_task(env.run("sleep 6106", timeout_seconds=60))
            await asyncio.sleep(1)
            os.kill(os.getpid(), signal.{name})
            await asyncio.sleep(5)

        asyncio.run(main())
        """
    )

    done = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=30)

    assert done.returncode < 0  # died of the signal, as before
    time.sleep(0.3)
    assert not _alive("sleep 6105") and not _alive("sleep 6106")
