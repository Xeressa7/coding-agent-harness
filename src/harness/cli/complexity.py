"""`--auto`: görevi okuyup karmaşıklığına göre effort + anatomi seçer.

Bu projede sağlayıcıların "ucuz model" / "güçlü model" diye ayrılmış bir
kataloğu yok (her sağlayıcının tek `default_model`'i var) — bu yüzden model/
sağlayıcı değişmez, yalnız effort (modelin ne kadar düşüneceği) ve anatomi
(açık araç seti) karmaşıklığa göre seçilir. Karmaşıklık, aynı sağlayıcının aynı
modeline en düşük effort'la gönderilen tek bir sınıflandırma isteğiyle ölçülür.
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


def effort_for(provider: Provider, complexity: Complexity) -> str | None:
    """Karmaşıklığı `provider.efforts`'un konumuna çevirir; liste boşsa hep None."""
    if not provider.efforts:
        return None
    if complexity == "basit":
        return provider.efforts[0]
    if complexity == "karmaşık":
        return provider.efforts[-1]
    return None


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
