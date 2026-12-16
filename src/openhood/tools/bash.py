"""bash: terminal komutu çalıştırır; stdout, stderr ve çıkış kodunu döner (FR-05).

Komutu kendisi çalıştırmaz, environments/ altındaki ortama verir. Zaman aşımı
oradadır. Çıktıyı toplamda kırpmaz (bu `output_limit`/`output_spill` katmanlarının işidir);
yalnız tek bir dev satır (minify JSON) bağlamı yemesin diye satır başına sınır koyar.

Kalıcı çalışma klasörü (`persistent_cwd` katmanı): her komut ayrı bir bash'te koşar;
`cd` bir sonraki komuta taşınsın diye araç komutun bittiği klasörü okur ve sonrakini
orada başlatır. Klasör, komutun sonuna eklenen bir çıkış kancasıyla tek satır olarak
stdout'a yazılır ve modele gitmeden çıktıdan silinir; ortamdan bağımsızdır (yarın
Docker'da da çalışır). Kök dışına çıkan klasör taşınmaz: sonraki komut eski yerinde
başlar ve model bunu sonuçtan okur. Dosya araçlarının yolları her zaman köke göredir.
"""

import asyncio
import re
import secrets
import time
from pathlib import Path, PurePosixPath

from pydantic import Field

from openhood.environments.base import BackgroundEnvironment, CommandResult, Environment
from openhood.environments.jobs import JobOutput
from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, count_lines, short

DEFAULT_TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 600
MAX_LINE_CHARS = 2000  # per output line; one minified-JSON line must not fill the context
# Terminal colour and cursor codes (CSI, OSC) mean nothing to the model.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")


class BashParams(StrictParams):
    command: str = Field(min_length=1, description="The bash command to run")
    timeout_seconds: int = Field(
        default=DEFAULT_TIMEOUT_SECONDS,
        ge=1,
        le=MAX_TIMEOUT_SECONDS,
        description=f"Timeout in seconds (default {DEFAULT_TIMEOUT_SECONDS}, max "
        f"{MAX_TIMEOUT_SECONDS}). A `timeout` inside the command does not extend it.",
    )
    background: bool = Field(
        default=False,
        description="true for a command that does not exit (dev server, watcher): it starts in "
        "the background and returns the first seconds of output and a job id; read it with "
        "job_output, stop it with job_stop",
    )


BACKGROUND_FIRST_SECONDS = 3.0  # how long a background job's first output is awaited
_TEST_COMMAND = re.compile(
    r"\b(pytest|py\.test|unittest|tox|nox|jest|vitest|mocha|rspec|phpunit|ctest"
    r"|(?:cargo|go|dotnet|mvn|gradle|make|npm|yarn|pnpm)\s+(?:run\s+)?test)\b"
)


