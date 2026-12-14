"""Subscription plan capacity: what one task costs in terms of the plan, not the list price.

A pay-as-you-go model is compared by list price. A subscription with a per-model allowance
(OpenCode Go) is compared by quota share: `task cost / model allowance`. The same task can be
a rounding error on one model and a fifth of the month on another.

Sources (accessed 2026-12-15):
- OpenCode Go docs (opencode.ai): each model has its own monthly dollar allowance; the 5-hour
  window is 20% of the monthly one, the weekly window 50%.
- One measured glm-5.3 benchmark task used about 1.2% of the monthly Go quota ($2.40 list).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from openhood.llm import pricing
from openhood.messages import TokenUsage

# Monthly dollar allowance per model, by provider. Source: OpenCode Go docs, 2026-12-15.
ALLOWANCE_USD: dict[str, dict[str, float]] = {
    "opencode-go": {
        "glm-5.3": 200.0,
        "deepseek-v4.1-flash": 100.0,
        "kimi-k3.1-pro": 60.0,
        "deepseek-v4-pro": 15.0,
        "glm-5.4": 15.0,
    },
}

# Share of the monthly allowance a window holds. Source: OpenCode Go docs, 2026-12-15.
WINDOW_FRACTION: dict[str, float] = {"5 saat": 0.20, "hafta": 0.50, "ay": 1.0}

# A reference task, used until the user has history on a model. The mix is chosen so that on
# glm-5.3 (Go list price) it costs ~$2.40 = ~1.2% of the $200 allowance, the measured benchmark
# task. On other models it is the same tokens at their price: an estimate, always labelled so.
REFERENCE_TASK = TokenUsage(input_tokens=2_400_000, cached_tokens=1_800_000, output_tokens=250_000)

# Id prefixes that name a model family (the part before the version).
FAMILIES = ("deepseek", "glm", "kimi", "qwen", "minimax", "gpt")

DEFAULT_GATE_PCT = 20.0  # keep in step with PlanConfig.gate_window_pct


def allowance(provider: str | None, model: str | None) -> float | None:
    return ALLOWANCE_USD.get(provider or "", {}).get(pricing.base_id(model))


def has_allowances(provider: str | None) -> bool:
    return (provider or "") in ALLOWANCE_USD


def reference_cost(provider: str | None, model: str | None) -> float | None:
    return pricing.cost_usd(pricing.price_provider(provider), model, REFERENCE_TASK)


def month_share_pct(provider: str | None, model: str | None, task_usd: float) -> float | None:
    """Share of the model's monthly allowance one task of `task_usd` uses, in percent."""
    limit = allowance(provider, model)
    return None if limit is None else 100 * task_usd / limit


_VERSION = re.compile(r"^[a-z]?\d+(?:\.\d+)*$")  # 6.2, v4.1, k3.1, m4
_GLUED = re.compile(r"^([a-z]{2,})(\d+(?:\.\d+)*)$")  # qwen3.8


def parse_id(model: str | None) -> tuple[str, tuple[int, ...]]:
    """(line, version) of a model id. The line is the id without version numbers
    (gpt-6.2-sol -> gpt-sol, glm-5.3-flash -> glm-flash, deepseek-v4-pro -> deepseek-pro); only
    models of one line are successors of each other."""
    words: list[str] = []
    version: tuple[int, ...] = ()
    for token in pricing.base_id(model).split("-"):
        glued = _GLUED.match(token)
        if _VERSION.match(token) or glued:
            digits = (
                token[len(glued.group(1)) :]
                if glued
                else token.lstrip("abcdefghijklmnopqrstuvwxyz")
            )
            if glued:
                words.append(glued.group(1))
            version = version or tuple(int(x) for x in digits.split("."))
        else:
            words.append(token)
    return "-".join(words), version


def family(model: str | None) -> str | None:
    line, _ = parse_id(model)
    return next((f for f in FAMILIES if line == f or line.startswith(f + "-")), None)


def unit_cost(provider: str, model: str) -> float | None:
    """What the reference task costs the user: quota share where the plan has allowances, else
    list price in USD. Comparable only within one provider."""
    cost = reference_cost(provider, model)
    if cost is None:
        return None
    limit = allowance(provider, model)
    if limit:
        return cost / limit
    return None if has_allowances(provider) else cost


@dataclass(frozen=True)
class Superseded:
    by: str
    released: str
    ratio: float  # how many times cheaper the newer model is (>= 1)


def superseded(provider: str, model: str) -> Superseded | None:
    """A newer model of the same LINE (family and variant: flash, pro, sol...) that costs no
    more: the older one is left out of automatic use. Other variants never supersede it, however
    new. Compared by quota share on plans with allowances, else by list price."""
    provider = pricing.price_provider(provider) or provider
    fam, mine = family(model), unit_cost(provider, model)
    line = parse_id(model)[0]
    born = pricing.release_date(provider, model)
    if fam is None or mine is None or born is None:
        return None
    best: Superseded | None = None
    for other_provider, other in pricing.PRICES:
        if other_provider != provider or other == model or parse_id(other)[0] != line:
            continue
        date, theirs = pricing.release_date(provider, other), unit_cost(provider, other)
        if date is None or theirs is None or date <= born or pricing.is_deprecated(provider, other):
            continue
        if theirs <= mine and (best is None or date > best.released):
            best = Superseded(other, date, mine / theirs if theirs else float("inf"))
    return best


_DATED_SUFFIX = re.compile(r"-(?:\d{8}|\d{4})$")


def served_id(model: str, served: Sequence[str]) -> str:
    """The id the provider actually serves: the model itself when listed, else its dated alias
    (`deepseek-v4.1-flash-1214`); the plain id when the list says nothing."""
    base = pricing.base_id(model)
    if model in served:
        return model
    aliases = sorted(s for s in served if s.startswith(base) and _DATED_SUFFIX.sub("", s) == base)
    return aliases[-1] if aliases else model


def derive_tiers(provider: str, gate_pct: float = DEFAULT_GATE_PCT) -> dict[str, str] | None:
    """strong/balanced/cheap of a plan with allowances, from quota share of the reference task.

    Models that are deprecated, superseded by a newer cheaper one, or whose task would fill
    more than `gate_pct` of the 5-hour window are not eligible. Of the rest, ordered by share:
    cheap = lowest, strong = highest, balanced = the lower middle (side jobs should not spend
    the quota the strong model needs). On Go: strong glm-5.3, balanced and cheap
    deepseek-v4.1-flash; deepseek-v4-pro takes ~25x flash's share and is superseded by it."""
    models = ALLOWANCE_USD.get(provider)
    if not models:
        return None
    fraction = WINDOW_FRACTION["5 saat"]
    ranked: list[tuple[float, str]] = []
    for model in models:
        cost = reference_cost(provider, model)
        if cost is None or pricing.is_deprecated(provider, model):
            continue
        share = month_share_pct(provider, model, cost) or 0.0
        if share / fraction > gate_pct or superseded(provider, model) is not None:
            continue
        ranked.append((share, model))
    ranked.sort()
    if not ranked:
        return None
    names = [m for _, m in ranked]
    return {"cheap": names[0], "balanced": names[(len(names) - 1) // 2], "strong": names[-1]}
