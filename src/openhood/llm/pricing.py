"""Fiyat tablosu: model başına USD / 1M token; bilinmeyen model → None ("—" gösterilir).

Kaynak: models.dev `api.json` (sağlayıcı bölümlerinin `cost` alanı), 2026-12-06 alındı.
Fiyat (sağlayıcı, model) çiftine bağlıdır: aynı model OpenCode Zen'de, Go'da ve doğrudan
sağlayıcıda farklı fiyatlıdır. Tabloda olmayan çift (ChatGPT planı, OpenRouter, yerel
modeller, listelenmemiş model) için maliyet uydurulmaz.

Sınırlar: önbelleğe yazma token'ı ayrı sayılmaz (`TokenUsage` taşımaz), normal girdi
fiyatıyla hesaplanır; Go aboneliğinde gösterilen, kullandıkça öde karşılığıdır.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from openhood.llm import live_plans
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
    ("opencode-go", "minimax-m3.1-flash"): Price(0.15, 0.015, 0.6),
    ("opencode-go", "qwen3.7-plus"): Price(0.4, 0.04, 1.6),
    ("opencode-go", "gemini-4-argon"): Price(4, 0.2, 20),
    ("opencode-go", "mimo-v2.6-flash"): Price(0.14, 0.0028, 0.28),
    ("opencode-go", "muse-spark-1.2-contributor"): Price(0.1, 0.002, 0.2),
    ("opencode-go", "claude-haiku-5-5"): Price(0.1, 0.01, 0.5),
    ("opencode-go", "gpt-5.6-luna"): Price(0.2, 0.02, 1.2),
    ("opencode-go", "grok-4.7"): Price(2, 0.5, 6),
    ("opencode-go", "hy4-flash"): Price(0.07, 0.003, 0.281),
    ("opencode-go", "muse-spark-1.3-contributor"): Price(0.1, 0.002, 0.2),
    ("opencode-go", "longcat-2.5"): Price(0.3, 0.006, 1.2),
    ("opencode-go", "glm-5.4"): Price(1.4, 0.26, 4.4),
    ("opencode-go", "step-5"): Price(1, 0.1, 2.7),
    ("opencode-go", "mimo-v2.6-pro"): Price(0.435, 0.003625, 0.87),
    ("opencode-go", "gpt-6-luna"): Price(0.1, 0.01, 0.5),
    ("opencode-go", "hy4"): Price(0.834, 0.042, 2.501),
}

# (release_date, status) per priced pair; status None means active. Source: models.dev
# `api.json` (`release_date`, `status`), local cache read 2026-12-15. models.dev lists no dated
# alias (e.g. deepseek-v4.1-flash-1214): a provider's own model list decides which id is served.
META: dict[tuple[str, str], tuple[str, str | None]] = {
    ("anthropic", "claude-opus-5-5"): ("2026-09-22", None),
    ("anthropic", "claude-opus-5"): ("2026-07-24", None),
    ("anthropic", "claude-sonnet-5-5"): ("2026-09-28", None),
    ("anthropic", "claude-sonnet-5"): ("2026-06-29", None),
    ("anthropic", "claude-haiku-5-5"): ("2026-10-07", None),
    ("anthropic", "claude-fable-5-2"): ("2026-11-09", None),
    ("anthropic", "claude-fable-5-1"): ("2026-09-01", None),
    ("opencode", "claude-opus-5-5"): ("2026-09-22", None),
    ("opencode", "claude-sonnet-5-5"): ("2026-09-28", None),
    ("opencode", "gpt-5.5"): ("2026-04-23", None),
    ("opencode", "glm-5.3"): ("2026-08-14", None),
    ("opencode", "deepseek-v4.1-flash"): ("2026-12-14", None),
    ("opencode-go", "glm-5.3"): ("2026-08-14", None),
    ("opencode-go", "deepseek-v4.1-flash"): ("2026-12-14", None),
    ("opencode-go", "deepseek-v4-pro"): ("2026-04-24", None),
    ("opencode-go", "kimi-k3.1-pro"): ("2026-10-23", None),
    ("opencode-go", "kimi-k3"): ("2026-07-16", None),
    ("opencode-go", "qwen3.8-max"): ("2026-08-03", None),
    ("opencode-go", "qwen4-max"): ("2026-11-16", None),
    ("opencode-go", "minimax-m4"): ("2026-12-03", None),
    ("opencode-go", "minimax-m3"): ("2026-06-01", None),
    ("opencode-go", "glm-5.3-flash"): ("2026-08-26", None),
    ("opencode-go", "qwen3.8-flash"): ("2026-08-26", None),
    ("openai", "gpt-5.5"): ("2026-04-23", None),
    ("openai", "gpt-6.3-astra"): ("2026-12-11", None),
    ("openai", "gpt-6-astra"): ("2026-09-04", None),
    ("openai", "gpt-6.2-sol"): ("2026-11-17", None),
    ("openai", "gpt-6-sol"): ("2026-09-22", None),
    ("openai", "gpt-6.1-terra"): ("2026-10-26", None),
    ("openai", "gpt-6-luna"): ("2026-09-22", None),
    ("deepseek", "deepseek-flash"): ("2026-12-14", None),
    ("deepseek", "deepseek-v4-flash"): ("2026-12-14", "deprecated"),
    ("deepseek", "deepseek-v4-pro"): ("2026-08-13", None),
    ("opencode-go", "minimax-m3.1-flash"): ("2026-10-19", None),
    ("opencode-go", "qwen3.7-plus"): ("2026-06-02", None),
    ("opencode-go", "gemini-4-argon"): ("2026-10-13", None),
    ("opencode-go", "mimo-v2.6-flash"): ("2026-09-22", None),
    ("opencode-go", "muse-spark-1.2-contributor"): ("2026-08-05", None),
    ("opencode-go", "claude-haiku-5-5"): ("2026-10-07", None),
    ("opencode-go", "gpt-5.6-luna"): ("2026-07-09", None),
    ("opencode-go", "grok-4.7"): ("2026-09-21", None),
    ("opencode-go", "hy4-flash"): ("2026-11-30", None),
    ("opencode-go", "muse-spark-1.3-contributor"): ("2026-09-02", None),
    ("opencode-go", "longcat-2.5"): ("2026-11-02", None),
    ("opencode-go", "glm-5.4"): ("2026-12-03", None),
    ("opencode-go", "step-5"): ("2026-12-01", None),
    ("opencode-go", "mimo-v2.6-pro"): ("2026-09-22", None),
    ("opencode-go", "gpt-6-luna"): ("2026-09-22", None),
    ("opencode-go", "hy4"): ("2026-11-04", None),
}

# Source: DeepSeek API pricing page, accessed 2026-12-15. models.dev has no time-of-day rules.
PEAK_MULTIPLIER = 2.0
PEAK_HOURS_UTC = ((1, 4), (6, 10))  # weekdays, [start, end)


def live_facts(provider: str | None, model: str | None) -> live_plans.PlanFacts | None:
    """What the provider's own list says about a model: under its id, its id without the date,
    or else the latest dated alias listed for it."""
    key, name = price_provider(provider) or "", (model or "").lower()
    base = base_id(name)
    found = live_plans.of(key, name) or live_plans.of(key, base)
    if found is not None:
        return found
    aliases = sorted(m for m in live_plans.models(key) if _DATED.sub(r"\1", m) == base)
    return live_plans.of(key, aliases[-1]) if aliases else None


def known_models(provider: str) -> list[str]:
    """Ids this module can name for a provider: its own chat list when known, else the priced."""
    live = live_plans.models(provider)
    if live:
        return [m for m, f in live.items() if f.kind == "chat" and not f.training]
    return [m for p, m in PRICES if p == provider]


def release_date(provider: str | None, model: str | None) -> str | None:
    facts = live_facts(provider, model)
    if facts is not None and facts.release_date:
        return facts.release_date
    found = META.get((price_provider(provider) or "", base_id(model)))
    return found[0] if found else None


def status(provider: str | None, model: str | None) -> str | None:
    """The catalog's status of a model (`deprecated`, `beta`, `alpha`...); None: production."""
    found = META.get((price_provider(provider) or "", base_id(model)))
    return found[1] if found else None


