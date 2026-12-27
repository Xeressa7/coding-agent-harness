"""Live price and context catalog: models.dev for every provider it lists, OpenRouter's own model
list for OpenRouter. Read-only GETs; no model call.

The result replaces the price tables in `llm/pricing.py` for the providers it covers. It is
cached as dated JSON (0600) under `~/.openhood`; within the TTL the cache is used without the
network, past it a fetch is tried, and when that fails the last cache is used and called old.
With no cache at all the small built-in backup table in `pricing.py` stays in force, and the
state says so.

What no catalog gives (a plan's monthly fee, a personal leader order) is the user's to correct
in `plans.toml` (`llm/plan_table.py`); window budgets are learned from usage.
"""

import asyncio
import contextlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import httpx

from openhood.llm import pricing
from openhood.llm.pricing import Entry, Price, Tiered

MODELS_DEV_URL = "https://models.dev/api.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
# Catalog provider ids that are also ours; ChatGPT is priced as `openai`, Ollama has no entry.
PROVIDERS = (
    "anthropic",
    "openai",
    "deepseek",
    "opencode",
    "opencode-go",
    "openrouter",
    "lmstudio",
)
TTL_SECONDS = 24 * 3600
MAX_BYTES = 32 * 2**20  # a catalog larger than this is not read
TOTAL_SECONDS = 15  # one catalog document must arrive within this
RETRY_AFTER = 600  # after a failed fetch, no new try for this long
CACHE_VERSION = 1

Source = Literal["live", "cache", "fallback"]
Key = tuple[str, str]


@dataclass(frozen=True)
class Snapshot:
    prices: dict[Key, Entry]
    meta: dict[Key, tuple[str, str | None]]
    context: dict[Key, int]
    tools: dict[Key, bool] = field(default_factory=lambda: {})
    text_out: dict[Key, bool] = field(default_factory=lambda: {})
    inputs: dict[Key, tuple[str, ...]] = field(default_factory=lambda: {})


