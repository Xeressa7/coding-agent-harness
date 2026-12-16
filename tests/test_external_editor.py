"""Ctrl+G editor command parsing: Windows paths keep their backslashes."""

import pytest

from openhood.cli.external_editor import split_command


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"C:\tools\nvim.exe", [r"C:\tools\nvim.exe"]),
        (
            r'"C:\Program Files\Microsoft VS Code\bin\code.cmd" --wait',
            [r"C:\Program Files\Microsoft VS Code\bin\code.cmd", "--wait"],
        ),
        ("notepad", ["notepad"]),
    ],
)
def test_windows_editor_commands_keep_backslashes_and_lose_quotes(
    value: str, expected: list[str]
) -> None:
    assert split_command(value, windows=True) == expected


def test_posix_editor_commands_use_shell_quoting() -> None:
    assert split_command("code --wait 'my file'", windows=False) == ["code", "--wait", "my file"]
