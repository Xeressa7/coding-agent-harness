"""Tasarımın tek kaynağı: renkler yalnız cli/themes.py'de, durum simgeleri yalnız cli/glyphs.py'de.

Bir tasarım değişikliği tek dosyada yapılsın diye: başka bir dosyaya renk kodu ya da durum
simgesi yazılırsa bu test kırılır. Web sayfaları (canlı panel, inceleme raporu, tarayıcı
sohbeti) renkleri ve simgeleri sunucuda bu iki kaynaktan alır.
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
STATUS_GLYPHS = {glyphs.OK, glyphs.FAIL, glyphs.INTERVENTION, glyphs.RUNNING, glyphs.CURRENT}


def test_no_color_code_outside_the_palette_file() -> None:
    offenders = [
        f"{path.relative_to(PACKAGE)}:{n}"
        for path in PACKAGE.rglob("*")
        if path.suffix in {".py", ".html", ".css", ".js", ".tcss"} and path.name != "themes.py"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if HEX.search(line)
    ]
    assert not offenders, offenders


def test_no_status_glyph_in_python_strings_outside_glyphs() -> None:
    offenders: list[str] = []
    for path in (PACKAGE / "cli").glob("*.py"):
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
    assert PALETTES["koyu"].primary in css and PALETTES["açık"].primary in css
    assert all(p.primary in themes for p in PALETTES.values())
    assert PALETTES["koyu"].error in report_css()

    report = render_report([], "boş.jsonl")
    assert report_css() in report

    server = WatchServer(PACKAGE)
    try:
        page = httpx.get(server.start()).text
    finally:
        server.close()
    assert "/*OPENHOOD_" not in page
    assert css in page and themes in page and glyphs.glyphs_json() in page