class Bash(Tool[BashParams]):
    name = "bash"
    description = (
        "Runs a bash command in the working directory; returns the exit code, stdout and stderr. "
        f"Default timeout {DEFAULT_TIMEOUT_SECONDS}s (set timeout_seconds, max "
        f"{MAX_TIMEOUT_SECONDS}); a command that exceeds it is killed. The command gets no "
        "input, so interactive commands do not work. Quote paths that contain spaces. Use "
        "the file tools (read_file, search, edit_file, write_file) instead of "
        "cat/grep/find/sed/echo; bash is for builds, tests, git and installed tools. Lines "
        f"over {MAX_LINE_CHARS} characters are shortened."
    )
    params_model = BashParams
    category = "exec"

    def __init__(
        self,
        environment: Environment,
        *,
        root: Path | None = None,
        guidance: bool = False,
        timeout_hint: bool = False,
    ) -> None:
        """root: when given, `cd` carries over between commands (persistent working directory).

        guidance and timeout_hint are the old `tool_guidance` and `timeout_hint` layer switches;
        both behaviours are now the baseline, so they no longer change anything."""
        del guidance, timeout_hint
        self._environment = environment
        self._root = root.resolve() if root is not None else None
        self._cwd = PurePosixPath()  # relative to the root; "." is the root itself
        self._marker = f"__harness_cwd_{secrets.token_hex(4)}__"
        if self._root is not None:
            self.description += (
                " Commands start in the project root (no `cd <root> &&` needed); `cd` carries "
                "over to later commands but never leaves the root. File tool paths stay "
                "relative to the root."
            )

    @property
    def cwd(self) -> str:
        """Sonraki komutun başlayacağı klasör, köke göre ("." kök)."""
        return str(self._cwd)

    def describe(self, params: BashParams) -> str:
        where = f"{self.cwd}/ " if self._root is not None and self.cwd != "." else ""
        return f"{where}{'& ' if params.background else '$ '}{short(params.command, 70)}"

    async def run(self, params: BashParams) -> ToolOutput:
        if params.background:
            return await self._start(params.command)
        command = self._wrap(params.command) if self._root is not None else params.command
        try:
            result = await self._environment.run(command, params.timeout_seconds)
        except FileNotFoundError as e:
            raise ToolError(str(e)) from e
        note = None
        if self._root is not None:
            result, note = self._follow(result)
        if result.timed_out:
            raise ToolError(_timeout_message(params, result.survivors) + "\n" + _format(result))
        out, err = count_lines(result.stdout), count_lines(result.stderr)
        output = f"{out} satır çıktı" + (f", {err} satır hata çıktısı" if err else "")  # TUI text
        details: dict[str, object] = {
            "exit_code": result.exit_code,
            "stdout_lines": out,
            "stderr_lines": err,
        }
        text = _format(result)
        if self._root is not None:
            details["cwd"] = self.cwd
            if self.cwd != ".":
                text += f"\n(working directory: {self.cwd}/)"
        if result.dropped_bytes:
            details["dropped_bytes"] = result.dropped_bytes
        if result.left_behind:
            details["left_behind"] = True
            if result.survivors:
                text += (
                    "\n[harness] The command finished but a process it left behind was holding "
                    "the output; it could NOT be stopped and may still be running. Use "
                    "background: true for commands that do not exit."
                )
            else:
                text += (
                    "\n[harness] The command finished but a process it left behind with `&` was "
                    "holding the output; that process was stopped. Use background: true for "
                    "commands that do not exit."
                )
        if note:
            text += f"\n{note}"
        return ToolOutput(
            text, summary=f"çıkış kodu {result.exit_code} · {output}", details=details
        )

    async def _start(self, command: str) -> ToolOutput:
        environment = self._environment
        if not isinstance(environment, BackgroundEnvironment):
            raise ToolError("This environment cannot run background jobs.")
        if self._root is not None and self.cwd != ".":
            start = self.cwd.replace("'", "'\\''")
            command = f"cd -- '{start}' && {command}"
        try:
            job = environment.start(command)
        except (RuntimeError, FileNotFoundError) as e:
            raise ToolError(str(e)) from e
        deadline = time.monotonic() + BACKGROUND_FIRST_SECONDS
        while job.exit_code is None and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        first = await asyncio.to_thread(job.read)
        if first.running:
            head = f"Background job {job.job_id} started and is running."
            tail = f"Read new output with job_output ({job.job_id}); stop it with job_stop."
        else:
            head = f"Background job {job.job_id} finished within {BACKGROUND_FIRST_SECONDS:.0f}s, "
            head += f"exit code {first.exit_code}."
            tail = ""
        body = job_text(first, label=f"first {BACKGROUND_FIRST_SECONDS:.0f}s of output")
        return ToolOutput(
            "\n".join(part for part in (head, body, tail) if part),
            summary=f"{job.job_id} · " + ("çalışıyor" if first.running else "bitti"),
            details={"job_id": job.job_id, "running": first.running, "exit_code": first.exit_code},
        )

    def _wrap(self, command: str) -> str:
        """Starts the command in the saved folder; prints the folder it ended in on a marked line.

        The report goes out three ways: the EXIT trap, an `exit` function, and an explicit call
        after the command. A command that sets its own `trap ... EXIT` replaces the first only."""
        start = str(self._cwd).replace("'", "'\\''")
        return (
            "__harness_shown=\n"
            "__harness_main=${BASHPID:-}\n"
            "__harness_where() {\n"
            '  [ -z "${__harness_shown:-}" ] || return 0\n'
            '  [ -z "$__harness_main" ] || [ "${BASHPID:-}" = "$__harness_main" ] || return 0\n'
            "  __harness_shown=1\n"
            f"  printf '\\n{self._marker}%s\\n' \"$(pwd -W 2>/dev/null || pwd)\"\n"
            "}\n"
            'exit() { local __c=$?; __harness_where; builtin exit "${1:-$__c}"; }\n'
            "trap __harness_where EXIT\n"
            f"cd -- '{start}' 2>/dev/null || "
            f"printf '[harness] folder {start}/ is gone; the command runs in the root.\\n' >&2\n"
            f"{command}\n\n"
            '__harness_rc=$?; __harness_where; builtin exit "$__harness_rc"\n'
        )

    def _follow(self, result: CommandResult) -> tuple[CommandResult, str | None]:
        """Çıktıdaki klasör satırını siler, kök içindeyse sonraki komut için saklar."""
        assert self._root is not None
        lines = result.stdout.split("\n")
        found = [i for i, line in enumerate(lines) if line.startswith(self._marker)]
        if not found:
            return result, None  # zaman aşımı, `exec` ya da kancayı ezen komut: klasör aynı
        where = lines[found[-1]][len(self._marker) :].strip()
        cut = found[-1] - 1 if found[-1] > 0 and lines[found[-1] - 1] == "" else found[-1]
        stdout = "\n".join(lines[:cut] + lines[found[-1] + 1 :])
        result = result.model_copy(update={"stdout": stdout})
        try:
            inside = Path(where).resolve().relative_to(self._root)
        except ValueError:
            return result, (
                f"[harness] The command ended outside the root ({where}); the working folder "
                f"does not move outside the root, the next command starts in {self.cwd}/."
            )
        self._cwd = PurePosixPath(inside.as_posix())
        return result, None


