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
from datetime import date

from openhood.llm import live_plans, plan_table, pricing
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
    """Monthly dollar allowance of a model on its plan: the user's plans.toml, else the
    provider's own list for the user's tier, else the built-in table. None when unlimited or
    not known (a share is never estimated)."""
    key, name = provider or "", pricing.base_id(model)
    table = ALLOWANCE_USD.get(key, {}).get(name)
    if name in plan_table.active().user_models.get(key, ()):
        return table
    facts = pricing.live_facts(provider, model)
    if facts is None:
        return table
    if facts.unlimited:
        return None
    given = facts.allowance.get(live_plans.tier())
    return table if given is None else (given or None)


def not_included(provider: str, model: str) -> bool:
    """The user's plan tier gives the model no allowance at all."""
    facts = pricing.live_facts(provider, model)
    if facts is None or facts.allowance.get(live_plans.tier()) != 0:
        return False
    return allowance(provider, model) is None


def unlimited(provider: str, model: str) -> bool:
    facts = pricing.live_facts(provider, model)
    return facts is not None and facts.unlimited and allowance(provider, model) is None


def trains(provider: str, model: str) -> bool:
    """Whether prompts sent to the model are used to train it: never chosen automatically."""
    facts = pricing.live_facts(provider, model)
    return facts is not None and facts.training


def has_allowances(provider: str | None) -> bool:
    return (provider or "") in ALLOWANCE_USD


def reference_cost(provider: str | None, model: str | None) -> float | None:
    """The reference task at list price. A model the provider's own list describes is priced at
    its base price (`base_cost`): its long-context price is per call, the task is many calls."""
    if pricing.live_facts(provider, model) is not None:
        return base_cost(provider, model)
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
            version += tuple(int(x) for x in digits.split("."))  # claude-opus-4-10: (4, 10)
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
    for other in pricing.known_models(provider):
        if other == model or parse_id(other)[0] != line:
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
RECENT_DAYS = 180  # older than this against the provider's newest candidate: last generation
# Words in a model id that mark a specialised, experimental or non-text variant (read off the
# models.dev and provider lists; locked by tests/test_plan_data.py). Never a tier candidate.
SPECIAL_WORDS = frozenset(
    {
        "healthcare", "cyber", "contributor", "decision", "preview", "exp", "experimental",
        "fast", "embed", "embedding", "tts", "audio", "realtime", "transcribe", "search",
        "codex", "live", "voice", "whisper", "rerank", "speech", "image", "imagine", "video",
        "veo", "seedance", "seedream", "sonic", "kokoro", "bge", "voyage", "moderation", "guard",
    }
)  # fmt: skip
# Brand and family words (ember, wonder, savant, omni, ultra...) are NOT here: they name
# legitimate models. A model whose catalog output is not text only is dropped by `usable`.


def is_specialized(model: str | None) -> bool:
    words = pricing.base_id(model).replace("/", "-").replace("_", "-").split("-")
    return bool(SPECIAL_WORDS.intersection(words)) or "embed" in (model or "")


def usable(provider: str, model: str) -> bool:
    """A model a coding agent could be given and that the price list knows."""
    return bool(reference_cost(provider, model)) and fits(provider, model)


def fits(provider: str, model: str) -> bool:
    """A general text model, in production, able to call tools (when the catalog says), with
    room, and not replaced by a newer cheaper one."""
    if is_specialized(model):
        return False
    if pricing.is_deprecated(provider, model) or pricing.status(provider, model) is not None:
        return False
    if pricing.tool_call(provider, model) is False or pricing.text_output(provider, model) is False:
        return False
    window = pricing.context_window(provider, model)
    return (window is None or window >= MIN_CONTEXT) and superseded(provider, model) is None


def _newest(provider: str, models: Sequence[str]) -> str:
    return max(models, key=lambda m: (parse_id(m)[1], pricing.release_date(provider, m) or ""))


