"""`--auto`: görevi okuyup karmaşıklığına göre effort + anatomi seçer.

Sağlayıcıların çoğunda "ucuz model" / "güçlü model" diye ayrılmış bir katalog
yok (tek `default_model`'leri var) — bu yüzden model/sağlayıcı sabit bırakılır,
yalnız effort (modelin ne kadar düşüneceği) ve anatomi (açık araç seti)
karmaşıklığa göre seçilir. Karmaşıklığın kendisi, aynı modelin en düşük
effort'uyla gönderilen tek bir sınıflandırma isteğiyle ölçülür.
"""

from typing import Literal, get_args

from openhood.llm.base import LLMClient
from openhood.llm.providers import Provider
from openhood.messages import SystemMessage, UserMessage

Complexity = Literal["basit", "orta", "karmaşık"]
_LEVELS: tuple[Complexity, ...] = get_args(Complexity)
_DEFAULT_COMPLEXITY: Complexity = "orta"

ANATOMY_BY_COMPLEXITY: dict[Complexity, str] = {
    "basit": "files",
    "orta": "bash+tool_guidance",
    "karmaşık": "full+tool_guidance+memory+narrow_scope+test_guard",
}

# Sent to the model, so English; `_parse` also accepts the Turkish names.
_SYSTEM_PROMPT = (
    "Rate how complex the task below is. Reply with exactly one of these three words and "
    "nothing else: simple, medium, complex.\n\n"
    "simple: a small job, such as answering one question or reading one file.\n"
    "medium: an ordinary task, such as reading a few files and making a small change.\n"
    "complex: a task with many steps or many files, or one that affects the architecture."
)
_ENGLISH: dict[str, Complexity] = {"simple": "basit", "medium": "orta", "complex": "karmaşık"}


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
    for word, level in _ENGLISH.items():
        if word in normalized:
            return level
    for level in _LEVELS:
        if level in normalized:
            return level
    return _DEFAULT_COMPLEXITY


async def classify_complexity(task: str, llm: LLMClient) -> Complexity:
    """Görev metnini `llm`'e sınıflandırtır; ayrıştırılamayan cevapta "orta"ya düşer."""
    reply = await llm.complete((SystemMessage(text=_SYSTEM_PROMPT), UserMessage(text=task)))
    return _parse(reply.text)
