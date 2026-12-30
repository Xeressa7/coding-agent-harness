"""Frozen PR-3 synthetic evaluation suite manifest (lab-only).

The manifest is an explicit, deterministic JSON artifact generated from the frozen
protocol templates. Nothing in production imports this package; `scenario list/load`
never reads this data directory.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from openhood.core import crew_tradeoff
from openhood.core.crew_proposal import family as model_family
from openhood.scenario.schema import (
    REAL_PROVIDER_IDS,
    BenchSpec,
    ModelSpec,
    PlanWindowSpec,
    ProviderProfile,
    Scenario,
    ScenarioProvider,
    WindowUse,
    list_scenarios,
    load_models,
    load_providers,
)
from openhood.scenario.snapshot import load_snapshot

DATA_DIR = Path(__file__).parent.parent / "data" / "synthetic"
SUITE_FILE = DATA_DIR / "suite.json"
GOLDEN_FILE = DATA_DIR / "frozen_pr2_golden.json"

SUITE_ID = "synthetic-suite-v1"
SUITE_VERSION = "synthetic-suite-v1"
SUITE_SCHEMA_VERSION = "synthetic-suite-schema-v1"
PROTOCOL_VERSION = "crew-optimizer-pr3-protocol-v1.1"
PROTOCOL_COMMIT = "6c7efe0"
PROTOCOL_SHA256 = "e535d3e0a7124d3503e783136815462b580742d2334f598ab4a9833255182872"
PROTOCOL_V1_VERSION = "crew-optimizer-pr3-protocol-v1"
PROTOCOL_V1_COMMIT = "3fda3c9"
PROTOCOL_V1_SHA256 = "7aefbe6f582325213c3db34fe009f3231a4411d5ffc872e98a40462c5c7de240"
CRITICAL_ROLES = ("main", "worker", "reviewer")
DESIGNATED_CANDIDATES_NOTE = (
    "All rows in the attached provider pool are eligible candidates for the critical roles "
    "main, worker and reviewer. declared_candidates names designated seed rows only; selected "
    "main, worker and reviewer roles may differ from the designated seeds."
)
_FORBIDDEN_ROLE_EXCLUSIVE_PHRASES = (
    "worker-only",
    "reviewer-only",
    "not a candidate",
    "not a designated",
    "worker değildir",
    "reviewer değildir",
    "adayı değil",
)
FIXED_NOW = "2026-12-30T12:00:00Z"
CREATED_AT = "2026-12-30T00:00:00Z"

SYNTHETIC_FAMILIES = (
    "solaris",
    "vega",
    "orion",
    "aster",
    "vela",
    "brine",
    "wren",
    "cinder",
    "yarrow",
    "dusk",
    "zephyr",
)

FACTORIAL_AXES: dict[str, tuple[str, ...]] = {
    "candidate_topology": ("narrow", "worker_alternative", "other_critical_alternative"),
    "critical_role_identity": ("shared", "distinct"),
    "worker_fit_input": ("lower", "higher"),
    "resource_pressure": ("loose", "constrained"),
}

FACTORIAL_IDS = tuple(
    f"syn-f{index:02d}-{topology}-{identity}-{fit}-{resource}"
    for index, (topology, identity, fit, resource) in enumerate(
        (
            (topology, identity, fit, resource)
            for topology in ("nar", "walt", "calt")
            for identity in ("shd", "dst")
            for fit in ("low", "high")
            for resource in ("loose", "constr")
        ),
        start=1,
    )
)

PAIR_IDS = (
    "syn-e1-control",
    "syn-e1-intervention",
    "syn-e2-control",
    "syn-e2-intervention",
    "syn-e3-control",
    "syn-e3-intervention",
    "syn-e4-control",
    "syn-e4-intervention",
)

ALL_SCENARIO_IDS = tuple(sorted((*FACTORIAL_IDS, *PAIR_IDS)))

_PAIR_CHANGED_PATH = {
    "E1": "models.aster-worker.price",
    "E2": "models.brine-worker.bench",
    "E3": "scenario.providers.px-e3-sub.windows",
    "E4": "models.zephyr-review.bench",
}

_COST_BAND_KEYS = ("free", "cheap", "mid", "expensive")
_ATOMIC_MODEL_FIELDS = ("bench", "price")
_COSMETIC_MODEL_FIELDS = frozenset({"name", "description", "release_date"})
_COSMETIC_PROVIDER_FIELDS = frozenset({"label", "notes"})
_COSMETIC_SCENARIO_FIELDS = frozenset({"name", "description", "tags", "notes"})


class ManifestError(ValueError):
    """Invalid or altered synthetic manifest."""


def canonical_json(payload: Any) -> str:
    """Deterministic canonical JSON used by every fingerprint in this package."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_payload(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def deps() -> dict[str, Any]:
    """Protocol profile digests, computed from the frozen PR-2 profile definitions."""
    return {
        profile.profile_id: crew_tradeoff.profile_digest(profile)
        for profile in crew_tradeoff.UNIQUE_PROFILES
    }


def profile_definition_digests() -> dict[str, str]:
    """The 12 frozen unique profile digests (aliases are not unique semantics)."""
    return deps()


def profile_definitions_sha256() -> str:
    payload = [
        {"profile_id": profile.profile_id, "profile_digest": crew_tradeoff.profile_digest(profile)}
        for profile in crew_tradeoff.UNIQUE_PROFILES
    ]
    return sha256_payload(payload)


def manifest_profile_digests(
    suite: SyntheticSuite | Mapping[str, Any],
) -> dict[str, str]:
    """The 12 frozen profile digests declared by the manifest."""
    manifest = suite.manifest if isinstance(suite, SyntheticSuite) else suite
    raw = manifest.get("profile_definitions")
    if not isinstance(raw, list):
        return {}
    declared: dict[str, str] = {}
    for item in cast(list[Any], raw):
        if not isinstance(item, dict):
            continue
        record = cast(dict[str, Any], item)
        profile_id = record.get("profile_id")
        digest = record.get("profile_digest")
        if isinstance(profile_id, str) and isinstance(digest, str):
            declared[profile_id] = digest
    return declared


def profile_definition_drift(suite: SyntheticSuite | Mapping[str, Any]) -> dict[str, Any]:
    """Compare manifest-declared profile digests with current profile_definition_digests()."""
    declared = manifest_profile_digests(suite)
    current = profile_definition_digests()
    mismatched = sorted(
        profile_id
        for profile_id in set(declared) | set(current)
        if declared.get(profile_id) != current.get(profile_id)
    )
    return {
        "declared_count": len(declared),
        "current_count": len(current),
        "mismatched_profile_ids": mismatched,
        "drift": len(mismatched),
    }


# --------------------------------------------------------------------------- typed views


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{where}: expected an object")
    return cast(dict[str, Any], value)


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ManifestError(f"{where}: expected a non-empty string")
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ManifestError(f"{where}: expected true or false")
    return value


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ManifestError(f"{where}: expected a number")
    return float(value)


@dataclass(frozen=True)
class SyntheticModelSpec:
    model_id: str
    raw: Mapping[str, Any]

    @property
    def id(self) -> str:
        return self.model_id

    @property
    def family(self) -> str:
        return _string(self.raw.get("family"), f"models.{self.model_id}.family")

    @property
    def bench(self) -> dict[str, Any] | None:
        raw: Any = self.raw.get("bench")
        if raw is None:
            return None
        return _mapping(raw, f"models.{self.model_id}.bench")

    @property
    def price(self) -> tuple[float, float, float] | None:
        raw: Any = self.raw.get("price")
        if raw is None:
            return None
        entry = _mapping(raw, f"models.{self.model_id}.price")
        return (
            _number(entry.get("input"), f"models.{self.model_id}.price.input"),
            _number(
                entry.get("cached", entry.get("input")), f"models.{self.model_id}.price.cached"
            ),
            _number(entry.get("output"), f"models.{self.model_id}.price.output"),
        )

    @property
    def context(self) -> int:
        value = self.raw.get("context")
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ManifestError(f"models.{self.model_id}.context: expected a positive int")
        return value

    @property
    def inputs(self) -> tuple[str, ...]:
        value = self.raw.get("inputs")
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in cast(list[Any], value)
        ):
            raise ManifestError(f"models.{self.model_id}.inputs: expected a list of strings")
        return tuple(cast(list[str], value))

    @property
    def efforts(self) -> tuple[str, ...]:
        value = self.raw.get("efforts")
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in cast(list[Any], value)
        ):
            raise ManifestError(f"models.{self.model_id}.efforts: expected a list of strings")
        return tuple(cast(list[str], value))

    @property
    def training(self) -> bool:
        return _bool(self.raw.get("training", False), f"models.{self.model_id}.training")

    @property
    def synthetic(self) -> bool:
        return _bool(self.raw.get("synthetic", False), f"models.{self.model_id}.synthetic")

    @property
    def bench_source(self) -> str:
        return str(self.raw.get("bench_source", ""))


