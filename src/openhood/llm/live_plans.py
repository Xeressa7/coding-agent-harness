"""The plan fields a provider's own model list carries (OpenCode Go): allowance per plan tier,
price, peak hours, efforts and data-use flags.

Parsing never raises: a field that cannot be read is skipped, and the price catalog or the
built-in plan table stands in. The entries of the last successful list are kept in a file with
their date, so a run without the network still knows them; old prices are not used."""

import contextlib
import json
import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

TIERS = ("go", "go-plus", "go-teams")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_MINUTES = 24 * 60
_CACHE_VERSION = 2
_DAY_SECONDS = 86_400
PRICE_MAX_DAYS = 7  # older prices give way to the price catalog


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
    # (input tokens above which it applies, price) of a long-context call
    long: tuple[int, tuple[float, float, float]] | None = None
    long_unreadable: bool = False  # it has long-context prices this code cannot read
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
    inputs: tuple[str, ...] | None = None  # input types (text, image...)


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


def input_kinds(values: Any) -> tuple[str, ...]:
    """Input types as text, image, video, audio, pdf. A list may name them or give MIME
    types; a type this code does not know is dropped."""
    found: dict[str, None] = {}
    for value in _list(values):
        text = _text(value).lower()
        major = text.partition("/")[0]
        if text in ("application/pdf", "file", "pdf"):
            found["pdf"] = None
        elif major in ("text", "image", "video", "audio"):
            found[major] = None
    return tuple(found)


def _price(cost: dict[str, Any]) -> tuple[float, float, float] | None:
    text = _obj(cost.get("text"))
    entry = _obj(text.get("input"))
    fresh, out = _number(entry.get("price")), _number(_obj(text.get("output")).get("price"))
    if fresh is None or out is None:
        return None
    cached = _number(_obj(entry.get("cache")).get("read"))
    return fresh, fresh if cached is None else cached, out


