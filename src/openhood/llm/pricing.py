"""Fiyat tablosu: model başına USD / 1M token; bilinmeyen model → None ("—" gösterilir).

Kaynak: models.dev `api.json` (sağlayıcı bölümlerinin `cost` alanı), 2026-12-06 alındı.
Fiyat (sağlayıcı, model) çiftine bağlıdır: aynı model OpenCode Zen'de, Go'da ve doğrudan
sağlayıcıda farklı fiyatlıdır. Tabloda olmayan çift (ChatGPT planı, OpenRouter, yerel
modeller, listelenmemiş model) için maliyet uydurulmaz.

Sınırlar: önbelleğe yazma token'ı ayrı sayılmaz (`TokenUsage` taşımaz), normal girdi
fiyatıyla hesaplanır; Go aboneliğinde gösterilen, kullandıkça öde karşılığıdır.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from openhood.messages import TokenUsage


@dataclass(frozen=True)
class Price:
    """USD / 1M token."""

    input: float
    cached: float  # önbellekten okunan girdi
    output: float


@dataclass(frozen=True)
class Tiered:
    """Girdi `above` token'ı aşan çağrı `long` fiyatından hesaplanır."""

    base: Price
    above: int
    long: Price


Entry = Price | Tiered

PRICES: dict[tuple[str, str], Entry] = {
    ("anthropic", "claude-opus-5-5"): Price(4, 0.2, 20),
    ("anthropic", "claude-opus-5"): Price(5, 0.5, 25),
    ("anthropic", "claude-sonnet-5-5"): Price(2, 0.1, 10),
    ("anthropic", "claude-sonnet-5"): Price(2, 0.2, 10),
    ("anthropic", "claude-haiku-5-5"): Tiered(
        Price(0.1, 0.01, 0.5), 100_000, Price(0.5, 0.05, 2.5)
    ),
    ("anthropic", "claude-fable-5-2"): Price(8, 0.2, 40),
    ("anthropic", "claude-fable-5-1"): Price(10, 0.25, 50),
    ("opencode", "claude-opus-5-5"): Price(4, 0.2, 20),
    ("opencode", "claude-sonnet-5-5"): Price(2, 0.1, 10),
    ("opencode", "gpt-5.5"): Tiered(Price(5, 0.5, 30), 272_000, Price(10, 1, 45)),
    ("opencode", "glm-5.3"): Price(0.56, 0.104, 1.76),
    ("opencode", "deepseek-v4.1-flash"): Price(0.12, 0.0024, 0.48),
    ("opencode-go", "glm-5.3"): Price(1.4, 0.26, 4.4),
    ("opencode-go", "deepseek-v4.1-flash"): Price(0.15, 0.003, 0.6),
    ("opencode-go", "deepseek-v4-pro"): Price(0.66, 0.022, 1.98),
    ("opencode-go", "kimi-k3.1-pro"): Price(2, 0.2, 10),
    ("opencode-go", "kimi-k3"): Price(3, 0.3, 15),
    ("opencode-go", "qwen3.8-max"): Price(2, 0.25, 6),
    ("opencode-go", "qwen4-max"): Price(1.5, 0.075, 4.5),
    ("opencode-go", "minimax-m4"): Price(0.8, 0.05, 3.1),
    ("opencode-go", "minimax-m3"): Price(0.3, 0.06, 1.2),
    ("opencode-go", "glm-5.3-flash"): Price(0.15, 0.03, 0.5),
    ("opencode-go", "qwen3.8-flash"): Price(0.15, 0.016, 0.47),
    ("openai", "gpt-5.5"): Tiered(Price(5, 0.5, 30), 272_000, Price(10, 1, 45)),
    ("openai", "gpt-6.3-astra"): Price(8, 0.4, 40),
    ("openai", "gpt-6-astra"): Price(10, 1, 50),
    ("openai", "gpt-6.2-sol"): Price(2, 0.1, 10),
    ("openai", "gpt-6-sol"): Price(2, 0.2, 10),
    ("openai", "gpt-6.1-terra"): Price(1, 0.05, 5),
    ("openai", "gpt-6-luna"): Tiered(Price(0.1, 0.01, 0.5), 272_000, Price(0.2, 0.02, 0.75)),
    ("deepseek", "deepseek-flash"): Price(0.15, 0.003, 0.6),
    ("deepseek", "deepseek-v4-flash"): Price(0.15, 0.003, 0.6),
    ("deepseek", "deepseek-v4-pro"): Price(0.66, 0.022, 1.98),
}


def price_provider(provider: str | None) -> str | None:
    """Table key of a provider: the ChatGPT plan serves the OpenAI models, priced as `openai`.

    Only for comparing and estimating; the plan itself is not billed per token."""
    return "openai" if provider == "chatgpt" else provider


def price_of(provider: str | None, model: str | None) -> Price | None:
    """Tablodaki taban fiyat; çift tabloda yoksa None."""
    entry = PRICES.get((provider or "", (model or "").lower()))
    return entry.base if isinstance(entry, Tiered) else entry


def price_at(provider: str | None, model: str | None, input_tokens: int | None) -> Price | None:
    """Price of a call that carries `input_tokens` of input: the long-context tier above the
    model's boundary; the base price when the size is unknown."""
    entry = PRICES.get((provider or "", (model or "").lower()))
    if isinstance(entry, Tiered):
        return entry.long if input_tokens is not None and input_tokens > entry.above else entry.base
    return entry


def cost_usd(provider: str | None, model: str | None, usage: TokenUsage | None) -> float | None:
    """Bir model çağrısının maliyeti; fiyat ya da girdi/çıktı sayımı bilinmiyorsa None.

    Önbellekten okunan girdi ayrı fiyatlanır; `cached_tokens` girdinin alt kümesidir.
    """
    entry = PRICES.get((provider or "", (model or "").lower()))
    if entry is None or usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    if isinstance(entry, Tiered):
        price = entry.long if usage.input_tokens > entry.above else entry.base
    else:
        price = entry
    cached = min(usage.cached_tokens or 0, usage.input_tokens)
    fresh = usage.input_tokens - cached
    return (fresh * price.input + cached * price.cached + usage.output_tokens * price.output) / 1e6


def total_cost(costs: Iterable[float | None]) -> float | None:
    """Oturum toplamı: bilinen adımların toplamı; hiçbiri bilinmiyorsa None."""
    known = [c for c in costs if c is not None]
    return sum(known) if known else None


def format_cost(value: float | None) -> str:
    """Ekranda maliyet: bilinmiyorsa "—", küçük tutarlarda 4 hane."""
    if value is None:
        return "—"
    return f"${value:.4f}" if value < 1 else f"${value:.2f}"
