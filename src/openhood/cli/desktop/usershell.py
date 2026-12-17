"""Commands the user types on the terminal page, run apart from the agent.

This is a second way to run a command, so it stays out of the agent: it is not the `bash` tool, it
asks no permission (the person at the keyboard is the one who decided), and nothing it prints goes
into the session log or to the model. It uses the same environment class as the agent's commands,
so the same bash, the same project folder and the same filter that keeps provider keys and session
tokens out of the process. Each command is its own process: a `cd` does not carry to the next one.
"""

import asyncio
import time
from dataclasses import dataclass, field

from openhood.cli import copy
from openhood.environments.jobs import BackgroundJob
from openhood.environments.local import LocalEnvironment

TIMEOUT_SECONDS = 120.0  # a longer command (a server) is started in the background instead
MAX_COMMANDS = 50  # earlier ones are forgotten
MAX_SHOWN = 20_000  # the last characters of an output that the page shows


@dataclass
class UserCommand:
    command_id: str
    command: str
    running: bool = True
    exit_code: int | None = None
    timed_out: bool = False
    output: str = ""
    seconds: float | None = None
    job: BackgroundJob | None = None  # set when it was started in the background

    @property
    def failed(self) -> bool:
        return self.timed_out or bool(self.exit_code)


@dataclass
class UserShell:
    """The user's commands of one session, newest last. One runs at a time."""

    environment: LocalEnvironment
    commands: list[UserCommand] = field(default_factory=lambda: [])
    _count: int = 0

    @property
    def busy(self) -> bool:
        """A foreground command is running. Background ones never block the next command."""
        return any(c.running for c in self.commands if c.job is None)

    def sync(self) -> None:
        """Copies what the background jobs printed so far into their entries."""
        for entry in self.commands:
            if entry.job is None or not entry.running:
                continue
            seen = entry.job.peek()
            entry.output = seen.text[-MAX_SHOWN:]
            if seen.exit_code is not None:
                entry.running, entry.exit_code = False, seen.exit_code
                entry.seconds = time.monotonic() - entry.job.started

    def start(self, command: str) -> UserCommand | None:
        """Starts a command in the background and returns at once; None for an empty line."""
        command = command.strip()
        if not command:
            return None
        self._count += 1
        entry = UserCommand(f"u{self._count}", command)
        self.commands.append(entry)
        del self.commands[:-MAX_COMMANDS]
        try:
            entry.job = self.environment.start(command)
        except FileNotFoundError as exc:  # no bash on this machine
            entry.output, entry.exit_code, entry.running = str(exc), 127, False
        except RuntimeError:  # too many jobs at once
            entry.output, entry.exit_code, entry.running = copy.DESKTOP_TERMINAL_TOO_MANY, 1, False
        return entry

    async def stop(self, command_id: str) -> bool:
        """Stops one background command; False when it is not one or has already ended."""
        entry = next((c for c in self.commands if c.command_id == command_id), None)
        if entry is None or entry.job is None or not entry.running:
            return False
        await asyncio.to_thread(entry.job.stop, keep_unread=True)
        self.sync()
        return True

    @property
    def next_id(self) -> str:
        """The id the next command gets. Ids never repeat, even after some are deleted."""
        return f"u{self._count + 1}"

    def remove(self, command_id: str) -> bool:
        """Deletes one finished command with its output; False when it is unknown or still runs."""
        entry = next((c for c in self.commands if c.command_id == command_id), None)
        if entry is None or entry.running:
            return False
        self.commands.remove(entry)
        return True

    def clear(self) -> int:
        """Deletes every finished command and returns how many went. Running ones stay."""
        keep = [c for c in self.commands if c.running]
        gone = len(self.commands) - len(keep)
        self.commands[:] = keep
        return gone

    async def run(self, command: str) -> UserCommand | None:
        """Runs one command and returns it when done; None for an empty line or while another
        command is still running."""
        command = command.strip()
        if not command or self.busy:
            return None
        self._count += 1
        entry = UserCommand(f"u{self._count}", command)
        self.commands.append(entry)
        del self.commands[:-MAX_COMMANDS]
        started = time.monotonic()
        try:
            result = await self.environment.run(command, TIMEOUT_SECONDS)
        except FileNotFoundError as exc:  # no bash on this machine
            entry.output, entry.exit_code = str(exc), 127
        else:
            entry.output = (result.stdout + result.stderr)[-MAX_SHOWN:]
            entry.exit_code, entry.timed_out = result.exit_code, result.timed_out
        finally:
            entry.running = False
            entry.seconds = time.monotonic() - started
        return entry

    def shutdown(self) -> None:
        self.environment.shutdown()
