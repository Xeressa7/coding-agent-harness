"""Design single source: colors only in cli/themes.py, status and UI glyphs only in cli/glyphs.py.

So a design change is one file: a color code or glyph written anywhere else breaks this test.
The web pages (live panel, report, browser chat) get colors and glyphs from these two sources.
"""

import io
import re
import tokenize
from pathlib import Path

from openhood.cli import glyphs
from openhood.cli.inspector import render_report
from openhood.cli.themes import PALETTES, report_css, web_css, web_themes_json

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "openhood"
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")
# Standalone skill assets keep their own colours: the report page is rendered in a browser, and
# archdoc.py writes a Mermaid classDef into generated documents (neither is the terminal UI).
SKILL_ASSETS = ("skills/*/references/*.html", "skills/architecture-docs/scripts/archdoc.py")
STATUS_GLYPHS = {
    glyphs.OK,
    glyphs.FAIL,
    glyphs.INTERVENTION,
    glyphs.RUNNING,
    glyphs.CURRENT,
    glyphs.PROMPT,
    glyphs.BRANCH,
    glyphs.BAR_FULL,
    glyphs.BAR_EMPTY,
    glyphs.EXPANDED,
    glyphs.IMAGE,
    glyphs.ALERT,
    glyphs.GAP,
    glyphs.EDITED,
    glyphs.CHILD,
    glyphs.OFF,
    glyphs.CHANGED,
    glyphs.FOCUS,
    *glyphs.SPINNER,
}


def test_no_color_code_outside_the_palette_file() -> None:
    offenders = [
        f"{path.relative_to(PACKAGE)}:{n}"
        for path in PACKAGE.rglob("*")
        if path.suffix in {".py", ".html", ".css", ".js", ".tcss"}
        and path.name != "themes.py"
        and not any(path.relative_to(PACKAGE).match(g) for g in SKILL_ASSETS)
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if HEX.search(line)
    ]
    assert not offenders, offenders


def test_no_ui_glyph_in_python_strings_outside_glyphs() -> None:
    offenders: list[str] = []
    for path in (PACKAGE / "cli").rglob("*.py"):
        if path.name == "glyphs.py":
            continue
        source = path.read_text(encoding="utf-8")
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            is_text = token.type == tokenize.STRING or token.type == getattr(
                tokenize, "FSTRING_MIDDLE", -1
            )
            if is_text and STATUS_GLYPHS & set(token.string):
                offenders.append(f"{path.name}:{token.start[0]}")
    assert not offenders, offenders


def test_web_pages_get_the_palette_from_the_single_source() -> None:
    import httpx

    from openhood.cli.watch import WatchServer

    css, themes = web_css(), web_themes_json()
    assert PALETTES["dark"].primary in css and PALETTES["light"].primary in css
    assert all(p.primary in themes for p in PALETTES.values())
    assert PALETTES["dark"].error in report_css()

    report = render_report([], "boş.jsonl")
    assert report_css() in report

    server = WatchServer(PACKAGE)
    try:
        page = httpx.get(server.start()).text
    finally:
        server.close()
    assert "/*OPENHOOD_" not in page
    assert css in page and themes in page and glyphs.glyphs_json() in page