def latest_per_family(provider: str, models: Sequence[str]) -> list[str]:
    """Of each family line (gpt-sol, glm, claude-haiku...) only its newest version."""
    lines: dict[str, list[str]] = {}
    for model in dict.fromkeys(models):
        lines.setdefault(parse_id(model)[0], []).append(model)
    return [_newest(provider, group) for group in lines.values()]


def _recent(provider: str, models: Sequence[str]) -> list[str]:
    born: dict[str, date] = {}
    for model in models:
        try:
            born[model] = date.fromisoformat(pricing.release_date(provider, model) or "")
        except ValueError:
            continue
    newest = max(born.values(), default=None)
    return [
        m
        for m in models
        if newest is None or m not in born or (newest - born[m]).days <= RECENT_DAYS
    ]


def candidates(provider: str, served: Sequence[str]) -> list[str]:
    """The current general models of the generation a provider's own list offers."""
    return _recent(
        provider, latest_per_family(provider, [m for m in served if usable(provider, m)])
    )


def current_of(provider: str, model: str, served: Sequence[str] = ()) -> str:
    """A tier model from the table, or its newest family member when it is gone: deprecated in
    the catalog, or missing from the provider's own list."""
    gone = pricing.is_deprecated(provider, model) or (
        bool(served) and served_id(model, served) not in served
    )
    if not gone:
        return model
    owner = pricing.price_provider(provider)
    pool = list(served) or pricing.known_models(owner or "")
    same = [
        m
        for m in pool
        if parse_id(m)[0] == parse_id(model)[0] and m != model and usable(provider, m)
    ]
    return _newest(provider, same) if same else model


def derive_tiers_from_prices(provider: str, served: Sequence[str]) -> dict[str, str] | None:
    """cheap and balanced of a provider the tier table does not know, from the models its own
    list offers: the cheapest candidate and the lower middle one. No strong tier: nothing here
    says the dearest model fits the user's quota, so it is never chosen automatically. None
    without a list (the provider is then reported as unknown) or without a candidate."""
    ranked = sorted((reference_cost(provider, m) or 0.0, m) for m in candidates(provider, served))
    if not ranked:
        return None
    found = [m for _, m in ranked]
    return {"cheap": found[0], "balanced": found[(len(found) - 1) // 2]}


def unverified(provider: str, served: Sequence[str]) -> list[str]:
    """Current models a plan with allowances serves but whose quota share is not documented:
    listed for the user to pick by hand, never recommended."""
    return [
        m
        for m in candidates(provider, served)
        if allowance(provider, m) is None and not unlimited(provider, m) and not trains(provider, m)
    ]


def derive_tiers(
    provider: str, gate_pct: float = DEFAULT_GATE_PCT, served: Sequence[str] = ()
) -> dict[str, str] | None:
    """strong/balanced/cheap of a plan with allowances, from quota share of the reference task.

    Only models with a documented allowance take part (a share is never estimated), and with a
    provider list only those it serves. Models that are deprecated, specialised, superseded by a
    newer cheaper one, or whose task would fill more than `gate_pct` of the 5-hour window are not
    eligible. Of the rest, ordered by share: cheap = lowest, strong = highest, balanced = the lower
    middle (side jobs should not spend the quota the strong model needs). On Go: strong glm-5.3,
    balanced and cheap deepseek-v4.1-flash; deepseek-v4-pro takes ~25x flash's share."""
    listed = ALLOWANCE_USD.get(provider)
    if not listed:
        return None
    fraction = WINDOW_FRACTION.get("5 saat")
    if not fraction:  # the plan table names no 5-hour window: no gate to judge the shares by
        return None
    ranked: list[tuple[float, str]] = []
    for model in listed:
        if served and served_id(model, served) not in served:
            continue
        cost = reference_cost(provider, model)
        if cost is None or not usable(provider, model) or trains(provider, model):
            continue
        share = month_share_pct(provider, model, cost)
        if share is not None and share / fraction <= gate_pct:
            ranked.append((share, model))
    ranked.sort()
    if not ranked:
        return None
    names = [m for _, m in ranked]
    return {"cheap": names[0], "balanced": names[(len(names) - 1) // 2], "strong": names[-1]}
