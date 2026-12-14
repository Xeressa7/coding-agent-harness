"""Kişisel talimat: ~/.openhood/AGENTS.md, kendi taban dosyası, dil — -p ve eval okumaz."""

from pathlib import Path

import pytest
import typer

from openhood.cli import app as cli
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.instructions import build_instructions, language_line, user_section
from openhood.llm.providers import get_provider


def test_user_file_is_its_own_framed_section_before_the_project(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_text("Prefer pytest.", encoding="utf-8")

    section = user_section(path)
    assert section is not None and section.kind == "user"
    assert section.text.startswith(f"# User instructions ({path})")
    assert "applies to all of their projects" in section.text
    assert section.text.endswith("Prefer pytest.")

    assert user_section(tmp_path / "yok.md") is None
    (tmp_path / "bos.md").write_text("  \n", encoding="utf-8")
    assert user_section(tmp_path / "bos.md") is None


def test_long_user_file_is_cut_and_says_so(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_text("x" * 25_000, encoding="utf-8")
    section = user_section(path)
    assert section is not None and section.text.endswith("[AGENTS.md cut: first 20,000 characters]")


def test_a_non_utf8_personal_file_does_not_crash_the_session(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_bytes(b"Prefer pytest. T\xfcrk\xe7e talimat.")

    section = user_section(path)

    assert section is not None and "Prefer pytest." in section.text


def test_own_base_file_replaces_the_package_base_but_keeps_layers(tmp_path: Path) -> None:
    mine = tmp_path / "mine.md"
    mine.write_text("You are my agent.", encoding="utf-8")

    built = build_instructions(get_preset("bash+narrow_scope"), "Turkish", base_file=mine)
    assert built.sections[0].source == str(mine) and built.text().startswith("You are my agent.")
    assert [s.kind for s in built.sections] == ["base", "layer", "language"]
    raw = build_instructions(get_preset("raw"), base_file=mine)
    assert raw.sections[0].name == "raw.md"  # seviye 0'ın tabanı değişmez


def test_personal_loader_adds_language_and_user_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = tmp_path / "AGENTS.md"
    user.write_text("Prefer pytest.", encoding="utf-8")
    monkeypatch.setattr(cli, "USER_INSTRUCTIONS", user)

    built = cli.personal_instructions(Settings(language="Turkish"))(get_preset("bash"))
    assert [s.kind for s in built.sections] == ["base", "user", "language"]
    assert built.text().endswith(language_line("Turkish"))


def test_missing_own_base_file_is_an_error_not_a_silent_fallback(tmp_path: Path) -> None:
    with pytest.raises(typer.BadParameter, match="Talimat dosyası bulunamadı"):
        cli.personal_instructions(Settings(system_prompt_file=str(tmp_path / "yok.md")))


@pytest.mark.parametrize("personal", [True, False])
def test_single_task_runs_ignore_personal_settings(
    personal: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = tmp_path / "AGENTS.md"
    user.write_text("Prefer pytest.", encoding="utf-8")
    monkeypatch.setattr(cli, "USER_INSTRUCTIONS", user)
    monkeypatch.setattr(cli, "SESSIONS_HOME", tmp_path / "sessions")  # gerçek ev klasörü değil
    monkeypatch.setattr(cli, "load_settings", lambda: Settings(language="Turkish", style="concise"))
    config = cli.RunConfig(
        provider=get_provider("chatgpt"), model="m", effort=None, anatomy=get_preset("bash")
    )

    session = cli.chat_session(tmp_path, config, None, personal=personal)  # type: ignore[arg-type]

    kinds = [s.kind for s in session.instructions.sections]
    if personal:
        assert kinds == ["base", "style", "user", "language"]
        assert "Turkish" in session.instructions.text()
    else:  # -p: deney koşusu makineden bağımsız
        assert kinds == ["base", "language"]
        assert session.instructions.text().endswith(language_line(None))
