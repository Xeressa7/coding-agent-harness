"""Renk temaları: hazır paletler, kişisel tema dosyası, /theme ve stil adlarının tamlığı."""

import itertools
import re
from pathlib import Path

import pytest
from rich.console import Console

from openhood.cli import copy, themes
from openhood.cli.commands import ChatSession
from openhood.core.anatomy import get_preset
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage

CLI = Path(themes.__file__).parent


def test_every_style_name_used_in_the_cli_is_defined_by_the_theme() -> None:
    # Tanımsız ad Rich'te ancak yazdırılırken patlar; burada hepsi önceden denetlenir.
    used: set[str] = set()
    for source in ("app.py", "render.py", "eval_report.py"):
        used |= set(re.findall(r"\bh\.[a-z]+(?:\.[a-z]+)?\b", (CLI / source).read_text("utf-8")))
    defined = set(themes.rich_theme(themes.PALETTES["dark"]).styles)
    assert used and used <= defined, used - defined
    console = Console(theme=themes.rich_theme(themes.PALETTES["colorblind"]), record=True)
    for name in sorted(used):
        console.print(f"[{name}]örnek[/]")


def test_custom_file_overrides_only_valid_colors_on_a_base(theme_file: Path) -> None:
    assert themes.load_custom() is None and themes.CUSTOM not in themes.available()
    theme_file.write_text(
        'base = "light"\n[colors]\nprimary = "#ff8a3d"\nerror = "kırmızı"\nyok = "#000"\n',
        encoding="utf-8",
    )
    custom = themes.load_custom()
    assert custom is not None and custom.name == themes.CUSTOM
    assert custom.primary == "#ff8a3d"
    assert custom.error == themes.PALETTES["light"].error  # geçersiz renk yok sayılır
    assert not custom.dark and themes.palette_for(themes.CUSTOM) == custom
    theme_file.write_text("[bozuk", encoding="utf-8")
    assert themes.load_custom() is None  # bozuk dosya sohbeti düşürmez


def test_unknown_names_fall_back_to_the_default_palette() -> None:
    assert themes.palette_for(None).name == themes.DEFAULT_THEME
    assert themes.palette_for("silinmiş-tema").name == themes.DEFAULT_THEME
    textual = themes.textual_theme(themes.PALETTES["high-contrast"])
    assert textual.name == "harness-high-contrast" and textual.background == "#000000"


@pytest.mark.anyio
async def test_theme_command_lists_picks_saves_and_cycles(tmp_path: Path) -> None:
    saved: list[str] = []

    async def no_models(provider: object) -> list[ModelInfo]:
        return []

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([AssistantMessage(text="ok")]),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        save_choice=lambda s: saved.append(s.theme),
        theme="yok-boyle-tema",
    )
    assert session.theme == "dark"
    picker = (await session.run("/theme")).picker
    assert picker is not None and picker.kind == "theme"
    assert [c.value for c in picker.choices] == list(themes.PALETTES)
    assert [c.label for c in picker.choices] == [copy.THEME_LABELS[n] for n in themes.PALETTES]
    assert next(c for c in picker.choices if c.current).value == "dark"

    reply = await session.choose("theme", "colorblind")
    assert reply.theme == "colorblind" and session.theme == "colorblind"
    assert reply.text == copy.theme_set(copy.THEME_LABELS["colorblind"])
    assert (await session.run("/theme mor")).text == copy.not_found(
        copy.KIND_THEME, "mor", "/theme"
    )
    # Turkish names (typed or saved by older versions) still select the internal theme.
    assert (await session.run("/theme Yüksek kontrast")).theme == "high-contrast"
    assert (await session.run("/theme koyu")).theme == "dark"
    assert (await session.run(f"/theme {copy.THEME_LABELS['night']}")).theme == "night"
    saved.clear()
    await session.choose("theme", "colorblind")
    assert (
        session.cycle_theme()
        == list(themes.PALETTES)[list(themes.PALETTES).index("colorblind") + 1]
    )
    session.theme = list(themes.PALETTES)[-1]
    assert session.cycle_theme() == "dark"  # son paletten başa döner
    assert saved == ["colorblind", "night", "dark"]


@pytest.mark.anyio
async def test_saved_turkish_theme_name_is_read_back(tmp_path: Path) -> None:
    async def no_models(provider: object) -> list[ModelInfo]:
        return []

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([AssistantMessage(text="ok")]),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        theme="Gece",
    )
    assert session.theme == "night"


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_every_text_color_is_readable_on_background_and_surface() -> None:
    """WCAG 1.4.3: normal metin >= 4.5:1. Soluk metin dahil; çerçeve rengi metin değil."""
    from openhood.cli.themes import PALETTES

    text_roles = (
        "primary",
        "foreground",
        "muted",
        "success",
        "warning",
        "error",
        "harness",
        "agent",
    )
    failures = [
        f"{palette.name}.{role} {getattr(palette, role)} / {ground} {ratio:.2f}"
        for palette in PALETTES.values()
        for role in text_roles
        for ground in (palette.background, palette.surface)
        if (ratio := _contrast(getattr(palette, role), ground)) < 4.5
    ]
    assert not failures, failures


def _lab(hex_color: str) -> tuple[float, float, float]:
    """sRGB hex to CIE Lab (D65)."""
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    x = 0.4124 * lin[0] + 0.3576 * lin[1] + 0.1805 * lin[2]
    y = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    z = 0.0193 * lin[0] + 0.1192 * lin[1] + 0.9505 * lin[2]

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x / 0.95047), f(y), f(z / 1.08883)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _delta_e(a: str, b: str) -> float:
    """CIE76 color difference."""
    return sum((p - q) ** 2 for p, q in zip(_lab(a), _lab(b), strict=True)) ** 0.5


def test_semantic_roles_are_pairwise_distinct_in_every_palette() -> None:
    # One color, one meaning: harness (amber), warning, error, success, primary, agent.
    roles = ("harness", "warning", "error", "success", "primary", "agent")
    for name, palette in themes.PALETTES.items():
        for a, b in itertools.combinations(roles, 2):
            distance = _delta_e(getattr(palette, a), getattr(palette, b))
            assert distance >= 20, f"{name}: {a} ~ {b} (ΔE {distance:.1f})"
