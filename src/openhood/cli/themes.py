"""Renk temaları: tek palet tanımından tam ekran (Textual) ve sade akış (Rich) renkleri.

Ön yüz renkleri anlamla adlandırır (hata, uyarı, harness müdahalesi...), renk adıyla
değil; tema değişince her yer birlikte değişir. Hazır paletlerin yanında
`~/.openhood/theme.toml` ile kişisel tema yazılabilir:

    base = "dark"          # üstüne yazılacak hazır palet
    [colors]
    primary = "#ff8a3d"    # yalnız değişmesi istenen renkler

`NO_COLOR` tanımlıysa sade akış renksizdir (Rich bunu kendisi uygular).
"""

import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import cast

from rich.style import Style
from rich.theme import Theme as RichTheme
from textual.theme import Theme as TextualTheme
from textual.widgets.text_area import TextAreaTheme

from openhood.cli import copy
from openhood.core.config import OPENHOOD_HOME

THEME_FILE = OPENHOOD_HOME / "theme.toml"
CUSTOM = "custom"


def _is_hex(value: str) -> bool:
    digits = value.removeprefix("#")
    return (
        value.startswith("#")
        and len(digits) in {3, 6}
        and all(c in "0123456789abcdefABCDEF" for c in digits)
    )


def _expand_hex(value: str) -> str:
    """`#abc` -> `#aabbcc`; a 6-digit color comes back as it was written."""
    digits = value.removeprefix("#")
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return f"#{digits}"


@dataclass(frozen=True)
class Palette:
    name: str
    description: str
    dark: bool
    primary: str  # vurgu: kullanıcı, başlıklar, seçili satır
    foreground: str
    background: str
    surface: str
    muted: str  # ikincil metin, düşünce
    border: str
    success: str
    warning: str
    error: str
    harness: str  # harness'ın kendi müdahaleleri (kehribar: ◆ işaretleri, katman olayları)
    agent: str  # modelin cevap başlığı
    # Düğme ve seçili satır dolgusu (masaüstü). Boşsa `primary`; metin rengi olması gerekmediği
    # için metin kontrastı aranmaz, yalnız üstündeki yazı okunur olmalı.
    fill: str = ""

    def __post_init__(self) -> None:
        for item in fields(self):
            if item.name in {"name", "description", "dark"}:
                continue
            value = getattr(self, item.name)
            if isinstance(value, str) and _is_hex(value):
                object.__setattr__(self, item.name, _expand_hex(value))

    @property
    def button_fill(self) -> str:
        return self.fill or self.primary

    def tinted(self, role: str, amount: float = 0.2) -> str:
        """A palette color (`success`, `error`...) laid faintly over the background: the wash
        behind added and removed lines."""
        return _mix(self.background, getattr(self, role), amount)

    @property
    def card(self) -> str:
        """Yüzeyin üstündeki kart: yüzey rengi metne doğru biraz açılır (koyu temada açılır)."""
        return _mix(self.surface, self.foreground, 0.06)


