"""Shared sources keep screens consistent: category colours, decimal commas, plain Turkish words."""

import json
import re
from importlib.resources import files

from openhood.cli import copy
from openhood.cli.themes import PALETTES, web_vars


def page(name: str) -> str:
    return files("openhood.cli").joinpath(name).read_text(encoding="utf-8")


def test_live_panel_tool_colours_come_from_the_report_categories() -> None:
    used = set(re.findall(r"var\(--(cat-[a-z]+)\)", page("watch.html")))
    assert used
    for palette in PALETTES.values():
        assert used <= set(web_vars(palette))


def test_numbers_use_the_turkish_decimal_comma() -> None:
    assert copy.decimal(2.64) == "2,6"
    assert copy.decimal(10, 2) == "10,00"
    ledger = page("watch_ledger.js") + page("web_static/index.html")
    assert ".toFixed(" not in ledger


def test_web_welcome_does_not_claim_reading_asks_permission() -> None:
    text = page("web_static/index.html")
    assert "sormadan çalışır" in text
    assert "dosya okuma/yazma" not in text


def test_screens_never_say_tur_for_a_task() -> None:
    for name in ("watch_ledger.js", "web_static/index.html"):
        shown = re.sub(r"//[^\n]*", "", page(name))  # code comments are not on screen
        assert not re.search(r"\b[Tt]ur(da|dan|u|lar)?\b", shown)


def test_panel_layer_and_action_names_come_from_the_catalog() -> None:
    ledger = page("watch_ledger.js")
    assert "const LAYERS = {" not in ledger and "const ACTIONS = {" not in ledger
    data = json.loads(copy.section_texts_json())
    assert data["layers"]["tool_call_fallback"] == copy.LAYER_NAMES["tool_call_fallback"]
    assert data["actions"]["save"] == copy.ACTIONS["save"]
