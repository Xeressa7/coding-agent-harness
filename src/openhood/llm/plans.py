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
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from openhood.llm import plan_table, pricing
from openhood.messages import TokenUsage

# Monthly dollar allowance per model and the share of the month a window holds, from the plan
# table (llm/plan_table.py: built-in data plus the user's plans.toml). Filled in place by
# `sync`, so other modules may keep a reference.
ALLOWANCE_USD: dict[str, dict[str, float]] = {}
WINDOW_FRACTION: dict[str, float] = {}


def sync() -> None:
    """Refreshes both tables from the active plan table."""
    table = plan_table.active().table
    ALLOWANCE_USD.clear()
    ALLOWANCE_USD.update(table.allowances())
    WINDOW_FRACTION.clear()
    WINDOW_FRACTION.update(table.window_fractions())


sync()

# A reference task, used until the user has history on a model. The mix is chosen so that on
# glm-5.3 (Go list price) it costs ~$2.40 = ~1.2% of the $200 allowance, the measured benchmark
# task. On other models it is the same tokens at their price: an estimate, always labelled so.
REFERENCE_TASK = TokenUsage(input_tokens=2_400_000, cached_tokens=1_800_000, output_tokens=250_000)

# Id prefixes that name a model family (the part before the version).
FAMILIES = ("deepseek", "glm", "kimi", "qwen", "minimax", "gpt", "claude")

DEFAULT_GATE_PCT = 20.0  # keep in step with PlanConfig.gate_window_pct


def allowance(provider: str | None, model: str | None) -> float | None:
    """Monthly dollar allowance of a model on its plan. A model the plan table does not list
    (new in the catalog) is assumed to hold the median allowance of its provider: an estimate."""
    table = ALLOWANCE_USD.get(provider or "")
    if not table:
        return None
    found = table.get(pricing.base_id(model))
    return found if found is not None else statistics.median(table.values())


def has_allowances(provider: str | None) -> bool:
    return (provider or "") in ALLOWANCE_USD


def reference_cost(provider: str | None, model: str | None) -> float | None:
    return pricing.cost_usd(pricing.price_provider(provider), model, REFERENCE_TASK)


def base_cost(provider: str | None, model: str | None) -> float | None:
    """The reference task at the model's base price: the task is many calls, so the long-context
    price of a tiered model, which applies per call, would overstate it. Used to rank tiers."""
    price = pricing.price_of(pricing.price_provider(provider), model)
    if price is None:
        return None
    task = REFERENCE_TASK
    cached = task.cached_tokens or 0
    fresh = (task.input_tokens or 0) - cached
    return (
        fresh * price.input + cached * price.cached + (task.output_tokens or 0) * price.output
    ) / 1e6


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


MIN_CONTEXT = 100_000  # a coding agent needs room: smaller known windows are not tier material


RECENT_DAYS = 180  # a model older than this against the provider's newest is last generation
PRICE_FLOOR = 0.02  # below this share of the median task price: a free or experimental entry


def _current(
    provider: str, ranked: list[tuple[float, str]], keep: Sequence[str] = ()
) -> list[tuple[float, str]]:
    """Of scored models, those of the current generation: a production status (no alpha, beta,
    deprecated), released within `RECENT_DAYS` of the provider's newest model, and not priced
    far below the rest. `keep` (documented models) is never dropped by recency or price."""
    ranked = [r for r in ranked if pricing.status(provider, r[1]) is None]
    born: dict[str, date] = {}
    for _, model in ranked:
        try:
            born[model] = date.fromisoformat(pricing.release_date(provider, model) or "")
        except ValueError:
            continue
    newest = max(born.values(), default=None)
    scores = sorted(score for score, _ in ranked)
    median = scores[len(scores) // 2] if scores else 0.0
    out: list[tuple[float, str]] = []
    for score, model in ranked:
        if model not in keep:
            if newest and model in born and (newest - born[model]).days > RECENT_DAYS:
                continue
            if score < PRICE_FLOOR * median:
                continue
        out.append((score, model))
    return out


def derive_tiers_from_prices(provider: str, served: Sequence[str] = ()) -> dict[str, str] | None:
    """strong/balanced/cheap from the catalog, no model names involved: among the models the
    provider serves (all its catalog models when the list is unknown) that are priced, current,
    not superseded and have room (known context at least `MIN_CONTEXT`), the dearest reference
    task is strong, the cheapest cheap, the lower middle balanced. None without such a model."""
    owner = pricing.price_provider(provider)
    names = list(dict.fromkeys(served)) or [m for p, m in pricing.PRICES if p == owner]
    ranked: list[tuple[float, str]] = []
    for model in names:
        cost = base_cost(provider, model)
        window = pricing.context_window(provider, model)
        if not cost or pricing.is_deprecated(provider, model):
            continue
        if (window is not None and window < MIN_CONTEXT) or superseded(provider, model):
            continue
        ranked.append((cost, model))
    ranked = sorted(_current(provider, ranked))
    if not ranked:
        return None
    found = [m for _, m in ranked]
    return {"cheap": found[0], "balanced": found[(len(found) - 1) // 2], "strong": found[-1]}


def derive_tiers(
    provider: str, gate_pct: float = DEFAULT_GATE_PCT, served: Sequence[str] = ()
) -> dict[str, str] | None:
    """strong/balanced/cheap of a plan with allowances, from quota share of the reference task.

    Models that are deprecated, superseded by a newer cheaper one, or whose task would fill
    more than `gate_pct` of the 5-hour window are not eligible. Of the rest, ordered by share:
    cheap = lowest, strong = highest, balanced = the lower middle (side jobs should not spend
    the quota the strong model needs). On Go: strong glm-5.3, balanced and cheap
    deepseek-v4.1-flash; deepseek-v4-pro takes ~25x flash's share and is superseded by it."""
    listed = ALLOWANCE_USD.get(provider)
    if not listed:
        return None
    # Table models plus whatever the catalog (or the provider's own list) has: new models count.
    owner = pricing.price_provider(provider)
    models = dict.fromkeys([*listed, *(served or (m for p, m in pricing.PRICES if p == owner))])
    fraction = WINDOW_FRACTION["5 saat"]
    ranked: list[tuple[float, str]] = []
    for model in models:
        cost = reference_cost(provider, model)
        if cost is None or pricing.is_deprecated(provider, model):
            continue
        share = month_share_pct(provider, model, cost) or 0.0
        window = pricing.context_window(provider, model)
        if share / fraction > gate_pct or superseded(provider, model) is not None:
            continue
        if window is not None and window < MIN_CONTEXT:
            continue
        ranked.append((share, model))
    ranked = sorted(_current(provider, ranked, keep=tuple(listed)))
    if not ranked:
        return None
    names = [m for _, m in ranked]
    # An estimated allowance (model not in the plan table) may fill the cheaper tiers but never
    # strong: that tier rests on documented quota only, when any model has it.
    documented = [m for m in names if m in listed]
    return {
        "cheap": names[0],
        "balanced": names[(len(names) - 1) // 2],
        "strong": (documented or names)[-1],
    }
