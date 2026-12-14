"""System clipboard: reading and writing independent of the terminal itself.

The full-screen UI writes the clipboard with an OSC 52 escape sequence; terminals such as GNOME
Terminal (VTE) ignore it and the copied text silently disappears. For reading, the terminal
passes on only what arrives with Ctrl+Shift+V; Ctrl+V pastes the app's own clipboard. This module
calls the operating system's clipboard tools directly: wl-copy/wl-paste (Wayland) or xclip (X11,
XWayland) on Linux, pbcopy/pbpaste on macOS, clip/PowerShell on Windows. With none of them it
returns False/None silently; the caller tells the user what to do.
"""

import os
import shutil
import subprocess
import sys

TIMEOUT_SECONDS = 2.0
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")


def _wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY"))


def _copy_commands() -> list[list[str]]:
    if sys.platform == "win32":
        return [["clip"]]
    if sys.platform == "darwin":
        return [["pbcopy"]]
    commands = [["wl-copy"]] if _wayland() else []
    return [*commands, ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]


def _paste_commands() -> list[list[str]]:
    if sys.platform == "win32":
        return [["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"]]
    if sys.platform == "darwin":
        return [["pbpaste"]]
    commands = [["wl-paste", "--no-newline", "--type", "text"]] if _wayland() else []
    return [*commands, ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard"]]


def copy_text(text: str) -> bool:
    """Writes the text to the system clipboard; the first tool that works wins."""
    for command in _copy_commands():
        if shutil.which(command[0]) is None:
            continue
        data = text.encode("utf-16-le") if command[0] == "clip" else text.encode()
        try:
            # wl-copy/xclip stay in the background to own the clipboard; no output is awaited.
            subprocess.run(
                command,
                input=data,
                check=True,
                timeout=TIMEOUT_SECONDS,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        return True
    return False


def paste_text() -> str | None:
    """Text on the system clipboard; None without a tool or without text."""
    for command in _paste_commands():
        if shutil.which(command[0]) is None:
            continue
        try:
            done = subprocess.run(command, capture_output=True, check=True, timeout=TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            continue
        return done.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return None


def image_type() -> str | None:
    """Type of an image on the clipboard (e.g. image/png); None when absent or unknown."""
    if sys.platform in {"win32", "darwin"}:
        return None  # reading images is not supported on these systems
    listings = [["wl-paste", "--list-types"]] if _wayland() else []
    listings.append(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    for command in listings:
        if shutil.which(command[0]) is None:
            continue
        try:
            done = subprocess.run(command, capture_output=True, check=True, timeout=TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            continue
        types = done.stdout.decode(errors="replace").split()
        return next((t for t in IMAGE_TYPES if t in types), None)
    return None


def paste_image() -> bytes | None:
    """Bytes of the image on the clipboard; None when there is none or it cannot be read."""
    kind = image_type()
    if kind is None:
        return None
    readers = [["wl-paste", "--no-newline", "--type", kind]] if _wayland() else []
    readers.append(["xclip", "-selection", "clipboard", "-t", kind, "-o"])
    for command in readers:
        if shutil.which(command[0]) is None:
            continue
        try:
            done = subprocess.run(command, capture_output=True, check=True, timeout=TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.stdout:
            return done.stdout
    return None
