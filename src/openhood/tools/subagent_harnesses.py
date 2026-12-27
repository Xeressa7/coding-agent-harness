"""Sub-agent adapters: the harness-specific part of driving a CLI harness.

A new harness is a `Harness` subclass added to `HARNESSES`; result parsing is shared."""

import json
import sys
from dataclasses import dataclass, field
from typing import Any, cast

from openhood.environments.processes import find_program
from openhood.tools.base import ToolError

STDERR_TAIL = 1500  # stderr characters kept in error results
PROVIDER_ERROR = "provider"

PACKAGED_CHILD = "--agent-child"  # packaging/sidecar_entry.py


def openhood_command() -> list[str]:
    """This very openhood as a command; `openhood` may not be on PATH in a venv. `-P` keeps the
    current folder, the project, off the import path: a `json.py` there must never run."""
    if getattr(sys, "frozen", False):  # the desktop package is no Python interpreter
        return [sys.executable, PACKAGED_CHILD]
    return [sys.executable, "-P", "-c", "from openhood.cli.app import main; main()"]


OPENHOOD_COMMAND = openhood_command()


@dataclass(frozen=True)
class SubagentResult:
    harness: str
    subtype: str  # success | step_limit | error | cancelled | stopped | harness-specific
    is_error: bool
    result: str
    error: str | None = None
    session_id: str | None = None
    num_turns: int | None = None
    duration_ms: int | None = None
    total_cost_usd: float | None = None
    usage: dict[str, Any] = field(default_factory=lambda: {})
    log_path: str | None = None
    permission_denials: tuple[str, ...] = ()
    exit_code: int | None = None
    error_kind: str | None = None  # PROVIDER_ERROR when the model or its provider refused
    tokens: int | None = None  # input and output of the whole run, when more is known than usage

    @property
    def tokens_used(self) -> int:
        if self.tokens is not None:
            return self.tokens
        return tokens_of(self.usage) or 0

    def details(self) -> dict[str, Any]:
        """Measurements for the session log."""
        return {
            "harness": self.harness,
            "subtype": self.subtype,
            "session_id": self.session_id,
            "log_path": self.log_path,
            "num_turns": self.num_turns,
            "usage": self.usage,
            "total_cost_usd": self.total_cost_usd,
            "duration_ms": self.duration_ms,
            "permission_denials": list(self.permission_denials),
            "exit_code": self.exit_code,
        }


def tokens_of(usage: Any) -> int | None:
    """Input plus output tokens of a usage object; None when it counts neither."""
    if not isinstance(usage, dict):
        return None
    fields = cast(dict[str, Any], usage)
    known = [n for k in ("input_tokens", "output_tokens") if (n := _int(fields.get(k))) is not None]
    return sum(known) if known else None


class Harness:
    name: str

    def command(self) -> list[str]:
        """Command prefix that starts the harness; ToolError when missing."""
        raise NotImplementedError

    def argv(self, prompt: str, session_id: str | None, extra: list[str]) -> list[str]:
        raise NotImplementedError


class OpenhoodHarness(Harness):
    name = "openhood"

    def command(self) -> list[str]:
        return list(OPENHOOD_COMMAND)

    def argv(self, prompt: str, session_id: str | None, extra: list[str]) -> list[str]:
        resume = ["--session", session_id] if session_id else []
        # `--print=` so a prompt starting with "-" is not read as an option.
        output = ["--output-format", "stream-json"]  # progress while it runs; same result line
        return [*self.command(), f"--print={prompt}", *output, *resume, *extra]


class ClaudeHarness(Harness):
    name = "claude"

    def command(self) -> list[str]:
        found = find_program("claude")
        if found is None:
            raise ToolError(
                "`claude` command not found; Claude Code must be installed and on PATH."
            )
        return [found]

    def argv(self, prompt: str, session_id: str | None, extra: list[str]) -> list[str]:
        resume = ["--resume", session_id] if session_id else []
        return [*self.command(), "-p", "--output-format", "json", *resume, *extra, "--", prompt]


HARNESSES: dict[str, Harness] = {h.name: h for h in (OpenhoodHarness(), ClaudeHarness())}


def parse_payload(stdout: str) -> dict[str, Any] | None:
    """Result object from a single object, a list, or the last JSON line; else None."""
    text = stdout.strip()
    candidates: list[Any] = []
    try:
        candidates.append(json.loads(text))
    except ValueError:
        for line in reversed(text.splitlines()):
            try:
                candidates.append(json.loads(line))
                break
            except ValueError:
                continue
    for data in candidates:
        items = cast(list[Any], data) if isinstance(data, list) else [data]
        for item in reversed(items):
            if isinstance(item, dict) and cast(dict[str, Any], item).get("type") == "result":
                return cast(dict[str, Any], item)
    return None


def _denials(raw: Any) -> tuple[str, ...]:
    names: list[str] = []
    for item in cast(list[Any], raw) if isinstance(raw, list) else []:
        if isinstance(item, dict):
            fields = cast(dict[str, Any], item)
            name = fields.get("tool_name") or fields.get("name")
            names.append(str(name) if name else json.dumps(fields, ensure_ascii=False))
        else:
            names.append(str(item))
    return tuple(names)


def _int(raw: Any) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _float(raw: Any) -> float | None:
    return float(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else None


def build_result(
    harness: str, stdout: str, stderr: str, exit_code: int | None, *, stopped: bool = False
) -> SubagentResult:
    """Common result from process output; unparsable output is an error."""
    data = parse_payload(stdout)
    tail = stderr.strip()[-STDERR_TAIL:]
    if data is None:
        if stopped:
            return SubagentResult(harness, "stopped", False, "", exit_code=exit_code)
        reason = (
            "output could not be parsed"
            if exit_code == 0
            else f"process exited with code {exit_code}"
        )
        error = reason + (f"; end of stderr:\n{tail}" if tail else "")
        return SubagentResult(harness, "error", True, "", error, exit_code=exit_code)
    is_error = bool(data.get("is_error"))
    error = data.get("error")
    if is_error and not error and tail:
        error = f"end of stderr:\n{tail}"
    usage = data.get("usage")
    log_path = data.get("log_path")
    session_id = data.get("session_id")
    return SubagentResult(
        harness=harness,
        subtype="stopped" if stopped else str(data.get("subtype") or "success"),
        is_error=is_error,
        result=str(data.get("result") or ""),
        error=str(error) if error else None,
        session_id=str(session_id) if session_id else None,
        num_turns=_int(data.get("num_turns")),
        duration_ms=_int(data.get("duration_ms")),
        total_cost_usd=_float(data.get("total_cost_usd")),
        usage=cast(dict[str, Any], usage) if isinstance(usage, dict) else {},
        log_path=str(log_path) if log_path else None,
        permission_denials=_denials(data.get("permission_denials")),
        exit_code=exit_code,
        error_kind=str(data["error_kind"]) if data.get("error_kind") else None,
    )