PALETTES: dict[str, Palette] = {
    p.name: p
    for p in (
        Palette(
            # Openhood varsayılanı (palet C, 2026-11-29): Okabe-Ito esinli. Renk körlüğü için
            # `colorblind` paletini kullanın (burada harness/error ve primary/agent benzetimde
            # yaklaşır); her metin rengi zemin ve yüzey üstünde ≥ 4.5:1 (WCAG).
            name="dark",
            description="varsayılan koyu tema (Openhood, Okabe-Ito tabanlı)",
            dark=True,
            primary="#56b4e9",
            foreground="#e8eaed",
            background="#101418",
            surface="#171c22",
            muted="#8b95a1",
            border="#27303a",
            success="#009e73",
            warning="#f0e442",
            error="#e8743b",
            harness="#f0a23b",
            agent="#b794f6",
        ),
        Palette(
            name="light",
            description="aydınlık ortam için (Openhood, Okabe-Ito tabanlı)",
            dark=False,
            primary="#005a8c",
            foreground="#171a1f",
            background="#fafaf7",
            surface="#f0f0eb",
            muted="#5c6670",
            border="#d8d8d0",
            success="#00785a",
            warning="#6b6600",
            error="#b34700",
            harness="#8f5f00",
            agent="#4b3fa6",
        ),
        Palette(
            name="high-contrast",
            description="siyah zemin, en yüksek okunurluk",
            dark=True,
            primary="#40c4ff",
            foreground="#ffffff",
            background="#000000",
            surface="#000000",
            muted="#d0d0d0",
            border="#ffffff",
            success="#00e676",
            warning="#ffd400",
            error="#ff5252",
            harness="#ff9f1a",
            agent="#b794ff",
        ),
        Palette(
            # Okabe-Ito: kırmızı-yeşil ayrımı yapamayanlar için seçilmiş renkler. harness =
            # turuncu #e69f00, warning = sarı #f0e442, success = #009e73, primary = #56b4e9
            # (hepsi sette). agent = açık nane #a5e9c1 (set dışı: #0072b2 koyu zeminde okunmaz,
            # #cc79a7 pembe; açık ton benzetimde primary ile ayrışır). error setteki #d55e00'dan
            # türetildi (#d9600a: koyu zeminde ≥ 4,5:1 için biraz açıldı). Turuncu/sarı/vermilyon
            # kırmızı-yeşil körlüğünde yaklaşır; en küçük fark ≈ 11,5 (CIEDE2000), testte belgeli.
            name="colorblind",
            description="kırmızı/yeşil yerine mavi/turuncu ayrımı (Okabe-Ito)",
            dark=True,
            primary="#56b4e9",
            foreground="#ebeff5",
            background="#0f1216",
            surface="#171b20",
            muted="#9199a5",
            border="#2a2e34",
            success="#009e73",
            warning="#f0e442",
            error="#d9600a",
            harness="#e69f00",
            agent="#a5e9c1",
        ),
        # Önceden yalnız canlı panelde tanımlı üç tema; artık her ön yüzde aynı.
        Palette(
            name="night",
            description="derin lacivert, camgöbeği vurgu",
            dark=True,
            primary="#5ad1ff",
            foreground="#dde6ff",
            background="#0a0f1e",
            surface="#111a2e",
            muted="#8693b8",
            border="#25314f",
            success="#4fd1a1",
            warning="#e9e35a",
            error="#ff6b6b",
            harness="#f0a23b",
            agent="#c39bf5",
        ),
        Palette(
            name="paper",
            description="sıcak, basılı sayfa gibi",
            dark=False,
            primary="#6e3516",
            foreground="#3a2e1f",
            background="#f3ead6",
            surface="#fbf6e9",
            muted="#6b5c45",
            border="#d8cba8",
            success="#2e7040",
            warning="#5f6a00",
            error="#c0141c",
            harness="#8a5c00",
            agent="#5b3f9a",
        ),
        Palette(
            name="phosphor",
            description="eski terminal ekranı",
            dark=True,
            primary="#39ff14",
            foreground="#b9ffb0",
            background="#040904",
            surface="#0a140a",
            muted="#5fa65a",
            border="#1d3a1d",
            success="#00d68f",
            warning="#e6ff3a",
            error="#ff5f56",
            harness="#ffb000",
            agent="#9d8cff",
        ),
        Palette(
            # Masaüstü uygulamasının mor teması (tasarım: koyu zemin, mor vurgu). `primary` metin
            # rengidir (açık mor, ≥ 4,5:1); düğme dolgusu `fill` ile ayrı verilir (üstündeki
            # yazı da ≥ 4,5:1).
            name="violet",
            description="koyu zemin, mor vurgu (masaüstü uygulaması)",
            dark=True,
            primary="#a78bfa",
            foreground="#f3f1fa",
            background="#171722",
            surface="#20202d",
            muted="#aaa8bc",
            border="#34344a",
            success="#35c779",
            warning="#f2dc5a",
            error="#f05b6e",
            harness="#f0a23b",
            agent="#7dd3fc",
            fill="#774cee",
        ),
    )
}
DEFAULT_THEME = "dark"
# Açık/koyu sistem tercihinde kullanılan iki palet (web sayfalarının varsayılanı).
LIGHT_THEME = "light"

# Kategori renkleri (inceleme raporunun zaman çizelgesi: model, okuma, arama, yazma, komut, ağ,
# plan): renk körlüğü denetiminden geçmiş sabit sıra; her şeridin yanında yazılı etiket var.
CATEGORY_COLORS: dict[bool, dict[str, str]] = {
    False: {
        "model": "#2a78d6",
        "read": "#eb6834",
        "search": "#1baf7a",
        "write": "#eda100",
        "exec": "#e87ba4",
        "network": "#008300",
        "plan": "#6250d6",
        "other": "#8a8984",
    },
    True: {
        "model": "#3987e5",
        "read": "#d95926",
        "search": "#199e70",
        "write": "#c98500",
        "exec": "#d55181",
        "network": "#008300",
        "plan": "#9085e9",
        "other": "#8a8984",
    },
}
_COLOR_FIELDS = [f.name for f in fields(Palette) if f.name not in {"name", "description", "dark"}]


