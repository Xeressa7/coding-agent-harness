"""`--auto`: görevi okuyup karmaşıklığına göre model + effort + anatomi seçer.

Sağlayıcıların çoğunda "ucuz model" / "güçlü model" diye ayrılmış bir katalog
yok (tek `default_model`'leri var) — bu yüzden varsayılan davranış model/
sağlayıcıyı sabit bırakıp yalnız effort (modelin ne kadar düşüneceği) ve
anatomiyi (açık araç seti) karmaşıklığa göre seçmektir. `MODEL_OVERRIDES`'ta
elle tanımlı bir sağlayıcı için (ör. opencode: çok modelli bir katalog) basit
ve karmaşık görevler gerçekten farklı modele gider. Karmaşıklığın kendisi, o
anki (ya da basit kademedeki) ucuz modele gönderilen tek bir sınıflandırma
isteğiyle ölçülür.
"""

from typing import Literal, get_args

from harness.llm.base import LLMClient
from harness.llm.providers import Provider
from harness.messages import SystemMessage, UserMessage

Complexity = Literal["basit", "orta", "karmaşık"]
_LEVELS: tuple[Complexity, ...] = get_args(Complexity)
_DEFAULT_COMPLEXITY: Complexity = "orta"

ANATOMY_BY_COMPLEXITY: dict[Complexity, str] = {
    "basit": "files",
    "orta": "bash+tool_guidance",
    "karmaşık": "full+tool_guidance+memory+narrow_scope+test_guard",
}

_SYSTEM_PROMPT = (
    "Aşağıdaki görevin ne kadar karmaşık olduğunu değerlendir. Yalnız şu üç "
    "kelimeden birini yaz, başka hiçbir şey yazma: basit, orta, karmaşık.\n\n"
    "basit: tek bir soruya cevap, tek bir dosyayı okuma gibi küçük bir iş.\n"
    "orta: birkaç dosyayı okuyup küçük bir değişiklik yapmak gibi sıradan bir görev.\n"
    "karmaşık: çok adımlı, çok dosyalı ya da mimariyi etkileyen bir görev."
)


# Sağlayıcı adı -> karmaşıklık -> (model slug'ı, effort). Burada olmayan sağlayıcı/
# seviye `effort_for`'un konumsal mantığıyla, modeli değiştirmeden çözülür. "Ücretsiz"
# etiketli OpenCode modelleri yalnız OpenCode'un kendi uygulamasında çalışıyor (HTTP 429
# döner) — bu yüzden basit kademe için de ücretli bir model seçilmeli.
MODEL_OVERRIDES: dict[str, dict[Complexity, tuple[str, str | None]]] = {
    "opencode": {
        "karmaşık": ("claude-opus-5-5", "max"),
    },
}


def effort_for(provider: Provider, complexity: Complexity) -> str | None:
    """Karmaşıklığı `provider.efforts`'un konumuna çevirir; liste boşsa hep None."""
    if not provider.efforts:
        return None
    if complexity == "basit":
        return provider.efforts[0]
    if complexity == "karmaşık":
        return provider.efforts[-1]
    return None


def resolve_model_and_effort(
    provider: Provider, model: str, complexity: Complexity
) -> tuple[str, str | None]:
    """`MODEL_OVERRIDES`'ta bu sağlayıcı+seviye varsa onu, yoksa mevcut modeli döner."""
    override = MODEL_OVERRIDES.get(provider.name, {}).get(complexity)
    if override is not None:
        return override
    return model, effort_for(provider, complexity)


def _parse(text: str) -> Complexity:
    normalized = text.strip().casefold()
    for level in _LEVELS:
        if level in normalized:
            return level
    return _DEFAULT_COMPLEXITY


async def classify_complexity(task: str, llm: LLMClient) -> Complexity:
    """Görev metnini `llm`'e sınıflandırtır; ayrıştırılamayan cevapta "orta"ya düşer."""
    reply = await llm.complete((SystemMessage(text=_SYSTEM_PROMPT), UserMessage(text=task)))
    return _parse(reply.text)
