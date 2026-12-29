"""Versioned, checked-in capability snapshot for the scenario laboratory.

The snapshot is generated from the local OpenRouter catalog cache and the scorecard cache
(`~/.openhood/...`) by a scratch script; only this compact JSON and its loader live in the
repository. It records raw model signals, price/context/inputs, and per-signal evidence
(source, URL, date). Models absent from the snapshot have no verified benchmarks and no
role-fit score — the lab never fills them with synthetic numbers.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from openhood.core.capability import CapabilityFacts, DesignArenaSummary

DATA_DIR = Path(__file__).parent / "data"
SNAPSHOT_FILE = DATA_DIR / "capability_snapshot.json"
VERSION = 1


class SnapshotError(ValueError):
    """The checked-in capability snapshot is missing or malformed."""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _inputs(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str) and item)


def _price(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, dict):
        return None
    fresh = _number(value.get("input"))
    cached = _number(value.get("cached"))
    out = _number(value.get("output"))
    if fresh is None or out is None:
        return None
    return (fresh, fresh if cached is None else cached, out)


@dataclass(frozen=True)
class SnapshotModel:
    model_id: str
    source_model: str
    source_name: str
    signals: dict[str, Any] = field(default_factory=lambda: {})
    context: int | None = None
    inputs: tuple[str, ...] = ()
    price: tuple[float, float, float] | None = None
    sources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    evidence: tuple[dict[str, Any], ...] = ()

    @property
    def aa_intelligence(self) -> float | None:
        return _number(self.signals.get("aa_intelligence"))

    @property
    def aa_coding_agent(self) -> float | None:
        return _number(self.signals.get("aa_coding_agent"))

    @property
    def terminal_bench(self) -> float | None:
        return _number(self.signals.get("terminal_bench"))

    @property
    def terminal_bench_agent(self) -> str:
        value = self.signals.get("terminal_bench_agent")
        return value if isinstance(value, str) else ""

    @property
    def terminal_bench_as_of(self) -> str:
        value = self.signals.get("terminal_bench_as_of")
        return value if isinstance(value, str) else ""

    @property
    def terminal_bench_benchmark(self) -> str:
        value = self.signals.get("terminal_bench_benchmark")
        return value if isinstance(value, str) else ""

    @property
    def design_arena_elo(self) -> float | None:
        return _number(self.signals.get("design_arena_elo"))

    @property
    def design_arena_categories(self) -> int:
        value = self.signals.get("design_arena_categories")
        if isinstance(value, bool) or not isinstance(value, int | float):
            return 0
        return int(value)

    @property
    def design_arena_rows(self) -> int:
        value = self.signals.get("design_arena_rows")
        if isinstance(value, bool) or not isinstance(value, int | float):
            return 0
        return int(value)

    @property
    def has_bench(self) -> bool:
        return any(
            value is not None
            for value in (
                self.aa_intelligence,
                self.aa_coding_agent,
                self.terminal_bench,
                self.design_arena_elo,
            )
        )

    def design_arena(self) -> DesignArenaSummary | None:
        if self.design_arena_elo is None and self.design_arena_categories == 0:
            return None
        return DesignArenaSummary(
            self.design_arena_elo, self.design_arena_categories, self.design_arena_rows
        )

    def facts(self) -> CapabilityFacts:
        """Real `CapabilityFacts` for this snapshot row (core scoring logic runs on it)."""
        return CapabilityFacts(
            model=self.model_id,
            aa_intelligence=self.aa_intelligence,
            aa_coding_agent=self.aa_coding_agent,
            terminal_bench=self.terminal_bench,
            terminal_bench_agent=self.terminal_bench_agent,
            terminal_bench_as_of=self.terminal_bench_as_of,
            terminal_bench_benchmark=self.terminal_bench_benchmark,
            design_arena=self.design_arena(),
            context=self.context,
            inputs=self.inputs,
            sources=self.sources,
            notes=self.notes,
        )


@dataclass(frozen=True)
class Snapshot:
    version: int
    captured_at: str
    sources: dict[str, Any]
    models: dict[str, SnapshotModel]

    def lookup(self, model_id: str) -> SnapshotModel | None:
        return self.models.get(model_id)

    def metadata(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "captured_at": self.captured_at,
            "sources": self.sources,
            "model_count": len(self.models),
            "models": sorted(self.models),
        }


def _parse_model(model_id: str, raw: Any) -> SnapshotModel:
    if not isinstance(raw, dict):
        raise SnapshotError(f"models.{model_id}: expected an object")
    entry = cast(dict[str, Any], raw)
    signals_raw = entry.get("signals")
    if not isinstance(signals_raw, dict):
        raise SnapshotError(f"models.{model_id}.signals: expected an object")
    evidence_raw = entry.get("evidence", [])
    evidence = (
        tuple(cast(dict[str, Any], item) for item in evidence_raw if isinstance(item, dict))
        if isinstance(evidence_raw, list)
        else ()
    )
    context = entry.get("context")
    return SnapshotModel(
        model_id=model_id,
        source_model=str(entry.get("source_model", "")),
        source_name=str(entry.get("source_name", "")),
        signals=dict(cast(dict[str, Any], signals_raw)),
        context=int(context)
        if isinstance(context, int | float) and not isinstance(context, bool)
        else None,
        inputs=_inputs(entry.get("inputs")),
        price=_price(entry.get("price_usd_per_million")),
        sources=_inputs(entry.get("sources")),
        notes=_inputs(entry.get("notes")),
        evidence=evidence,
    )


def snapshot_from_json(data: Any) -> Snapshot:
    if not isinstance(data, dict):
        raise SnapshotError("capability_snapshot: expected a JSON object")
    raw = cast(dict[str, Any], data)
    if raw.get("version") != VERSION:
        raise SnapshotError(f"capability_snapshot.version: expected {VERSION}")
    captured_at = raw.get("captured_at")
    if not isinstance(captured_at, str) or not captured_at:
        raise SnapshotError("capability_snapshot.captured_at: expected a timestamp string")
    sources = raw.get("sources")
    if not isinstance(sources, dict):
        raise SnapshotError("capability_snapshot.sources: expected an object")
    models_raw = raw.get("models")
    if not isinstance(models_raw, dict):
        raise SnapshotError("capability_snapshot.models: expected an object")
    models = {
        str(model_id): _parse_model(str(model_id), entry)
        for model_id, entry in cast(dict[str, Any], models_raw).items()
    }
    return Snapshot(
        version=VERSION,
        captured_at=captured_at,
        sources=dict(cast(dict[str, Any], sources)),
        models=models,
    )


def load_snapshot(path: Path | None = None) -> Snapshot:
    source = path or SNAPSHOT_FILE
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"{source.name}: {exc}") from exc
    return snapshot_from_json(data)


__all__ = [
    "SNAPSHOT_FILE",
    "Snapshot",
    "SnapshotError",
    "SnapshotModel",
    "load_snapshot",
    "snapshot_from_json",
]
