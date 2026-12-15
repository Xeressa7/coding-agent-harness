"""Guards for the Electron window's sources (desktop-ui/src).

Same rules as the Python side: every Turkish text lives in `cli/copy.py` and reaches the window
through `/api/texts`, and every colour comes from `cli/themes.py` through `/theme.css`. So a
Turkish letter or a colour code written in the window's sources breaks this test, and so does a
text name the window asks for that the sidecar does not send.
"""

import re
from pathlib import Path

from openhood.cli.desktop.service import DesktopService

SRC = Path(__file__).resolve().parent.parent / "desktop-ui" / "src"
FILES = [p for p in SRC.rglob("*") if p.suffix in {".ts", ".tsx", ".css"}]
TURKISH = re.compile("[çğıöşüÇĞİÖŞÜ]")
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla)\(")
# T("NAME"), L("NAME", ...), table("NAME")
ASKED = re.compile(r"\b(?:T|L|table)\(\s*\"([A-Z][A-Z0-9_]+)\"")


def test_the_window_has_sources_to_check() -> None:
    assert len(FILES) > 10


def test_no_turkish_text_is_written_in_the_window_sources() -> None:
    bad = [p.name for p in FILES if TURKISH.search(p.read_text(encoding="utf-8"))]
    assert not bad, f"Turkish text belongs in cli/copy.py: {bad}"


def test_no_colour_code_is_written_in_the_window_sources() -> None:
    bad = [p.name for p in FILES if COLOUR.search(p.read_text(encoding="utf-8"))]
    assert not bad, f"Colours come from cli/themes.py through /theme.css: {bad}"


def test_every_text_the_window_asks_for_is_sent_by_the_sidecar() -> None:
    sent = DesktopService.texts()
    asked = {
        name
        for p in FILES
        if p.suffix != ".css"
        for name in ASKED.findall(p.read_text(encoding="utf-8"))
    }
    assert asked, "the window asks for no texts: the pattern is stale"
    missing = sorted(asked - set(sent))
    assert not missing, f"texts the window asks for but copy.py does not send: {missing}"
