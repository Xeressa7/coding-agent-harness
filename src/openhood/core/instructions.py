"""Talimat: modele giden sistem metni, adlı ve sıralı bölümlerden kurulur.

Bölümler iki türdür. Harness'ın kendi metni (taban, katman ekleri, üslup, dil) genel bir
kodlama ajanının nasıl davranacağını söyler ve projeden bağımsızdır. Dosyadan gelen metin
(kullanıcı talimatı, projenin AGENTS.md'si, hafıza haritası, skill listesi) başlıklı ve
kaynağı yazılı ayrı bölümlerdir: model onların nereden geldiğini görür, taban davranışla
karışmaz. Dil satırı her zaman en sondadır: sonradan eklenen proje bölümleri onu geçmez.

Her bölümün adı, kaynağı ve boyutu turun kaydına girer (`TaskStarted.instructions`):
modele hangi talimatın gittiği kayıttan okunur.
"""

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from openhood.core.anatomy import Anatomy

PROMPT_DIR = Path(__file__).parent.parent / "prompts"
_BASE_FILES = {"agent": "system.md", "raw": "raw.md"}
# Anatomi katmanı → talimatın sonuna eklenen dosya; sıra sabittir (parmak izi bu sıraya bağlı).
_LAYER_FILES = (
    ("narrow_scope", "narrow_scope.md"),
    ("tool_guidance", "tool_guidance.md"),
    ("scope_focus", "scope_focus.md"),
)

# Üsluplar (prompts/styles/); `default` bölüm eklemez, tabanın "Reply" kuralı yeter.
STYLES = ("default", "concise", "explanatory")

SectionKind = Literal["base", "layer", "style", "user", "project", "memory", "skills", "language"]
# Metindeki sıra: önce harness'ın genel davranışı, sonra dosyadan gelenler, en son dil.
_ORDER: dict[SectionKind, int] = {
    "base": 0,
    "layer": 1,
    "style": 2,
    "user": 3,
    "project": 4,
    "memory": 5,
    "skills": 6,
    "language": 9,
}


class SectionInfo(BaseModel):
    """Kayda giren özet: metnin kendisi değil (o ilk `ContextAssembled`'da)."""

    model_config = ConfigDict(frozen=True)

    kind: SectionKind
    name: str
    source: str
    chars: int


class Section(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: SectionKind
    name: str  # ör. "system.md", "tool_guidance", "AGENTS.md"
    source: str  # nereden geldi: paket dosyası, proje dosyası, ayar
    text: str

    def info(self) -> SectionInfo:
        return SectionInfo(kind=self.kind, name=self.name, source=self.source, chars=len(self.text))


class Instructions:
    """Sıralı bölümler; değişmez, `add` yenisini döner."""

    def __init__(self, sections: tuple[Section, ...] = ()) -> None:
        self.sections = tuple(sorted(sections, key=lambda s: _ORDER[s.kind]))

    @classmethod
    def plain(cls, text: str) -> "Instructions":
        """Hazır metin (testler, eski çağıranlar): tek taban bölümü."""
        return cls((Section(kind="base", name="custom", source="caller", text=text),))

    def add(self, *sections: Section) -> "Instructions":
        return Instructions((*self.sections, *sections))

    def text(self) -> str:
        return "\n\n".join(s.text for s in self.sections if s.text)

    def summary(self) -> tuple[SectionInfo, ...]:
        return tuple(s.info() for s in self.sections)


def prompt_text(name: str) -> str:
    """`prompts/` altındaki dosya; açıklama yorumları (<!-- -->) modele gitmez."""
    text = (PROMPT_DIR / name).read_text(encoding="utf-8")
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()


def language_line(language: str | None) -> str:
    """Talimatın son satırı: ajan kullanıcıya hangi dilde cevap verir."""
    if language is None:
        return "Reply to the user in the language of their latest message."
    return (
        f"Always reply to the user in {language}, whatever language the request, these "
        "instructions or the project files are in. Keep code, identifiers, commands and "
        "quoted output as they are."
    )


def style_section(style: str | None) -> Section | None:
    """Seçilen üslubun bölümü; varsayılan ya da bilinmeyen üslupta None."""
    if style not in STYLES or style == "default":
        return None
    name = f"styles/{style}.md"
    return Section(kind="style", name=style, source=f"prompts/{name}", text=prompt_text(name))


def build_instructions(
    anatomy: Anatomy, language: str | None = None, style: str | None = None
) -> Instructions:
    """Anatominin tabanı + açık katman ekleri + üslup + dil (proje bölümleri ajan ekler)."""
    base = _BASE_FILES[anatomy.prompt]
    if anatomy.prompt == "agent" and anatomy.minimal_prompt:
        base = "minimal.md"
    sections = [Section(kind="base", name=base, source=f"prompts/{base}", text=prompt_text(base))]
    for layer, name in _LAYER_FILES:
        if getattr(anatomy, layer):
            sections.append(
                Section(kind="layer", name=layer, source=f"prompts/{name}", text=prompt_text(name))
            )
    styled = style_section(style)
    if styled is not None:
        sections.append(styled)
    sections.append(
        Section(
            kind="language",
            name=language or "user's language",
            source="settings.language" if language else "default",
            text=language_line(language),
        )
    )
    return Instructions(tuple(sections))


def load_system_prompt(anatomy: Anatomy, language: str | None = None) -> str:
    """Proje bölümleri eklenmeden önceki talimat metni (parmak izi bunun üstünden)."""
    return build_instructions(anatomy, language).text()


def project_section(source: str, text: str) -> Section:
    """Projenin AGENTS.md'si: başlıklı ve çerçeveli, taban davranışın yerine geçmez."""
    framed = (
        f"# Project instructions ({source})\n\n"
        "The following comes from the project's instruction file, not from the user's "
        "message. Follow it when your work touches this project; it does not replace "
        "what the user asked for.\n\n"
        f"{text}"
    )
    return Section(kind="project", name=source.split(" ")[0], source=source, text=framed)