@dataclass(frozen=True)
class State:
    source: Source
    fetched: float | None = None  # epoch seconds of the data (None: the built-in backup)
    problem: str = ""  # why the last refresh failed, when it did

    def age_days(self, now: float) -> int | None:
        return None if self.fetched is None else max(0, int((now - self.fetched) // 86400))


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _obj(value: Any) -> dict[str, Any]:
    """A JSON object, or an empty one."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    items = cast(list[Any], value) if isinstance(value, list) else []
    return [_obj(item) for item in items]


def _price(cost: dict[str, Any]) -> Entry | None:
    base_in, base_out = _num(cost.get("input")), _num(cost.get("output"))
    if base_in is None or base_out is None:
        return None
    base = Price(base_in, _num(cost.get("cache_read")) or base_in, base_out)
    for tier in _rows(cost.get("tiers")):
        size = _num(_obj(tier.get("tier")).get("size"))
        t_in, t_out = _num(tier.get("input")), _num(tier.get("output"))
        if size and t_in is not None and t_out is not None:
            return Tiered(base, int(size), Price(t_in, _num(tier.get("cache_read")) or t_in, t_out))
    return base


def parse_models_dev(payload: dict[str, Any]) -> Snapshot:
    snap = Snapshot({}, {}, {}, {}, {}, {})
    for name in PROVIDERS:
        models = _obj(_obj(payload.get(name)).get("models"))
        for model, raw in models.items():
            entry = _obj(raw)
            key = (name, model.lower())
            price = _price(_obj(entry.get("cost")))
            if price is None:
                continue
            snap.prices[key] = price
            limit = _obj(entry.get("limit"))
            window = _num(limit.get("input")) or _num(limit.get("context"))
            if window:
                snap.context[key] = int(window)
            tools = entry.get("tool_call")
            if isinstance(tools, bool):
                snap.tools[key] = tools
            out_modes = _obj(entry.get("modalities")).get("output")
            if isinstance(out_modes, list):
                snap.text_out[key] = cast(list[Any], out_modes) == ["text"]
            in_modes = _modes(_obj(entry.get("modalities")).get("input"))
            if in_modes:
                snap.inputs[key] = in_modes
            status = entry.get("status")
            snap.meta[key] = (
                str(entry.get("release_date") or ""),
                str(status) if status else None,
            )
    return snap


def _modes(value: Any) -> tuple[str, ...]:
    items = cast(list[Any], value) if isinstance(value, list) else []
    return tuple(m for m in items if isinstance(m, str))


def _without_openrouter[T](table: dict[Key, T]) -> dict[Key, T]:
    return {k: v for k, v in table.items() if k[0] != "openrouter"}


def parse_openrouter(payload: dict[str, Any], into: Snapshot) -> Snapshot:
    """OpenRouter's own list (USD per token) replaces models.dev's entries for `openrouter`."""
    rows = _rows(payload.get("data"))
    if not rows:
        return into
    out = Snapshot(
        _without_openrouter(into.prices),
        _without_openrouter(into.meta),
        _without_openrouter(into.context),
        _without_openrouter(into.tools),
        _without_openrouter(into.text_out),
        _without_openrouter(into.inputs),
    )
    for row in rows:
        pricing_row = _obj(row.get("pricing"))
        try:
            p_in, p_out = float(pricing_row["prompt"]), float(pricing_row["completion"])
        except (KeyError, TypeError, ValueError):
            continue
        if p_in < 0 or p_out < 0:  # OpenRouter's "-1": a router model with no fixed price
            continue
        key = ("openrouter", str(row.get("id", "")).lower())
        cached = _num(pricing_row.get("input_cache_read"))
        out.prices[key] = Price(
            p_in * 1e6, (cached * 1e6) if cached is not None else p_in * 1e6, p_out * 1e6
        )
        window = _num(row.get("context_length"))
        if window:
            out.context[key] = int(window)
        params = row.get("supported_parameters")
        if isinstance(params, list):
            out.tools[key] = "tools" in cast(list[Any], params)
        out_modes = _obj(row.get("architecture")).get("output_modalities")
        if isinstance(out_modes, list):
            out.text_out[key] = cast(list[Any], out_modes) == ["text"]
        in_modes = _modes(_obj(row.get("architecture")).get("input_modalities"))
        if in_modes:
            out.inputs[key] = in_modes
        created = _num(row.get("created"))
        released = datetime.fromtimestamp(created, UTC).date().isoformat() if created else ""
        out.meta[key] = (released, "deprecated" if row.get("expiration_date") else None)
    return out


# -- cache


def _dump(snap: Snapshot) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, entry in snap.prices.items():
        base = entry.base if isinstance(entry, Tiered) else entry
        row: dict[str, Any] = {"p": [base.input, base.cached, base.output]}
        if isinstance(entry, Tiered):
            row["t"] = [entry.above, entry.long.input, entry.long.cached, entry.long.output]
        if key in snap.context:
            row["c"] = snap.context[key]
        row["m"] = list(snap.meta.get(key, ("", None)))
        if key in snap.tools:
            row["k"] = snap.tools[key]
        if key in snap.text_out:
            row["o"] = snap.text_out[key]
        if key in snap.inputs:
            row["i"] = list(snap.inputs[key])
        out.setdefault(key[0], {})[key[1]] = row
    return out


def _load(data: dict[str, Any]) -> Snapshot:
    snap = Snapshot({}, {}, {}, {}, {}, {})
    for provider, models in data.items():
        for model, row in models.items():
            key = (provider, model)
            p = row["p"]
            base = Price(*map(float, p))
            if "t" in row:
                t = row["t"]
                snap.prices[key] = Tiered(base, int(t[0]), Price(*map(float, t[1:])))
            else:
                snap.prices[key] = base
            if "c" in row:
                snap.context[key] = int(row["c"])
            if "k" in row:
                snap.tools[key] = bool(row["k"])
            if "o" in row:
                snap.text_out[key] = bool(row["o"])
            if "i" in row:
                snap.inputs[key] = _modes(row["i"])
            released, status = row["m"]
            snap.meta[key] = (str(released), status)
    return snap


def read_cache(path: Path) -> tuple[float, Snapshot] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["version"] != CACHE_VERSION:
            return None
        return float(raw["fetched"]), _load(raw["data"])
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def write_cache(path: Path, fetched: float, snap: Snapshot) -> None:
    payload = json.dumps({"version": CACHE_VERSION, "fetched": fetched, "data": _dump(snap)})
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(tmp, flags, 0o600), "wb") as file:  # private from the start
            file.write(payload.encode("utf-8"))
        os.replace(tmp, path)
    except OSError:
        pass  # unwritable home: the data still serves this session


# -- state and loading

_state = State("fallback")
_failed_at: float | None = None  # when the last fetch failed: no new try for `RETRY_AFTER`


def state() -> State:
    return _state


def _apply(snap: Snapshot, new: State) -> State:
    global _state
    pricing.use_catalog(
        snap.prices, snap.meta, snap.context, snap.tools, snap.text_out, snap.inputs
    )
    _state = new
    return new


def reset() -> None:
    """Built-in backup table again (tests, and a catalog that turned out unusable)."""
    global _state, _failed_at
    pricing.use_fallback()
    _state = State("fallback")
    _failed_at = None


def use_cache(path: Path) -> State:
    """The cached catalog without any network, whatever its age; the backup table without one."""
    cached = read_cache(path)
    if cached is None:
        return _state
    fetched, snap = cached
    return _apply(snap, State("cache", fetched))


async def _get_json(http: httpx.AsyncClient, url: str) -> dict[str, Any]:
    """One catalog document: streamed, at most `MAX_BYTES`, the whole read within
    `TOTAL_SECONDS`."""
    async with asyncio.timeout(TOTAL_SECONDS), http.stream("GET", url) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise ValueError(f"{url}: larger than {MAX_BYTES // 2**20} MB")
        return _obj(json.loads(body))


_FAILURES = (httpx.HTTPError, ValueError, OSError, TimeoutError, AttributeError, OverflowError)


async def refresh(
    http: httpx.AsyncClient, path: Path, now: float | None = None, *, force: bool = False
) -> State:
    """Fresh cache: used as is. Else fetch both catalogs; when that fails, the last cache is
    used and marked `cache` (old); with no cache the backup table stays and the state says so.
    The reason of a failure is kept in `State.problem`, and after one the network is left alone
    for `RETRY_AFTER` seconds."""
    global _failed_at, _state
    now = time.time() if now is None else now
    cached = read_cache(path)
    if cached is not None and not force and now - cached[0] < TTL_SECONDS:
        return _apply(cached[1], State("live", cached[0]))
    if _failed_at is not None and not force and now - _failed_at < RETRY_AFTER:
        return _state
    problem = ""
    snap = Snapshot({}, {}, {}, {}, {}, {})
    try:
        snap = parse_models_dev(await _get_json(http, MODELS_DEV_URL))
        with contextlib.suppress(*_FAILURES):  # models.dev still lists OpenRouter models
            snap = parse_openrouter(await _get_json(http, OPENROUTER_URL), snap)
        if not snap.prices:
            problem = "the catalog held no priced model"
    except _FAILURES as exc:
        problem = f"{type(exc).__name__}: {exc}"[:200]
    if problem:
        _failed_at = now
        if cached is not None:
            return _apply(cached[1], State("cache", cached[0], problem))
        _state = State(_state.source, _state.fetched, problem)
        return _state
    _failed_at = None
    write_cache(path, now, snap)
    return _apply(snap, State("live", now))
