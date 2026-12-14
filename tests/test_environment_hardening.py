"""Environment hardening: bounded output, children killed with their job, exit cleanup."""

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from openhood.environments.capture import HeadTail
from openhood.environments.local import LocalEnvironment, find_bash
from openhood.tools.bash import Bash, BashParams
from openhood.tools.jobs import JobStop, JobStopParams

pytestmark = pytest.mark.anyio

posix_bash = pytest.mark.skipif(
    find_bash() is None or sys.platform == "win32", reason="needs bash and POSIX process groups"
)


def _alive(marker: str) -> bool:
    found = subprocess.run(["pgrep", "-f", f"^{marker}$"], capture_output=True).stdout
    return bool(found.strip())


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
