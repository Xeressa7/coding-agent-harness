"""Adım başına model yönlendirmesi (routing) — opsiyonel, varsayılan kapalı.

Bu bir `Anatomy` katmanı DEĞİL: `Anatomy` (core/anatomy.py) modelin GÖRDÜĞÜ araç
setini seçer ("hangi aletler kutuda"); router HANGİ MODELİN cevapladığını seçer
("kutuyu kim taşıyor"). Bu yüzden `Agent`'ın `provider`/`model_label`/`effort`
gibi kardeş bir parametresidir, yeni bir `Anatomy` alanı değildir.

Tek yönlü geçiş, cascade değil: hiçbir sağlayıcıda elle önbellek işareti yok —
önbellek isabeti aynı model + aynı mesaj öneki ister. Model her adımda değişirse
önbellek her seferinde sıfırlanır; bu da tam token tasarrufu hedefiyle çelişir.
Bu yüzden ilk politika (`escalate_after_first_edit`) faz başına EN FAZLA BİR KEZ
yükselir, bir daha düşmez — restoran mutfağındaki sıcak tezgah gibi: her adımda
aşçı (model) değiştirmek tezgahı sürekli soğutur, gerekçeli tek bir el değişimi
yalnız bir kez soğutur.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from openhood.core.metrics import EDIT_TOOLS
from openhood.llm.pricing import cheapest_model
from openhood.llm.providers import Provider
from openhood.messages import AssistantMessage, Message, ToolResult

Phase = Literal["keşif", "düzenleme"]


def has_edited(history: Sequence[Message]) -> bool:
    """`history`'de başarılı (hatasız) bir dosya düzenlemesi var mı.

    Olay akışına değil, mesaj geçmişine bakar: `ToolFinished` 5 ayrı yerde
    üretiliyor (paralel çağrı, izin onayı, hata yolu...) — oraları tek tek
    kancalamak yerine, her adımda `self.history`'den taze hesaplanır. `EDIT_TOOLS`
    bash'i saymaz (core/metrics.py'deki sınırla aynı, belgelenmiş bir sınır).
    """
    edit_call_ids = {
        call.id
        for message in history
        if isinstance(message, AssistantMessage)
        for call in message.tool_calls
        if call.name in EDIT_TOOLS
    }
    return any(
        isinstance(message, ToolResult)
        and not message.is_error
        and message.tool_call_id in edit_call_ids
        for message in history
    )


@dataclass(frozen=True)
class ModelChoice:
    """Router'ın bir adım için istediği model; `Agent` zaten o modeldeyse hiçbir şey
    yeniden kurulmaz (gereksiz `llm_factory` çağrısı yok)."""

    provider: str
    model: str
    effort: str | None = None


# (adım, faz, bağlamdaki en son girdi token'ı, sağlayıcı) -> istenen model ya da None
# ("bu fazda görüşüm yok, olduğu gibi kalsın"). `provider`, routing'in içinde kaldığı
# katalog — bugün yalnız `opencode`/`opencode-go` birden fazla fiyatlanmış model taşıyor.
RoutingPolicy = Callable[[int, Phase, int, Provider], ModelChoice | None]


def escalate_after_first_edit(provider: Provider) -> RoutingPolicy:
    """Keşif fazında (ilk başarılı düzenlemeye kadar) en ucuz fiyatlı modele düşer;
    düzenleme fazına geçince sağlayıcının kendi varsayılan modeline yükselir ve BİR
    DAHA DÜŞMEZ. `llm/pricing.py`'nin `PRICES` tablosunu kullanır — yeni bir maliyet
    kataloğu icat etmez, canlı bir API çağrısı gerektirmez (senkron karar).

    Sağlayıcı `llm/pricing.py`'nin `PRICES` tablosunda hiç geçmiyorsa (`chatgpt`,
    `openrouter`, yerel modeller — `Provider.default_model` TEK olsa da fiyat
    tablosu `--model` ile geçilebilecek her stringi değil, yalnız bilineni listeler)
    hep `None` döner: o sağlayıcılarda routing'in seçecek bir şeyi yok.
    """
    cheap = cheapest_model(provider.name, exclude=provider.default_model)

    def policy(
        step: int, phase: Phase, context_tokens: int, current: Provider
    ) -> ModelChoice | None:
        if cheap is None:
            return None
        if phase == "keşif":
            return ModelChoice(provider.name, cheap)
        return ModelChoice(provider.name, provider.default_model)

    return policy
