"""Text that came from outside (tool output, model text, folder names) made safe to print.

A terminal treats ESC, other C0 controls and the C1 range (CSI 0x9b, OSC 0x9d ...) as commands:
an OSC 52 sequence in a file the agent read would overwrite the clipboard, OSC 2 retitles the
window. Everything shown on a terminal goes through `safe_display` first.
"""

import re

# Everything except \n and \t: C0 (incl. ESC, \r), DEL and C1.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def safe_display(text: str) -> str:
    """`text` without control characters; newlines and tabs stay, `\\r\\n` becomes `\\n`."""
    return _UNSAFE.sub("", text.replace("\r\n", "\n"))
