"""Typer's own help and error texts are Turkish (cli/localize.py)."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli import copy
from openhood.cli.app import app, resolve_config
from openhood.cli.localize import translate_error
from openhood.core.config import Settings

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


def test_unknown_provider_in_model_flag_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "openhood.cli.app.load_settings", lambda: Settings(provider="chatgpt", model="gpt-6-luna")
    )
    text = run("-m", "nope/model", "-p", "x")
    assert "'nope' adında sağlayıcı yok" in text and "chatgpt" in text


def test_replay_and_inspect_say_what_is_wrong_with_the_file(tmp_path: Path) -> None:
    broken = tmp_path / "bozuk.jsonl"
    broken.write_text("bozuk\n", encoding="utf-8")
    assert "Kayıt biçimi bozuk" in run("replay", str(broken))
    assert "Dosya bulunamadı" in run("replay", str(tmp_path / "yok.jsonl"))
    text = run("inspect", str(tmp_path / "yok.jsonl"))
    assert "Dosya bulunamadı" in text and "No such file" not in text
    assert "Dosya bulunamadı" in run("ev" + "al", "--report", str(tmp_path / "yok"))


def test_cli_still_opens_in_english_when_typer_internals_move() -> None:
    code = (
        "import typer.rich_utils as r\n"
        "del r.OptionHighlighter\n"
        "from typer.testing import CliRunner\n"
        "from openhood.cli.app import app\n"
        "out = CliRunner().invoke(app, ['--help']).output\n"
        "print('Usage' in out and 'Kullanım' not in out)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.stdout.strip() == "True", result.stderr


def test_help_has_no_english_type_names_or_argument_names() -> None:
    texts = [run(*args) for args in (["--help"], ["models", "--help"], ["send", "--help"])]
    texts.append(run("ev" + "al", "--help"))
    joined = " ".join(texts)
    for english in ("<str>", "<int", "<path>", "int range", "x>=1", "provider_name", "tasks_dir"):
        assert english not in joined, english
    assert "<tam sayı> [en az 1]" in joined and "SAĞLAYICI" in joined and "OTURUM" in joined


def test_slash_model_provider_keeps_the_prefix_as_part_of_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "openhood.cli.app.load_settings",
        lambda: Settings(provider="openrouter", model="openai/gpt-oss-120b"),
    )
    config = resolve_config("meta/llama", None, None)
    assert (config.provider.name, config.model) == ("openrouter", "meta/llama")


def test_replay_calls_an_unreadable_log_broken_and_inspect_refuses_to_write_an_empty_page(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "bozuk.jsonl"
    broken.write_text("bozuk\n", encoding="utf-8")
    assert "Kayıt biçimi bozuk" in run("replay", str(broken))
    text = run("inspect", str(broken))
    assert "Kayıt biçimi bozuk" in text
    assert not broken.with_suffix(".html").exists()
    empty = tmp_path / "bos.jsonl"
    empty.write_text("", encoding="utf-8")
    assert "Kayıtta oynatılacak olay yok" in run("replay", str(empty))
