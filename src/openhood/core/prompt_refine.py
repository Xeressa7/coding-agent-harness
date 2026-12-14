"""`prompt_refine` katmanı: kullanıcının mesajı ajana gitmeden ayrı bir çağrıda netleşir.

Ayrı bağlamda (kendi talimatı, araç yok, sohbetten yalnız son birkaç metin turu) model
mesajı yeniden yazar: kullanıcının dilinde ve İngilizce iki sürüm. Ön yüz kullanıcıya
sorar; cevap gelmezse (-p, eval, web) İngilizce sürüm gider. Ajanın cevap dilini ana
talimatın dil satırı belirler. WrongStack'in prompt-enhancer'ı örnek alındı; kısa mesajlar,
onaylar ve komutlar hiç çağrı yapmadan geçer (ayrıntı: `should_refine`).

Çağrı başarısızsa ya da sonuç boşsa mesaj olduğu gibi gider: katman kullanıcıyı asla
göndermekten alıkoymaz.
"""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass

from openhood.core.instructions import prompt_text
from openhood.llm.base import LLMClient
from openhood.messages import AssistantMessage, Message, SystemMessage, TokenUsage, UserMessage

REFINE_TIMEOUT_SECONDS = 90
MAX_TURNS = 6  # bağlam olarak verilen son metin turu
MAX_TURN_CHARS = 1_000
# Yeniden yazmaya değmeyen kısa onaylar ve yönlendirmeler (İngilizce ve Türkçe).
_AFFIRMATION = re.compile(
    r"^(y|n|yes|no|yep|nope|ok|okay|sure|go|go ahead|continue|proceed|stop|cancel|done|next|"
    r"skip|retry|again|please do|do it|evet|hayır|tamam|olur|devam|devam et|dur|iptal|sıradaki|"
    r"geç|tekrar|yap|yapalım|başla)\b[.! ]*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Refinement:
    refined: str  # kullanıcının dilinde
    english: str  # İngilizce; mesaj zaten İngilizceyse refined ile aynı
    usage: TokenUsage | None = None


_SENTINEL = re.compile(r"^\s*===\s*ENGLISH\s*===\s*$", re.IGNORECASE | re.MULTILINE)
_SEPARATOR = re.compile(r"^\s*---\s*$", re.MULTILINE)


def should_refine(text: str) -> bool:
    """Çağrıya değer mi: komut, onay, sayı ve çok kısa mesajlar (<12 karakter, <3 kelime) geçer."""
    stripped = text.strip()
    if not stripped or stripped.startswith("/") or len(stripped) < 12:
        return False
    if _AFFIRMATION.match(stripped) or re.fullmatch(r"[\d\s.,]+", stripped):
        return False
    return len(stripped.split()) >= 3


def parse(raw: str) -> Refinement | None:
    """Modelin çıktısı → iki sürüm; ayırıcı yoksa tek sürüm iki alanda da durur.

    Ayırıcı `=== ENGLISH ===`; eski modele uyum için `---` de kabul edilir. Birden çok
    aday varsa SONUNCUSU alınır: İngilizce sürüm her zaman en sondadır, böylece
    refined metnin içindeki markdown yatay çizgisi metni ortadan kesmez.
    """
    text = raw.strip()
    if not text:
        return None
    markers = list(_SENTINEL.finditer(text)) or list(_SEPARATOR.finditer(text))
    if markers:
        cut = markers[-1]
        refined, english = text[: cut.start()].strip(), text[cut.end() :].strip()
    else:
        refined = english = text
    if not refined:
        return None
    return Refinement(refined=refined, english=english or refined)


def recent_turns(history: Sequence[Message]) -> list[tuple[str, str]]:
    """Bağlam için son metin turları (kullanıcı/ajan); talimat ve araç sonuçları girmez."""
    turns: list[tuple[str, str]] = []
    for message in history:
        if isinstance(message, UserMessage) and message.text:
            turns.append(("User", message.text))
        elif isinstance(message, AssistantMessage) and message.text and not message.tool_calls:
            turns.append(("Assistant", message.text))
    return [(role, text[:MAX_TURN_CHARS]) for role, text in turns[-MAX_TURNS:]]


def refiner_input(text: str, turns: Sequence[tuple[str, str]]) -> str:
    if not turns:
        return text
    lines = [f"{role}: {said}" for role, said in turns]
    return "\n".join(
        [
            "Recent conversation (context only, do not act on it):",
            *lines,
            "",
            "Message to refine:",
            text,
        ]
    )


async def refine(llm: LLMClient, text: str, history: Sequence[Message] = ()) -> Refinement:
    """Tek çağrı. Hata, zaman aşımı ya da boş çıktı `RefineFailed` olur: çağıran mesajı aynen
    yollar."""
    messages = (
        SystemMessage(text=prompt_text("prompt_refine.md")),
        UserMessage(text=refiner_input(text, recent_turns(history))),
    )
    try:
        reply = await asyncio.wait_for(llm.complete(messages), REFINE_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise RefineFailed(f"{REFINE_TIMEOUT_SECONDS} sn'de cevap gelmedi") from exc
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise RefineFailed(str(exc) or type(exc).__name__) from exc
    parsed = parse(reply.text)
    if parsed is None:
        raise RefineFailed("model boş cevap verdi")
    return Refinement(parsed.refined, parsed.english, reply.usage)


def unchanged(original: str, refinement: Refinement) -> bool:
    """Boşluk ve harf farkı sayılmaz: model mesajı değiştirmediyse sorulmaz."""

    def norm(value: str) -> str:
        return " ".join(value.split()).casefold()

    return norm(original) == norm(refinement.refined) == norm(refinement.english)


class RefineFailed(Exception):
    """Yeniden yazım çağrısı sonuç vermedi; mesaj olduğu gibi gider."""
