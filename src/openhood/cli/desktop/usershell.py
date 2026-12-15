"""Commands the user types on the terminal page, run apart from the agent (no Qt).

This is a second way to run a command, so it stays out of the agent: it is not the `bash` tool, it
asks no permission (the person at the keyboard is the one who decided), and nothing it prints goes
into the session log or to the model. It uses the same environment class as the agent's commands,
so the same bash, the same project folder and the same filter that keeps provider keys and session
tokens out of the process. Each command is its own process: a `cd` does not carry to the next one.
"""

import time
from dataclasses import dataclass, field

from openhood.environments.local import LocalEnvironment

TIMEOUT_SECONDS = 120.0  # a longer command (a server) is a job for the agent's background jobs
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
        return any(c.running for c in self.commands)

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
