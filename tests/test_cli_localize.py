"""Typer's own help and error texts are Turkish (cli/localize.py)."""

import re

import pytest
from typer.testing import CliRunner

from openhood.cli import copy
from openhood.cli.app import app
from openhood.cli.localize import translate_error

ENGLISH = (
    "Usage:",
    "Options",
    "Commands",
    "Arguments",
    "Show this message and exit",
    "Install completion",
    "Show completion",
    "[default:",
    "[required]",
    "Invalid value",
    "Missing argument",
    "No such",
    "Try '",
)


def run(*args: str) -> str:
    result = CliRunner().invoke(app, list(args), color=False)
    return re.sub(r"[│╭╮╰╯─\s]+", " ", result.output)  # box lines and wrapping do not matter


@pytest.mark.parametrize("args", [["--help"], ["sessions", "--help"], ["inspect", "--help"]])
def test_help_screens_have_no_english_framework_text(args: list[str]) -> None:
    text = run(*args)
    assert "Kullanım:" in text
    assert "Bu yardımı göster ve çık." in text
    assert not [word for word in ENGLISH if word in text]


def test_root_help_lists_turkish_panels() -> None:
    text = run("--help")
    assert "Seçenekler" in text and "Komutlar" in text
    assert "[varsayılan: 150]" in text


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["nope"], "Böyle bir komut yok"),
        (["sessions", "--bad"], "Böyle bir seçenek yok: --bad"),
        (["sessions", "--lve"], "Olası seçenekler: --live"),
        (["inspect"], "Eksik argüman"),
        (["--max-steps", "x", "-p", "a"], "geçerli bir tam sayı değil"),
        (["--max-steps", "0", "-p", "a"], "aralığın dışında"),
        (["--effort"], "bir değer ister"),
    ],
)
def test_parse_errors_are_turkish(args: list[str], expected: str) -> None:
    text = run(*args)
    assert expected in text
    assert "Hata" in text
    assert not [word for word in ENGLISH if word in text]


def test_every_error_pattern_rewrites_its_own_example() -> None:
    examples = {
        "Missing argument 'path'.": "Eksik argüman",
        "Invalid value for '--x': 'a' is not a valid float range.": "ondalıklı sayı",
        "Option '--x' requires 2 arguments.": "2 değer ister",
        "Option '--x' does not take a value.": "değer almaz",
        "Got unexpected extra argument(s) (a b)": "Fazladan argüman",
        "'z' is not a valid UUID.": "UUID",
        "'z' is not a valid boolean. Recognized values: yes, no": "Kabul edilenler",
        "5 is not in the range 1<=x<=3.": "aralığın dışında",
        "'z' does not match the format %Y.": "biçime uymuyor",
        "2 values are required, but 1 given.": "2 değer gerekir",
    }
    for english, turkish in examples.items():
        assert turkish in translate_error(english), english


def test_unknown_error_message_stays_as_it_is() -> None:
    assert translate_error("something else") == "something else"


def test_table_placeholders_survive_translation() -> None:
    for english, turkish in copy.CLI_FRAMEWORK_TEXTS.items():
        assert re.findall(r"\{[^}]*\}", english) == re.findall(r"\{[^}]*\}", turkish)
