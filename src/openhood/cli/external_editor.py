"""Ctrl+G: edit the draft in the user's own editor ($VISUAL, $EDITOR, else nano/vi)."""

import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path


def editor_command() -> list[str] | None:
    for name in ("VISUAL", "EDITOR"):
        value = os.environ.get(name, "").strip()
        if value:
            parts = shlex.split(value)
            if parts:
                return parts
    for fallback in ("nano", "vi"):
        if shutil.which(fallback):
            return [fallback]
    return None


def edit_text(text: str) -> str | None:
    """Runs the editor on a temp file; the edited text, or None if it could not run or failed."""
    command = editor_command()
    if command is None:
        return None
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
