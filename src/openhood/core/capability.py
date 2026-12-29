"""Capability facts for model choice: verified benchmark signals, not guesses.

Two sources are merged per model without a single universal score:

- OpenRouter's public catalog (`/api/v1/models`, no key) carries Artificial Analysis
  best-config indexes and Design Arena rows, cached in `~/.openhood/openrouter.json`.
- The model scorecard cache carries page-verified Terminal-Bench rows.

`CapabilityFacts` keeps the raw signals and offers role-specific weighted scores. A score is
returned only when enough of its evidence is present (coverage >= 0.5); description, context
and parameter counts are never used as quality.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import httpx

from openhood.core import model_scorecard
from openhood.core.config import OPENHOOD_HOME
from openhood.core.model_scorecard import Score, Scorecard

CACHE_FILE = OPENHOOD_HOME / "openrouter.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
VERSION = 1
TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MIN_COVERAGE = 0.5
SHRINK_FLOOR = 0.60  # score factor when coverage is 0; full coverage gives 1.0
SHRINK_SPAN = 0.40

Role = Literal["main", "worker", "researcher", "designer", "reviewer"]

ROLE_WEIGHTS: dict[str, dict[str, float]] = {
    "main": {"aa_intelligence": 0.45, "aa_coding_agent": 0.35, "terminal_bench": 0.20},
    "worker": {"terminal_bench": 0.45, "aa_coding_agent": 0.35, "aa_intelligence": 0.20},
    "reviewer": {"aa_coding_agent": 0.45, "terminal_bench": 0.35, "aa_intelligence": 0.20},
    "researcher": {"aa_intelligence": 0.60, "aa_coding_agent": 0.40},
    "designer": {"design_arena": 0.45, "aa_intelligence": 0.30, "aa_coding_agent": 0.25},
}
CORE_WEIGHTS: dict[str, float] = {"aa_coding_agent": 0.55, "terminal_bench": 0.45}

# Vendor words a page/catalog may put before the model name; never part of the model itself.
_VENDORS = frozenset(
    {
        "alibaba", "amazon", "anthropic", "bytedance", "cohere", "deepseek", "google",
        "meta", "microsoft", "minimax", "mistral", "moonshot", "nvidia", "openai",
        "perplexity", "qwen", "tencent", "xai", "zai", "z-ai", "zhipu", "xiaomi",
    }
)  # fmt: skip
_TOKEN_ALIASES = {"hy4.1": "hy4"}
_DATE_SUFFIX = "0123456789"


@dataclass(frozen=True)
class DesignArenaSummary:
    """Compact Design Arena signal: the best (maximum) Elo and category count.

    The representative Elo is the maximum across rows; scoring maps it deterministically to 0-100
    with clamp((elo - 1000) / 7.0, 0, 100). No Elo leaves the signal absent (None).
    """

    best_elo: float | None
    categories: int
    rows: int = 0

    @property
    def elo(self) -> float | None:
        return self.best_elo


@dataclass(frozen=True)
class CapabilityFacts:
    """Raw benchmark signals of one model; None means unknown, never zero."""

    model: str = ""
    aa_intelligence: float | None = None
    aa_coding_agent: float | None = None
    terminal_bench: float | None = None
    terminal_bench_agent: str = ""
    terminal_bench_as_of: str = ""
    terminal_bench_benchmark: str = ""
    design_arena: DesignArenaSummary | None = None
    context: int | None = None
    inputs: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    raw: Any = field(default=None, compare=False, repr=False)

    @property
    def tb_agent(self) -> str:
        return self.terminal_bench_agent

    @property
    def terminal_bench_harness(self) -> str:
        return self.terminal_bench_agent

    @property
    def tb_as_of(self) -> str:
        return self.terminal_bench_as_of

    @property
    def terminal_bench_date(self) -> str:
        return self.terminal_bench_as_of

    @property
    def design_arena_elo(self) -> float | None:
        return None if self.design_arena is None else self.design_arena.best_elo

    @property
    def design_arena_categories(self) -> int:
        return 0 if self.design_arena is None else self.design_arena.categories

    def _signal(self, name: str) -> float | None:
        if name == "design_arena":
            return self._design_arena_score()
        return cast(
            float | None,
            {
                "aa_intelligence": self.aa_intelligence,
                "aa_coding_agent": self.aa_coding_agent,
                "terminal_bench": self.terminal_bench,
            }[name],
        )

    def _design_arena_score(self) -> float | None:
        if self.design_arena is None or self.design_arena.best_elo is None:
            return None
        elo = self.design_arena.best_elo
        return max(0.0, min(100.0, (elo - 1000.0) / 7.0))

    def _covered(self, weights: Mapping[str, float]) -> tuple[float, float, float]:
        """(weighted sum, available weight, total weight) over the signals present."""
        total_w = sum(weights.values())
        available_w = 0.0
        total = 0.0
        for name, weight in weights.items():
            value = self._signal(name)
            if value is None:
                continue
            available_w += weight
            total += weight * value
        return total, available_w, total_w

    def _coverage(self, weights: Mapping[str, float]) -> float:
        total_w = sum(weights.values())
        if total_w <= 0:
            return 0.0
        return self._covered(weights)[1] / total_w

    def _weighted(self, weights: Mapping[str, float]) -> float | None:
        total, available_w, total_w = self._covered(weights)
        if available_w <= 0 or total_w <= 0:
            return None
        coverage = available_w / total_w
        if coverage < MIN_COVERAGE:
            return None
        raw = total / available_w
        return raw * (SHRINK_FLOOR + SHRINK_SPAN * coverage)

    def role_coverage(self, role: str) -> float:
        """Share of the role's signal weights that are present, 0-1."""
        key = "main" if role == "leader" else role
        weights = ROLE_WEIGHTS.get(key)
        return 0.0 if weights is None else self._coverage(weights)

    def core_coverage(self) -> float:
        """Share of the shared coding/agentic weights that are present, 0-1."""
        return self._coverage(CORE_WEIGHTS)

    def role_score(self, role: str) -> float | None:
        """Role-fit score on a 0-100 scale (shrunk by missing-signal coverage), or None when
        coverage is below 0.5."""
        key = "main" if role == "leader" else role
        weights = ROLE_WEIGHTS.get(key)
        return None if weights is None else self._weighted(weights)

    def core_score(self) -> float | None:
        """Shared coding/agentic score for leader-worker and reviewer floors."""
        return self._weighted(CORE_WEIGHTS)

    def bench_text(self) -> str:
        """Compact neutral benchmark facts for the proposal list."""
        parts: list[str] = []
        if self.aa_intelligence is not None:
            parts.append(f"AA Intelligence {_number(self.aa_intelligence)} (best config)")
        if self.aa_coding_agent is not None:
            parts.append(f"AA Coding Agent {_number(self.aa_coding_agent)} (best config)")
        if self.terminal_bench is not None:
            label = self.terminal_bench_benchmark or "Terminal-Bench 4.1"
            detail = ", ".join(
                x for x in (self.terminal_bench_agent, self.terminal_bench_as_of) if x
            )
            suffix = f" ({detail})" if detail else ""
            parts.append(f"{label} {self.terminal_bench:.1f}%{suffix}")
        if self.design_arena is not None:
            if self.design_arena.best_elo is None:
                parts.append(f"Design Arena ({self.design_arena.categories} categories, no Elo)")
            else:
                parts.append(
                    f"Design Arena Elo {_number(self.design_arena.best_elo)} "
                    f"({self.design_arena.categories} categories)"
                )
        return "bench: " + ("; ".join(parts) if parts else "no verified benchmark score")

    def line(self) -> str:
        return self.bench_text()


