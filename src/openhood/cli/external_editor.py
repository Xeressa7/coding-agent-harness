"""Ctrl+G: edit the draft in the user's own editor ($VISUAL, $EDITOR, else nano/vi)."""

import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from openhood.environments.processes import find_program


def split_command(value: str, *, windows: bool | None = None) -> list[str]:
    """`$EDITOR` as argv. POSIX rules eat backslashes (`C:\\tools\\nvim.exe`), so Windows
    splits without them and strips the quotes itself."""
    if not (sys.platform == "win32" if windows is None else windows):
        return shlex.split(value)
    parts = shlex.split(value, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def editor_command() -> list[str] | None:
    for name in ("VISUAL", "EDITOR"):
        value = os.environ.get(name, "").strip()
        if value:
            parts = split_command(value)
            if parts:
                return parts
    for fallback in ("nano", "vi"):
        if found := find_program(fallback):
            return [found]
    return None


def edit_text(text: str) -> str | None:
    """Runs the editor on a temp file; the edited text, or None if it could not run or failed."""
    command = editor_command()
    if command is None:
        return None
    if not os.path.dirname(command[0]):  # a bare name: PATH only, not the project folder
        found = find_program(command[0])
        if found is None:
            return None
        command = [found, *command[1:]]
    with tempfile.TemporaryDirectory(prefix="openhood-") as folder:
        path = Path(folder) / "mesaj.md"
        path.write_text(text, encoding="utf-8")
        try:
            done = subprocess.run([*command, str(path)], check=False)
        except OSError:
            return None
        if done.returncode != 0:
            return None
        return path.read_text(encoding="utf-8").rstrip("\n")
