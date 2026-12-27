"""The plan fields a provider's own model list carries (OpenCode Go): allowance per plan tier,
price, peak hours, efforts and data-use flags.

Parsing never raises: a field that cannot be read is skipped, and the price catalog or the
built-in plan table stands in. The entries of the last successful list are kept in a file, so a
run without the network still knows them."""

import contextlib
import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

TIERS = ("go", "go-plus", "go-teams")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_MINUTES = 24 * 60
_CACHE_VERSION = 1


@dataclass(frozen=True)
class PeakRule:
    days: frozenset[int]  # weekdays, Monday = 0
    spans: tuple[tuple[int, int], ...]  # minutes of the UTC day, [start, end)
    factor: float

    def applies(self, at: datetime) -> bool:
        moment = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
        minute = moment.hour * 60 + moment.minute
        return moment.weekday() in self.days and any(a <= minute < b for a, b in self.spans)


@dataclass(frozen=True)
class PlanFacts:
    """One model as the provider describes it; an empty or None field was not given."""

    model: str
    name: str = ""
    kind: str = "chat"  # chat, embedding, decision...
    family: str = ""
    release_date: str = ""
    description: str = ""
    price: tuple[float, float, float] | None = None  # input, cached input, output; USD / 1M
    peak: tuple[PeakRule, ...] = ()
    efforts: tuple[str, ...] = ()
    tools: bool | None = None
    context: int | None = None
    allowance: Mapping[str, float] = field(default_factory=lambda: {})  # plan tier -> USD / month
    unlimited: bool = False
    training: bool = False  # prompts are used to train the model
    zdr: bool | None = None
    limited_regions: bool = False
    featured: bool = False