def _timeout_message(params: BashParams, survivors: bool = False) -> str:
    seconds = params.timeout_seconds
    if survivors:
        message = (
            f"Command timed out after {seconds}s. Some process it started could NOT be "
            "stopped and may still be running."
        )
    else:
        message = f"Command timed out after {seconds}s and was killed."
    if seconds < MAX_TIMEOUT_SECONDS:
        message += (
            f" If it needs longer, retry with a larger timeout_seconds (max "
            f"{MAX_TIMEOUT_SECONDS}) or with background: true."
        )
    else:
        message += " timeout_seconds is already at its max; use background: true for long jobs."
    if _TEST_COMMAND.search(params.command):
        message += (
            " For a long test suite: run the tests of the code you changed first; run the full "
            "suite with background: true and follow it with job_output. Do not repeat the same "
            "command with the same limit."
        )
    return message


def _clip_lines(text: str) -> str:
    """Shortens lines over MAX_LINE_CHARS; the cut is marked with the number of chars dropped."""
    if len(text) <= MAX_LINE_CHARS:
        return text
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if len(line) > MAX_LINE_CHARS:
            lines[i] = f"{line[:MAX_LINE_CHARS]} … [{len(line) - MAX_LINE_CHARS} chars truncated]"
    return "\n".join(lines)


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


def _format(result: CommandResult) -> str:
    parts = [f"exit code: {result.exit_code if result.exit_code is not None else '—'}"]
    stdout, stderr = _plain(result.stdout), _plain(result.stderr)
    if stdout:
        parts.append("--- stdout ---\n" + _clip_lines(stdout.rstrip("\n")))
    if stderr:
        parts.append("--- stderr ---\n" + _clip_lines(stderr.rstrip("\n")))
    if not stdout and not stderr:
        parts.append("(no output)")
    return "\n".join(parts)


def job_text(output: JobOutput, *, label: str = "new output") -> str:
    """A background job's output read; says how much was skipped if output was dropped unread."""
    lost = f"[harness: {output.dropped:,} unread characters skipped]\n"
    body = _clip_lines(_plain(output.text).rstrip("\n")) if output.text else "(no output)"
    return f"--- {label} ---\n" + (lost if output.dropped else "") + body