def _override(side: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """(threshold, entry) of a price's `context.gt` override; None without one.
    ValueError: an override this code cannot read."""
    raw = side.get("overrides")
    if raw is None or raw == []:
        return None
    entries = _list(raw)
    if len(entries) != 1:
        raise ValueError("expected one override")
    entry = _obj(entries[0])
    when = _obj(entry.get("when"))
    context = _obj(when.get("context"))
    above = _number(context.get("gt"))
    if set(when) != {"context"} or set(context) != {"gt"} or not above:
        raise ValueError("unknown condition")
    if _number(entry.get("price")) is None:
        raise ValueError("no price")
    return int(above), entry


def _long(
    cost: dict[str, Any], base: tuple[float, float, float]
) -> tuple[int, tuple[float, float, float]] | None:
    """The long-context price; a side without an override keeps its base price."""
    text = _obj(cost.get("text"))
    fresh = _override(_obj(text.get("input")))
    out = _override(_obj(text.get("output")))
    found = {o[0] for o in (fresh, out) if o is not None}
    if not found:
        return None
    if len(found) != 1:
        raise ValueError("input and output change at different sizes")
    price, cached, output = base
    if fresh is not None:
        price = _number(fresh[1]["price"]) or 0.0
        read = _number(_obj(fresh[1].get("cache")).get("read"))
        cached = price if read is None else read
    if out is not None:
        output = _number(out[1]["price"]) or 0.0
    return found.pop(), (price, cached, output)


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
    """(tier -> monthly USD, unlimited). Only an explicit null means unlimited; 0 means the
    tier does not include the model."""
    if "monthly_usage" not in go:
        return {}, False
    usage = go["monthly_usage"]
    if usage is None:
        return {}, True
    found = {tier: _number(_obj(usage).get(tier)) for tier in TIERS}
    return {tier: usd for tier, usd in found.items() if usd is not None}, False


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
    modes = input_kinds(_obj(entry.get("modalities")).get("input") or capabilities.get("input"))
    price, long, long_unreadable = _price(cost), None, False
    if price is not None:
        try:
            long = _long(cost, price)
        except ValueError:
            long_unreadable = True
    return PlanFacts(
        model=model,
        name=_text(entry.get("name")),
        kind=_text(entry.get("type")) or "chat",
        family=_text(entry.get("family")),
        release_date=_text(entry.get("release_date")),
        description=_text(entry.get("description")),
        price=price,
        long=long,
        long_unreadable=long_unreadable,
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
        inputs=modes or None,
    )


# -- the facts in force

_facts: dict[str, dict[str, PlanFacts]] = {}
_entries: dict[str, list[dict[str, Any]]] = {}  # as received, for the cache file
_fetched: dict[str, float] = {}  # provider -> epoch seconds of its list
_tier = TIERS[0]
_path: Path | None = None
_generation = 0


def of(provider: str, model: str) -> PlanFacts | None:
    return _facts.get(provider, {}).get(model)


def models(provider: str) -> Mapping[str, PlanFacts]:
    return _facts.get(provider, {})


def listed(model: str) -> bool:
    return any(model in found for found in _facts.values())


def generation() -> int:
    """Changes whenever the facts or the tier do: what was derived from them is out of date."""
    return _generation


def age_days(provider: str) -> int | None:
    """Whole days since the provider's list was fetched; None without one."""
    fetched = _fetched.get(provider)
    return None if fetched is None else max(0, int((time.time() - fetched) // _DAY_SECONDS))


def prices_current(provider: str) -> bool:
    age = age_days(provider)
    return age is not None and age < PRICE_MAX_DAYS


def tier() -> str:
    """The user's plan tier; allowances differ between tiers."""
    return _tier


def set_tier(name: str) -> None:
    global _tier, _generation
    wanted = name if name in TIERS else TIERS[0]
    if wanted != _tier:
        _tier = wanted
        _generation += 1


def _store(provider: str, entries: list[Any], fetched: float) -> bool:
    """Takes a model list in; False when it holds no plan data (the facts stay as they were)."""
    rows = [_obj(e) for e in entries]
    parsed = [p for p in map(parse_entry, rows) if p is not None]
    if not any(p.price or p.allowance or p.unlimited for p in parsed):
        return False
    global _generation
    _facts[provider] = {p.model: p for p in parsed}
    _entries[provider] = [e for e in rows if e]
    _fetched[provider] = fetched
    _generation += 1
    return True


def use(provider: str, entries: list[Any], now: float | None = None) -> None:
    """A fresh list from the provider."""
    if _store(provider, entries, time.time() if now is None else now):
        _write()


def persist_to(path: Path | None) -> None:
    global _path
    _path = path


def _write() -> None:
    if _path is None:
        return
    tmp = _path.with_name(f"{_path.name}.{os.getpid()}.tmp")
    providers = {p: {"fetched": _fetched[p], "entries": e} for p, e in _entries.items()}
    with contextlib.suppress(OSError, TypeError, ValueError):  # the facts still serve this run
        _path.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = json.dumps({"version": _CACHE_VERSION, "providers": providers})
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, _path)
        finally:
            tmp.unlink(missing_ok=True)


def load_cache(path: Path) -> None:
    """The last saved lists, and `path` as the place to save the next ones."""
    persist_to(path)
    try:
        raw = _obj(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return
    if raw.get("version") != _CACHE_VERSION:
        return
    for provider, saved in _obj(raw.get("providers")).items():
        # An undated list is as old as can be: its flags count, its prices do not.
        fetched = _number(_obj(saved).get("fetched")) or 0.0
        _store(provider, _list(_obj(saved).get("entries")), fetched)


def reset() -> None:
    """No live facts, the default tier, no cache file (tests)."""
    global _path, _generation
    _facts.clear()
    _entries.clear()
    _fetched.clear()
    _generation += 1
    set_tier(TIERS[0])
    _path = None