@dataclass(frozen=True)
class SyntheticProviderSpec:
    provider_id: str
    raw: Mapping[str, Any]

    @property
    def id(self) -> str:
        return self.provider_id

    @property
    def label(self) -> str:
        return str(self.raw.get("label") or self.provider_id)

    @property
    def plan(self) -> str:
        return _string(self.raw.get("plan"), f"providers.{self.provider_id}.plan")

    @property
    def kind(self) -> str:
        return _string(self.raw.get("kind"), f"providers.{self.provider_id}.kind")

    @property
    def usage(self) -> str:
        return str(self.raw.get("usage", "none"))

    @property
    def windows(self) -> tuple[dict[str, Any], ...]:
        value = self.raw.get("windows", [])
        if not isinstance(value, list):
            raise ManifestError(f"providers.{self.provider_id}.windows: expected a list")
        return tuple(
            _mapping(item, f"providers.{self.provider_id}.windows")
            for item in cast(list[Any], value)
        )

    @property
    def models(self) -> tuple[str, ...]:
        value = self.raw.get("models")
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in cast(list[Any], value)
        ):
            raise ManifestError(f"providers.{self.provider_id}.models: expected a list of strings")
        return tuple(cast(list[str], value))

    @property
    def allowances(self) -> dict[str, float]:
        raw: Any = self.raw.get("allowances", {})
        if not isinstance(raw, dict):
            raise ManifestError(f"providers.{self.provider_id}.allowances: expected an object")
        out: dict[str, float] = {}
        for key, value in cast(dict[str, Any], raw).items():
            out[key] = _number(value, f"providers.{self.provider_id}.allowances.{key}")
        return out


@dataclass(frozen=True)
class MatchedPairSpec:
    raw: Mapping[str, Any]

    @property
    def pair_id(self) -> str:
        return _string(self.raw.get("pair_id"), "matched_pair.pair_id")

    @property
    def role(self) -> str:
        return _string(self.raw.get("role"), "matched_pair.role")

    @property
    def counterpart_id(self) -> str:
        return _string(self.raw.get("counterpart_id"), "matched_pair.counterpart_id")

    @property
    def changed_input_path(self) -> str:
        return _string(self.raw.get("changed_input_path"), "matched_pair.changed_input_path")

    @property
    def atomic_change_scope(self) -> str:
        return _string(self.raw.get("atomic_change_scope"), "matched_pair.atomic_change_scope")

    @property
    def derived_effects(self) -> tuple[str, ...]:
        value = self.raw.get("derived_effects", [])
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in cast(list[Any], value)
        ):
            raise ManifestError("matched_pair.derived_effects: expected a list of strings")
        return tuple(cast(list[str], value))


@dataclass(frozen=True)
class SyntheticScenarioSpec:
    scenario_id: str
    raw: Mapping[str, Any]

    @property
    def id(self) -> str:
        return self.scenario_id

    @property
    def scenario_family(self) -> str:
        return str(self.raw.get("scenario_family", ""))

    @property
    def axis_values(self) -> dict[str, Any]:
        return _mapping(self.raw.get("axis_values"), f"{self.scenario_id}.axis_values")

    @property
    def source_template_id(self) -> str:
        return str(self.raw.get("source_template_id", ""))

    @property
    def declared_candidates(self) -> dict[str, Any]:
        return _mapping(
            self.raw.get("declared_candidates"), f"{self.scenario_id}.declared_candidates"
        )

    @property
    def designated_candidates_note(self) -> str:
        return str(self.raw.get("designated_candidates_note", ""))

    @property
    def models(self) -> dict[str, SyntheticModelSpec]:
        raw = _mapping(self.raw.get("models"), f"{self.scenario_id}.models")
        return {
            str(model_id): SyntheticModelSpec(
                str(model_id), _mapping(spec, f"{self.scenario_id}.models.{model_id}")
            )
            for model_id, spec in raw.items()
        }

    @property
    def providers(self) -> dict[str, SyntheticProviderSpec]:
        raw = _mapping(self.raw.get("providers"), f"{self.scenario_id}.providers")
        return {
            str(provider_id): SyntheticProviderSpec(
                str(provider_id), _mapping(spec, f"{self.scenario_id}.providers.{provider_id}")
            )
            for provider_id, spec in raw.items()
        }

    @property
    def scenario_body(self) -> dict[str, Any]:
        return _mapping(self.raw.get("scenario"), f"{self.scenario_id}.scenario")

    @property
    def evidence_availability(self) -> dict[str, bool]:
        raw = _mapping(
            self.raw.get("evidence_availability"), f"{self.scenario_id}.evidence_availability"
        )
        return {
            str(key): _bool(value, f"{self.scenario_id}.evidence_availability.{key}")
            for key, value in raw.items()
        }

    @property
    def matched_pair(self) -> MatchedPairSpec | None:
        raw: Any = self.raw.get("matched_pair")
        if raw is None:
            return None
        return MatchedPairSpec(_mapping(raw, f"{self.scenario_id}.matched_pair"))

    @property
    def interaction_notes(self) -> tuple[str, ...]:
        value = self.raw.get("interaction_notes", [])
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in cast(list[Any], value)
        ):
            raise ManifestError(f"{self.scenario_id}.interaction_notes: expected a list of strings")
        return tuple(cast(list[str], value))

    @property
    def input_fingerprint(self) -> str:
        return str(self.raw.get("input_fingerprint", ""))

    @property
    def structural_fingerprint(self) -> str:
        return str(self.raw.get("structural_fingerprint", ""))

    @property
    def synthetic_provenance(self) -> dict[str, Any]:
        return _mapping(
            self.raw.get("synthetic_provenance"), f"{self.scenario_id}.synthetic_provenance"
        )


@dataclass(frozen=True)
class SyntheticSuite:
    manifest: Mapping[str, Any]
    path: Path

    @property
    def suite_id(self) -> str:
        return str(self.manifest.get("suite_id", ""))

    @property
    def suite_version(self) -> str:
        return str(self.manifest.get("suite_version", ""))

    @property
    def suite_schema_version(self) -> str:
        return str(self.manifest.get("suite_schema_version", ""))

    @property
    def protocol_version(self) -> str:
        return str(self.manifest.get("protocol_version", ""))

    @property
    def protocol_commit(self) -> str:
        return str(self.manifest.get("protocol_commit", ""))

    @property
    def protocol_sha256(self) -> str:
        return str(self.manifest.get("protocol_sha256", ""))

    @property
    def templates(self) -> dict[str, Any]:
        return _mapping(self.manifest.get("templates"), "suite.templates")

    @property
    def records(self) -> tuple[SyntheticScenarioSpec, ...]:
        raw = self.manifest.get("scenarios")
        if not isinstance(raw, list):
            raise ManifestError("suite.scenarios: expected a list")
        return tuple(
            SyntheticScenarioSpec(
                _string(_mapping(item, "suite.scenarios[]").get("scenario_id"), "scenario_id"),
                _mapping(item, "suite.scenarios[]"),
            )
            for item in cast(list[Any], raw)
        )

    def scenario(self, scenario_id: str) -> SyntheticScenarioSpec:
        for item in self.records:
            if item.scenario_id == scenario_id:
                return item
        raise KeyError(scenario_id)

    @property
    def by_id(self) -> dict[str, SyntheticScenarioSpec]:
        return {item.scenario_id: item for item in self.records}


# --------------------------------------------------------------------------- input payloads


