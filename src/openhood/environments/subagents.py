"""Sub-agent processes: another harness run as a child, each in its own process tree.

A `LiveCall` is the same kind of sub-agent, but its work happens in a chat the user has
already open (environments/live_client.py) instead of a new process."""

import asyncio
import atexit
import contextlib
import json
import secrets
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any, Protocol, cast

from openhood.environments.live_client import LiveEntry, deliver
from openhood.environments.processes import (
    RUN_MARKER_ENV,
    kill_marked,
    spawn_options,
    tree_for_process,
)

MAX_SUBAGENTS = 3  # concurrent sub-agents
STOP_DEADLINE_SECONDS = 5.0  # shared budget for marker sweep + output reader + process wait
KEPT_LINES = 200  # other output lines kept beside a watched child's events


class Watcher(Protocol):
    """Follows a child while it runs; its calls come from the reader thread."""

    streams: bool  # read the output line by line
    cost_usd: float | None  # what the child spent as far as its output says
    tokens: int | None

    def begin(self) -> None: ...

    def line(self, raw: bytes) -> bool:
        """False: the line is consumed and need not be kept."""
        ...

    def close(self, stdout: str, stderr: str, exit_code: int | None, stopped: bool) -> None: ...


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
        cleanup: Callable[[], None] | None = None,
        watcher: Watcher | None = None,
        on_close: "Callable[[SubagentProcess], None] | None" = None,
    ) -> None:
        """on_close: called once from the reader thread when the process is over, however it
        ended (done, crashed, stopped)."""
        self.agent_id = agent_id
        self._on_close = on_close
        self.harness = harness
        self.prompt = prompt
        self._watcher = watcher
        self.background = background
        self.stopped = False
        self.reported = False  # the owner was handed the result (tools/subagent.py)
        self.collected = False  # the model was told how it ended
        self.may_write = False  # set by the owner: stopping it can leave a change half done
        self.owner: Callable[[Any], None] | None = None  # takes the result, once
        self._cleanup = cleanup
        self._started = time.monotonic()
        self._ended: float | None = None
        # The marker rides in the child's environment, so descendants that escape the
        # process group (`setsid`, double fork) are still found and killed with the tree.
        parent = env.get(RUN_MARKER_ENV)
        self._marker = f"{parent or 'subagent'}.{secrets.token_hex(6)}"
        self._process = subprocess.Popen(
            argv,
            cwd=cwd,
            env={**env, RUN_MARKER_ENV: self._marker},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **spawn_options(),
        )
        self._tree = tree_for_process(self._process, self._marker)
        self._done = threading.Event()
        self._stdout = b""
        self._stderr = b""
        if watcher is not None:
            with contextlib.suppress(Exception):  # progress never costs the child
                watcher.begin()
        threading.Thread(target=self._collect, name=f"agent-{agent_id}", daemon=True).start()

    def _collect(self) -> None:
        try:
            if self._watcher is not None and self._watcher.streams:
                self._stdout, self._stderr = self._follow(self._watcher)
            else:
                self._stdout, self._stderr = cast(tuple[bytes, bytes], self._process.communicate())
        finally:
            self._ended = time.monotonic()
            self._tree.close()
            if self._cleanup is not None:
                with contextlib.suppress(Exception):
                    self._cleanup()
            if self._watcher is not None:
                with contextlib.suppress(Exception):
                    self._watcher.close(
                        self.stdout, self.stderr, self._process.returncode, self.stopped
                    )
            if self._on_close is not None:
                with contextlib.suppress(Exception):
                    self._on_close(self)
            self._done.set()

    def _follow(self, watcher: Watcher) -> tuple[bytes, bytes]:
        """`communicate`, showing each output line to the watcher as it comes."""
        out = cast(IO[bytes], self._process.stdout)
        err = cast(IO[bytes], self._process.stderr)
        errors: list[bytes] = []
        drain = threading.Thread(target=lambda: errors.append(err.read()), daemon=True)
        drain.start()
        kept: deque[bytes] = deque(maxlen=KEPT_LINES)
        with out:
            for line in iter(out.readline, b""):
                keep = True
                with contextlib.suppress(Exception):
                    keep = watcher.line(line)
                if keep:
                    kept.append(line)
        drain.join()
        err.close()
        self._process.wait()
        return b"".join(kept), b"".join(errors)

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    @property
    def exit_code(self) -> int | None:
        return self._process.returncode if self._ended is not None else None

    @property
    def cost_seen(self) -> float | None:
        """Spending the child reported while it ran; known even when it left no result."""
        return self._watcher.cost_usd if self._watcher is not None else None

    @property
    def tokens_seen(self) -> int | None:
        return self._watcher.tokens if self._watcher is not None else None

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
        """Kill the process tree, including detached marked descendants, and wait for it
        within one shared deadline."""
        if self.finished:
            # The harness exited, but a detached descendant may still carry the marker.
            if not self._tree.escaped():
                return
            deadline = time.monotonic() + STOP_DEADLINE_SECONDS
            while True:
                kill_marked(self._marker)
                if not self._tree.escaped() or time.monotonic() >= deadline:
                    return
                time.sleep(0.02)
        self.stopped = True
        deadline = time.monotonic() + STOP_DEADLINE_SECONDS
        while True:
            self._tree.kill()
            if not self._tree.escaped() or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        self._done.wait(timeout=max(0.0, deadline - time.monotonic()))
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(timeout=max(0.0, deadline - time.monotonic()))


