"""bash: 120 s default, the timeout message, per-line output limit and the description."""

import json

import pytest

from openhood.environments.base import CommandResult
from openhood.messages import ToolCall
from openhood.tools.base import ToolRegistry
from openhood.tools.bash import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_LINE_CHARS,
    MAX_TIMEOUT_SECONDS,
    Bash,
    BashParams,
)

pytestmark = pytest.mark.anyio


class Fake:
    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.timeouts: list[float] = []

    async def run(self, command: str, timeout_seconds: float) -> CommandResult:
        self.timeouts.append(timeout_seconds)
        return self.result


def call(**arguments: object) -> ToolCall:
    return ToolCall(id="c", name="bash", arguments=json.dumps(arguments))


async def run(result: CommandResult, **arguments: object) -> tuple[str, bool, Fake]:
    env = Fake(result)
    outcome = await ToolRegistry([Bash(env)]).call(call(**arguments))
    return outcome.content, outcome.is_error, env


async def test_default_timeout_is_120_seconds_and_the_schema_says_so() -> None:
    _, _, env = await run(CommandResult(stdout="ok\n", stderr="", exit_code=0), command="true")
    prop = (
        Bash(Fake(CommandResult(stdout="", stderr="", exit_code=0)))
        .spec()
        .parameters["properties"]["timeout_seconds"]
    )

    assert env.timeouts == [120] and DEFAULT_TIMEOUT_SECONDS == 120
    assert prop["default"] == 120 and prop["maximum"] == MAX_TIMEOUT_SECONDS == 600
    assert "default 120" in prop["description"]


async def test_a_timeout_always_names_timeout_seconds_background_and_the_partial_output() -> None:
    timed_out = CommandResult(stdout="half", stderr="", exit_code=None, timed_out=True)

    content, is_error, _ = await run(timed_out, command="sleep 500", timeout_seconds=7)

    assert is_error
    assert content.startswith("Command timed out after 7s and was killed.")
    assert "larger timeout_seconds (max 600)" in content and "background: true" in content
    assert "--- stdout ---\nhalf" in content
    assert "[harness]" not in content  # no test-suite note for a non-test command


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "uv run pytest tests/",
        "npm test",
        "npm run test",
        "cargo test",
        "go test ./...",
    ],
)
async def test_the_test_suite_note_appears_for_test_commands(command: str) -> None:
    timed_out = CommandResult(stdout="", stderr="", exit_code=None, timed_out=True)

    content, _, _ = await run(timed_out, command=command)

    assert "For a long test suite" in content and "job_output" in content


@pytest.mark.parametrize("command", ["sleep 500", "make build", "python server.py", "git status"])
async def test_no_test_suite_note_for_other_commands(command: str) -> None:
    timed_out = CommandResult(stdout="", stderr="", exit_code=None, timed_out=True)

    content, _, _ = await run(timed_out, command=command)

    assert "test suite" not in content


async def test_a_giant_output_line_is_shortened_and_counted() -> None:
    huge = "k" * (MAX_LINE_CHARS + 390_000)
    result = CommandResult(stdout=f"first\n{huge}\nlast\n", stderr=f"{huge}\n", exit_code=0)

    content, is_error, _ = await run(result, command="grep -rn x .")

    assert not is_error and len(content) < 3 * MAX_LINE_CHARS
    assert content.count("… [390000 chars truncated]") == 2  # stdout and stderr line
    assert "first\n" in content and "\nlast" in content


async def test_lines_within_the_limit_are_untouched() -> None:
    line = "y" * MAX_LINE_CHARS
    content, _, _ = await run(
        CommandResult(stdout=line + "\n", stderr="", exit_code=0), command="x"
    )

    assert line in content and "truncated" not in content


def test_the_description_covers_the_tool_rules() -> None:
    description = Bash(Fake(CommandResult(stdout="", stderr="", exit_code=0))).description

    assert "no input" in description and "interactive commands do not work" in description
    assert "Quote paths that contain spaces" in description
    assert "the file tools (read_file, search, edit_file, write_file)" in description
    assert f"Default timeout {DEFAULT_TIMEOUT_SECONDS}s" in description
    assert not any(ch in description for ch in "çğıöşüÇĞİÖŞÜ")


def test_params_reject_a_timeout_outside_the_range() -> None:
    with pytest.raises(ValueError, match="less than or equal to 600"):
        BashParams(command="x", timeout_seconds=601)
