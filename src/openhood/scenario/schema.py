"""Scenario data model: provider/plan profiles and fixed-count scenario files.

Data is declarative TOML under `data/`; this module only parses and validates it. No network,
no credentials, no paths outside the package. Provider ids must be synthetic and must not
collide with the real providers in `llm/providers.py`.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from openhood.core.roles import CREW_ROLES
from openhood.llm import live_plans, providers
from openhood.scenario.snapshot import Snapshot, SnapshotModel, load_snapshot

DATA_DIR = Path(__file__).parent / "data"
MODELS_FILE = DATA_DIR / "models.toml"
PROVIDERS_FILE = DATA_DIR / "providers.toml"
SCENARIOS_DIR = DATA_DIR / "scenarios"
SYNTHETIC_PREFIX = "sim-"
CAPABILITY_MODES = ("hybrid", "synthetic")
HANDOVER_STAGES = ("none", "start_held", "mid_task_simulated")

# Captured at import time so validating inside an open world cannot accept a real provider id
# that the world temporarily overlaid.
REAL_PROVIDER_IDS = frozenset(providers.PROVIDERS)
KINDS = ("subscription", "metered", "local")
USAGE_SOURCES = ("endpoint", "headers", "learned", "metered", "none")
_ACTION_ROLES = ("main", *CREW_ROLES)
_SPAN = re.compile(r"^(\d+(?:\.\d+)?)([mhdw])$")
_MAX_PROVIDERS = 3
_UNITS = {"m": 60.0, "h": 3600.0, "d": 86_400.0, "w": 604_800.0}


class ScenarioError(ValueError):
    """Invalid scenario or profile data."""


def _obj(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScenarioError(f"{where}: expected a table")
    return cast(dict[str, Any], value)


def _only(raw: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ScenarioError(f"{where}: unknown key(s): {', '.join(unknown)}")


def _text(raw: dict[str, Any], key: str, where: str, default: str | None = None) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ScenarioError(f"{where}.{key}: expected a non-empty string")
    return value.strip()


def _optional_text(raw: dict[str, Any], key: str, where: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise ScenarioError(f"{where}.{key}: expected a string")
    return value


def _bool(raw: dict[str, Any], key: str, where: str, default: bool = False) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ScenarioError(f"{where}.{key}: expected true or false")
    return value


def _number(
    raw: dict[str, Any], key: str, where: str, default: float | None = None
) -> float | None:
    value = raw.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ScenarioError(f"{where}.{key}: expected a number")
    return float(value)


def _positive(value: float | None, where: str) -> float | None:
    if value is not None and value <= 0:
        raise ScenarioError(f"{where}: expected a positive number")
    return value


def _strings(
    raw: dict[str, Any], key: str, where: str, default: tuple[str, ...] = ()
) -> tuple[str, ...]:
    value = raw.get(key, list(default))
    items = cast(list[Any], value) if isinstance(value, list) else []
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in items):
        raise ScenarioError(f"{where}.{key}: expected a list of non-empty strings")
    return tuple(v.strip() for v in cast(list[str], value))


@dataclass(frozen=True)
class BenchSpec:
    aa_intelligence: float | None = None
    aa_coding_agent: float | None = None
    terminal_bench: float | None = None
    terminal_bench_agent: str = "synthetic-lab"
    terminal_bench_as_of: str = "2026-12-29"
    terminal_bench_benchmark: str = "Terminal-Bench 4.1 (lab)"
    design_arena_elo: float | None = None
    design_arena_categories: int = 0


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    family: str = ""
    release_date: str = ""
    description: str = ""
    price: tuple[float, float, float] | None = None
    context: int | None = None
    inputs: tuple[str, ...] | None = None
    efforts: tuple[str, ...] = ()
    training: bool = False
    synthetic: bool = False
    bench: BenchSpec = field(default_factory=BenchSpec)
    bench_source: str = ""  # "snapshot" | "synthetic-scenario" | ""
    snapshot_model: str = ""
    evidence: tuple[dict[str, Any], ...] = ()

    @property
    def has_bench(self) -> bool:
        b = self.bench
        return any(
            v is not None
            for v in (b.aa_intelligence, b.aa_coding_agent, b.terminal_bench, b.design_arena_elo)
        )

    @property
    def has_verified_bench(self) -> bool:
        return self.bench_source == "snapshot" and self.has_bench


@dataclass(frozen=True)
class PlanWindowSpec:
    label: str
    span: str
    share: float | None = None


@dataclass(frozen=True)
class ProviderProfile:
    id: str
    label: str
    plan: str
    kind: Literal["subscription", "metered", "local"]
    monthly_usd: float | None = None
    pool_usd: float | None = None
    windows: tuple[PlanWindowSpec, ...] = ()
    models: tuple[str, ...] = ()
    allowances: dict[str, float] = field(default_factory=lambda: {})
    unlimited_models: tuple[str, ...] = ()
    tiers: dict[str, str] = field(default_factory=lambda: {})
    efforts: tuple[str, ...] = ()
    local: bool = False
    usage: str = "none"
    uncertain: bool = False
    entitlement: str = ""
    default_model: str = ""
    notes: str = ""


@dataclass(frozen=True)
class WindowUse:
    label: str
    used_pct: float | None
    resets_in: str = ""

    def resets_at(self, now: datetime) -> datetime | None:
        return add_duration(now, self.resets_in) if self.resets_in else None


@dataclass(frozen=True)
class ScenarioProvider:
    profile: str
    windows: tuple[WindowUse, ...] = ()


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    now: datetime
    providers: dict[str, ScenarioProvider]
    web: bool = False
    tier: str = "go"
    held: tuple[str, ...] = ()
    main: str | None = None
    fallbacks: dict[str, str] = field(default_factory=lambda: {})
    roles: dict[str, str] = field(default_factory=lambda: {})
    fallback_policy: dict[str, Any] = field(default_factory=lambda: {})
    handover_stage: str = "none"
    mid_task_failure: tuple[str, ...] = ()
    capability_mode: str = "hybrid"
    tags: tuple[str, ...] = ()
    notes: str = ""


def add_duration(now: datetime, text: str) -> datetime:
    """`30m`, `4h`, `2d`, `1w` from a fixed reference time."""
    found = _SPAN.match(text.strip())
    if not found:
        raise ScenarioError(f"resets_in '{text}': expected a duration like 30m, 4h, 2d or 1w")
    amount, unit = float(found.group(1)), found.group(2)
    if amount <= 0:
        raise ScenarioError(f"resets_in '{text}': expected a positive duration")
    return now + timedelta(seconds=amount * _UNITS[unit])


def _parse_sim_price(raw: dict[str, Any], where: str) -> tuple[float, float, float] | None:
    price_raw = raw.get("price")
    if price_raw is None:
        return None
    entry = _obj(price_raw, f"{where}.price")
    _only(entry, {"input", "cached", "output"}, f"{where}.price")
    fresh = _number(entry, "input", f"{where}.price")
    out = _number(entry, "output", f"{where}.price")
    cached = _number(entry, "cached", f"{where}.price", fresh)
    if fresh is None or out is None or cached is None:
        raise ScenarioError(f"{where}.price: input and output are required")
    if min(fresh, cached, out) < 0:
        raise ScenarioError(f"{where}.price: prices must not be negative")
    return (fresh, cached, out)


def _parse_sim_bench(raw: dict[str, Any], where: str) -> BenchSpec:
    bench_raw = raw.get("bench")
    if bench_raw is None:
        return BenchSpec()
    entry = _obj(bench_raw, f"{where}.bench")
    _only(
        entry,
        {
            "aa_intelligence",
            "aa_coding_agent",
            "terminal_bench",
            "terminal_bench_agent",
            "terminal_bench_as_of",
            "terminal_bench_benchmark",
            "design_arena_elo",
            "design_arena_categories",
        },
        f"{where}.bench",
    )
    categories = _number(entry, "design_arena_categories", f"{where}.bench", 0.0) or 0.0
    if categories < 0 or categories != int(categories):
        raise ScenarioError(f"{where}.bench.design_arena_categories: expected a whole number")
    return BenchSpec(
        aa_intelligence=_number(entry, "aa_intelligence", f"{where}.bench"),
        aa_coding_agent=_number(entry, "aa_coding_agent", f"{where}.bench"),
        terminal_bench=_number(entry, "terminal_bench", f"{where}.bench"),
        terminal_bench_agent=_optional_text(entry, "terminal_bench_agent", f"{where}.bench")
        or "synthetic-lab",
        terminal_bench_as_of=_optional_text(entry, "terminal_bench_as_of", f"{where}.bench")
        or "2026-12-29",
        terminal_bench_benchmark=_optional_text(entry, "terminal_bench_benchmark", f"{where}.bench")
        or "Terminal-Bench 4.1 (lab)",
        design_arena_elo=_number(entry, "design_arena_elo", f"{where}.bench"),
        design_arena_categories=int(categories),
    )


def _bench_from_snapshot(snap: SnapshotModel) -> BenchSpec:
    return BenchSpec(
        aa_intelligence=snap.aa_intelligence,
        aa_coding_agent=snap.aa_coding_agent,
        terminal_bench=snap.terminal_bench,
        terminal_bench_agent=snap.terminal_bench_agent,
        terminal_bench_as_of=snap.terminal_bench_as_of,
        terminal_bench_benchmark=snap.terminal_bench_benchmark,
        design_arena_elo=snap.design_arena_elo,
        design_arena_categories=snap.design_arena_categories,
    )


def _parse_model(model_id: str, raw: dict[str, Any], snapshot: Snapshot | None = None) -> ModelSpec:
    where = f"models.{model_id}"
    _only(
        raw,
        {
            "name",
            "family",
            "release_date",
            "description",
            "price",
            "context",
            "inputs",
            "efforts",
            "training",
            "synthetic",
            "bench",
        },
        where,
    )
    is_sim = model_id.startswith(SYNTHETIC_PREFIX)
    if not is_sim:
        forbidden = sorted(set(raw) & {"price", "context", "inputs", "bench"})
        if forbidden:
            raise ScenarioError(
                f"{where}: real-named models load facts from the capability snapshot; "
                f"remove {', '.join(forbidden)}"
            )
    price: tuple[float, float, float] | None = None
    context: int | None = None
    inputs: tuple[str, ...] | None = None
    bench = BenchSpec()
    bench_source = ""
    snapshot_model = ""
    evidence: tuple[dict[str, Any], ...] = ()
    if is_sim:
        price = _parse_sim_price(raw, where)
        context_num = _number(raw, "context", where)
        if context_num is not None and (context_num <= 0 or context_num != int(context_num)):
            raise ScenarioError(f"{where}.context: expected a positive whole number")
        context = int(context_num) if context_num is not None else None
        inputs_raw = raw.get("inputs")
        if inputs_raw is not None:
            input_items = cast(list[Any], inputs_raw) if isinstance(inputs_raw, list) else []
            if not isinstance(inputs_raw, list) or any(
                not isinstance(v, str) or not v for v in input_items
            ):
                raise ScenarioError(f"{where}.inputs: expected a list of input kinds")
            inputs = tuple(v.strip().lower() for v in cast(list[str], inputs_raw))
        bench = _parse_sim_bench(raw, where)
        if any(
            v is not None
            for v in (
                bench.aa_intelligence,
                bench.aa_coding_agent,
                bench.terminal_bench,
                bench.design_arena_elo,
            )
        ):
            bench_source = "synthetic-scenario"
            evidence = (
                {
                    "source": "synthetic-scenario",
                    "note": "illustrative lab profile; not verified third-party data",
                },
            )
    else:
        docs = snapshot if snapshot is not None else load_snapshot()
        snap = docs.lookup(model_id)
        if snap is not None:
            price = snap.price
            context = snap.context
            inputs = snap.inputs or None
            bench = _bench_from_snapshot(snap)
            snapshot_model = snap.source_model
            evidence = snap.evidence
            if snap.has_bench:
                bench_source = "snapshot"
    return ModelSpec(
        id=model_id,
        name=_text(raw, "name", where, model_id),
        family=_optional_text(raw, "family", where),
        release_date=_optional_text(raw, "release_date", where),
        description=_optional_text(raw, "description", where),
        price=price,
        context=context,
        inputs=inputs,
        efforts=_strings(raw, "efforts", where),
        training=_bool(raw, "training", where),
        synthetic=is_sim,
        bench=bench,
        bench_source=bench_source,
        snapshot_model=snapshot_model,
        evidence=evidence,
    )


def load_models(path: Path | None = None, snapshot: Snapshot | None = None) -> dict[str, ModelSpec]:
    source = path or MODELS_FILE
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ScenarioError(f"{source.name}: {exc}") from exc
    _only(raw, {"models"}, source.name)
    models = _obj(raw.get("models"), "models")
    docs = snapshot if snapshot is not None else load_snapshot()
    out = {
        model_id: _parse_model(model_id, _obj(entry, f"models.{model_id}"), docs)
        for model_id, entry in models.items()
    }
    for model_id, model in out.items():
        if not model_id.startswith(SYNTHETIC_PREFIX) and model.bench_source == "synthetic-scenario":
            raise ScenarioError(
                f"models.{model_id}: synthetic bench is only allowed for {SYNTHETIC_PREFIX}* models"
            )
    return out


def _parse_profile(
    profile_id: str, raw: dict[str, Any], models: dict[str, ModelSpec]
) -> ProviderProfile:
    where = f"providers.{profile_id}"
    if profile_id in REAL_PROVIDER_IDS:
        raise ScenarioError(f"{where}: real provider ids are forbidden in scenarios")
    _only(
        raw,
        {
            "label",
            "plan",
            "kind",
            "monthly_usd",
            "pool_usd",
            "usage",
            "uncertain",
            "entitlement",
            "windows",
            "models",
            "allowances",
            "unlimited_models",
            "tiers",
            "efforts",
            "local",
            "default_model",
            "notes",
        },
        where,
    )
    kind = _text(raw, "kind", where)
    if kind not in KINDS:
        raise ScenarioError(f"{where}.kind: expected one of {', '.join(KINDS)}")
    usage = _text(raw, "usage", where, "none")
    if usage not in USAGE_SOURCES:
        raise ScenarioError(f"{where}.usage: expected one of {', '.join(USAGE_SOURCES)}")
    model_ids = _strings(raw, "models", where)
    if not model_ids:
        raise ScenarioError(f"{where}.models: at least one model is required")
    if len(set(model_ids)) != len(model_ids):
        raise ScenarioError(f"{where}.models: duplicate model id")
    for model_id in model_ids:
        if model_id not in models:
            raise ScenarioError(f"{where}.models: unknown model '{model_id}'")
    windows_raw = raw.get("windows", [])
    if not isinstance(windows_raw, list):
        raise ScenarioError(f"{where}.windows: expected a list")
    windows: list[PlanWindowSpec] = []
    labels: set[str] = set()
    for index, item in enumerate(cast(list[Any], windows_raw)):
        entry = _obj(item, f"{where}.windows[{index}]")
        _only(entry, {"label", "span", "share"}, f"{where}.windows[{index}]")
        label = _text(entry, "label", f"{where}.windows[{index}]")
        span = _text(entry, "span", f"{where}.windows[{index}]")
        if label in labels:
            raise ScenarioError(f"{where}.windows: duplicate label '{label}'")
        labels.add(label)
        if not re.match(r"^\d+(?:\.\d+)?[hdw]$", span):
            raise ScenarioError(
                f"{where}.windows[{index}].span: expected a length like 5h, 7d or 4w"
            )
        share = _number(entry, "share", f"{where}.windows[{index}]")
        if share is not None and not 0 < share <= 1:
            raise ScenarioError(f"{where}.windows[{index}].share: expected (0, 1]")
        windows.append(PlanWindowSpec(label, span, share))
    allowances_raw = raw.get("allowances", {})
    if not isinstance(allowances_raw, dict):
        raise ScenarioError(f"{where}.allowances: expected a table")
    allowances: dict[str, float] = {}
    for model_id, amount in cast(dict[str, Any], allowances_raw).items():
        if model_id not in model_ids:
            raise ScenarioError(f"{where}.allowances: '{model_id}' is not in models")
        if isinstance(amount, bool) or not isinstance(amount, int | float) or amount <= 0:
            raise ScenarioError(f"{where}.allowances.{model_id}: expected a positive number")
        allowances[model_id] = float(amount)
    unlimited = _strings(raw, "unlimited_models", where)
    for model_id in unlimited:
        if model_id not in model_ids:
            raise ScenarioError(f"{where}.unlimited_models: '{model_id}' is not in models")
        if model_id in allowances:
            raise ScenarioError(f"{where}: '{model_id}' is both unlimited and allowance-capped")
    tiers_raw = raw.get("tiers", {})
    if not isinstance(tiers_raw, dict):
        raise ScenarioError(f"{where}.tiers: expected a table")
    tiers = {str(k): str(v) for k, v in cast(dict[str, Any], tiers_raw).items()}
    if tiers:
        if set(tiers) != {"strong", "balanced", "cheap"}:
            raise ScenarioError(f"{where}.tiers: expected strong, balanced and cheap")
        for name, model_id in tiers.items():
            if model_id not in model_ids:
                raise ScenarioError(f"{where}.tiers.{name}: '{model_id}' is not in models")
    local = _bool(raw, "local", where, kind == "local")
    if local != (kind == "local"):
        raise ScenarioError(f"{where}.local: must match kind == 'local'")
    default_model = _optional_text(raw, "default_model", where) or model_ids[0]
    if default_model not in model_ids:
        raise ScenarioError(f"{where}.default_model: '{default_model}' is not in models")
    return ProviderProfile(
        id=profile_id,
        label=_text(raw, "label", where, profile_id),
        plan=_text(raw, "plan", where),
        kind=kind,
        monthly_usd=_positive(_number(raw, "monthly_usd", where), f"{where}.monthly_usd"),
        pool_usd=_positive(_number(raw, "pool_usd", where), f"{where}.pool_usd"),
        windows=tuple(windows),
        models=model_ids,
        allowances=allowances,
        unlimited_models=unlimited,
        tiers=tiers,
        efforts=_strings(raw, "efforts", where),
        local=local,
        usage=usage,
        uncertain=_bool(raw, "uncertain", where),
        entitlement=_optional_text(raw, "entitlement", where),
        default_model=default_model,
        notes=_optional_text(raw, "notes", where),
    )


def load_providers(
    path: Path | None = None, models: dict[str, ModelSpec] | None = None
) -> dict[str, ProviderProfile]:
    source = path or PROVIDERS_FILE
    known = load_models() if models is None else models
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ScenarioError(f"{source.name}: {exc}") from exc
    _only(raw, {"providers"}, source.name)
    entries = _obj(raw.get("providers"), "providers")
    return {
        profile_id: _parse_profile(profile_id, _obj(entry, f"providers.{profile_id}"), known)
        for profile_id, entry in entries.items()
    }


def _parse_now(raw: dict[str, Any], where: str) -> datetime:
    value = raw.get("now")
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ScenarioError(f"{where}.now: {exc}") from exc
    else:
        raise ScenarioError(f"{where}.now: expected an ISO-8601 timestamp")
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def _split_target(label: str) -> tuple[str, str, str | None]:
    body, _, effort = label.strip().partition("#")
    provider, separator, model = body.partition("/")
    if not separator or not provider or not model:
        raise ScenarioError(f"'{label}': expected provider/model or provider/model#effort")
    return provider, model, effort.strip() or None


def _parse_fallback_policy(raw: Any, where: str) -> dict[str, Any]:
    if raw is None:
        return {}
    entry = _obj(raw, f"{where}.fallback_policy")
    _only(
        entry,
        {"enabled", "allow_metered", "allow_cross_provider_data", "max_cost_usd"},
        f"{where}.fallback_policy",
    )
    out: dict[str, Any] = {}
    for key in ("enabled", "allow_metered", "allow_cross_provider_data"):
        if key in entry:
            out[key] = _bool(entry, key, f"{where}.fallback_policy")
    if "max_cost_usd" in entry:
        value = entry["max_cost_usd"]
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ScenarioError(f"{where}.fallback_policy.max_cost_usd: expected a number")
            if value <= 0:
                raise ScenarioError(
                    f"{where}.fallback_policy.max_cost_usd: expected a positive number"
                )
            out["max_cost_usd"] = float(value)
    return out


def _parse_scenario(
    raw: dict[str, Any],
    profiles: dict[str, ProviderProfile],
    name: str,
    models: dict[str, ModelSpec] | None = None,
) -> Scenario:
    where = "scenario"
    _only(
        raw,
        {
            "name",
            "description",
            "now",
            "web",
            "tier",
            "providers",
            "held",
            "main",
            "fallbacks",
            "roles",
            "fallback_policy",
            "handover_stage",
            "mid_task_failure",
            "capability_mode",
            "tags",
            "notes",
        },
        where,
    )
    capability_mode = _text(raw, "capability_mode", where, "hybrid")
    if capability_mode not in CAPABILITY_MODES:
        raise ScenarioError(
            f"{where}.capability_mode: expected one of {', '.join(CAPABILITY_MODES)}"
        )
    handover_stage = _text(raw, "handover_stage", where, "none")
    if handover_stage not in HANDOVER_STAGES:
        raise ScenarioError(f"{where}.handover_stage: expected one of {', '.join(HANDOVER_STAGES)}")
    providers_raw = _obj(raw.get("providers"), f"{where}.providers")
    if not 1 <= len(providers_raw) <= _MAX_PROVIDERS:
        raise ScenarioError(f"{where}.providers: expected 1..{_MAX_PROVIDERS} providers")
    providers_out: dict[str, ScenarioProvider] = {}
    for provider_id, item in providers_raw.items():
        if provider_id in REAL_PROVIDER_IDS:
            raise ScenarioError(f"{where}.providers: real provider id '{provider_id}' is forbidden")
        if provider_id not in profiles:
            raise ScenarioError(f"{where}.providers: unknown provider profile '{provider_id}'")
        profile = profiles[provider_id]
        entry = _obj(item, f"{where}.providers.{provider_id}")
        _only(entry, {"windows"}, f"{where}.providers.{provider_id}")
        windows_raw = entry.get("windows", [])
        if not isinstance(windows_raw, list):
            raise ScenarioError(f"{where}.providers.{provider_id}.windows: expected a list")
        allowed_labels = {w.label for w in profile.windows}
        seen: set[str] = set()
        windows: list[WindowUse] = []
        for index, window in enumerate(cast(list[Any], windows_raw)):
            w = _obj(window, f"{where}.providers.{provider_id}.windows[{index}]")
            win_where = f"{where}.providers.{provider_id}.windows[{index}]"
            _only(w, {"label", "used_pct", "resets_in"}, win_where)
            label = _text(w, "label", win_where)
            if label not in allowed_labels:
                raise ScenarioError(
                    f"{win_where}.label: '{label}' is not a plan window of {provider_id}"
                )
            if label in seen:
                raise ScenarioError(f"{win_where}.label: duplicate window '{label}'")
            seen.add(label)
            used = _number(w, "used_pct", win_where)
            if used is None or not 0 <= used <= 200:
                raise ScenarioError(f"{win_where}.used_pct: expected a number in 0..200")
            resets = _optional_text(w, "resets_in", win_where)
            if resets:
                add_duration(_parse_now(raw, where), resets)  # validate format early
            windows.append(WindowUse(label, used, resets))
        providers_out[provider_id] = ScenarioProvider(profile=provider_id, windows=tuple(windows))

    held = _strings(raw, "held", where)
    for provider_id in held:
        if provider_id not in providers_out:
            raise ScenarioError(f"{where}.held: '{provider_id}' is not a scenario provider")

    mid_task_failure = _strings(raw, "mid_task_failure", where)
    for provider_id in mid_task_failure:
        if provider_id not in providers_out:
            raise ScenarioError(
                f"{where}.mid_task_failure: '{provider_id}' is not a scenario provider"
            )
    if mid_task_failure and handover_stage != "mid_task_simulated":
        raise ScenarioError(
            f"{where}.mid_task_failure: only allowed with handover_stage = 'mid_task_simulated'"
        )
    if handover_stage == "mid_task_simulated" and not mid_task_failure:
        raise ScenarioError(
            f"{where}.mid_task_failure: required for handover_stage = 'mid_task_simulated'"
        )

    if capability_mode != "synthetic":
        for provider_id in providers_out:
            for model_id in profiles[provider_id].models:
                if model_id.startswith(SYNTHETIC_PREFIX):
                    raise ScenarioError(
                        f"{where}.providers.{provider_id}: synthetic model '{model_id}' is only "
                        'allowed with capability_mode = "synthetic"'
                    )

    main_label = raw.get("main")
    if main_label is not None:
        if not isinstance(main_label, str):
            raise ScenarioError(f"{where}.main: expected provider/model#effort")
        provider_id, model_id, effort = _split_target(main_label)
        _check_target(
            providers_out, profiles, provider_id, model_id, effort, f"{where}.main", models
        )

    fallbacks_raw = raw.get("fallbacks", {})
    if not isinstance(fallbacks_raw, dict):
        raise ScenarioError(f"{where}.fallbacks: expected a table")
    fallbacks: dict[str, str] = {}
    for role, label in cast(dict[str, Any], fallbacks_raw).items():
        if role not in _ACTION_ROLES:
            raise ScenarioError(
                f"{where}.fallbacks.{role}: unknown role (known: {', '.join(_ACTION_ROLES)})"
            )
        if not isinstance(label, str):
            raise ScenarioError(f"{where}.fallbacks.{role}: expected provider/model#effort")
        provider_id, model_id, effort = _split_target(label)
        _check_target(
            providers_out,
            profiles,
            provider_id,
            model_id,
            effort,
            f"{where}.fallbacks.{role}",
            models,
        )
        fallbacks[role] = label.strip()

    roles_raw = raw.get("roles", {})
    if not isinstance(roles_raw, dict):
        raise ScenarioError(f"{where}.roles: expected a table")
    role_targets: dict[str, str] = {}
    for role, label in cast(dict[str, Any], roles_raw).items():
        if role not in CREW_ROLES:
            raise ScenarioError(
                f"{where}.roles.{role}: unknown role (known: {', '.join(CREW_ROLES)})"
            )
        if not isinstance(label, str):
            raise ScenarioError(f"{where}.roles.{role}: expected provider/model#effort")
        provider_id, model_id, effort = _split_target(label)
        _check_target(
            providers_out,
            profiles,
            provider_id,
            model_id,
            effort,
            f"{where}.roles.{role}",
            models,
        )
        role_targets[role] = label.strip()

    tier = _text(raw, "tier", where, "go")
    if tier not in live_plans.TIERS:
        raise ScenarioError(f"{where}.tier: expected one of {', '.join(live_plans.TIERS)}")
    fallback_policy = _parse_fallback_policy(raw.get("fallback_policy"), where)
    return Scenario(
        name=_text(raw, "name", where, name),
        description=_text(raw, "description", where, ""),
        now=_parse_now(raw, where),
        providers=providers_out,
        web=_bool(raw, "web", where),
        tier=tier,
        held=held,
        main=main_label.strip() if isinstance(main_label, str) else None,
        fallbacks=fallbacks,
        roles=role_targets,
        fallback_policy=fallback_policy,
        handover_stage=handover_stage,
        mid_task_failure=mid_task_failure,
        capability_mode=capability_mode,
        tags=_strings(raw, "tags", where),
        notes=_optional_text(raw, "notes", where),
    )


def _check_target(
    providers: dict[str, ScenarioProvider],
    profiles: dict[str, ProviderProfile],
    provider_id: str,
    model_id: str,
    effort: str | None,
    where: str,
    models: dict[str, ModelSpec] | None = None,
) -> None:
    if provider_id not in providers:
        raise ScenarioError(f"{where}: provider '{provider_id}' is not in this scenario")
    profile = profiles[provider_id]
    if model_id not in profile.models:
        raise ScenarioError(f"{where}: model '{model_id}' is not offered by {provider_id}")
    if effort is not None:
        _check_effort(provider_id, profile, model_id, effort, where, models)


def _check_effort(
    provider_id: str,
    profile: ProviderProfile,
    model_id: str,
    effort: str,
    where: str,
    models: dict[str, ModelSpec] | None = None,
) -> None:
    allowed = set(profile.efforts)
    if not allowed and models is not None and model_id in models:
        allowed = set(models[model_id].efforts)
    if not allowed:
        raise ScenarioError(
            f"{where}: effort '{effort}' given but {provider_id}/{model_id} lists no levels"
        )
    if effort not in allowed:
        raise ScenarioError(f"{where}: effort '{effort}' is not a level of {provider_id}")


def load_scenario(name: str) -> Scenario:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ScenarioError(f"invalid scenario name: {name!r}")
    return load_scenario_file(SCENARIOS_DIR / f"{name}.toml")


def load_scenario_file(path: Path) -> Scenario:
    models = load_models()
    profiles = load_providers(models=models)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ScenarioError(f"{path.name}: {exc}") from exc
    _only(raw, {"scenario"}, path.name)
    entry = _obj(raw.get("scenario"), f"{path.name}.scenario")
    return _parse_scenario(entry, profiles, path.stem, models)


def list_scenarios() -> list[str]:
    if not SCENARIOS_DIR.is_dir():
        return []
    return sorted(path.stem for path in SCENARIOS_DIR.glob("*.toml"))


def load_all_scenarios() -> dict[str, Scenario]:
    return {name: load_scenario(name) for name in list_scenarios()}
