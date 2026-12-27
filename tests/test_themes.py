"""Renk temaları: hazır paletler, kişisel tema dosyası, /theme ve stil adlarının tamlığı."""

import colorsys
import itertools
import math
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
    from openhood.cli.themes import DESKTOP_PALETTES, PALETTES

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
        for palette in (*PALETTES.values(), *DESKTOP_PALETTES.values())
        for role in text_roles
        for ground in (palette.background, palette.surface)
        if (ratio := _contrast(getattr(palette, role), ground)) < 4.5
    ]
    assert not failures, failures


def _linear(hex_color: str) -> list[float]:
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]


def _lab_from_linear(lin: list[float]) -> tuple[float, float, float]:
    x = 0.4124 * lin[0] + 0.3576 * lin[1] + 0.1805 * lin[2]
    y = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    z = 0.0193 * lin[0] + 0.1192 * lin[1] + 0.9505 * lin[2]

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x / 0.95047), f(y), f(z / 1.08883)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _ciede2000(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    """CIEDE2000 (Sharma et al. 2005), kL = kC = kH = 1."""
    l1, a1, b1 = lab1
    l2, a2, b2 = lab2
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(c_bar**7 / (c_bar**7 + 25**7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1, c2 = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1 = math.degrees(math.atan2(b1, a1p)) % 360 if c1 else 0.0
    h2 = math.degrees(math.atan2(b2, a2p)) % 360 if c2 else 0.0
    dl, dc = l2 - l1, c2 - c1
    if not c1 * c2:
        dh = 0.0
    elif abs(h2 - h1) <= 180:
        dh = h2 - h1
    else:
        dh = h2 - h1 + (360 if h2 <= h1 else -360)
    d_h = 2 * math.sqrt(c1 * c2) * math.sin(math.radians(dh / 2))
    l_bar, c_bar_p = (l1 + l2) / 2, (c1 + c2) / 2
    if not c1 * c2:
        h_bar = h1 + h2
    elif abs(h1 - h2) <= 180:
        h_bar = (h1 + h2) / 2
    else:
        h_bar = (h1 + h2 + (360 if h1 + h2 < 360 else -360)) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(h_bar - 30))
        + 0.24 * math.cos(math.radians(2 * h_bar))
        + 0.32 * math.cos(math.radians(3 * h_bar + 6))
        - 0.20 * math.cos(math.radians(4 * h_bar - 63))
    )
    sl = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    sc = 1 + 0.045 * c_bar_p
    sh = 1 + 0.015 * c_bar_p * t
    rc = 2 * math.sqrt(c_bar_p**7 / (c_bar_p**7 + 25**7))
    rt = -math.sin(math.radians(60 * math.exp(-(((h_bar - 275) / 25) ** 2)))) * rc
    return math.sqrt(
        (dl / sl) ** 2 + (dc / sc) ** 2 + (d_h / sh) ** 2 + rt * (dc / sc) * (d_h / sh)
    )


def _delta_e(a: str, b: str) -> float:
    return _ciede2000(_lab_from_linear(_linear(a)), _lab_from_linear(_linear(b)))


# Machado et al. 2009, severity 1.0, applied in linear RGB.
_CVD = {
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
}


def _delta_e_cvd(a: str, b: str, kind: str) -> float:
    m = _CVD[kind]

    def seen(h: str) -> list[float]:
        lin = _linear(h)
        return [min(1.0, max(0.0, sum(r * c for r, c in zip(row, lin, strict=True)))) for row in m]

    return _ciede2000(_lab_from_linear(seen(a)), _lab_from_linear(seen(b)))


# CIEDE2000 >= 14: clearly different hues at a glance (2.3 is a just-noticeable difference).
MIN_DELTA_E = 14.0
# Orange, yellow and vermilion converge for red-green deficiency (Okabe-Ito itself does);
# 11 keeps them separable by lightness.
MIN_DELTA_E_CVD = 11.0
ROLES = ("harness", "warning", "error", "success", "primary", "agent")


def test_semantic_roles_are_pairwise_distinct_in_every_palette() -> None:
    # One color, one meaning; the agent header must also stand apart from body and soft text.
    for name, palette in themes.PALETTES.items():
        pairs = [*itertools.combinations(ROLES, 2), ("agent", "foreground"), ("agent", "muted")]
        for a, b in pairs:
            distance = _delta_e(getattr(palette, a), getattr(palette, b))
            assert distance >= MIN_DELTA_E, f"{name}: {a} ~ {b} (ΔE00 {distance:.1f})"


def test_colorblind_palette_roles_stay_distinct_under_color_vision_deficiency() -> None:
    palette = themes.PALETTES["colorblind"]
    roles = ROLES
    for kind in _CVD:
        for a, b in itertools.combinations(roles, 2):
            distance = _delta_e_cvd(getattr(palette, a), getattr(palette, b), kind)
            assert distance >= MIN_DELTA_E_CVD, f"{kind}: {a} ~ {b} (ΔE00 {distance:.1f})"


def test_no_semantic_role_is_pink_in_any_palette() -> None:
    # The harness is amber and nothing else may read as pink/magenta (hue 300-350, saturated).
    for name, palette in themes.PALETTES.items():
        for role in ROLES:
            r, g, b = (int(getattr(palette, role)[i : i + 2], 16) / 255 for i in (1, 3, 5))
            hue, _, sat = colorsys.rgb_to_hls(r, g, b)
            assert not (300 <= hue * 360 <= 350 and sat > 0.2), f"{name}.{role} is pink"


def test_three_digit_custom_hex_colors_are_expanded_for_every_front_end(
    theme_file: Path,
) -> None:
    theme_file.write_text(
        'base = "dark"\n[colors]\nprimary = "#abc"\nbackground = "#fff"\nforeground = "#111"\n',
        encoding="utf-8",
    )
    custom = themes.load_custom()
    assert custom is not None
    assert custom.primary == "#aabbcc" and custom.background == "#ffffff"

    variables = themes.web_vars(custom)
    assert variables["accent"] == "#aabbcc" and variables["bg"] == "#ffffff"
    css = themes.desktop_css(custom)
    assert "--accent: #aabbcc;" in css and "--add-bg: #" in css
    theme = themes.textarea_theme(custom)
    assert theme.name == "harness-custom"
    assert themes.web_vars(themes.PALETTES["dark"])["accent"] == "#56b4e9"