def is_deprecated(provider: str | None, model: str | None) -> bool:
    found = META.get((price_provider(provider) or "", base_id(model)))
    return bool(found and found[1] == "deprecated")


def in_peak(provider: str | None, at: datetime) -> bool:
    """DeepSeek's own API charges double on weekdays in `PEAK_HOURS_UTC` (not OpenCode Go)."""
    if provider != "deepseek":
        return False
    moment = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
    return moment.weekday() < 5 and any(a <= moment.hour < b for a, b in PEAK_HOURS_UTC)


def peak_ends(provider: str | None, at: datetime) -> datetime | None:
    """When the current peak window closes (UTC); None outside a peak."""
    if not in_peak(provider, at):
        return None
    moment = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
    end = next(b for a, b in PEAK_HOURS_UTC if a <= moment.hour < b)
    return moment.replace(hour=end, minute=0, second=0, microsecond=0)


def peak_factor(provider: str | None, at: datetime | None, model: str | None = None) -> float:
    """The price multiplier at `at`: the provider's own rules for the model when it gives them,
    else DeepSeek's."""
    if at is None:
        return 1.0
    facts = live_facts(provider, model) if model else None
    if facts is not None and facts.price is not None:
        return max((r.factor for r in facts.peak if r.applies(at)), default=1.0)
    return PEAK_MULTIPLIER if in_peak(provider, at) else 1.0


