"""Sub-agent processes: another harness run as a child, each in its own process tree."""

import atexit
import contextlib
import subprocess
import threading
import time
from pathlib import Path
from typing import cast

from openhood.environments.processes import ProcessTree, spawn_options

MAX_SUBAGENTS = 3  # concurrent sub-agents


class SubagentProcess:
    def __init__(
        self,
        agent_id: str,
        harness: str,
        prompt: str,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        background: bool,
    ) -> None:
        self.agent_id = agent_id
        self.harness = harness
        self.prompt = prompt
        self.background = background
        self.stopped = False
        self._started = time.monotonic()
        self._ended: float | None = None
        self._process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **spawn_options(),
        )
        self._tree = ProcessTree(self._process.pid)
        self._done = threading.Event()
        self._stdout = b""
        self._stderr = b""
        threading.Thread(target=self._collect, name=f"agent-{agent_id}", daemon=True).start()

    def _collect(self) -> None:
        try:
            self._stdout, self._stderr = cast(tuple[bytes, bytes], self._process.communicate())
        finally:
            self._ended = time.monotonic()
            self._tree.close()
            self._done.set()

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    @property
    def exit_code(self) -> int | None:
        return self._process.returncode if self.finished else None

    @property
    def elapsed(self) -> float:
        return (self._ended or time.monotonic()) - self._started

    @property
    def stdout(self) -> str:
        return self._stdout.decode("utf-8", errors="replace")

    @property
    def stderr(self) -> str:
        return self._stderr.decode("utf-8", errors="replace")

    def stop(self) -> None:
        """Kill the process tree and wait for the output reader."""
        if self.finished:
            return
        self.stopped = True
        self._tree.kill()
        self._done.wait(timeout=5)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(timeout=1)


class SubagentTable:
    """Sub-agents of one environment; ids are `a1`, `a2`, ..."""

    def __init__(self) -> None:
        self._agents: dict[str, SubagentProcess] = {}
        self._next = 1
        self._registered = False  # atexit hook is registered on first start

    def start(
        self,
        harness: str,
        prompt: str,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        background: bool,
    ) -> SubagentProcess:
        running = [agent for agent in self._agents.values() if not agent.finished]
        if len(running) >= MAX_SUBAGENTS:
            names = ", ".join(agent.agent_id for agent in running)
            raise RuntimeError(
                f"En fazla {MAX_SUBAGENTS} alt ajan aynı anda çalışabilir ({names}); "
                "önce birini bekle ya da durdur."
            )
        if not self._registered:
            atexit.register(self.stop_all)
            self._registered = True
        agent = SubagentProcess(
            f"a{self._next}", harness, prompt, argv, cwd, env, background=background
        )
        self._next += 1
        self._agents[agent.agent_id] = agent
        return agent

    def get(self, agent_id: str) -> SubagentProcess | None:
        return self._agents.get(agent_id.strip())

    def background(self) -> list[SubagentProcess]:
        return [agent for agent in self._agents.values() if agent.background]

    def stop_all(self) -> None:
        for agent in self._agents.values():
            agent.stop()