def _number(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed and parsed not in (float("inf"), float("-inf")) else None


# -- OpenRouter cache ----------------------------------------------------------------------


def _base_key(raw_id: str) -> str:
    name = raw_id.strip()
    while name.startswith("~"):
        name = name[1:]
    if ":" in name:
        name = name.split(":", 1)[0]
    return name.lower()


def _clean_design(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry = cast(dict[str, Any], row)
        clean: dict[str, Any] = {}
        for key in ("arena", "category"):
            if isinstance(entry.get(key), str):
                clean[key] = entry[key]
        for key in ("elo", "win_rate", "rank"):
            value = _num(entry.get(key))
            if value is not None:
                clean[key] = value
        if clean:
            out.append(clean)
    return out


def _model_entry(raw: Mapping[str, Any]) -> dict[str, Any]:
    benchmarks_raw = raw.get("benchmarks")
    benchmarks_raw = benchmarks_raw if isinstance(benchmarks_raw, Mapping) else {}
    bm: dict[str, Any] = {}
    aa_raw = benchmarks_raw.get("artificial_analysis")
    if isinstance(aa_raw, Mapping):
        aa: dict[str, float | None] = {}
        for key in ("intelligence_index", "coding_agent_index"):
            aa[key] = _num(aa_raw.get(key))
        if any(v is not None for v in aa.values()):
            bm["artificial_analysis"] = aa
    design = _clean_design(benchmarks_raw.get("design_arena"))
    if design:
        bm["design_arena"] = design
    arch = raw.get("architecture")
    arch = arch if isinstance(arch, Mapping) else {}
    raw_inputs = arch.get("input_modalities") or raw.get("input_modalities")
    inputs = [str(x) for x in raw_inputs] if isinstance(raw_inputs, list | tuple) else []
    context = _num(raw.get("context_length", raw.get("context")))
    pricing_raw = raw.get("pricing")
    pricing: dict[str, Any] = {}
    if isinstance(pricing_raw, Mapping):
        for key in ("prompt", "completion", "input_cache_read"):
            if pricing_raw.get(key) is not None:
                pricing[key] = pricing_raw[key]
    entry: dict[str, Any] = {
        "benchmarks": bm,
        "context": int(context) if context is not None else None,
        "inputs": inputs,
    }
    if isinstance(raw.get("name"), str):
        entry["name"] = raw["name"]
    if pricing:
        entry["pricing"] = pricing
    return entry


def _cached_entry(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and compact one stored cache model entry; malformed parts become absent."""
    entry: dict[str, Any] = {}
    if isinstance(raw.get("name"), str):
        entry["name"] = raw["name"]
    bm: dict[str, Any] = {}
    benchmarks = raw.get("benchmarks")
    if isinstance(benchmarks, Mapping):
        aa_raw = benchmarks.get("artificial_analysis")
        if isinstance(aa_raw, Mapping):
            aa = {
                key: _num(aa_raw.get(key))
                for key in ("intelligence_index", "coding_agent_index")
            }
            if any(value is not None for value in aa.values()):
                bm["artificial_analysis"] = aa
        design = _clean_design(benchmarks.get("design_arena"))
        if design:
            bm["design_arena"] = design
    entry["benchmarks"] = bm
    context = _num(raw.get("context"))
    entry["context"] = int(context) if context is not None else None
    inputs_raw = raw.get("inputs")
    entry["inputs"] = (
        [str(x) for x in inputs_raw] if isinstance(inputs_raw, list | tuple) else []
    )
    pricing_raw = raw.get("pricing")
    if isinstance(pricing_raw, Mapping):
        pricing = {
            key: pricing_raw[key]
            for key in ("prompt", "completion", "input_cache_read")
            if pricing_raw.get(key) is not None
        }
        if pricing:
            entry["pricing"] = pricing
    return entry


def openrouter_from_json(data: Any) -> dict[str, dict[str, Any]] | None:
    """The stored model map, or None for anything that is not a cache of this version."""
    if not isinstance(data, Mapping):
        return None
    if data.get("version") != VERSION or not isinstance(data.get("models"), Mapping):
        return None
    models: dict[str, dict[str, Any]] = {}
    for key, value in data["models"].items():
        if isinstance(key, str) and isinstance(value, Mapping):
            models[key] = _cached_entry(value)
    return models


def load_openrouter(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or CACHE_FILE
    try:
        loaded = openrouter_from_json(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}
    return loaded or {}


def save_openrouter(models: Mapping[str, Any], path: Path | None = None) -> None:
    """Atomic, owner-only write of the compact catalog."""
    target = path or CACHE_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".openrouter-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(
                {
                    "version": VERSION,
                    "fetched": datetime.now(UTC).isoformat(timespec="seconds"),
                    "models": models,
                },
                out,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        os.chmod(temp, 0o600)
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _catalog_models(data: Any) -> dict[str, dict[str, Any]] | None:
    rows = data.get("data") if isinstance(data, Mapping) else None
    if not isinstance(rows, list):
        return None
    chosen: dict[str, tuple[tuple[int, int, int, int], dict[str, Any]]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        raw_id = row.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        key = _base_key(raw_id)
        if not key:
            continue
        entry = _model_entry(row)
        # Prefer the plain primary id over `~` aliases and `:variant` copies.
        rank = (
            1 if raw_id.strip().startswith("~") else 0,
            1 if ":" in raw_id else 0,
            0 if raw_id.strip().lower() == key else 1,
            index,
        )
        old = chosen.get(key)
        if old is None:
            chosen[key] = (rank, entry)
            continue
        if rank < old[0]:
            # Fill anything the new primary lacks from the old copy.
            merged = dict(entry)
            if not merged.get("benchmarks") and old[1].get("benchmarks"):
                merged["benchmarks"] = old[1]["benchmarks"]
            chosen[key] = (rank, merged)
        elif not old[1].get("benchmarks") and entry.get("benchmarks"):
            old[1]["benchmarks"] = entry["benchmarks"]
    return {key: entry for key, (_, entry) in chosen.items()}


async def refresh_openrouter(
    path: Path | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    url: str = OPENROUTER_URL,
    timeout: float = TIMEOUT_SECONDS,
) -> bool:
    """Fetch the OpenRouter catalog and store the compact cache; never deletes an old cache.

    Returns True when a new cache was written. Any network/parse/write failure leaves the
    existing file untouched and returns False.
    """
    try:
        async with (
            httpx.AsyncClient(timeout=timeout, transport=transport) as client,
            client.stream("GET", url) as response,
        ):
            response.raise_for_status()
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise ValueError("OpenRouter response exceeds the size cap")
                chunks.append(chunk)
        data: Any = json.loads(b"".join(chunks).decode("utf-8"))
        models = _catalog_models(data)
        if not models:
            return False
        save_openrouter(models, path)
    except Exception:  # network, malformed payload or disk: keep the old cache
        return False
    return True


# -- model name matching --------------------------------------------------------------------


def _name_tokens(model: str) -> tuple[str, ...]:
    base = model.rsplit("/", 1)[-1]
    tokens = [_TOKEN_ALIASES.get(t, t) for t in model_scorecard.name_tokens(base)]
    while tokens and tokens[-1].isdigit() and 4 <= len(tokens[-1]) <= 8:
        tokens.pop()  # a dated suffix such as -1214 / -20261214
    return tuple(tokens)


def _same_tokens(a: Sequence[str], b: Sequence[str]) -> bool:
    if not a or not b:
        return False
    if tuple(a) == tuple(b):
        return True
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    if len(shorter) == len(longer):
        return False
    prefix = longer[: len(longer) - len(shorter)]
    return tuple(longer[len(longer) - len(shorter) :]) == tuple(shorter) and all(
        tok in _VENDORS for tok in prefix
    )


def _matches(a: str, b: str) -> bool:
    return _same_tokens(_name_tokens(a), _name_tokens(b))


# -- loading and merging --------------------------------------------------------------------


def _same_model_tokens(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return _same_tokens(left, right)


def _later_score(old: Score | None, new: Score) -> bool:
    if old is None:
        return True
    old_rank = (old.as_of_kind == "entry", old.as_of if old.as_of_kind == "entry" else "")
    new_rank = (new.as_of_kind == "entry", new.as_of if new.as_of_kind == "entry" else "")
    return new_rank > old_rank


def _design_summary(rows: Iterable[Any]) -> DesignArenaSummary | None:
    clean = [row for row in rows if isinstance(row, Mapping)]
    elos = [v for row in clean if (v := _num(row.get("elo"))) is not None]
    categories = {str(row.get("category")) for row in clean if row.get("category")}
    if not elos and not categories:
        return None
    return DesignArenaSummary(max(elos) if elos else None, len(categories), len(clean))


@dataclass(frozen=True)
class _Record:
    key: str
    openrouter: Mapping[str, Any] | None = None
    card_rows: tuple[Score, ...] = ()
    card_model: str = ""


def _facts_from(record: _Record) -> CapabilityFacts:
    orow = record.openrouter or {}
    bm = orow.get("benchmarks") if isinstance(orow.get("benchmarks"), Mapping) else {}
    aa = bm.get("artificial_analysis") if isinstance(bm.get("artificial_analysis"), Mapping) else {}
    aa_i = _num(aa.get("intelligence_index")) if aa else None
    aa_c = _num(aa.get("coding_agent_index")) if aa else None
    sources: list[str] = []
    notes: list[str] = []
    if orow:
        sources.append("openrouter")
        if aa_i is not None or aa_c is not None:
            notes.append("Artificial Analysis indexes are best-config (OpenRouter)")
    rows = isinstance(bm.get("design_arena"), list) and bm["design_arena"] or []
    design = _design_summary(rows)
    tb: Score | None = None
    for row in record.card_rows:
        source = row.source.casefold()
        bench = row.benchmark.casefold()
        if "terminal-bench" in bench or source == "terminal-bench":
            if _later_score(tb, row):
                tb = row
        elif "artificial analysis intelligence index" in bench or source == "aa-intelligence":
            if aa_i is None:
                aa_i = row.score
                if "scorecard" not in sources:
                    sources.append("scorecard")
        elif ("coding agent index" in bench or source == "aa-coding-agent-index") and (
            aa_c is None
        ):
            aa_c = row.score
            if "scorecard" not in sources:
                sources.append("scorecard")
    if tb is not None and "scorecard" not in sources:
        sources.append("scorecard")
    inputs_raw = orow.get("inputs")
    inputs = tuple(str(x) for x in inputs_raw) if isinstance(inputs_raw, list) else ()
    context = orow.get("context")
    name = orow.get("name")
    alias = (
        str(name)
        if isinstance(name, str) and _name_tokens(name) != _name_tokens(record.key)
        else ""
    )
    return CapabilityFacts(
        model=record.key,
        aa_intelligence=aa_i,
        aa_coding_agent=aa_c,
        terminal_bench=tb.score if tb is not None else None,
        terminal_bench_agent=tb.agent if tb is not None else "",
        terminal_bench_as_of=tb.as_of if tb is not None else "",
        terminal_bench_benchmark=tb.benchmark if tb is not None else "",
        design_arena=design,
        context=int(context) if isinstance(context, int | float) else None,
        inputs=inputs,
        aliases=(alias,) if alias else (),
        sources=tuple(dict.fromkeys(sources)),
        notes=tuple(notes),
        raw={"openrouter": dict(orow), "scorecard": [r.as_json() for r in record.card_rows]},
    )


class Capabilities(Mapping[str, CapabilityFacts]):
    """Lookup of capability facts by model name (provider prefix and dated suffix tolerant)."""

    def __init__(self, facts: Iterable[CapabilityFacts] = ()) -> None:
        self._facts = tuple(facts)
        self._index: dict[tuple[str, ...], CapabilityFacts] = {}
        for fact in self._facts:
            for alias in (fact.model, *fact.aliases):
                key = _name_tokens(alias)
                if key and key not in self._index:
                    self._index[key] = fact

    def lookup(self, provider: str, model: str) -> CapabilityFacts | None:
        tokens = _name_tokens(model)
        direct = self._index.get(tokens)
        if direct is not None:
            return direct
        for key, fact in self._index.items():
            if _same_model_tokens(tokens, key):
                return fact
        return None

    def __getitem__(self, key: str) -> CapabilityFacts:
        model = key.rsplit("/", 1)[-1] if key.count("/") > 0 else key
        full = self.lookup("", key)
        if full is not None:
            return full
        found = self.lookup("", model)
        if found is None:
            raise KeyError(key)
        return found

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __iter__(self) -> Iterator[str]:
        return (fact.model for fact in self._facts)

    def __len__(self) -> int:
        return len(self._facts)


def _build_records(
    openrouter: Mapping[str, Mapping[str, Any]], card: Scorecard | None
) -> list[_Record]:
    records: list[_Record] = []
    used_rows: set[int] = set()
    card_rows = list(card.rows) if card is not None else []
    for key, entry in openrouter.items():
        name = entry.get("name") if isinstance(entry.get("name"), str) else ""
        tokens = [_name_tokens(key)] + ([_name_tokens(name)] if name else [])
        matched: list[Score] = []
        for index, row in enumerate(card_rows):
            if index in used_rows:
                continue
            row_tokens = _name_tokens(row.model)
            if any(_same_model_tokens(t, row_tokens) for t in tokens):
                matched.append(row)
                used_rows.add(index)
        records.append(_Record(key=key, openrouter=entry, card_rows=tuple(matched)))
    by_tokens: dict[tuple[str, ...], list[Score]] = {}
    for index, row in enumerate(card_rows):
        if index in used_rows:
            continue
        tokens = _name_tokens(row.model)
        by_tokens.setdefault(tokens, []).append(row)
    for rows in by_tokens.values():
        records.append(
            _Record(key=rows[0].model, card_rows=tuple(rows), card_model=rows[0].model)
        )
    return records


_LOAD_CARD = object()


def load_capabilities(
    path: Path | None = None,
    card: object = _LOAD_CARD,
    *,
    scorecard_path: Path | None = None,
) -> Capabilities:
    """Merge the OpenRouter cache and the scorecard cache into a lookup.

    `card` overrides the stored scorecard for tests (`None` means no scorecard; omitted reads
    `model_scorecard.load_cache()`). `path` overrides the OpenRouter cache path.
    """
    openrouter = load_openrouter(path)
    chosen: Scorecard | None
    if card is _LOAD_CARD:
        chosen = model_scorecard.load_cache(scorecard_path)
    else:
        chosen = cast(Scorecard | None, card)
    records = _build_records(openrouter, chosen)
    return Capabilities(_facts_from(record) for record in records)