# Context window (tokens) per priced pair; only the live catalog fills it (llm/catalog.py).
CONTEXT: dict[tuple[str, str], int] = {}
# Whether the catalog says a model can call tools; a missing pair means unknown (not "no").
TOOL_CALL: dict[tuple[str, str], bool] = {}
# Whether the catalog says a model's output is text only (no image, audio or video output).
TEXT_OUT: dict[tuple[str, str], bool] = {}
# Input types a model takes (text, image, video, audio), from the catalog.
INPUTS: dict[tuple[str, str], tuple[str, ...]] = {}
_FALLBACK = (dict(PRICES), dict(META))  # the built-in backup table, for when there is no catalog
_priced_ids = frozenset(model for _, model in PRICES)


def use_catalog(
    prices: dict[tuple[str, str], Entry],
    meta: dict[tuple[str, str], tuple[str, str | None]],
    context: dict[tuple[str, str], int],
    tools: dict[tuple[str, str], bool] | None = None,
    text_out: dict[tuple[str, str], bool] | None = None,
    inputs: dict[tuple[str, str], tuple[str, ...]] | None = None,
) -> None:
    """Replaces the tables of every provider the catalog covers; others keep the backup table."""
    global _priced_ids
    covered = {p for p, _ in prices}
    for table in (PRICES, META, CONTEXT, TOOL_CALL, TEXT_OUT, INPUTS):
        for key in [k for k in table if k[0] in covered]:
            del table[key]
    PRICES.update(prices)
    META.update(meta)
    CONTEXT.update(context)
    TOOL_CALL.update(tools or {})
    TEXT_OUT.update(text_out or {})
    INPUTS.update(inputs or {})
    _priced_ids = frozenset(model for _, model in PRICES)


def use_fallback() -> None:
    """Back to the built-in backup table."""
    global _priced_ids
    PRICES.clear()
    PRICES.update(_FALLBACK[0])
    META.clear()
    META.update(_FALLBACK[1])
    CONTEXT.clear()
    TOOL_CALL.clear()
    TEXT_OUT.clear()
    INPUTS.clear()
    _priced_ids = frozenset(model for _, model in PRICES)


def tool_call(provider: str | None, model: str | None) -> bool | None:
    """True/False when known whether the model can call tools; None: unknown."""
    facts = live_facts(provider, model)
    if facts is not None and facts.tools is not None:
        return facts.tools
    return TOOL_CALL.get((price_provider(provider) or "", base_id(model)))


def text_output(provider: str | None, model: str | None) -> bool | None:
    """True/False when the catalog says whether the model outputs text only; None: unknown."""
    return TEXT_OUT.get((price_provider(provider) or "", base_id(model)))


