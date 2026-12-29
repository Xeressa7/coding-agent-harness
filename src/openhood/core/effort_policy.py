"""Cost-aware effort policy and per-provider cost bands (pure functions).

Effort levels come from one place: the provider's fixed list when it has one, else the
model-level lists. Hints are deterministic from role, cost band and offered ladder; model
names are never consulted.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from openhood.core.advisor import Candidate
from openhood.llm import plans
from openhood.llm.providers import PROVIDERS

Band = Literal["free", "cheap", "mid", "expensive", "unknown"]

EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")
_ROLE_ORDER = ("main", "worker", "researcher", "designer", "reviewer")
_CHEAP_RATIO = 0.5
_EXPENSIVE_RATIO = 2.0


def supported_efforts(
    provider: str | None,
    row_efforts: Sequence[Any] | None,
    model_info_efforts: Sequence[Any] | None = None,
) -> tuple[str, ...]:
    """Supported crew effort levels for one model, in semantic order, never `none`.

    Provider fixed levels constrain the choices (a model may list fewer); when the provider
    has no fixed levels the model's own lists are used. Empty means the model offers no level
    (the only valid answer there is null).
    """
    provider_levels = (
        tuple(e.strip().casefold() for e in PROVIDERS[provider].efforts)
        if provider in PROVIDERS
        else ()
    )
    model_levels = _level_names(row_efforts) + _level_names(model_info_efforts)
    provided = bool(row_efforts) or bool(model_info_efforts)
    if provider_levels:
        allowed = set(provider_levels)
        source = [e for e in model_levels if e in allowed]
        if not source and not provided:
            source = list(provider_levels)
    else:
        source = model_levels
    return _ordered(source)


def _level_names(levels: Sequence[Any] | None) -> list[str]:
    if not levels:
        return []
    names: list[str] = []
    for level in levels:
        if isinstance(level, str):
            name = level.strip().casefold()
        elif (attr := getattr(level, "name", None)) is not None:
            name = str(attr).strip().casefold()
        else:
            continue
        if name and name not in ("none", "null"):
            names.append(name)
    return names


def _ordered(levels: Sequence[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for level in levels:
        seen.setdefault(level, None)
    known = [e for e in EFFORT_ORDER if e in seen]
    other = [e for e in seen if e not in EFFORT_ORDER]
    return tuple(known + other)


def base_effort(efforts: Sequence[str]) -> str | None:
    """`medium` when listed, else the level nearest the middle of the ladder (lower on tie)."""
    ladder = [e for e in _ordered(efforts) if e not in ("none", "null")]
    if not ladder:
        return None
    if "medium" in ladder:
        return "medium"
    if len(ladder) % 2:
        return ladder[len(ladder) // 2]
    return ladder[len(ladder) // 2 - 1]


@dataclass(frozen=True)
class CostBand:
    """Cost classification of one model row inside its provider."""

    band: Band
    metric: float | None = None
    basis: Literal["plan_pct", "usd", "free", "unknown"] = "unknown"
    text: str = ""


def _metric(row: Candidate, provider: str) -> tuple[float | None, Literal["plan_pct", "usd"]]:
    if plans.has_allowances(provider):
        if row.month_pct is None:
            return None, "plan_pct"
        return float(row.month_pct), "plan_pct"
    if row.task_usd is None:
        return None, "usd"
    return float(row.task_usd), "usd"


def _is_free(row: Candidate, provider: str) -> bool:
    if provider in PROVIDERS and PROVIDERS[provider].local:
        return True
    if row.unlimited:
        return True
    return row.task_usd is not None and row.task_usd <= 0


def _free_text(row: Candidate, provider: str) -> str:
    if provider in PROVIDERS and PROVIDERS[provider].local:
        return "cost: free (local model)"
    if row.unlimited:
        return "cost: free (no quota limit)"
    return "cost: free ($0 per task)"


def _amount(value: float) -> str:
    if value >= 0.01:
        return f"${value:.2f}"
    if value < 0.00005:
        return "<$0.0001"
    return f"${value:.4f}".rstrip("0").rstrip(".")


def _pct(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}%"


def _band_text(row: Candidate, provider: str, band: Band, metric: float | None, basis: str) -> str:
    if band == "free":
        return _free_text(row, provider)
    if band == "unknown":
        why = "quota share unknown" if basis == "plan_pct" else "price unknown"
        return f"cost: unknown ({why})"
    if basis == "plan_pct" and metric is not None:
        return f"cost: {band} ({_pct(metric)} of plan per task)"
    return f"cost: {band} ({_amount(metric or 0.0)} per task)"


def cost_band(provider: str, rows: Sequence[Candidate]) -> dict[str, CostBand]:
    """Classify each row of one provider as free/cheap/mid/expensive/unknown."""
    raw: dict[str, tuple[Band | None, float | None, str]] = {}
    for row in rows:
        if _is_free(row, provider):
            raw[row.model] = ("free", None, "free")
            continue
        metric, basis = _metric(row, provider)
        raw[row.model] = (None, metric, basis)
    priced = [metric for band, metric, _ in raw.values() if band is None and metric is not None]
    median = statistics.median(priced) if priced else None
    out: dict[str, CostBand] = {}
    for row in rows:
        band, metric, basis = raw[row.model]
        if band is None:
            if metric is None or median is None or len(priced) <= 1:
                band = "mid" if metric is not None else "unknown"
            elif metric <= _CHEAP_RATIO * median:
                band = "cheap"
            elif metric >= _EXPENSIVE_RATIO * median:
                band = "expensive"
            else:
                band = "mid"
        basis_name = basis if band != "free" else "free"
        if band == "unknown":
            basis_name = "unknown"
        text = _band_text(row, provider, band, metric, basis)
        out[row.model] = CostBand(
            band=band, metric=metric, basis=basis_name, text=text  # type: ignore[arg-type]
        )
    return out


def cost_bands(provider: str, rows: Sequence[Candidate]) -> dict[str, CostBand]:
    """Alias of `cost_band` for callers that prefer the plural name."""
    return cost_band(provider, rows)


def hint(role: str, efforts: Sequence[str], band: str) -> str | None:
    """Recommended effort for one role at one cost band; always a supported level or None."""
    ladder = [e for e in _ordered(efforts) if e not in ("none", "null")]
    if not ladder:
        return None
    key = "main" if role == "leader" else role
    if key not in _ROLE_ORDER:
        key = "worker"
    base = base_effort(ladder)
    assert base is not None
    lowest = "low" if "low" in ladder else ladder[0]

    def high_or_base() -> str:
        return "high" if "high" in ladder else base

    if band in ("cheap", "free"):
        if "high" in ladder:
            return "high"
        if "max" in ladder:
            return "max"
        if "xhigh" in ladder:
            return "xhigh"
        return base
    if band == "mid":
        if key in ("main", "reviewer"):
            return high_or_base()
        if key == "researcher":
            return lowest
        return base
    if band == "expensive":
        return base
    return base  # unknown / unset: conservative base


def hints(efforts: Sequence[str], band: str) -> dict[str, str | None]:
    """Hints for every crew role, in proposal role order."""
    options = tuple(e for e in _ordered(efforts) if e not in ("none", "null"))
    return {role: hint(role, options, band) for role in _ROLE_ORDER}


def format_cost_band(cost: CostBand) -> str:
    return cost.text


def band_of(costs: Mapping[str, CostBand], model: str) -> str:
    found = costs.get(model)
    return found.band if found is not None else "unknown"