def _cosmetic_stripped_model(spec: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(value)
        for key, value in spec.items()
        if key not in _COSMETIC_MODEL_FIELDS
    }


def _cosmetic_stripped_provider(spec: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(value)
        for key, value in spec.items()
        if key not in _COSMETIC_PROVIDER_FIELDS
    }


def _scenario_input_body(entry: Mapping[str, Any]) -> dict[str, Any]:
    body = _mapping(entry.get("scenario"), "scenario")
    out = {
        key: copy.deepcopy(value)
        for key, value in body.items()
        if key not in _COSMETIC_SCENARIO_FIELDS
    }
    providers_raw = _mapping(body.get("providers", {}), "scenario.providers")
    out["providers"] = {
        str(provider_id): copy.deepcopy(_mapping(value, f"scenario.providers.{provider_id}"))
        for provider_id, value in providers_raw.items()
    }
    return out


def scenario_input_payload(entry: Mapping[str, Any] | SyntheticScenarioSpec) -> dict[str, Any]:
    raw = entry.raw if isinstance(entry, SyntheticScenarioSpec) else entry
    models = _mapping(raw.get("models"), "entry.models")
    providers = _mapping(raw.get("providers"), "entry.providers")
    return {
        "models": {
            str(model_id): _cosmetic_stripped_model(_mapping(spec, f"models.{model_id}"))
            for model_id, spec in sorted(models.items())
        },
        "providers": {
            str(provider_id): _cosmetic_stripped_provider(
                _mapping(spec, f"providers.{provider_id}")
            )
            for provider_id, spec in sorted(providers.items())
        },
        "scenario": _scenario_input_body(raw),
    }


def scenario_input_fingerprint(entry: Mapping[str, Any] | SyntheticScenarioSpec) -> str:
    return sha256_payload(scenario_input_payload(entry))