class LiveCall:
    """A message sent to a live session; mirrors SubagentProcess so the tools treat both alike.

    `stdout` is the result object as JSON (the same shape a child `-p` prints)."""

    def __init__(
        self, agent_id: str, entry: LiveEntry, prompt: str, sender: str, *, background: bool
    ) -> None:
        self.agent_id = agent_id
        self.harness = f"openhood-live:{entry.live_id}"
        self.prompt = prompt
        self.background = background
        self.stopped = False
        self.reported = False
        self.collected = False  # the model was told how it ended
        self.owner: Callable[[Any], None] | None = None  # its cost and session are not ours
        self.cost_seen: float | None = None
        self.tokens_seen: int | None = None
        self.may_write = False
        self._entry = entry
        self._sender = sender
        self._started = time.monotonic()
        self._ended: float | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._done = threading.Event()
        self._result: dict[str, object] | None = None
        threading.Thread(target=self._run, name=f"live-{agent_id}", daemon=True).start()

    def _run(self) -> None:
        try:
            asyncio.run(self._send())
        except asyncio.CancelledError:
            pass
        finally:
            self._ended = time.monotonic()
            self._done.set()

    async def _send(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        self._result = await deliver(self._entry, self.prompt, sender=self._sender)

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    @property
    def exit_code(self) -> int | None:
        if not self.finished:
            return None
        return 1 if self._result is None or self._result.get("is_error") else 0

    @property
    def elapsed(self) -> float:
        return (self._ended or time.monotonic()) - self._started

    @property
    def stdout(self) -> str:
        return "" if self._result is None else json.dumps(self._result, ensure_ascii=False)

    @property
    def stderr(self) -> str:
        return ""

    def stop(self) -> None:
        """Abandons the call; a still-waiting message is withdrawn from the live session."""
        if self.finished:
            return
        self.stopped = True
        if self._loop is not None and self._task is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._task.cancel)
        self._done.wait(timeout=5)


Subagent = SubagentProcess | LiveCall


class SubagentTable:
    """Sub-agents of one environment; ids are `a1`, `a2`, ..."""

    def __init__(self) -> None:
        self._agents: dict[str, Subagent] = {}
        self._next = 1
        self._registered = False  # atexit hook is registered on first start

    @property
    def running(self) -> list[Subagent]:
        return [agent for agent in list(self._agents.values()) if not agent.finished]

    @property
    def has_room(self) -> bool:
        return len(self.running) < MAX_SUBAGENTS

    def _check_room(self) -> None:
        if not self.has_room:
            names = ", ".join(agent.agent_id for agent in self.running)
            raise RuntimeError(
                f"At most {MAX_SUBAGENTS} sub-agents can run at once ({names}); "
                "wait for one or stop one first."
            )

    def start(
        self,
        harness: str,
        prompt: str,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        background: bool,
        cleanup: Callable[[], None] | None = None,
        watcher: Watcher | None = None,
        on_close: Callable[[SubagentProcess], None] | None = None,
    ) -> SubagentProcess:
        self._check_room()
        if not self._registered:
            atexit.register(self.stop_all)
            self._registered = True
        agent = SubagentProcess(
            f"a{self._next}",
            harness,
            prompt,
            argv,
            cwd,
            env,
            background=background,
            cleanup=cleanup,
            watcher=watcher,
            on_close=on_close,
        )
        self._next += 1
        self._agents[agent.agent_id] = agent
        return agent

    def start_live(
        self, entry: LiveEntry, prompt: str, sender: str, *, background: bool
    ) -> LiveCall:
        self._check_room()
        call = LiveCall(f"a{self._next}", entry, prompt, sender, background=background)
        self._next += 1
        self._agents[call.agent_id] = call
        return call

    def get(self, agent_id: str) -> Subagent | None:
        return self._agents.get(agent_id.strip())

    def background(self) -> list[Subagent]:
        return [agent for agent in self._agents.values() if agent.background]

    def uncollected(self) -> list[Subagent]:
        """Background children whose end the model has not been told yet, running ones too."""
        return [agent for agent in self.background() if not agent.collected]

    def forget(self) -> None:
        """The conversation that started them was left: no result is owed to anyone."""
        for agent in self._agents.values():
            agent.collected = True

    def stop_running(self) -> int:
        """Stops the children that still run, at the same time; returns how many there were."""
        running = self.running
        with ThreadPoolExecutor(max_workers=MAX_SUBAGENTS) as pool:
            list(pool.map(lambda agent: agent.stop(), running))
        return len(running)

    def stop_all(self) -> None:
        for agent in self._agents.values():
            agent.stop()