def _obj(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _price(cost: dict[str, Any]) -> tuple[float, float, float] | None:
    text = _obj(cost.get("text"))
    entry = _obj(text.get("input"))
    fresh, out = _number(entry.get("price")), _number(_obj(text.get("output")).get("price"))
    if fresh is None or out is None:
        return None
    cached = _number(_obj(entry.get("cache")).get("read"))
    return fresh, fresh if cached is None else cached, out


def _minutes(value: Any) -> int | None:
    hours, _, minutes = _text(value).partition(":")
    if not (hours.isdigit() and minutes.isdigit()):
        return None
    total = int(hours) * 60 + int(minutes)
    return total if total <= _DAY_MINUTES else None


def _span(conditions: list[Any]) -> tuple[int, int] | None:
    """The hours all the `utc_hours` conditions allow together; None when one is unreadable."""
    start, end = 0, _DAY_MINUTES
    for raw in conditions:
        condition = _obj(raw)
        bounds = _obj(condition.get("utc_hours"))
        if set(condition) != {"utc_hours"} or not bounds or set(bounds) - {"gte", "lt"}:
            return None
        for key, value in bounds.items():
            minute = _minutes(value)
            if minute is None:
                return None
            start, end = (max(start, minute), end) if key == "gte" else (start, min(end, minute))
    return (start, end) if start < end else None


def _rule(raw: Any) -> PeakRule | None:
    """A price multiplier. A condition this code does not know drops the whole rule: applying
    half of it would charge at the wrong hours."""
    entry = _obj(raw)
    when, factor = _obj(entry.get("when")), _number(entry.get("factor"))
    if not factor or not when or set(when) - {"utc_days", "any"}:
        return None
    days = frozenset(range(7))
    if "utc_days" in when:
        names = _list(_obj(when["utc_days"]).get("in"))
        if not names or any(n not in _DAYS for n in names):
            return None
        days = frozenset(_DAYS.index(n) for n in names)
    spans: list[tuple[int, int]] = [(0, _DAY_MINUTES)]
    if "any" in when:
        found = [_span(_list(_obj(group).get("all"))) for group in _list(when["any"])]
        if not found or any(not _list(_obj(g).get("all")) for g in _list(when["any"])):
            return None
        if any(s is None for s in found):
            return None
        spans = [s for s in found if s is not None]
    return PeakRule(days, tuple(spans), factor)


def _allowance(go: dict[str, Any]) -> tuple[dict[str, float], bool]:
    """(tier -> monthly USD, unlimited). Only an explicit null means unlimited."""
    if "monthly_usage" not in go:
        return {}, False
    usage = go["monthly_usage"]
    if usage is None:
        return {}, True
    found = {tier: _number(_obj(usage).get(tier)) for tier in TIERS}
    return {tier: usd for tier, usd in found.items() if usd}, False


def parse_entry(raw: Any) -> PlanFacts | None:
    entry = _obj(raw)
    model = _text(entry.get("id")).lower()
    if not model:
        return None
    cost, go = _obj(entry.get("cost")), _obj(entry.get("go"))
    capabilities = _obj(entry.get("capabilities"))
    tools = _obj(capabilities.get("tools")).get("supported")
    efforts = _list(_obj(capabilities.get("reasoning")).get("effort"))
    context = _number(_obj(entry.get("limit")).get("context"))
    allowance, unlimited = _allowance(go)
    zdr = go.get("zdr")
    return PlanFacts(
        model=model,
        name=_text(entry.get("name")),
        kind=_text(entry.get("type")) or "chat",
        family=_text(entry.get("family")),
        release_date=_text(entry.get("release_date")),
        description=_text(entry.get("description")),
        price=_price(cost),
        peak=tuple(r for r in map(_rule, _list(cost.get("multipliers"))) if r is not None),
        efforts=tuple(e for e in efforts if isinstance(e, str)),
        tools=tools if isinstance(tools, bool) else None,
        context=int(context) if context else None,
        allowance=allowance,
        unlimited=unlimited,
        # An unreadable flag counts as training: it decides where the user's prompts may go.
        training=go.get("training") not in (False, None),
        zdr=zdr if isinstance(zdr, bool) else None,
        limited_regions=go.get("limited_regions") is True,
        featured=go.get("featured") is True,
    )


# -- the facts in force

_facts: dict[str, dict[str, PlanFacts]] = {}
_entries: dict[str, list[dict[str, Any]]] = {}  # as received, for the cache file
_tier = TIERS[0]
_path: Path | None = None


def of(provider: str, model: str) -> PlanFacts | None:
    return _facts.get(provider, {}).get(model)


def models(provider: str) -> Mapping[str, PlanFacts]:
    return _facts.get(provider, {})


def listed(model: str) -> bool:
    return any(model in found for found in _facts.values())


def tier() -> str:
    """The user's plan tier; allowances differ between tiers."""
    return _tier


def set_tier(name: str) -> None:
    global _tier
    _tier = name if name in TIERS else TIERS[0]


def _store(provider: str, entries: list[Any]) -> bool:
    """Takes a model list in; False when it holds no plan data (the facts stay as they were)."""
    rows = [_obj(e) for e in entries]
    parsed = [p for p in map(parse_entry, rows) if p is not None]
    if not any(p.price or p.allowance or p.unlimited for p in parsed):
        return False
    _facts[provider] = {p.model: p for p in parsed}
    _entries[provider] = [e for e in rows if e]
    return True


def use(provider: str, entries: list[Any]) -> None:
    """A fresh list from the provider."""
    if _store(provider, entries):
        _write()


def persist_to(path: Path | None) -> None:
    global _path
    _path = path


def _write() -> None:
    if _path is None:
        return
    tmp = _path.with_name(_path.name + ".tmp")
    with contextlib.suppress(OSError, TypeError, ValueError):  # the facts still serve this run
        _path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            json.dumps({"version": _CACHE_VERSION, "providers": _entries}), encoding="utf-8"
        )
        os.replace(tmp, _path)


def load_cache(path: Path) -> None:
    """The last saved lists, and `path` as the place to save the next ones."""
    persist_to(path)
    try:
        raw = _obj(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return
    if raw.get("version") != _CACHE_VERSION:
        return
    for provider, entries in _obj(raw.get("providers")).items():
        _store(provider, _list(entries))


def reset() -> None:
    """No live facts, the default tier, no cache file (tests)."""
    global _path
    _facts.clear()
    _entries.clear()
    set_tier(TIERS[0])
    _path = None
