"""Text single source: user-visible Turkish lives in cli/copy.py, and copy.py keeps one voice.

Two guards. (1) No Turkish string literal in cli/ code outside the catalog: a literal counts when
it has a Turkish letter or a Turkish UI word. (2) The catalog's own strings obey the voice rules
(no internal names, no formal address, no stale terms, no semicolon chains).
"""

import ast
import re
from pathlib import Path
from typing import Any

from openhood.cli import copy

CLI = Path(__file__).resolve().parent.parent / "src" / "openhood" / "cli"
CATALOG_FILES = {"copy.py", "glyphs.py", "themes.py"}  # themes: palette descriptions are data
TURKISH_LETTER = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
# Turkish words without a Turkish letter that still read as UI text.
TURKISH_WORDS = {
    "Sen",
    "Ajan",
    "Hata",
    "Oturum",
    "Görev",
    "Komut",
    "Bitti",
    "Özet",
    "Evet",
    "Hayır",
}
WORD = re.compile(r"[A-Za-zÇĞİÖŞÜçğıöşü]+")

# Deliberate exceptions: file -> most Turkish literals it may still hold. The number only goes
# down; a new user-visible string belongs in copy.py.
ALLOWED = {
    "timeline.py": 69,  # HTML report pages (separate surface, next pass)
    "inspector.py": 43,  # HTML report pages (separate surface, next pass)
}


def turkish_literals(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in docstrings:
            continue
        value = node.value
        if TURKISH_LETTER.search(value) or TURKISH_WORDS & set(WORD.findall(value)):
            found.append((node.lineno, value[:60]))
    return found


def test_no_turkish_string_literal_outside_the_catalog() -> None:
    offenders: list[str] = []
    for path in sorted(CLI.rglob("*.py")):
        if path.name in CATALOG_FILES:
            continue
        literals = turkish_literals(path)
        if len(literals) > ALLOWED.get(path.name, 0):
            offenders += [f"{path.name}:{n}: {text!r}" for n, text in literals[:5]]
    assert not offenders, "\n".join(offenders)


def catalog_strings() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, value in vars(copy).items():
        if name.startswith("_") or not name.isupper():
            continue
        entry: Any = value
        values: list[Any] = list(entry.values()) if isinstance(value, dict) else [value]
        for item in values:  # type: ignore[reportUnknownVariableType]
            if isinstance(item, str):
                found.append((name, item))
            elif isinstance(item, tuple):
                found += [(name, part) for part in item if isinstance(part, str)]  # type: ignore[reportUnknownVariableType]
    return found


BANNED = {
    "bypassPermissions": "internal permission value",
    "Tamamlandı": "the word is Bitti",
    "Görev bitti": "the word is Bitti",
    "izinsiz": "the mode is Sormadan çalış",
    "Errno": "raw exception text",
    "Traceback": "raw exception text",
}
STALE_TERMS = re.compile(r"\b[Tt]ur(?:u|un|da)?\b")  # a task is "görev", never "tur"
FORMAL_ADDRESS = re.compile(r"\b\w+(?:ınız|iniz|unuz|ünüz)\b|\b(?:kurun|yapıştırın|girin|seçin)\b")
TOOL_ID = re.compile(r"\b(?:read_file|list_dir|edit_file|write_file|delete_file|fetch_url)\b")


def test_catalog_strings_follow_the_voice_rules() -> None:
    strings = catalog_strings()
    assert len(strings) > 50
    problems: list[str] = []
    for name, text in strings:
        for banned, why in BANNED.items():
            if banned in text:
                problems.append(f"{name}: {banned!r} ({why})")
        if FORMAL_ADDRESS.search(text):
            problems.append(f"{name}: formal address in {text!r}")
        if TOOL_ID.search(text):
            problems.append(f"{name}: raw tool id in {text!r}")
        if STALE_TERMS.search(text):
            problems.append(f"{name}: stale term in {text!r}")
        if ";" in text:
            problems.append(f"{name}: semicolon in {text!r}")
        if name.startswith("TOAST_") and len(text) > 90:
            problems.append(f"{name}: toast over 90 characters")
    assert not problems, "\n".join(problems)


def test_error_text_classifies_instead_of_leaking_raw_exceptions() -> None:
    import httpx

    raw = httpx.ConnectError(
        "[Errno 111] Connection refused: https://chatgpt.com/backend-api/codex/responses"
    )
    shown = copy.error_text(raw)
    assert "Errno" not in shown and "backend-api" not in shown
    assert shown.startswith("Bağlantı kurulamadı")
    assert copy.error_text(RuntimeError("[Errno 2] boom\nsecond line")) == "boom"
    assert copy.error_text("") == "Beklenmeyen hata"


ONE_TERM = re.compile(r"\b(?:[Ss]ohbet|[Kk]onuş|[Oo]nay)\w*|system_prompt_file")


def test_one_term_per_concept_in_every_catalog_string() -> None:
    """The session is "oturum", a permission "izin": no "sohbet", "konuşma" or "onay"; no
    setting name on screen. Checked over every literal of copy.py, functions included."""
    tree = ast.parse((CLI / "copy.py").read_text(encoding="utf-8"))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    problems = [
        f"copy.py:{node.lineno}: {node.value[:60]!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and ONE_TERM.search(node.value)
    ]
    assert not problems, "\n".join(problems)


def test_error_text_turns_a_raw_http_auth_error_into_one_plain_line() -> None:
    from openhood.llm.base import LLMError

    raw = 'HTTP 401: {"error": {"message": "bad"}}'
    for source in (LLMError(raw, status=401), raw, RuntimeError(raw)):
        shown = copy.error_text(source)
        assert shown == "Giriş ya da anahtar geçersiz (401)", shown
    forbidden = copy.error_text('HTTP 403: {"error": "region"}')
    assert forbidden.startswith("Yetki reddedildi (403)") and "{" not in forbidden
    assert copy.error_text("HTTP 500: boom").startswith("HTTP 500")  # other codes stay as they are