# Turkish names saved by older versions or typed by users -> internal names.
THEME_ALIASES = {
    "koyu": "dark",
    "açık": "light",
    "acik": "light",
    "yüksek-kontrast": "high-contrast",
    "yuksek-kontrast": "high-contrast",
    "renk-körü": "colorblind",
    "renk-koru": "colorblind",
    "gece": "night",
    "kâğıt": "paper",
    "kagit": "paper",
    "fosfor": "phosphor",
    "özel": "custom",
    "ozel": "custom",
}


def theme_name(name: str | None) -> str | None:
    """Internal theme name for a saved or typed one (older Turkish names still work)."""
    key = (name or "").strip().lower()
    return THEME_ALIASES.get(key, key) or None


def load_custom(path: Path | None = None) -> Palette | None:
    """theme.toml varsa kişisel palet; yoksa ya da bozuksa None (hata sohbeti düşürmez)."""
    path = path or THEME_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    base = PALETTES.get(theme_name(str(data.get("base", ""))) or "", PALETTES[DEFAULT_THEME])
    raw_colors = data.get("colors")
    colors = cast(dict[str, object], raw_colors) if isinstance(raw_colors, dict) else {}
    changes = {k: str(v) for k, v in colors.items() if k in _COLOR_FIELDS and _is_hex(str(v))}
    return replace(base, name=CUSTOM, description=f"{path} · {base.name} üstüne", **changes)


def available(path: Path | None = None) -> dict[str, Palette]:
    custom = load_custom(path)
    return {**PALETTES, **({CUSTOM: custom} if custom else {})}


def palette_for(name: str | None, path: Path | None = None) -> Palette:
    return available(path).get(theme_name(name) or DEFAULT_THEME, PALETTES[DEFAULT_THEME])


