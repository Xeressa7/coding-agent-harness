"""System clipboard: reading and writing independent of the terminal itself.

The full-screen UI writes the clipboard with an OSC 52 escape sequence; terminals such as GNOME
Terminal (VTE) ignore it and the copied text silently disappears. For reading, the terminal
passes on only what arrives with Ctrl+Shift+V; Ctrl+V pastes the app's own clipboard. This module
calls the operating system's clipboard tools directly: wl-copy/wl-paste (Wayland) or xclip (X11,
XWayland) on Linux, pbcopy/pbpaste on macOS, clip/PowerShell on Windows. With none of them it
returns False/None silently; the caller tells the user what to do. Image paste reads the
clipboard on Linux and Windows (PowerShell/System.Windows.Forms); macOS reads text only.
"""

import base64
import binascii
import os
import subprocess
import sys

from openhood.environments.processes import find_program

TIMEOUT_SECONDS = 2.0
# PowerShell starts slower than the Linux clipboard tools; allow for the module load too.
WINDOWS_IMAGE_TIMEOUT_SECONDS = 6.0
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
# System.Windows.Forms.Clipboard needs an STA thread; the image is written as PNG and returned
# as base64 so stdout stays plain ASCII.
_WINDOWS_IMAGE_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
    "if ($img -eq $null) { "
    "$data = [System.Windows.Forms.Clipboard]::GetDataObject(); "
    "if ($data -ne $null -and $data.GetDataPresent('PNG')) { "
    "$img = [System.Drawing.Image]::FromStream($data.GetData('PNG')) } }; "
    "if ($img -ne $null) { $ms = New-Object System.IO.MemoryStream; "
    "$img.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); "
    "[Console]::Out.Write([Convert]::ToBase64String($ms.ToArray())) }"
)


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
        # PowerShell 5.1 writes redirected output in the OEM code page unless told otherwise
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"
        return [["powershell", "-NoProfile", "-Command", script]]
    if sys.platform == "darwin":
        return [["pbpaste"]]
    commands = [["wl-paste", "--no-newline", "--type", "text"]] if _wayland() else []
    return [*commands, ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard"]]


def _read(program: str, command: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command, executable=program, capture_output=True, check=True, timeout=TIMEOUT_SECONDS
    )


def copy_text(text: str) -> bool:
    """Writes the text to the system clipboard; the first tool that works wins."""
    for command in _copy_commands():
        program = find_program(command[0])
        if program is None:
            continue
        data = text.encode("utf-16-le") if command[0] == "clip" else text.encode()
        try:
            # wl-copy/xclip stay in the background to own the clipboard; no output is awaited.
            subprocess.run(
                command,
                executable=program,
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
        program = find_program(command[0])
        if program is None:
            continue
        try:
            done = _read(program, command)
        except (OSError, subprocess.SubprocessError):
            continue
        return done.stdout.decode("utf-8-sig", errors="replace").replace(
            "\r\n", "\n"
        )  # BOM: PS 5.1
    return None


def _windows_image() -> bytes | None:
    """PNG bytes of the image on the Windows clipboard; None when there is none or no tool."""
    program = find_program("powershell")
    if program is None:
        return None
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-STA",
        "-Command",
        _WINDOWS_IMAGE_SCRIPT,
    ]
    try:
        done = subprocess.run(
            command,
            executable=program,
            capture_output=True,
            check=True,
            timeout=WINDOWS_IMAGE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        data = base64.b64decode(done.stdout.strip(), validate=True)
    except (ValueError, binascii.Error):
        return None
    return data or None


def image_type() -> str | None:
    """Type of an image on the clipboard (e.g. image/png); None when absent or unknown."""
    if sys.platform == "win32":
        return "image/png" if _windows_image() is not None else None
    if sys.platform == "darwin":
        return None  # reading images is not supported on this system
    listings = [["wl-paste", "--list-types"]] if _wayland() else []
    listings.append(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    for command in listings:
        program = find_program(command[0])
        if program is None:
            continue
        try:
            done = _read(program, command)
        except (OSError, subprocess.SubprocessError):
            continue
        types = done.stdout.decode(errors="replace").split()
        return next((t for t in IMAGE_TYPES if t in types), None)
    return None


def paste_image() -> bytes | None:
    """Bytes of the image on the clipboard; None when there is none or it cannot be read."""
    if sys.platform == "win32":
        return _windows_image()
    kind = image_type()
    if kind is None:
        return None
    readers = [["wl-paste", "--no-newline", "--type", kind]] if _wayland() else []
    readers.append(["xclip", "-selection", "clipboard", "-t", kind, "-o"])
    for command in readers:
        program = find_program(command[0])
        if program is None:
            continue
        try:
            done = _read(program, command)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.stdout:
            return done.stdout
    return None