def input_types(provider: str | None, model: str | None) -> tuple[str, ...] | None:
    """What the model takes as input; None: unknown."""
    facts = live_facts(provider, model)
    if facts is not None and facts.inputs:
        return facts.inputs
    return INPUTS.get((price_provider(provider) or "", base_id(model)))


def context_window(provider: str | None, model: str | None) -> int | None:
    facts = live_facts(provider, model)
    if facts is not None and facts.context:
        return facts.context
    return CONTEXT.get((price_provider(provider) or "", base_id(model)))


_DATED = re.compile(r"^(.+)-(\d{8}|\d{4})$")  # provider alias like deepseek-v4.1-flash-1214


def _date_like(digits: str) -> bool:
    month, day = (digits[4:6], digits[6:8]) if len(digits) == 8 else (digits[:2], digits[2:])
    return 1 <= int(month) <= 12 and 1 <= int(day) <= 31 and (len(digits) == 4 or digits[0] in "12")


def base_id(model: str | None) -> str:
    """Model id without a dated alias suffix (`-1214`, `-20261214`). Only when what is left is
    a model this table prices: `glm-4-0520` and other unknown ids stay as they are."""
    text = (model or "").lower()
    found = _DATED.match(text)
    if (
        found
        and _date_like(found.group(2))
        and (found.group(1) in _priced_ids or live_plans.listed(found.group(1)))
    ):
        return found.group(1)
    return text


def _entry(provider: str | None, model: str | None) -> Entry | None:
    key = (provider or "", (model or "").lower())
    listed = PRICES.get(key) or PRICES.get((key[0], base_id(model)))
    facts = live_facts(provider, model)
    if facts is None or facts.price is None:
        return listed
    if not live_plans.prices_current(price_provider(provider) or ""):
        return listed
    if facts.long is not None:
        return Tiered(Price(*facts.price), facts.long[0], Price(*facts.long[1]))
    if facts.long_unreadable and isinstance(listed, Tiered):
        return listed
    return Price(*facts.price)


def price_provider(provider: str | None) -> str | None:
    """Table key of a provider: the ChatGPT plan serves the OpenAI models, priced as `openai`.

    Only for comparing and estimating; the plan itself is not billed per token."""
    return "openai" if provider == "chatgpt" else provider


def price_of(provider: str | None, model: str | None) -> Price | None:
    """Tablodaki taban fiyat; çift tabloda yoksa None."""
    entry = _entry(provider, model)
    return entry.base if isinstance(entry, Tiered) else entry


def price_at(provider: str | None, model: str | None, input_tokens: int | None) -> Price | None:
    """Price of a call that carries `input_tokens` of input: the long-context tier above the
    model's boundary; the base price when the size is unknown."""
    entry = _entry(provider, model)
    if isinstance(entry, Tiered):
        return entry.long if input_tokens is not None and input_tokens > entry.above else entry.base
    return entry


def cost_usd(
    provider: str | None,
    model: str | None,
    usage: TokenUsage | None,
    at: datetime | None = None,
) -> float | None:
    """Bir model çağrısının maliyeti; fiyat ya da girdi/çıktı sayımı bilinmiyorsa None.

    Önbellekten okunan girdi ayrı fiyatlanır; `cached_tokens` girdinin alt kümesidir. `at`
    verilirse DeepSeek zirve saati çarpanı uygulanır.
    """
    entry = _entry(provider, model)
    if entry is None or usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    if isinstance(entry, Tiered):
        price = entry.long if usage.input_tokens > entry.above else entry.base
    else:
        price = entry
    cached = min(usage.cached_tokens or 0, usage.input_tokens)
    fresh = usage.input_tokens - cached
    base = (fresh * price.input + cached * price.cached + usage.output_tokens * price.output) / 1e6
    return base * peak_factor(provider, at, model)


def total_cost(costs: Iterable[float | None]) -> float | None:
    """Oturum toplamı: bilinen adımların toplamı; hiçbiri bilinmiyorsa None."""
    known = [c for c in costs if c is not None]
    return sum(known) if known else None


def format_cost(value: float | None) -> str:
    """Ekranda maliyet: bilinmiyorsa "—", küçük tutarlarda 4 hane."""
    if value is None:
        return "—"
    return f"${value:.4f}" if value < 1 else f"${value:.2f}"