def _mix(base: str, top: str, amount: float) -> str:
    """`top` laid over `base` at `amount` (0..1), as a hex color."""
    base, top = _expand_hex(base), _expand_hex(top)
    a = [int(base.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    b = [int(top.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b, strict=True))


def textarea_theme(palette: Palette) -> TextAreaTheme:
    """The message editor: chips (`[Görsel 1]`, pasted-text placeholders) as tinted tokens."""
    chip = Style(color=palette.primary, bgcolor=_mix(palette.background, palette.primary, 0.22))
    return TextAreaTheme(name=f"harness-{palette.name}", syntax_styles={"chip": chip})


def textual_theme(palette: Palette) -> TextualTheme:
    return TextualTheme(
        name=f"harness-{palette.name}",
        primary=palette.primary,
        secondary=palette.primary,
        accent=palette.primary,
        foreground=palette.foreground,
        background=palette.background,
        surface=palette.surface,
        panel=palette.surface,
        success=palette.success,
        warning=palette.warning,
        error=palette.error,
        variables={"text-muted": palette.muted, "border": palette.border},
        dark=palette.dark,
    )


def rich_theme(palette: Palette) -> RichTheme:
    """Sade akışın stil adları; ön yüz renk değil bu adları kullanır."""
    return RichTheme(
        {
            "h.user": f"bold {palette.primary}",
            "h.agent": f"bold {palette.agent}",
            # "dim" (SGR 2) bazı terminallerde hiç uygulanmıyor: soluk metin paletin rengiyle.
            "h.muted": palette.muted,
            "h.thought": f"italic {palette.muted}",
            "h.ok": palette.success,
            "h.ok.strong": f"bold {palette.success}",
            "h.warn": palette.warning,
            "h.warn.strong": f"bold {palette.warning}",
            "h.error": palette.error,
            "h.harness": palette.harness,
        }
    )


# ---------------------------------------------------------------------------- web sayfaları
# Canlı panel, inceleme raporu ve tarayıcı sohbeti renklerini buradan alır; sayfalarda sabit
# renk yoktur (tests/test_themes.py bekçisi). Değişken adları web tarafının sözlüğüdür.


def label(palette: Palette) -> str:
    return copy.label_of(copy.THEME_LABELS, palette.name)


def web_vars(palette: Palette) -> dict[str, str]:
    """Bir paletin web CSS değişkenleri (ad → renk); `surface2` yüzeyle metin arası ton."""
    return {
        "bg": palette.background,
        "surface": palette.surface,
        "surface2": _mix(palette.surface, palette.foreground, 0.07),
        "text": palette.foreground,
        "muted": palette.muted,
        "border": palette.border,
        "accent": palette.primary,
        "ok": palette.success,
        "warn": palette.warning,
        "err": palette.error,
        "harness": palette.harness,
        "agent": palette.agent,
        # one source for tool category colours: the report and the live panel share them
        **{f"cat-{name}": color for name, color in CATEGORY_COLORS[palette.dark].items()},
    }


def web_themes_json() -> str:
    """Canlı panelin tema listesi: {ad: {label, note, dark, ...renkler}}."""
    import json

    data = {
        name: {"label": label(p), "note": p.description, "dark": p.dark, **web_vars(p)}
        for name, p in PALETTES.items()
    }
    return json.dumps(data, ensure_ascii=False)


def _css_block(selector: str, variables: dict[str, str], dark: bool) -> str:
    body = " ".join(f"--{k.replace('surface2', 'surface-2')}: {v};" for k, v in variables.items())
    return f"{selector} {{ color-scheme: {'dark' if dark else 'light'}; {body} }}"


def web_css() -> str:
    """Varsayılan tema değişkenleri: sistem açıksa açık palet, koyuysa koyu palet."""
    light, dark = PALETTES[LIGHT_THEME], PALETTES[DEFAULT_THEME]
    return (
        _css_block(":root", web_vars(light), False)
        + " @media (prefers-color-scheme: dark) { "
        + _css_block(":root:not([data-theme='light'])", web_vars(dark), True)
        + " } "
        + _css_block(":root[data-theme='dark']", web_vars(dark), True)
    )


# The desktop wears one look, the brand's, in a dark and a light version
# (docs/tasarim/roller). The terminal keeps every palette above.
DESKTOP_PALETTES: dict[str, Palette] = {
    "dark": replace(
        PALETTES["dark"],
        primary="#62b6e8",
        foreground="#eae8e0",
        background="#0f100e",
        surface="#161512",
        muted="#98968b",
        border="#33342e",
        success="#2aa67f",
        warning="#e3cf4a",
        error="#ec6a4c",
    ),
    "light": replace(PALETTES["light"], surface="#f3f2ec"),
}


def desktop_theme(name: str | None) -> str:
    """The desktop version for a saved name: an older theme maps to dark or light by its ground."""
    if name in DESKTOP_PALETTES:
        return name
    old = PALETTES.get(name or "")
    return "light" if old is not None and not old.dark else "dark"


def desktop_css(palette: Palette) -> str:
    """The desktop window's palette as CSS variables: one theme (the one the user picked), no
    media query. The window's own style files hold no colour, only these names."""
    variables = {
        **web_vars(palette),
        "card": palette.card,
        "fill": palette.button_fill,
        "add-bg": palette.tinted("success"),
        "del-bg": palette.tinted("error"),
    }
    body = " ".join(f"--{k.replace('surface2', 'surface-2')}: {v};" for k, v in variables.items())
    return f":root {{ color-scheme: {'dark' if palette.dark else 'light'}; {body} }}"


def report_vars(palette: Palette) -> dict[str, str]:
    """İnceleme raporunun değişkenleri: arayüz rolleri + kategori renkleri."""
    ink2 = _mix(palette.foreground, palette.muted, 0.5)
    return {
        "bg": palette.background,
        "surface": palette.surface,
        "line": palette.border,
        "ink": palette.foreground,
        "ink-2": ink2,
        "muted": palette.muted,
        "fresh": palette.primary,
        "critical": palette.error,
        "think": _mix(palette.background, CATEGORY_COLORS[palette.dark]["model"], 0.22),
        "wait": _mix(palette.background, palette.muted, 0.45),
        "carried": _mix(palette.background, palette.border, 0.8),
        **CATEGORY_COLORS[palette.dark],
    }


def report_css() -> str:
    light, dark = PALETTES[LIGHT_THEME], PALETTES[DEFAULT_THEME]

    def block(selector: str, palette: Palette) -> str:
        body = " ".join(f"--{k}: {v};" for k, v in report_vars(palette).items())
        scheme = "dark" if palette.dark else "light"
        return f"{selector} {{ color-scheme: {scheme}; {body} }}"

    return (
        block(":root", light)
        + " @media (prefers-color-scheme: dark) { "
        + block(":root:not([data-theme='light'])", dark)
        + " } "
        + block(":root[data-theme='dark']", dark)
    )