def _provider_window_map(entry: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    body = _scenario_input_body(entry)
    providers = _mapping(body.get("providers"), "scenario.providers")
    out: dict[str, list[dict[str, Any]]] = {}
    for provider_id, spec in providers.items():
        item = _mapping(spec, f"scenario.providers.{provider_id}")
        windows = item.get("windows", [])
        out[provider_id] = (
            copy.deepcopy(cast(list[dict[str, Any]], windows)) if isinstance(windows, list) else []
        )
    return out


def structural_payload(entry: Mapping[str, Any] | SyntheticScenarioSpec) -> dict[str, Any]:
    """Name-free canonical structure preserving model equality/family relationships."""
    raw = entry.raw if isinstance(entry, SyntheticScenarioSpec) else entry
    models_raw = _mapping(raw.get("models"), "entry.models")
    providers_raw = _mapping(raw.get("providers"), "entry.providers")
    window_map = _provider_window_map(raw)
    model_ids = sorted(models_raw)

    def model_spec(model_id: str) -> dict[str, Any]:
        spec = _mapping(models_raw[model_id], f"models.{model_id}")
        return {
            key: copy.deepcopy(value)
            for key, value in spec.items()
            if key
            not in {
                "id",
                "family",
                "name",
                "description",
                "release_date",
                "synthetic",
                "bench_source",
                "synthetic_provenance",
            }
        }

    def hosting_attrs(model_id: str) -> tuple[tuple[str, str], ...]:
        items: list[tuple[str, str]] = []
        for provider_id, provider_raw in sorted(providers_raw.items()):
            provider = _mapping(provider_raw, f"providers.{provider_id}")
            listed = cast(list[str], provider.get("models", []))
            if model_id not in listed:
                continue
            attrs = {
                "kind": provider.get("kind"),
                "plan": provider.get("plan"),
                "usage": provider.get("usage"),
                "local": provider.get("local", provider.get("kind") == "local"),
                "uncertain": provider.get("uncertain", False),
                "entitlement": provider.get("entitlement", ""),
                "windows": provider.get("windows", []),
                "allowance": _mapping(provider.get("allowances", {}), "allowances").get(model_id),
                "unlimited": model_id in cast(list[str], provider.get("unlimited_models", [])),
                "efforts": provider.get("efforts", []),
                "scenario_windows": window_map.get(str(provider_id), []),
                "model_position": listed.index(model_id),
                "provider_model_count": len(listed),
            }
            items.append((canonical_json(attrs), canonical_json(model_spec(model_id))))
        return tuple(sorted(items))

    families: dict[str, list[str]] = {}
    for model_id in model_ids:
        families.setdefault(model_family(str(model_id)), []).append(str(model_id))

    family_profiles: list[tuple[str, str]] = []
    for family_name, members in families.items():
        member_descriptors = sorted(
            canonical_json(
                {
                    "spec": model_spec(member),
                    "hosts": [list(item) for item in hosting_attrs(member)],
                }
            )
            for member in members
        )
        family_profiles.append((canonical_json(member_descriptors), family_name))
    family_profiles.sort()
    family_alias = {
        family_name: f"family-{index}"
        for index, (_profile, family_name) in enumerate(family_profiles)
    }

    model_descriptors: list[tuple[str, str]] = []
    for model_id in model_ids:
        family_name = model_family(model_id)
        descriptor = canonical_json(
            {
                "family": family_alias[family_name],
                "spec": model_spec(model_id),
                "hosts": [list(item) for item in hosting_attrs(model_id)],
            }
        )
        model_descriptors.append((descriptor, model_id))
    model_descriptors.sort()
    model_alias = {
        model_id: f"m{index}" for index, (_descriptor, model_id) in enumerate(model_descriptors)
    }

    provider_descriptors: list[tuple[str, str]] = []
    for provider_id in sorted(providers_raw):
        provider = _mapping(providers_raw[provider_id], f"providers.{provider_id}")
        normalized_profile = {
            key: copy.deepcopy(value)
            for key, value in provider.items()
            if key not in _COSMETIC_PROVIDER_FIELDS
        }
        normalized_profile["models"] = [
            model_alias.get(str(item), str(item)) for item in provider.get("models", [])
        ]
        normalized_profile["allowances"] = {
            model_alias.get(str(key), str(key)): value
            for key, value in sorted(_mapping(provider.get("allowances", {}), "allowances").items())
        }
        normalized_profile["unlimited_models"] = [
            model_alias.get(str(item), str(item)) for item in provider.get("unlimited_models", [])
        ]
        default_model = provider.get("default_model") or (provider.get("models") or [None])[0]
        normalized_profile["default_model"] = model_alias.get(
            str(default_model), str(default_model)
        )
        descriptor = canonical_json(
            {
                "profile": normalized_profile,
                "scenario_windows": window_map.get(str(provider_id), []),
            }
        )
        provider_descriptors.append((descriptor, str(provider_id)))
    provider_descriptors.sort()
    provider_alias = {
        provider_id: f"p{index}"
        for index, (_descriptor, provider_id) in enumerate(provider_descriptors)
    }

    body = _scenario_input_body(raw)
    body_providers = _mapping(body.get("providers"), "scenario.providers")
    normalized_scenario: dict[str, Any] = {
        key: copy.deepcopy(value) for key, value in body.items() if key not in {"providers", "now"}
    }
    normalized_scenario["providers"] = {
        provider_alias.get(str(provider_id), str(provider_id)): copy.deepcopy(item)
        for provider_id, item in sorted(body_providers.items())
    }

    normalized_models: dict[str, Any] = {}
    for model_id in model_ids:
        normalized_models[model_alias[model_id]] = {
            "family": family_alias[model_family(model_id)],
            "spec": model_spec(model_id),
        }

    normalized_providers: dict[str, Any] = {}
    for provider_id in sorted(providers_raw):
        provider = _mapping(providers_raw[provider_id], f"providers.{provider_id}")
        normalized = {
            key: copy.deepcopy(value)
            for key, value in provider.items()
            if key not in _COSMETIC_PROVIDER_FIELDS and key != "models"
        }
        normalized["models"] = [
            model_alias.get(str(item), str(item)) for item in provider.get("models", [])
        ]
        normalized["allowances"] = {
            model_alias.get(str(key), str(key)): value
            for key, value in sorted(_mapping(provider.get("allowances", {}), "allowances").items())
        }
        normalized["unlimited_models"] = [
            model_alias.get(str(item), str(item)) for item in provider.get("unlimited_models", [])
        ]
        default_model = provider.get("default_model") or (provider.get("models") or [None])[0]
        normalized["default_model"] = model_alias.get(str(default_model), str(default_model))
        normalized_providers[provider_alias[provider_id]] = normalized

    return {
        "models": normalized_models,
        "providers": normalized_providers,
        "scenario": normalized_scenario,
    }


def structural_fingerprint(entry: Mapping[str, Any] | SyntheticScenarioSpec) -> str:
    return sha256_payload(structural_payload(entry))


def loaded_scenario_entry(name: str) -> dict[str, Any]:
    """Convert one frozen TOML scenario into the structural-entry shape (for duplicate checks)."""
    from openhood.scenario.schema import load_scenario

    scenario = load_scenario(name)
    all_models = load_models()
    all_profiles = load_providers(models=all_models)
    providers_raw: dict[str, Any] = {}
    used_models: set[str] = set()
    for provider_id in scenario.providers:
        profile = all_profiles[provider_id]
        used_models.update(profile.models)
        providers_raw[provider_id] = {
            "label": profile.label,
            "plan": profile.plan,
            "kind": profile.kind,
            "monthly_usd": profile.monthly_usd,
            "pool_usd": profile.pool_usd,
            "usage": profile.usage,
            "uncertain": profile.uncertain,
            "entitlement": profile.entitlement,
            "windows": [
                {
                    "label": window.label,
                    "span": window.span,
                    **({"share": window.share} if window.share is not None else {}),
                }
                for window in profile.windows
            ],
            "models": list(profile.models),
            "allowances": dict(profile.allowances),
            "unlimited_models": list(profile.unlimited_models),
            "tiers": dict(profile.tiers),
            "efforts": list(profile.efforts),
            "local": profile.local,
            "default_model": profile.default_model,
            "notes": profile.notes,
        }
    models_raw: dict[str, Any] = {}
    for model_id in sorted(used_models):
        model = all_models[model_id]
        entry: dict[str, Any] = {
            "family": model.family,
            "context": model.context,
            "inputs": list(model.inputs) if model.inputs is not None else None,
            "efforts": list(model.efforts),
            "training": model.training,
            "synthetic": model.synthetic,
            "bench_source": model.bench_source,
        }
        if model.price is not None:
            entry["price"] = {
                "input": model.price[0],
                "cached": model.price[1],
                "output": model.price[2],
            }
        if model.has_bench:
            entry["bench"] = {
                "aa_intelligence": model.bench.aa_intelligence,
                "aa_coding_agent": model.bench.aa_coding_agent,
                "terminal_bench": model.bench.terminal_bench,
                "design_arena_elo": model.bench.design_arena_elo,
                "design_arena_categories": model.bench.design_arena_categories,
            }
        models_raw[model_id] = entry
    scenario_providers = {
        provider_id: {
            "windows": [
                {
                    "label": window.label,
                    "used_pct": window.used_pct,
                    **({"resets_in": window.resets_in} if window.resets_in else {}),
                }
                for window in configured.windows
            ]
        }
        for provider_id, configured in scenario.providers.items()
    }
    scenario_raw = {
        "name": scenario.name,
        "description": scenario.description,
        "now": scenario.now.isoformat(),
        "web": scenario.web,
        "tier": scenario.tier,
        "held": list(scenario.held),
        "main": scenario.main,
        "fallbacks": dict(scenario.fallbacks),
        "roles": dict(scenario.roles),
        "fallback_policy": dict(scenario.fallback_policy),
        "handover_stage": scenario.handover_stage,
        "mid_task_failure": list(scenario.mid_task_failure),
        "capability_mode": scenario.capability_mode,
        "tags": list(scenario.tags),
        "notes": scenario.notes,
        "providers": scenario_providers,
    }
    return {
        "models": models_raw,
        "providers": providers_raw,
        "scenario": scenario_raw,
    }


# --------------------------------------------------------------------------- pair diffs


def _diff_paths(left: Any, right: Any, path: str = "") -> list[str]:
    if left == right:
        return []
    if isinstance(left, dict) and isinstance(right, dict):
        left_map = cast(dict[str, Any], left)
        right_map = cast(dict[str, Any], right)
        out: list[str] = []
        for key in sorted(set(left_map) | set(right_map)):
            child = f"{path}.{key}" if path else str(key)
            if key in _ATOMIC_MODEL_FIELDS and path.startswith("models.") and path.count(".") == 1:
                if left_map.get(key) != right_map.get(key):
                    out.append(child)
                continue
            if key == "windows" and path.startswith("scenario.providers.") and path.count(".") == 2:
                if left_map.get(key) != right_map.get(key):
                    out.append(child)
                continue
            if key not in left_map or key not in right_map:
                out.append(child)
            else:
                out.extend(_diff_paths(left_map[key], right_map[key], child))
        return out
    return [path]


def pair_diff_paths(
    left: Mapping[str, Any] | SyntheticScenarioSpec,
    right: Mapping[str, Any] | SyntheticScenarioSpec,
) -> list[str]:
    return sorted(_diff_paths(scenario_input_payload(left), scenario_input_payload(right)))


def remove_path(payload: Any, path: str) -> Any:
    """Return a deep copy with a dotted `a.b.c` path removed from both sides."""
    data = copy.deepcopy(payload)
    parts = path.split(".")
    target: Any = data
    for part in parts[:-1]:
        if not isinstance(target, dict) or part not in target:
            return data
        target = cast(dict[str, Any], target)[part]
    if isinstance(target, dict):
        cast(dict[str, Any], target).pop(parts[-1], None)
    return data


def pair_canonical_fingerprint_without_path(
    left: Mapping[str, Any] | SyntheticScenarioSpec,
    right: Mapping[str, Any] | SyntheticScenarioSpec,
    path: str,
) -> tuple[str, str]:
    left_payload = remove_path(scenario_input_payload(left), path)
    right_payload = remove_path(scenario_input_payload(right), path)
    return sha256_payload(left_payload), sha256_payload(right_payload)


# --------------------------------------------------------------------------- materialization


def materialize_models(entry: Mapping[str, Any] | SyntheticScenarioSpec) -> dict[str, ModelSpec]:
    raw = entry.raw if isinstance(entry, SyntheticScenarioSpec) else entry
    models_raw = _mapping(raw.get("models"), "entry.models")
    out: dict[str, ModelSpec] = {}
    for model_id, spec_raw in models_raw.items():
        spec = _mapping(spec_raw, f"models.{model_id}")
        family_name = _string(spec.get("family"), f"models.{model_id}.family")
        bench_raw: Any = spec.get("bench")
        bench = BenchSpec()
        bench_source = str(spec.get("bench_source", "synthetic-scenario"))
        evidence: tuple[dict[str, Any], ...] = (
            {
                "source": "synthetic-scenario",
                "note": "illustrative lab profile; not verified third-party data",
            },
        )
        if bench_raw is not None:
            bench_map = _mapping(bench_raw, f"models.{model_id}.bench")
            bench = BenchSpec(
                aa_intelligence=_number(
                    bench_map.get("aa_intelligence"), f"models.{model_id}.bench.aa_intelligence"
                ),
                aa_coding_agent=_number(
                    bench_map.get("aa_coding_agent"), f"models.{model_id}.bench.aa_coding_agent"
                ),
                terminal_bench=_number(
                    bench_map.get("terminal_bench"), f"models.{model_id}.bench.terminal_bench"
                ),
                design_arena_elo=_number(
                    bench_map.get("design_arena_elo"), f"models.{model_id}.bench.design_arena_elo"
                ),
                design_arena_categories=int(
                    _number(
                        bench_map.get("design_arena_categories", 0),
                        f"models.{model_id}.bench.design_arena_categories",
                    )
                ),
            )
        price: tuple[float, float, float] | None = None
        price_raw: Any = spec.get("price")
        if price_raw is not None:
            price_map = _mapping(price_raw, f"models.{model_id}.price")
            fresh = _number(price_map.get("input"), f"models.{model_id}.price.input")
            cached = _number(price_map.get("cached", fresh), f"models.{model_id}.price.cached")
            out_price = _number(price_map.get("output"), f"models.{model_id}.price.output")
            price = (fresh, cached, out_price)
        context = _number(spec.get("context"), f"models.{model_id}.context")
        if context <= 0 or context != int(context):
            raise ManifestError(f"models.{model_id}.context: expected a positive whole number")
        out[str(model_id)] = ModelSpec(
            id=str(model_id),
            name=str(model_id),
            family=family_name,
            release_date="",
            description="",
            price=price,
            context=int(context),
            inputs=tuple(cast(list[str], spec.get("inputs", []))),
            efforts=tuple(cast(list[str], spec.get("efforts", []))),
            training=_bool(spec.get("training", False), f"models.{model_id}.training"),
            synthetic=True,
            bench=bench,
            bench_source=bench_source,
            snapshot_model="",
            evidence=evidence,
        )
    return out


def materialize_profile(
    provider: SyntheticProviderSpec | Mapping[str, Any],
    models: Mapping[str, ModelSpec],
) -> ProviderProfile:
    if isinstance(provider, SyntheticProviderSpec):
        spec = provider.raw
        provider_id = provider.provider_id
    else:
        spec = _mapping(provider, "provider")
        provider_id = _string(spec.get("id"), "provider.id")
    model_ids = tuple(_strings(spec.get("models"), f"providers.{provider_id}.models"))
    for model_id in model_ids:
        if model_id not in models:
            raise ManifestError(f"providers.{provider_id}.models: unknown model '{model_id}'")
    windows_raw = spec.get("windows", [])
    if not isinstance(windows_raw, list):
        raise ManifestError(f"providers.{provider_id}.windows: expected a list")
    windows: list[PlanWindowSpec] = []
    for index, item in enumerate(cast(list[Any], windows_raw)):
        entry = _mapping(item, f"providers.{provider_id}.windows[{index}]")
        label = _string(entry.get("label"), f"providers.{provider_id}.windows[{index}].label")
        span = _string(entry.get("span"), f"providers.{provider_id}.windows[{index}].span")
        if not re.match(r"^\d+(?:\.\d+)?[hdw]$", span):
            raise ManifestError(f"providers.{provider_id}.windows[{index}].span: invalid span")
        share_raw = entry.get("share")
        share: float | None = None
        if share_raw is not None:
            share = _number(share_raw, f"providers.{provider_id}.windows[{index}].share")
            if not 0 < share <= 1:
                raise ManifestError(
                    f"providers.{provider_id}.windows[{index}].share: expected (0, 1]"
                )
        windows.append(PlanWindowSpec(label=label, span=span, share=share))
    allowances_raw = _mapping(spec.get("allowances", {}), f"providers.{provider_id}.allowances")
    allowances: dict[str, float] = {}
    for model_id, value in allowances_raw.items():
        if str(model_id) not in model_ids:
            raise ManifestError(
                f"providers.{provider_id}.allowances: '{model_id}' is not in models"
            )
        allowances[str(model_id)] = _number(value, f"providers.{provider_id}.allowances.{model_id}")
    unlimited = tuple(
        _strings(spec.get("unlimited_models", []), f"providers.{provider_id}.unlimited_models")
    )
    local = bool(spec.get("local", spec.get("kind") == "local"))
    return ProviderProfile(
        id=provider_id,
        label=str(spec.get("label") or provider_id),
        plan=_string(spec.get("plan"), f"providers.{provider_id}.plan"),
        kind=cast(Any, _string(spec.get("kind"), f"providers.{provider_id}.kind")),
        monthly_usd=(
            _number(spec.get("monthly_usd"), f"providers.{provider_id}.monthly_usd")
            if spec.get("monthly_usd") is not None
            else None
        ),
        pool_usd=(
            _number(spec.get("pool_usd"), f"providers.{provider_id}.pool_usd")
            if spec.get("pool_usd") is not None
            else None
        ),
        windows=tuple(windows),
        models=model_ids,
        allowances=allowances,
        unlimited_models=unlimited,
        tiers={str(k): str(v) for k, v in _mapping(spec.get("tiers", {}), "tiers").items()},
        efforts=tuple(_strings(spec.get("efforts", []), f"providers.{provider_id}.efforts")),
        local=local,
        usage=str(spec.get("usage", "none")),
        uncertain=_bool(spec.get("uncertain", False), f"providers.{provider_id}.uncertain"),
        entitlement=str(spec.get("entitlement", "")),
        default_model=str(spec.get("default_model") or model_ids[0]),
        notes=str(spec.get("notes", "")),
    )


def _strings(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in cast(list[Any], value)
    ):
        raise ManifestError(f"{where}: expected a list of non-empty strings")
    return [str(item) for item in cast(list[str], value)]


def materialize_scenario(
    entry: SyntheticScenarioSpec | Mapping[str, Any],
) -> Scenario:
    raw = entry.raw if isinstance(entry, SyntheticScenarioSpec) else entry
    scenario_id = str(
        entry.scenario_id if isinstance(entry, SyntheticScenarioSpec) else raw.get("scenario_id")
    )
    body = _scenario_input_body(raw)
    providers_raw = _mapping(raw.get("providers"), "entry.providers")
    scenario_providers = _mapping(body.get("providers"), "scenario.providers")
    now_raw = _string(body.get("now"), f"{scenario_id}.scenario.now")
    now = datetime.fromisoformat(now_raw.replace("Z", "+00:00"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    providers: dict[str, ScenarioProvider] = {}
    for provider_id in scenario_providers:
        if str(provider_id) not in providers_raw:
            raise ManifestError(f"{scenario_id}: scenario provider '{provider_id}' has no profile")
        item = _mapping(scenario_providers[provider_id], f"scenario.providers.{provider_id}")
        windows_raw = item.get("windows", [])
        if not isinstance(windows_raw, list):
            raise ManifestError(
                f"{scenario_id}: scenario.providers.{provider_id}.windows must be a list"
            )
        windows: list[WindowUse] = []
        provider_window_rows = _mapping(providers_raw[provider_id], "provider").get("windows", [])
        allowed_labels = {
            str(window.get("label")) for window in cast(list[dict[str, Any]], provider_window_rows)
        }
        for index, window_raw in enumerate(cast(list[Any], windows_raw)):
            window = _mapping(window_raw, f"scenario.providers.{provider_id}.windows[{index}]")
            label = _string(window.get("label"), "window.label")
            if label not in allowed_labels:
                raise ManifestError(
                    f"{scenario_id}: unknown window label '{label}' for {provider_id}"
                )
            used_raw = window.get("used_pct")
            used: float | None = None if used_raw is None else _number(used_raw, "window.used_pct")
            windows.append(
                WindowUse(label=label, used_pct=used, resets_in=str(window.get("resets_in", "")))
            )
        providers[str(provider_id)] = ScenarioProvider(
            profile=str(provider_id), windows=tuple(windows)
        )
    return Scenario(
        name=scenario_id,
        description=str(body.get("description", "")),
        now=now,
        providers=providers,
        web=_bool(body.get("web", False), "scenario.web"),
        tier=str(body.get("tier", "go")),
        held=tuple(_strings(body.get("held", []), "scenario.held")),
        main=(
            str(body["main"]) if isinstance(body.get("main"), str) and body.get("main") else None
        ),
        fallbacks={
            str(k): str(v) for k, v in _mapping(body.get("fallbacks", {}), "fallbacks").items()
        },
        roles={str(k): str(v) for k, v in _mapping(body.get("roles", {}), "roles").items()},
        fallback_policy={},
        handover_stage=str(body.get("handover_stage", "none")),
        mid_task_failure=tuple(
            _strings(body.get("mid_task_failure", []), "scenario.mid_task_failure")
        ),
        capability_mode=str(body.get("capability_mode", "synthetic")),
        tags=tuple(_strings(body.get("tags", []), "scenario.tags")),
        notes=str(body.get("notes", "")),
    )


def materialize_entry(
    entry: SyntheticScenarioSpec | Mapping[str, Any],
) -> tuple[Scenario, dict[str, ModelSpec], dict[str, ProviderProfile]]:
    raw = entry.raw if isinstance(entry, SyntheticScenarioSpec) else entry
    models = materialize_models(raw)
    providers_raw = _mapping(raw.get("providers"), "entry.providers")
    profiles: dict[str, ProviderProfile] = {}
    for provider_id, spec in providers_raw.items():
        provider = _mapping(spec, f"providers.{provider_id}")
        provider_with_id = {**provider, "id": str(provider_id)}
        profiles[str(provider_id)] = materialize_profile(provider_with_id, models)
    scenario = materialize_scenario(raw)
    return scenario, models, profiles


# --------------------------------------------------------------------------- hashing / loading


def critical_role_admissibility_problems(
    suite: SyntheticSuite | Mapping[str, Any],
) -> list[str]:
    """Check via world/listing()/fact_against() that every pool row is critical-role admissible."""
    from openhood.core import crew_proposal
    from openhood.scenario.world import world

    checking = suite if isinstance(suite, SyntheticSuite) else SyntheticSuite(suite, SUITE_FILE)
    problems: list[str] = []
    for record in checking.records:
        scenario, models, profiles = materialize_entry(record)
        with world(scenario, models=models, profiles=profiles) as built:
            listed = tuple(built.listed)
            if {row.model for row in listed} != set(record.models):
                problems.append(f"{record.scenario_id}: listed pool differs from manifest models")
            for row in listed:
                for role in CRITICAL_ROLES:
                    if role in row.refused:
                        problems.append(
                            f"{record.scenario_id}: {row.model} refused for {role} "
                            f"({row.refused[role]})"
                        )
            for rows in built.rows.values():
                for candidate in rows:
                    for role in CRITICAL_ROLES:
                        code = crew_proposal.fact_against(role, candidate, {})
                        if code:
                            problems.append(
                                f"{record.scenario_id}: fact_against({role}, "
                                f"{candidate.model})={code}"
                            )
    return problems


def _manifest_canonical_body(manifest: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(value)
        for key, value in manifest.items()
        if key not in {"manifest_sha256", "result_fingerprint", "created_at"}
    }


def manifest_hash(suite: SyntheticSuite | Mapping[str, Any]) -> str:
    manifest = suite.manifest if isinstance(suite, SyntheticSuite) else suite
    return sha256_payload(_manifest_canonical_body(manifest))


def load_suite(path: Path | None = None) -> SyntheticSuite:
    source = path or SUITE_FILE
    try:
        raw: Any = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{source.name}: {exc}") from exc
    manifest = _mapping(raw, "suite")
    suite = SyntheticSuite(manifest=manifest, path=source)
    validate_manifest(suite)
    return suite


def _production_collisions() -> tuple[set[str], set[str], set[str]]:
    prod_models = set(load_models().keys())
    snapshot_models = set(load_snapshot().models)
    prod_providers = set(load_providers().keys())
    from openhood.llm import providers as llm_providers

    provider_ids = set(prod_providers) | set(llm_providers.PROVIDERS) | set(REAL_PROVIDER_IDS)
    scenario_ids = set(list_scenarios())
    return (
        prod_models | snapshot_models | set(provider_ids) | scenario_ids,
        provider_ids | scenario_ids,
        scenario_ids,
    )


def validate_manifest(suite: SyntheticSuite | Mapping[str, Any]) -> bool:
    """Validate the frozen manifest structure, cells, pairs, fingerprints and digests."""
    manifest = suite.manifest if isinstance(suite, SyntheticSuite) else suite
    if str(manifest.get("suite_id")) != SUITE_ID:
        raise ManifestError("suite.suite_id: expected synthetic-suite-v1")
    if str(manifest.get("suite_version")) != SUITE_VERSION:
        raise ManifestError("suite.suite_version: expected synthetic-suite-v1")
    if str(manifest.get("suite_schema_version")) != SUITE_SCHEMA_VERSION:
        raise ManifestError("suite.suite_schema_version: expected synthetic-suite-schema-v1")
    if str(manifest.get("protocol_version")) != PROTOCOL_VERSION:
        raise ManifestError("suite.protocol_version: expected frozen PR-3 protocol v1.1")
    if str(manifest.get("protocol_commit")) != PROTOCOL_COMMIT:
        raise ManifestError("suite.protocol_commit: expected 6c7efe0")
    if str(manifest.get("protocol_sha256")) != PROTOCOL_SHA256:
        raise ManifestError("suite.protocol_sha256: expected frozen protocol v1.1 sha256")
    if str(manifest.get("protocol_v1_commit")) != PROTOCOL_V1_COMMIT:
        raise ManifestError("suite.protocol_v1_commit: expected 3fda3c9")
    if str(manifest.get("protocol_v1_sha256")) != PROTOCOL_V1_SHA256:
        raise ManifestError("suite.protocol_v1_sha256: expected frozen protocol v1 sha256")
    if int(manifest.get("scenario_count", -1)) != 32:
        raise ManifestError("suite.scenario_count: expected 32")
    if int(manifest.get("main_factorial_cells", -1)) != 24:
        raise ManifestError("suite.main_factorial_cells: expected 24")
    if int(manifest.get("matched_pair_count", -1)) != 4:
        raise ManifestError("suite.matched_pair_count: expected 4")
    if int(manifest.get("evidence_scenario_count", -1)) != 8:
        raise ManifestError("suite.evidence_scenario_count: expected 8")
    if (
        str(manifest.get("suite_label", ""))
        != "Independently constructed, protocol-frozen synthetic evaluation suite."
    ):
        raise ManifestError("suite.suite_label: missing frozen suite label")

    raw_scenarios = manifest.get("scenarios")
    if not isinstance(raw_scenarios, list) or len(cast(list[Any], raw_scenarios)) != 32:
        raise ManifestError("suite.scenarios: expected 32 records")
    entries = [
        _mapping(item, f"suite.scenarios[{index}]")
        for index, item in enumerate(cast(list[Any], raw_scenarios))
    ]
    ids = [str(entry.get("scenario_id", "")) for entry in entries]
    if len(set(ids)) != 32:
        raise ManifestError("suite.scenario_ids: scenario ids must be unique")
    if tuple(sorted(ids)) != ALL_SCENARIO_IDS:
        raise ManifestError("suite.scenario_ids: does not match the frozen 32-id set")
    if tuple(manifest.get("scenario_ids", [])) != ALL_SCENARIO_IDS:
        raise ManifestError("suite.scenario_ids: expected sorted frozen id list")
    if ids != list(ALL_SCENARIO_IDS):
        raise ManifestError("suite.scenarios: entries must be sorted by scenario_id")

    declared_profiles = manifest.get("profile_definitions")
    if not isinstance(declared_profiles, list) or len(cast(list[Any], declared_profiles)) != 12:
        raise ManifestError("suite.profile_definitions: expected 12 profile digests")
    digests = profile_definition_digests()
    seen_profiles: dict[str, str] = {}
    for item in cast(list[Any], declared_profiles):
        record = _mapping(item, "profile_definitions[]")
        profile_id = _string(record.get("profile_id"), "profile_definitions.profile_id")
        digest = _string(record.get("profile_digest"), "profile_definitions.profile_digest")
        if profile_id not in digests:
            raise ManifestError(f"profile_definitions: unknown profile '{profile_id}'")
        if digests[profile_id] != digest:
            raise ManifestError(f"profile_definitions.{profile_id}: profile digest drift")
        seen_profiles[profile_id] = digest
    if set(seen_profiles) != set(digests):
        raise ManifestError("profile_definitions: expected all 12 unique profiles")
    if manifest.get("profile_definitions_sha256") != profile_definitions_sha256():
        raise ManifestError("suite.profile_definitions_sha256: profile definitions drift")
    if manifest.get("manifest_sha256") != manifest_hash(manifest):
        raise ManifestError("suite.manifest_sha256: manifest content hash mismatch")

    templates = _mapping(manifest.get("templates"), "suite.templates")
    expected_templates = {
        "factorial-template-v1",
        "pair-template-E1-v1",
        "pair-template-E2-v1",
        "pair-template-E3-v1",
        "pair-template-E4-v1",
    }
    if not expected_templates <= set(templates):
        raise ManifestError("suite.templates: missing frozen source template definitions")
    templates_blob = canonical_json(templates).lower()
    for phrase in _FORBIDDEN_ROLE_EXCLUSIVE_PHRASES:
        if phrase in templates_blob:
            raise ManifestError(f"suite.templates: role-exclusive wording '{phrase}' is forbidden")

    prod_models, prod_providers, prod_scenarios = _production_collisions()
    factorial_axes_seen: set[tuple[str, str, str, str]] = set()
    pair_roles: dict[str, dict[str, Mapping[str, Any]]] = {}
    all_structural: set[str] = set()
    all_model_ids: set[str] = set()
    all_provider_ids: set[str] = set()

    for entry in entries:
        scenario_id = str(entry["scenario_id"])
        where = f"scenario[{scenario_id}]"
        if scenario_id in prod_scenarios or scenario_id in prod_providers:
            raise ManifestError(f"{where}: scenario id collides with production/lab records")
        if entry.get("suite_id") != SUITE_ID or entry.get("suite_version") != SUITE_VERSION:
            raise ManifestError(f"{where}: suite id/version mismatch")
        if entry.get("suite_schema_version") != SUITE_SCHEMA_VERSION:
            raise ManifestError(f"{where}: schema version mismatch")
        family = str(entry.get("scenario_family", ""))
        if family not in {"factorial", "evidence_pair"}:
            raise ManifestError(f"{where}: unknown scenario_family")
        if str(entry.get("source_template_id", "")) not in templates:
            raise ManifestError(f"{where}: unknown source_template_id")
        if entry.get("designated_candidates_note") != DESIGNATED_CANDIDATES_NOTE:
            raise ManifestError(f"{where}: designated_candidates_note missing or altered")
        entry_notes_blob = canonical_json(
            [entry.get("designated_candidates_note"), entry.get("interaction_notes", [])]
        ).lower()
        for phrase in _FORBIDDEN_ROLE_EXCLUSIVE_PHRASES:
            if phrase in entry_notes_blob:
                raise ManifestError(f"{where}: role-exclusive wording '{phrase}' is forbidden")

        models_raw = _mapping(entry.get("models"), f"{where}.models")
        providers_raw = _mapping(entry.get("providers"), f"{where}.providers")
        if not models_raw or not providers_raw:
            raise ManifestError(f"{where}: models and providers are required")
        declared = _mapping(entry.get("declared_candidates"), f"{where}.declared_candidates")
        if set(declared) != {
            "main_candidate",
            "worker_candidate",
            "reviewer_candidate",
            "critical_identity_relation",
        }:
            raise ManifestError(f"{where}.declared_candidates: required seed fields mismatch")
        pooled_model_ids: set[str] = set()
        for provider_raw in providers_raw.values():
            provider = _mapping(provider_raw, f"{where}.providers")
            pooled_model_ids.update(_strings(provider.get("models"), f"{where}.providers.models"))
        for field in ("main_candidate", "worker_candidate", "reviewer_candidate"):
            candidate_id = _string(declared.get(field), f"{where}.declared_candidates.{field}")
            if candidate_id not in models_raw:
                raise ManifestError(
                    f"{where}.declared_candidates.{field}: unknown model '{candidate_id}'"
                )
            if candidate_id not in pooled_model_ids:
                raise ManifestError(
                    f"{where}.declared_candidates.{field}: '{candidate_id}' not in provider pool"
                )
        for model_id, model_raw in models_raw.items():
            model = _mapping(model_raw, f"{where}.models.{model_id}")
            model_id_str = str(model_id)
            if model_id_str in prod_models:
                raise ManifestError(
                    f"{where}: model '{model_id_str}' collides with production/snapshot/lab records"
                )
            if model_id_str.startswith("sim-"):
                raise ManifestError(
                    f"{where}: model '{model_id_str}' reuses the sim- lab namespace"
                )
            expected_family = model_family(model_id_str)
            manifest_family = str(model.get("family", ""))
            if manifest_family not in SYNTHETIC_FAMILIES or expected_family != manifest_family:
                raise ManifestError(
                    f"{where}.models.{model_id_str}: family must match frozen synthetic namespace"
                )
            if model.get("synthetic") is not True:
                raise ManifestError(f"{where}.models.{model_id_str}: synthetic must be true")
            bench_raw = model.get("bench")
            if model.get("bench_source") != "synthetic-scenario":
                raise ManifestError(
                    f"{where}.models.{model_id_str}: bench_source must be synthetic-scenario"
                )
            if bench_raw is not None:
                bench = _mapping(bench_raw, f"{where}.models.{model_id_str}.bench")
                for key in (
                    "aa_intelligence",
                    "aa_coding_agent",
                    "terminal_bench",
                    "design_arena_elo",
                ):
                    _number(bench.get(key), f"{where}.models.{model_id_str}.bench.{key}")
                _number(
                    bench.get("design_arena_categories"),
                    f"{where}.models.{model_id_str}.bench.categories",
                )
            if model.get("context") != 200000:
                raise ManifestError(f"{where}.models.{model_id_str}: context must be 200000")
            if tuple(model.get("inputs", [])) != ("text", "image"):
                raise ManifestError(f"{where}.models.{model_id_str}: inputs must be text,image")
            if tuple(model.get("efforts", [])) != ("low", "medium", "high"):
                raise ManifestError(
                    f"{where}.models.{model_id_str}: efforts must be low,medium,high"
                )
            _bool(model.get("training", False), f"{where}.models.{model_id_str}.training")
            all_model_ids.add(model_id_str)
        for provider_id, provider_raw in providers_raw.items():
            provider = _mapping(provider_raw, f"{where}.providers.{provider_id}")
            provider_id_str = str(provider_id)
            if provider_id_str in prod_providers:
                raise ManifestError(
                    f"{where}: provider '{provider_id_str}' collides with production/lab providers"
                )
            all_provider_ids.add(provider_id_str)
            if provider.get("kind") not in ("subscription", "metered", "local"):
                raise ManifestError(f"{where}.providers.{provider_id_str}: invalid kind")
            if provider.get("usage", "none") not in (
                "endpoint",
                "headers",
                "learned",
                "metered",
                "none",
            ):
                raise ManifestError(f"{where}.providers.{provider_id_str}: invalid usage")
            listed_models = _strings(
                provider.get("models"), f"{where}.providers.{provider_id_str}.models"
            )
            if not listed_models:
                raise ManifestError(f"{where}.providers.{provider_id_str}: models required")
            for model_id in listed_models:
                if model_id not in models_raw:
                    raise ManifestError(
                        f"{where}.providers.{provider_id_str}: unknown model '{model_id}'"
                    )
            windows_raw = provider.get("windows", [])
            if not isinstance(windows_raw, list):
                raise ManifestError(f"{where}.providers.{provider_id_str}.windows: expected list")
            for item in cast(list[Any], windows_raw):
                window = _mapping(item, f"{where}.providers.{provider_id_str}.windows")
                if not re.match(r"^\d+(?:\.\d+)?[hdw]$", str(window.get("span", ""))):
                    raise ManifestError(f"{where}.providers.{provider_id_str}: invalid window span")
                if window.get("share") is not None and not 0 < float(window["share"]) <= 1:
                    raise ManifestError(
                        f"{where}.providers.{provider_id_str}: invalid window share"
                    )

        if family == "factorial":
            axes = _mapping(entry.get("axis_values"), f"{where}.axis_values")
            if set(axes) != set(FACTORIAL_AXES):
                raise ManifestError(f"{where}: factorial axis keys mismatch")
            key = tuple(str(axes[name]) for name in FACTORIAL_AXES)
            for name, value in zip(FACTORIAL_AXES, key, strict=True):
                if value not in FACTORIAL_AXES[name]:
                    raise ManifestError(f"{where}.axis_values.{name}: invalid level '{value}'")
            factorial_axes_seen.add(cast(tuple[str, str, str, str], key))
            expected_relation = (
                "same_id" if axes["critical_role_identity"] == "shared" else "distinct_ids"
            )
            declared = _mapping(entry.get("declared_candidates"), f"{where}.declared_candidates")
            if declared.get("critical_identity_relation") != expected_relation:
                raise ManifestError(f"{where}: declared critical identity relation mismatch")
            if axes["critical_role_identity"] == "shared":
                if declared.get("main_candidate") != declared.get("worker_candidate"):
                    raise ManifestError(f"{where}: shared factorial cell must share main/worker id")
            elif declared.get("main_candidate") == declared.get("worker_candidate"):
                raise ManifestError(
                    f"{where}: distinct factorial cell must use distinct main/worker ids"
                )
            pair_value = entry.get("matched_pair")
            if pair_value is not None:
                raise ManifestError(f"{where}: factorial scenario must not carry matched_pair")
        else:
            axes = _mapping(entry.get("axis_values"), f"{where}.axis_values")
            if set(axes) != {"pair_id", "role", "evidence_axis", "evidence_state"}:
                raise ManifestError(f"{where}: pair axis keys mismatch")
            pair_id = str(axes.get("pair_id"))
            role = str(axes.get("role"))
            if pair_id not in {"E1", "E2", "E3", "E4"} or role not in {"control", "intervention"}:
                raise ManifestError(f"{where}: invalid pair/role")
            if str(entry.get("source_template_id")) != f"pair-template-{pair_id}-v1":
                raise ManifestError(f"{where}: pair template mismatch")
            pair = _mapping(entry.get("matched_pair"), f"{where}.matched_pair")
            if pair.get("pair_id") != pair_id or pair.get("role") != role:
                raise ManifestError(f"{where}: matched_pair metadata mismatch")
            if pair.get("changed_input_path") != _PAIR_CHANGED_PATH[pair_id]:
                raise ManifestError(f"{where}: matched_pair changed_input_path mismatch")
            _string(pair.get("atomic_change_scope"), f"{where}.matched_pair.atomic_change_scope")
            expected_counterpart = (
                f"syn-{pair_id.lower()}-{'intervention' if role == 'control' else 'control'}"
            )
            if pair.get("counterpart_id") != expected_counterpart:
                raise ManifestError(f"{where}: matched_pair counterpart mismatch")
            pair_roles.setdefault(pair_id, {})[role] = entry
            declared = _mapping(entry.get("declared_candidates"), f"{where}.declared_candidates")
            if declared.get("critical_identity_relation") != "distinct_ids":
                raise ManifestError(f"{where}: pair bases must declare distinct critical ids")
            if axes.get("pair_id") != pair_id:
                raise ManifestError(f"{where}: pair_id mismatch")

        if "evidence_availability" not in entry:
            raise ManifestError(f"{where}: evidence_availability required")
        availability = _mapping(
            entry.get("evidence_availability"), f"{where}.evidence_availability"
        )
        if set(availability) != {
            "cost_known",
            "worker_scored",
            "quota_readable",
            "reviewer_admissible",
        }:
            raise ManifestError(f"{where}.evidence_availability: required keys mismatch")
        for key, value in availability.items():
            _bool(value, f"{where}.evidence_availability.{key}")

        computed_input = scenario_input_fingerprint(entry)
        if entry.get("input_fingerprint") != computed_input:
            raise ManifestError(f"{where}: input_fingerprint mismatch")
        computed_structural = structural_fingerprint(entry)
        if entry.get("structural_fingerprint") != computed_structural:
            raise ManifestError(f"{where}: structural_fingerprint mismatch")
        if computed_structural in all_structural:
            raise ManifestError(f"{where}: exact structural duplicate inside synthetic suite")
        all_structural.add(computed_structural)
        provenance = _mapping(entry.get("synthetic_provenance"), f"{where}.synthetic_provenance")
        if provenance.get("source") != "synthetic-protocol-v1":
            raise ManifestError(f"{where}: synthetic_provenance.source mismatch")
        for flag in (
            "no_production_records",
            "no_frozen_scenario_copy",
            "regret_values_not_inputs",
        ):
            if provenance.get(flag) is not True:
                raise ManifestError(f"{where}: synthetic_provenance.{flag} must be true")
        if provenance.get("generator_version") != SUITE_VERSION:
            raise ManifestError(f"{where}: synthetic_provenance.generator_version mismatch")
        if provenance.get("protocol_version") != PROTOCOL_VERSION:
            raise ManifestError(f"{where}: synthetic_provenance.protocol_version mismatch")
        if provenance.get("protocol_commit") != PROTOCOL_COMMIT:
            raise ManifestError(f"{where}: synthetic_provenance.protocol_commit mismatch")
        if provenance.get("protocol_v1_commit") != PROTOCOL_V1_COMMIT:
            raise ManifestError(f"{where}: synthetic_provenance.protocol_v1_commit mismatch")

    expected_axes = {
        (topology, identity, fit, resource)
        for topology in FACTORIAL_AXES["candidate_topology"]
        for identity in FACTORIAL_AXES["critical_role_identity"]
        for fit in FACTORIAL_AXES["worker_fit_input"]
        for resource in FACTORIAL_AXES["resource_pressure"]
    }
    if len(factorial_axes_seen) != 24 or factorial_axes_seen != expected_axes:
        raise ManifestError("factorial cells: expected full 3x2x2x2 grid of 24 cells")
    if set(pair_roles) != {"E1", "E2", "E3", "E4"} or any(
        set(roles) != {"control", "intervention"} for roles in pair_roles.values()
    ):
        raise ManifestError("matched pairs: expected 4 complete control/intervention pairs")
    for pair_id, roles in pair_roles.items():
        control = roles["control"]
        intervention = roles["intervention"]
        path = _PAIR_CHANGED_PATH[pair_id]
        diff = pair_diff_paths(control, intervention)
        if diff != [path]:
            raise ManifestError(f"pair {pair_id}: expected exactly [{path}] changed, got {diff}")
        left_hash, right_hash = pair_canonical_fingerprint_without_path(control, intervention, path)
        if left_hash != right_hash:
            raise ManifestError(f"pair {pair_id}: canonical payload differs outside {path}")
        if control.get("structural_fingerprint") == intervention.get("structural_fingerprint"):
            raise ManifestError(
                f"pair {pair_id}: intervention did not change structural fingerprint"
            )
        if pair_diff_paths(control, intervention) == []:
            raise ManifestError(f"pair {pair_id}: empty pair diff")

    if "result_fingerprint" in manifest and manifest.get("result_fingerprint") is not None:
        fp = manifest.get("result_fingerprint")
        if not isinstance(fp, str) or len(fp) != 64:
            raise ManifestError("suite.result_fingerprint: expected null or sha256 hex")
    if manifest.get("created_at") != CREATED_AT:
        raise ManifestError("suite.created_at: expected frozen constant")
    if not all_model_ids or not all_provider_ids:
        raise ManifestError("suite: models and providers required")
    return True


__all__ = [
    "ALL_SCENARIO_IDS",
    "CREATED_AT",
    "CRITICAL_ROLES",
    "DATA_DIR",
    "DESIGNATED_CANDIDATES_NOTE",
    "FACTORIAL_AXES",
    "FACTORIAL_IDS",
    "FIXED_NOW",
    "GOLDEN_FILE",
    "ManifestError",
    "MatchedPairSpec",
    "PAIR_IDS",
    "PROTOCOL_COMMIT",
    "PROTOCOL_SHA256",
    "PROTOCOL_V1_COMMIT",
    "PROTOCOL_V1_SHA256",
    "PROTOCOL_V1_VERSION",
    "PROTOCOL_VERSION",
    "SUITE_FILE",
    "SUITE_ID",
    "SUITE_SCHEMA_VERSION",
    "SUITE_VERSION",
    "SYNTHETIC_FAMILIES",
    "SyntheticModelSpec",
    "SyntheticProviderSpec",
    "SyntheticScenarioSpec",
    "SyntheticSuite",
    "canonical_json",
    "critical_role_admissibility_problems",
    "load_suite",
    "manifest_hash",
    "manifest_profile_digests",
    "materialize_entry",
    "materialize_models",
    "materialize_profile",
    "materialize_scenario",
    "pair_diff_paths",
    "pair_canonical_fingerprint_without_path",
    "profile_definition_drift",
    "profile_definition_digests",
    "profile_definitions_sha256",
    "remove_path",
    "scenario_input_fingerprint",
    "scenario_input_payload",
    "sha256_payload",
    "structural_fingerprint",
    "structural_payload",
    "validate_manifest",
]
