# pyright: reportPrivateUsage=false
"""PR-2 lab-only worker-fit guardrail sensitivity & objective trade-off characterization.

This module is an explicit-opt-in laboratory experiment on top of the frozen PR-1 legacy
reference (`legacy-v1` / `legacy-lab-objective-v1`). It enumerates the declared legacy
assignment domain once per scenario and characterizes selection under versioned lab
profiles. It is not a product selector, makes no network/LLM calls, reads no clock, and uses
no mutable module cache.

Frozen experiment contract (version `crew-tradeoff-lab-v1`):

- Reference universe `C_s` = all legacy-check-valid complete assignments in the declared
  legacy domain, both FEASIBLE and DEGRADED, independent of new guardrails and objectives.
- Worker role-fit evidence is tri-state: known centi integer, or UNKNOWN. Unknown is never
  converted to zero, a floor, a pass, or a fail; known_required restricts selection to known
  evidence and strict guardrails select only PASS.
- Profiles cover two objectives (`legacy-lab-objective-v1`, `worker-fit-first-lab-v1`) and
  three constraint/evidence settings (legacy evidence, known_required, and absolute floor /
  relative tolerance guardrails). Guardrail is a constraint, never an objective.
- Exact trade-off boundary metrics separate unavoidable constraint sacrifice from objective
  selection sacrifice.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from openhood.core import crew_optimizer, crew_proposal
from openhood.core.crew_optimizer import ObjectiveScore
from openhood.core.crew_proposal import Listed, Pick

BASE_POLICY_VERSION = "legacy-v1"
LEGACY_OBJECTIVE_VERSION = "legacy-lab-objective-v1"
WORKER_FIRST_OBJECTIVE_VERSION = "worker-fit-first-lab-v1"
GUARDRAIL_VERSION = "worker-fit-guardrail-lab-v1"
REFERENCE_POPULATION_VERSION = "legacy-admissible-v1"
ANALYSIS_VERSION = "crew-tradeoff-lab-v1"
FROZEN_BASELINE_COMMIT = "ebeaf6c"

SELECTED = "SELECTED"
BASE_INFEASIBLE = "BASE_INFEASIBLE"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT = "NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"
SELECTION_STATUSES = (
    SELECTED,
    BASE_INFEASIBLE,
    INSUFFICIENT_EVIDENCE,
    NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT,
)

GUARDRAIL_PASS = "PASS"
GUARDRAIL_FAIL = "FAIL"
GUARDRAIL_UNKNOWN = "UNKNOWN"

EVIDENCE_LEGACY = "legacy"
EVIDENCE_KNOWN_REQUIRED = "known_required"
EVIDENCE_MODES = (EVIDENCE_LEGACY, EVIDENCE_KNOWN_REQUIRED)

GUARDRAIL_NONE = "none"
GUARDRAIL_ABSOLUTE = "absolute"
GUARDRAIL_RELATIVE = "relative"
GUARDRAIL_KINDS = (GUARDRAIL_NONE, GUARDRAIL_ABSOLUTE, GUARDRAIL_RELATIVE)

OUTCOME_RANK = {"FEASIBLE": 0, "DEGRADED": 1}

FLOOR_GRID_CENTI = (0, 2000, 4000, 6000, 8000, 10000)
TOLERANCE_GRID_CENTI = (0, 2000, 4000, 6000, 8000, 10000)

_ROLE_ORDER = crew_optimizer.ROLES
_GAP_ORDER = crew_optimizer.ASSURANCE_GAP_ORDER


class TradeoffConfigError(ValueError):
    """Unsupported or ambiguous trade-off experiment configuration."""


# --------------------------------------------------------------------------- configuration


def _require_nonempty_str(value: object, *, name: str) -> None:
    if not isinstance(value, str) or not value:
        raise TradeoffConfigError(f"{name} must be a non-empty string")


def _require_type(value: object, expected: type, *, name: str) -> None:
    if not isinstance(value, expected):
        raise TradeoffConfigError(f"{name} must be a {expected.__name__}")


def _validate_centi(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TradeoffConfigError(f"{name} must be an int centi value, got {value!r}")
    if not 0 <= value <= 10000:
        raise TradeoffConfigError(f"{name} must be in 0..10000 centi, got {value!r}")
    return value


@dataclass(frozen=True)
class WorkerGuardrailConfig:
    """Versioned worker-fit guardrail definition (a constraint, not an objective)."""

    kind: str = GUARDRAIL_NONE
    parameter_centi: int | None = None
    version: str = GUARDRAIL_VERSION

    def __post_init__(self) -> None:
        if self.version != GUARDRAIL_VERSION:
            raise TradeoffConfigError(f"unsupported guardrail version: {self.version!r}")
        _require_nonempty_str(self.kind, name="guardrail kind")
        if self.kind not in GUARDRAIL_KINDS:
            raise TradeoffConfigError(f"unsupported guardrail kind: {self.kind!r}")
        if self.kind == GUARDRAIL_NONE:
            if self.parameter_centi is not None:
                raise TradeoffConfigError("guardrail kind 'none' must not carry a centi parameter")
        else:
            _validate_centi(self.parameter_centi, name="guardrail parameter_centi")

    @property
    def enabled(self) -> bool:
        return self.kind != GUARDRAIL_NONE

    def evaluate(
        self,
        worker_fit_centi: int | None,
        best_known_admissible_worker_fit_centi: int | None,
    ) -> str:
        """Three-valued guardrail result; unknown evidence is never PASS or FAIL."""
        if worker_fit_centi is None:
            return GUARDRAIL_UNKNOWN
        if self.kind == GUARDRAIL_NONE:
            return GUARDRAIL_PASS
        assert self.parameter_centi is not None
        if self.kind == GUARDRAIL_ABSOLUTE:
            return GUARDRAIL_PASS if worker_fit_centi >= self.parameter_centi else GUARDRAIL_FAIL
        if best_known_admissible_worker_fit_centi is None:
            return GUARDRAIL_UNKNOWN
        return (
            GUARDRAIL_PASS
            if best_known_admissible_worker_fit_centi - worker_fit_centi <= self.parameter_centi
            else GUARDRAIL_FAIL
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "parameter_centi": self.parameter_centi,
            "version": self.version,
        }


@dataclass(frozen=True)
class TradeoffProfile:
    """Immutable, validated experiment profile definition."""

    profile_id: str
    label: str
    evidence_mode: str = EVIDENCE_KNOWN_REQUIRED
    guardrail: WorkerGuardrailConfig = field(default_factory=WorkerGuardrailConfig)
    objective_version: str = LEGACY_OBJECTIVE_VERSION
    base_policy_version: str = BASE_POLICY_VERSION
    reference_population_version: str = REFERENCE_POPULATION_VERSION
    analysis_version: str = ANALYSIS_VERSION
    alias_of: str | None = None

    def __post_init__(self) -> None:
        _require_nonempty_str(self.profile_id, name="profile_id")
        _require_nonempty_str(self.label, name="profile label")
        if self.base_policy_version != BASE_POLICY_VERSION:
            raise TradeoffConfigError(
                f"unsupported base_policy_version: {self.base_policy_version!r}"
            )
        if self.reference_population_version != REFERENCE_POPULATION_VERSION:
            raise TradeoffConfigError(
                f"unsupported reference_population_version: {self.reference_population_version!r}"
            )
        if self.analysis_version != ANALYSIS_VERSION:
            raise TradeoffConfigError(f"unsupported analysis_version: {self.analysis_version!r}")
        if self.objective_version not in (
            LEGACY_OBJECTIVE_VERSION,
            WORKER_FIRST_OBJECTIVE_VERSION,
        ):
            raise TradeoffConfigError(f"unsupported objective_version: {self.objective_version!r}")
        if self.evidence_mode not in EVIDENCE_MODES:
            raise TradeoffConfigError(f"unsupported evidence_mode: {self.evidence_mode!r}")
        _require_type(self.guardrail, WorkerGuardrailConfig, name="guardrail")
        if self.alias_of is not None:
            _require_nonempty_str(self.alias_of, name="alias_of")
        if self.evidence_mode == EVIDENCE_LEGACY:
            if self.objective_version != LEGACY_OBJECTIVE_VERSION:
                raise TradeoffConfigError("legacy evidence mode requires legacy-lab-objective-v1")
            if self.guardrail.enabled:
                raise TradeoffConfigError("legacy evidence mode cannot use a worker guardrail")
        if self.objective_version == WORKER_FIRST_OBJECTIVE_VERSION:
            if self.evidence_mode != EVIDENCE_KNOWN_REQUIRED:
                raise TradeoffConfigError(
                    "worker-fit-first objective requires known_required evidence"
                )
            if self.guardrail.enabled:
                raise TradeoffConfigError(
                    "worker-fit-first objective is defined only without a guardrail"
                )
        if self.guardrail.enabled:
            if self.evidence_mode != EVIDENCE_KNOWN_REQUIRED:
                raise TradeoffConfigError("worker guardrail requires known_required evidence")
            if self.objective_version != LEGACY_OBJECTIVE_VERSION:
                raise TradeoffConfigError("worker guardrail requires legacy-lab-objective-v1")

    @property
    def known_required(self) -> bool:
        return self.evidence_mode == EVIDENCE_KNOWN_REQUIRED

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "label": self.label,
            "evidence_mode": self.evidence_mode,
            "guardrail": self.guardrail.as_dict(),
            "objective_version": self.objective_version,
            "base_policy_version": self.base_policy_version,
            "reference_population_version": self.reference_population_version,
            "analysis_version": self.analysis_version,
            "alias_of": self.alias_of,
            "known_required": self.known_required,
            "profile_digest": profile_digest(self),
        }


def _profile_payload(profile: TradeoffProfile) -> dict[str, Any]:
    return {
        "profile_id": profile.profile_id,
        "label": profile.label,
        "evidence_mode": profile.evidence_mode,
        "guardrail": profile.guardrail.as_dict(),
        "objective_version": profile.objective_version,
        "base_policy_version": profile.base_policy_version,
        "reference_population_version": profile.reference_population_version,
        "analysis_version": profile.analysis_version,
        "alias_of": profile.alias_of,
    }


def profile_digest(profile: TradeoffProfile) -> str:
    """Deterministic identity digest of one experiment profile."""
    text = json.dumps(_profile_payload(profile), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _legacy_profile() -> TradeoffProfile:
    return TradeoffProfile(
        profile_id="L",
        label="legacy (legacy evidence, no guardrail, legacy objective)",
        evidence_mode=EVIDENCE_LEGACY,
        guardrail=WorkerGuardrailConfig(),
        objective_version=LEGACY_OBJECTIVE_VERSION,
    )


def _known_only_profile() -> TradeoffProfile:
    return TradeoffProfile(
        profile_id="K",
        label="known_only (known_required, no guardrail, legacy objective)",
        evidence_mode=EVIDENCE_KNOWN_REQUIRED,
        guardrail=WorkerGuardrailConfig(),
        objective_version=LEGACY_OBJECTIVE_VERSION,
    )


def _worker_first_profile() -> TradeoffProfile:
    return TradeoffProfile(
        profile_id="W",
        label="worker_fit_first (known_required, no guardrail, worker-fit-first)",
        evidence_mode=EVIDENCE_KNOWN_REQUIRED,
        guardrail=WorkerGuardrailConfig(),
        objective_version=WORKER_FIRST_OBJECTIVE_VERSION,
    )


def _floor_profile(centi: int, alias_of: str | None = None) -> TradeoffProfile:
    return TradeoffProfile(
        profile_id=f"A({centi})",
        label=f"absolute floor {centi} centi ({centi / 100:g} fit points)",
        evidence_mode=EVIDENCE_KNOWN_REQUIRED,
        guardrail=WorkerGuardrailConfig(kind=GUARDRAIL_ABSOLUTE, parameter_centi=centi),
        objective_version=LEGACY_OBJECTIVE_VERSION,
        alias_of=alias_of,
    )


def _tolerance_profile(centi: int, alias_of: str | None = None) -> TradeoffProfile:
    return TradeoffProfile(
        profile_id=f"R({centi})",
        label=f"relative tolerance {centi} centi ({centi / 100:g} fit points)",
        evidence_mode=EVIDENCE_KNOWN_REQUIRED,
        guardrail=WorkerGuardrailConfig(kind=GUARDRAIL_RELATIVE, parameter_centi=centi),
        objective_version=LEGACY_OBJECTIVE_VERSION,
        alias_of=alias_of,
    )


LEGACY_PROFILE = _legacy_profile()
KNOWN_ONLY_PROFILE = _known_only_profile()
WORKER_FIRST_PROFILE = _worker_first_profile()
FLOOR_UNIQUE_PROFILES = tuple(_floor_profile(v) for v in (2000, 4000, 6000, 8000, 10000))
TOLERANCE_UNIQUE_PROFILES = tuple(_tolerance_profile(v) for v in (2000, 4000, 6000, 8000))
UNIQUE_PROFILES = (
    LEGACY_PROFILE,
    KNOWN_ONLY_PROFILE,
    WORKER_FIRST_PROFILE,
    *FLOOR_UNIQUE_PROFILES,
    *TOLERANCE_UNIQUE_PROFILES,
)
ALIAS_PROFILES = (
    _floor_profile(0, alias_of="K"),
    _tolerance_profile(10000, alias_of="K"),
    _tolerance_profile(0, alias_of="W"),
)
ALL_PROFILES = (*UNIQUE_PROFILES, *ALIAS_PROFILES)
PROFILE_BY_ID = {profile.profile_id: profile for profile in ALL_PROFILES}
UNIQUE_PROFILE_BY_ID = {profile.profile_id: profile for profile in UNIQUE_PROFILES}


def _validate_max_nodes(max_nodes: object) -> int | None:
    if max_nodes is None:
        return None
    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int):
        raise TradeoffConfigError("max_nodes must be null or a positive int")
    if max_nodes < 1:
        raise TradeoffConfigError("max_nodes must be at least 1")
    return max_nodes


# --------------------------------------------------------------------------- requests/digests


def _canonical_listed_payload(listed: Sequence[Listed]) -> list[dict[str, Any]]:
    rows = crew_optimizer._canonical_rows(listed)
    return [crew_optimizer._row_payload(row) for row in rows]


def _sha256_payload(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TradeoffRequest:
    """Frozen legacy input snapshot + one lab profile + optional node budget."""

    listed: Sequence[Listed]
    profile: TradeoffProfile
    max_nodes: int | None = None

    def __post_init__(self) -> None:
        _require_type(self.profile, TradeoffProfile, name="profile")
        _validate_max_nodes(self.max_nodes)


def input_digest(request: TradeoffRequest) -> str:
    """Replay digest over canonical listed snapshot, profile config and node budget."""
    _require_type(request, TradeoffRequest, name="request")
    _validate_max_nodes(request.max_nodes)
    payload = {
        "listed": _canonical_listed_payload(request.listed),
        "profile": _profile_payload(request.profile),
        "max_nodes": request.max_nodes,
    }
    return _sha256_payload(payload)


def analysis_input_digest(
    listed: Sequence[Listed],
    profiles: Sequence[TradeoffProfile] = ALL_PROFILES,
    *,
    max_nodes: int | None = None,
) -> str:
    """Replay digest for a scenario-level trade-off analysis (all versioned settings)."""
    _validate_max_nodes(max_nodes)
    payload = {
        "listed": _canonical_listed_payload(listed),
        "analysis_version": ANALYSIS_VERSION,
        "base_policy_version": BASE_POLICY_VERSION,
        "reference_population_version": REFERENCE_POPULATION_VERSION,
        "guardrail_version": GUARDRAIL_VERSION,
        "profiles": [_profile_payload(profile) for profile in profiles],
        "max_nodes": max_nodes,
    }
    return _sha256_payload(payload)


# --------------------------------------------------------------------------- assignment model


@dataclass(frozen=True)
class TradeoffAssignment:
    """One check-valid complete assignment in the declared legacy lab domain."""

    outcome: str
    worker_fit_centi: int | None
    main_fit_centi: int | None
    total_role_fit_centi: int
    unscored_required_roles: int
    assurance_gaps: tuple[int, ...]
    unknown_cost_roles: int
    cost_rank_sum: int
    cost_comparable: bool
    worker_id: str | None
    main_id: str | None
    worker_cost_band: str | None
    main_cost_band: str | None
    objective: ObjectiveScore
    answer: Mapping[str, Any]
    picks: Mapping[str, Pick]
    primary_signature: tuple[tuple[str, str] | None, ...]

    @property
    def assurance_gap_codes(self) -> tuple[str, ...]:
        return tuple(
            code for code, flag in zip(_GAP_ORDER, self.assurance_gaps, strict=False) if flag
        )

    def legacy_sort_key(self) -> tuple[Any, ...]:
        return self.objective.sort_key()

    def worker_first_sort_key(self) -> tuple[Any, ...]:
        if self.worker_fit_centi is None:
            raise TradeoffConfigError(
                "worker-fit-first key is undefined without known worker role-fit"
            )
        return (-self.worker_fit_centi, self.objective.sort_key())

    def summary(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "worker_fit_centi": self.worker_fit_centi,
            "main_fit_centi": self.main_fit_centi,
            "total_role_fit_centi": self.total_role_fit_centi,
            "unscored_required_roles": self.unscored_required_roles,
            "assurance_gaps": list(self.assurance_gaps),
            "assurance_gap_codes": list(self.assurance_gap_codes),
            "unknown_cost_roles": self.unknown_cost_roles,
            "cost_rank_sum": self.cost_rank_sum,
            "cost_comparable": self.cost_comparable,
            "worker_id": self.worker_id,
            "main_id": self.main_id,
            "worker_cost_band": self.worker_cost_band,
            "main_cost_band": self.main_cost_band,
            "primary_signature": [
                None if item is None else list(item) for item in self.primary_signature
            ],
        }


@dataclass(frozen=True)
class _Universe:
    assignments: tuple[TradeoffAssignment, ...]
    nodes: int
    primary_total: int
    primary_valid: int
    pruned_primary: int
    primary_prefilter_calls: int
    validator_calls: int
    full_validator_calls: int
    fallback_completion_attempts: int
    max_nodes: int | None
    truncated: bool
    budget_exhausted_reason: str | None
    search_complete: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "nodes": self.nodes,
            "primary_total": self.primary_total,
            "primary_valid": self.primary_valid,
            "pruned_primary": self.pruned_primary,
            "primary_prefilter_calls": self.primary_prefilter_calls,
            "validator_calls": self.validator_calls,
            "full_validator_calls": self.full_validator_calls,
            "fallback_completion_attempts": self.fallback_completion_attempts,
            "max_nodes": self.max_nodes,
            "truncated": self.truncated,
            "budget_exhausted_reason": self.budget_exhausted_reason,
            "search_complete": self.search_complete,
            "complete_assignment_count": len(self.assignments),
        }


def _fit_centi(row: Listed | None, role: str) -> int | None:
    if row is None:
        return None
    score = row.role_scores.get(role)
    if score is None:
        return None
    return int(round(score * 100))


def _unpick_count(required_roles: Sequence[str], picks: Mapping[str, Pick]) -> int:
    return sum(1 for role in required_roles if picks.get(role) is None)


def enumerate_assignments(listed: Sequence[Listed], *, max_nodes: int | None = None) -> _Universe:
    """Enumerate the declared legacy assignment universe completely within the node budget.

    Uses the shared PR-1 structural main+worker prefilter (fixed-primary entry/capability
    problems that no completion can repair). It applies no objective-specific pruning,
    dominance filtering, or early best-only logic. Every returned assignment is independently
    re-validated with the unchanged `crew_proposal.check`.
    """
    _validate_max_nodes(max_nodes)
    rows = crew_optimizer._canonical_rows(listed)
    fits = crew_optimizer._fits(rows)
    options = crew_optimizer._role_options(fits)
    option_lists = [options[role] for role in _ROLE_ORDER]
    primary_total = 1
    for items in option_lists:
        primary_total *= len(items)
    pair_valid = crew_optimizer._primary_worker_valid_pairs(rows, fits, options)
    primary_prefilter_calls = len(pair_valid)
    validator_calls = primary_prefilter_calls
    full_validator_calls = 0
    fallback_completion_attempts = 0
    by_id = {row.id: row for row in rows}
    assignments: list[TradeoffAssignment] = []
    nodes = 0
    primary_valid = 0
    pruned_primary = 0
    truncated = False

    for combination in itertools.product(*option_lists):
        if max_nodes is not None and nodes >= max_nodes:
            truncated = True
            break
        nodes += 1
        primary = dict(zip(_ROLE_ORDER, combination, strict=True))
        main_row = primary.get("main")
        worker_row = primary.get("worker")
        pair_key = (
            main_row.id if main_row is not None else None,
            worker_row.id if worker_row is not None else None,
        )
        if not pair_valid.get(pair_key, False):
            pruned_primary += 1
            continue
        completed = crew_optimizer._complete_crew(rows, fits, primary)
        validator_calls += completed.validator_calls
        full_validator_calls += completed.validator_calls
        fallback_completion_attempts += completed.fallback_calls
        if completed.answer is None or completed.picks is None:
            continue
        answer = completed.answer
        picks, problems = crew_proposal.check(answer, rows)
        validator_calls += 1
        full_validator_calls += 1
        if problems:
            continue
        assessment = crew_optimizer.assess_legacy(rows, picks, problems)
        if assessment.outcome not in ("FEASIBLE", "DEGRADED"):
            continue
        objective = crew_optimizer.objective_for(rows, picks, assessment)
        worker_pick = picks.get("worker")
        main_pick = picks.get("main")
        worker_row_picked = by_id.get(worker_pick.target.label) if worker_pick is not None else None
        main_row_picked = by_id.get(main_pick.target.label) if main_pick is not None else None
        required_roles = objective.required_roles
        unpicked_required = _unpick_count(required_roles, picks)
        cost_comparable = objective.unknown_cost_roles == 0 and unpicked_required == 0
        primary_signature = tuple(
            None if primary.get(role) is None else (primary[role].provider, primary[role].model)  # type: ignore[union-attr]
            for role in _ROLE_ORDER
        )
        assignment = TradeoffAssignment(
            outcome=assessment.outcome,
            worker_fit_centi=_fit_centi(worker_row_picked, "worker"),
            main_fit_centi=_fit_centi(main_row_picked, "main"),
            total_role_fit_centi=objective.role_fit_sum_centi,
            unscored_required_roles=objective.unscored_required_roles,
            assurance_gaps=objective.assurance_gaps,
            unknown_cost_roles=objective.unknown_cost_roles,
            cost_rank_sum=objective.cost_rank_sum,
            cost_comparable=cost_comparable,
            worker_id=worker_row_picked.id if worker_row_picked is not None else None,
            main_id=main_row_picked.id if main_row_picked is not None else None,
            worker_cost_band=(
                worker_row_picked.cost_band if worker_row_picked is not None else None
            ),
            main_cost_band=main_row_picked.cost_band if main_row_picked is not None else None,
            objective=objective,
            answer=answer,
            picks=picks,
            primary_signature=primary_signature,
        )
        primary_valid += 1
        assignments.append(assignment)

    complete = not truncated
    return _Universe(
        assignments=tuple(assignments),
        nodes=nodes,
        primary_total=primary_total,
        primary_valid=primary_valid,
        pruned_primary=pruned_primary,
        primary_prefilter_calls=primary_prefilter_calls,
        validator_calls=validator_calls,
        full_validator_calls=full_validator_calls,
        fallback_completion_attempts=fallback_completion_attempts,
        max_nodes=max_nodes,
        truncated=truncated,
        budget_exhausted_reason="primary_node_limit" if truncated else None,
        search_complete=complete,
    )


# --------------------------------------------------------------------------- reference metrics


def _max_centi(values: Sequence[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return max(known) if known else None


@dataclass(frozen=True)
class TradeoffBoundary:
    """Exact trade-off boundary; null when complete evidence is absent."""

    best_known_admissible_worker_fit_centi: int | None
    best_known_feasible_worker_fit_centi: int | None
    minimum_worker_regret_for_feasible_centi: int | None
    max_absolute_floor_preserving_feasible_centi: int | None
    minimum_relative_tolerance_for_feasible_centi: int | None
    exact: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "best_known_admissible_worker_fit_centi": (self.best_known_admissible_worker_fit_centi),
            "best_known_feasible_worker_fit_centi": self.best_known_feasible_worker_fit_centi,
            "minimum_worker_regret_for_feasible_centi": (
                self.minimum_worker_regret_for_feasible_centi
            ),
            "max_absolute_floor_preserving_feasible_centi": (
                self.max_absolute_floor_preserving_feasible_centi
            ),
            "minimum_relative_tolerance_for_feasible_centi": (
                self.minimum_relative_tolerance_for_feasible_centi
            ),
            "exact": self.exact,
        }


def reference_boundary(
    assignments: Sequence[TradeoffAssignment], *, search_complete: bool
) -> TradeoffBoundary:
    if not search_complete:
        return TradeoffBoundary(
            best_known_admissible_worker_fit_centi=None,
            best_known_feasible_worker_fit_centi=None,
            minimum_worker_regret_for_feasible_centi=None,
            max_absolute_floor_preserving_feasible_centi=None,
            minimum_relative_tolerance_for_feasible_centi=None,
            exact=False,
        )
    known = [a for a in assignments if a.worker_fit_centi is not None]
    known_feasible = [a for a in known if a.outcome == "FEASIBLE"]
    best_admissible = _max_centi([a.worker_fit_centi for a in known])
    best_feasible = _max_centi([a.worker_fit_centi for a in known_feasible])
    regret: int | None = None
    tolerance: int | None = None
    if best_admissible is not None and best_feasible is not None:
        regret = best_admissible - best_feasible
        if regret < 0:
            raise AssertionError("minimum worker regret must never be negative")
        tolerance = regret
    return TradeoffBoundary(
        best_known_admissible_worker_fit_centi=best_admissible,
        best_known_feasible_worker_fit_centi=best_feasible,
        minimum_worker_regret_for_feasible_centi=regret,
        max_absolute_floor_preserving_feasible_centi=best_feasible,
        minimum_relative_tolerance_for_feasible_centi=tolerance,
        exact=True,
    )


# --------------------------------------------------------------------------- legacy reference


@dataclass(frozen=True)
class LegacyReference:
    """Unchanged `reference_answer` evaluation for comparison provenance."""

    outcome: str
    worker_fit_centi: int | None
    main_fit_centi: int | None
    total_role_fit_centi: int | None
    unscored_required_roles: int | None
    assurance_gaps: tuple[int, ...]
    unknown_cost_roles: int | None
    cost_rank_sum: int | None
    cost_comparable: bool | None
    worker_id: str | None
    main_id: str | None

    @property
    def assurance_gap_codes(self) -> tuple[str, ...]:
        return tuple(
            code for code, flag in zip(_GAP_ORDER, self.assurance_gaps, strict=False) if flag
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "worker_fit_centi": self.worker_fit_centi,
            "main_fit_centi": self.main_fit_centi,
            "total_role_fit_centi": self.total_role_fit_centi,
            "unscored_required_roles": self.unscored_required_roles,
            "assurance_gaps": list(self.assurance_gaps),
            "assurance_gap_codes": list(self.assurance_gap_codes),
            "unknown_cost_roles": self.unknown_cost_roles,
            "cost_rank_sum": self.cost_rank_sum,
            "cost_comparable": self.cost_comparable,
            "worker_id": self.worker_id,
            "main_id": self.main_id,
        }


def legacy_reference_for_answer(
    listed: Sequence[Listed], answer: Mapping[str, Any] | None
) -> LegacyReference | None:
    if answer is None:
        return None
    rows = crew_optimizer._canonical_rows(listed)
    evaluation = crew_optimizer.evaluate_answer(answer, rows)
    assessment = evaluation.assessment
    objective = evaluation.objective
    by_id = {row.id: row for row in rows}
    worker_pick = evaluation.picks.get("worker")
    main_pick = evaluation.picks.get("main")
    worker_row = by_id.get(worker_pick.target.label) if worker_pick is not None else None
    main_row = by_id.get(main_pick.target.label) if main_pick is not None else None
    if objective is None or not evaluation.valid:
        return LegacyReference(
            outcome=assessment.outcome,
            worker_fit_centi=_fit_centi(worker_row, "worker"),
            main_fit_centi=_fit_centi(main_row, "main"),
            total_role_fit_centi=None,
            unscored_required_roles=None,
            assurance_gaps=(),
            unknown_cost_roles=None,
            cost_rank_sum=None,
            cost_comparable=None,
            worker_id=worker_row.id if worker_row is not None else None,
            main_id=main_row.id if main_row is not None else None,
        )
    unpicked_required = _unpick_count(objective.required_roles, evaluation.picks)
    cost_comparable = objective.unknown_cost_roles == 0 and unpicked_required == 0
    return LegacyReference(
        outcome=assessment.outcome,
        worker_fit_centi=_fit_centi(worker_row, "worker"),
        main_fit_centi=_fit_centi(main_row, "main"),
        total_role_fit_centi=objective.role_fit_sum_centi,
        unscored_required_roles=objective.unscored_required_roles,
        assurance_gaps=objective.assurance_gaps,
        unknown_cost_roles=objective.unknown_cost_roles,
        cost_rank_sum=objective.cost_rank_sum,
        cost_comparable=cost_comparable,
        worker_id=worker_row.id if worker_row is not None else None,
        main_id=main_row.id if main_row is not None else None,
    )


# --------------------------------------------------------------------------- profile results


@dataclass(frozen=True)
class TradeoffResult:
    """One profile's selection and evidence coverage on one scenario."""

    scenario_name: str
    profile: TradeoffProfile
    input_digest: str
    selection_status: str | None
    legacy_outcome_status: str | None
    selected: TradeoffAssignment | None
    admissible_assignment_count: int
    admissible_feasible_assignment_count: int
    admissible_degraded_assignment_count: int
    known_assignment_count: int
    unknown_assignment_count: int
    guardrail_pass_count: int | None
    guardrail_fail_count: int | None
    guardrail_unknown_count: int | None
    search_complete: bool
    optimality_proven: bool
    worker_delta_vs_legacy_reference_centi: int | None = None
    worker_regression_vs_legacy_reference: bool | None = None
    worker_delta_vs_legacy_optimizer_centi: int | None = None
    worker_regression_vs_legacy_optimizer: bool | None = None
    main_delta_vs_legacy_reference_centi: int | None = None
    total_role_fit_delta_vs_legacy_reference_centi: int | None = None
    cost_rank_delta_vs_legacy_reference: int | None = None
    cost_comparable_vs_legacy_reference: bool | None = None
    worker_regret_vs_best_known_centi: int | None = None
    assurance_gaps_removed_vs_legacy_reference: tuple[str, ...] = ()
    assurance_gaps_added_vs_legacy_reference: tuple[str, ...] = ()
    legacy_degradation_avoidable: bool | None = None
    result_digest: str = ""

    @property
    def selected_worker_fit_centi(self) -> int | None:
        return None if self.selected is None else self.selected.worker_fit_centi

    @property
    def selected_outcome(self) -> str | None:
        return None if self.selected is None else self.selected.outcome

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario_name": self.scenario_name,
            "profile": self.profile.as_dict(),
            "input_digest": self.input_digest,
            "result_digest": self.result_digest,
            "selection_status": self.selection_status,
            "legacy_outcome_status": self.legacy_outcome_status,
            "selected": None if self.selected is None else self.selected.summary(),
            "selected_worker_fit_centi": self.selected_worker_fit_centi,
            "selected_outcome": self.selected_outcome,
            "admissible_assignment_count": self.admissible_assignment_count,
            "admissible_feasible_assignment_count": (self.admissible_feasible_assignment_count),
            "admissible_degraded_assignment_count": (self.admissible_degraded_assignment_count),
            "known_assignment_count": self.known_assignment_count,
            "unknown_assignment_count": self.unknown_assignment_count,
            "guardrail_pass_count": self.guardrail_pass_count,
            "guardrail_fail_count": self.guardrail_fail_count,
            "guardrail_unknown_count": self.guardrail_unknown_count,
            "search_complete": self.search_complete,
            "optimality_proven": self.optimality_proven,
            "worker_delta_vs_legacy_reference_centi": (self.worker_delta_vs_legacy_reference_centi),
            "worker_regression_vs_legacy_reference": (self.worker_regression_vs_legacy_reference),
            "worker_delta_vs_legacy_optimizer_centi": (self.worker_delta_vs_legacy_optimizer_centi),
            "worker_regression_vs_legacy_optimizer": (self.worker_regression_vs_legacy_optimizer),
            "main_delta_vs_legacy_reference_centi": (self.main_delta_vs_legacy_reference_centi),
            "total_role_fit_delta_vs_legacy_reference_centi": (
                self.total_role_fit_delta_vs_legacy_reference_centi
            ),
            "cost_rank_delta_vs_legacy_reference": self.cost_rank_delta_vs_legacy_reference,
            "cost_comparable_vs_legacy_reference": self.cost_comparable_vs_legacy_reference,
            "worker_regret_vs_best_known_centi": self.worker_regret_vs_best_known_centi,
            "assurance_gaps_removed_vs_legacy_reference": list(
                self.assurance_gaps_removed_vs_legacy_reference
            ),
            "assurance_gaps_added_vs_legacy_reference": list(
                self.assurance_gaps_added_vs_legacy_reference
            ),
            "legacy_degradation_avoidable": self.legacy_degradation_avoidable,
        }


def _selected_signature(selected: TradeoffAssignment | None) -> Any:
    if selected is None:
        return None
    return {
        "outcome": selected.outcome,
        "worker_fit_centi": selected.worker_fit_centi,
        "main_fit_centi": selected.main_fit_centi,
        "total_role_fit_centi": selected.total_role_fit_centi,
        "primary_signature": [
            None if item is None else list(item) for item in selected.primary_signature
        ],
    }


def _result_digest(
    request_digest: str,
    selection_status: str | None,
    legacy_outcome_status: str | None,
    selected: TradeoffAssignment | None,
    admissible_count: int,
    search_complete: bool,
    optimality_proven: bool,
) -> str:
    return _sha256_payload(
        {
            "input_digest": request_digest,
            "selection_status": selection_status,
            "legacy_outcome_status": legacy_outcome_status,
            "selected": _selected_signature(selected),
            "admissible_assignment_count": admissible_count,
            "search_complete": search_complete,
            "optimality_proven": optimality_proven,
        }
    )


def _guardrail_counts(
    profile: TradeoffProfile,
    assignments: Sequence[TradeoffAssignment],
    boundary: TradeoffBoundary,
) -> tuple[int | None, int | None, int | None]:
    if not profile.guardrail.enabled:
        return None, None, None
    passed = failed = unknown = 0
    best = boundary.best_known_admissible_worker_fit_centi
    for assignment in assignments:
        state = profile.guardrail.evaluate(assignment.worker_fit_centi, best)
        if state == GUARDRAIL_PASS:
            passed += 1
        elif state == GUARDRAIL_FAIL:
            failed += 1
        else:
            unknown += 1
    return passed, failed, unknown


def _evaluate_profile(
    scenario_name: str,
    listed: Sequence[Listed],
    profile: TradeoffProfile,
    universe: _Universe,
    boundary: TradeoffBoundary,
    *,
    max_nodes: int | None,
) -> TradeoffResult:
    request = TradeoffRequest(listed=listed, profile=profile, max_nodes=max_nodes)
    digest = input_digest(request)
    assignments = universe.assignments
    complete = universe.search_complete
    known = [a for a in assignments if a.worker_fit_centi is not None]
    unknown_count = len(assignments) - len(known)
    pass_count, fail_count, guardrail_unknown = _guardrail_counts(profile, assignments, boundary)

    if profile.guardrail.enabled:
        admissible = [
            a
            for a in assignments
            if profile.guardrail.evaluate(
                a.worker_fit_centi, boundary.best_known_admissible_worker_fit_centi
            )
            == GUARDRAIL_PASS
        ]
    elif profile.known_required:
        if not complete and boundary.best_known_admissible_worker_fit_centi is None:
            admissible = known
        else:
            admissible = known
    else:
        admissible = list(assignments)

    admissible_feasible = sum(1 for a in admissible if a.outcome == "FEASIBLE")
    admissible_degraded = sum(1 for a in admissible if a.outcome == "DEGRADED")

    selection_status: str | None
    legacy_outcome_status: str | None
    selected: TradeoffAssignment | None = None
    if not assignments and complete:
        selection_status = BASE_INFEASIBLE
        legacy_outcome_status = "INFEASIBLE"
    elif not admissible:
        if not complete:
            selection_status = None
            legacy_outcome_status = None
        elif profile.known_required and not known:
            selection_status = INSUFFICIENT_EVIDENCE
            legacy_outcome_status = None
        elif profile.guardrail.enabled:
            selection_status = NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT
            legacy_outcome_status = None
        elif profile.known_required:
            # Unreachable when known is non-empty; kept explicit.
            selection_status = INSUFFICIENT_EVIDENCE
            legacy_outcome_status = None
        else:
            selection_status = BASE_INFEASIBLE
            legacy_outcome_status = "INFEASIBLE"
    else:
        if profile.objective_version == WORKER_FIRST_OBJECTIVE_VERSION:
            selected = min(admissible, key=lambda a: a.worker_first_sort_key())
        else:
            selected = min(admissible, key=lambda a: a.legacy_sort_key())
        selection_status = SELECTED
        legacy_outcome_status = selected.outcome

    optimality_proven = complete
    result_digest = _result_digest(
        digest,
        selection_status,
        legacy_outcome_status,
        selected,
        len(admissible),
        complete,
        optimality_proven,
    )
    return TradeoffResult(
        scenario_name=scenario_name,
        profile=profile,
        input_digest=digest,
        selection_status=selection_status,
        legacy_outcome_status=legacy_outcome_status,
        selected=selected,
        admissible_assignment_count=len(admissible),
        admissible_feasible_assignment_count=admissible_feasible,
        admissible_degraded_assignment_count=admissible_degraded,
        known_assignment_count=len(known),
        unknown_assignment_count=unknown_count,
        guardrail_pass_count=pass_count,
        guardrail_fail_count=fail_count,
        guardrail_unknown_count=guardrail_unknown,
        search_complete=complete,
        optimality_proven=optimality_proven,
        worker_regret_vs_best_known_centi=(
            boundary.best_known_admissible_worker_fit_centi - selected.worker_fit_centi
            if selected is not None
            and selected.worker_fit_centi is not None
            and boundary.best_known_admissible_worker_fit_centi is not None
            else None
        ),
        result_digest=result_digest,
    )


def _assurance_gap_diff(
    before: Sequence[int], after: Sequence[int]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    before_codes = {code for code, flag in zip(_GAP_ORDER, before, strict=False) if flag}
    after_codes = {code for code, flag in zip(_GAP_ORDER, after, strict=False) if flag}
    removed = tuple(code for code in _GAP_ORDER if code in before_codes - after_codes)
    added = tuple(code for code in _GAP_ORDER if code in after_codes - before_codes)
    return removed, added


def _enrich_result(
    result: TradeoffResult,
    boundary: TradeoffBoundary,
    legacy_reference: LegacyReference | None,
    legacy_optimizer: TradeoffResult | None,
) -> TradeoffResult:
    selected = result.selected
    if selected is None:
        return result
    legacy_worker = None if legacy_reference is None else legacy_reference.worker_fit_centi
    legacy_main = None if legacy_reference is None else legacy_reference.main_fit_centi
    worker_delta = (
        selected.worker_fit_centi - legacy_worker
        if selected.worker_fit_centi is not None and legacy_worker is not None
        else None
    )
    main_delta = (
        selected.main_fit_centi - legacy_main
        if selected.main_fit_centi is not None and legacy_main is not None
        else None
    )
    total_delta = (
        selected.total_role_fit_centi - legacy_reference.total_role_fit_centi
        if legacy_reference is not None and legacy_reference.total_role_fit_centi is not None
        else None
    )
    cost_delta: int | None = None
    cost_comparable: bool | None = None
    if (
        legacy_reference is not None
        and legacy_reference.cost_rank_sum is not None
        and legacy_reference.cost_comparable is not None
    ):
        cost_comparable = selected.cost_comparable and legacy_reference.cost_comparable
        if cost_comparable:
            cost_delta = selected.cost_rank_sum - legacy_reference.cost_rank_sum
        else:
            cost_delta = None
        cost_comparable_versus = cost_comparable
    else:
        cost_comparable_versus = None
    removed: tuple[str, ...] = ()
    added: tuple[str, ...] = ()
    if legacy_reference is not None:
        removed, added = _assurance_gap_diff(
            legacy_reference.assurance_gaps, selected.assurance_gaps
        )
    optimizer_worker = (
        None
        if legacy_optimizer is None or legacy_optimizer.selected is None
        else legacy_optimizer.selected.worker_fit_centi
    )
    optimizer_delta = (
        selected.worker_fit_centi - optimizer_worker
        if selected.worker_fit_centi is not None and optimizer_worker is not None
        else None
    )
    degradation_avoidable: bool | None = None
    if legacy_reference is not None and legacy_reference.outcome == "DEGRADED":
        if selected.outcome == "FEASIBLE":
            degradation_avoidable = True
        elif not result.search_complete:
            degradation_avoidable = None
        elif result.admissible_feasible_assignment_count == 0:
            degradation_avoidable = False
        else:
            degradation_avoidable = None
    return replace(
        result,
        worker_delta_vs_legacy_reference_centi=worker_delta,
        worker_regression_vs_legacy_reference=(None if worker_delta is None else worker_delta < 0),
        worker_delta_vs_legacy_optimizer_centi=optimizer_delta,
        worker_regression_vs_legacy_optimizer=(
            None if optimizer_delta is None else optimizer_delta < 0
        ),
        main_delta_vs_legacy_reference_centi=main_delta,
        total_role_fit_delta_vs_legacy_reference_centi=total_delta,
        cost_rank_delta_vs_legacy_reference=cost_delta,
        cost_comparable_vs_legacy_reference=cost_comparable_versus,
        assurance_gaps_removed_vs_legacy_reference=removed,
        assurance_gaps_added_vs_legacy_reference=added,
        legacy_degradation_avoidable=degradation_avoidable,
    )


# --------------------------------------------------------------------------- pareto


def _assignment_point_key(assignment: TradeoffAssignment) -> str:
    return json.dumps(
        {
            "primary": [None if p is None else list(p) for p in assignment.primary_signature],
            "picks": _picks_key(assignment.picks),
            "objective": list(assignment.objective.sort_key())[:6],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _picks_key(picks: Mapping[str, Pick]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role in _ROLE_ORDER:
        pick = picks.get(role)
        if pick is None:
            out[role] = None
            continue
        out[role] = {
            "target": [
                pick.target.provider,
                pick.target.model,
                pick.target.effort,
            ],
            "fallback": None
            if pick.fallback is None
            else [pick.fallback.provider, pick.fallback.model, pick.fallback.effort],
        }
    return out


def _frontier(
    entries: Sequence[tuple[tuple[int, ...], TradeoffAssignment | None, str | None]],
    *,
    maximize: Sequence[bool],
    minimize: Sequence[bool],
) -> list[dict[str, Any]]:
    """Generic small Pareto filter over known entries with deterministic representatives.

    Dominance is strict in at least one dimension and non-worse in all. Equal criterion
    vectors are represented once, choosing the smallest input order (callers pass entries in
    deterministic canonical order).
    """
    if not entries:
        return []
    nondominated: list[int] = []
    for i, (criteria_i, _assignment_i, _profile_i) in enumerate(entries):
        dominated = False
        for j, (criteria_j, _assignment_j, _profile_j) in enumerate(entries):
            if i == j:
                continue
            better_or_equal = True
            strict = False
            for k, (ci, cj) in enumerate(zip(criteria_i, criteria_j, strict=True)):
                if maximize[k]:
                    if cj < ci:
                        better_or_equal = False
                        break
                    if cj > ci:
                        strict = True
                elif minimize[k]:
                    if cj > ci:
                        better_or_equal = False
                        break
                    if cj < ci:
                        strict = True
                else:
                    raise AssertionError("criterion must be marked maximize or minimize")
            if better_or_equal and strict:
                dominated = True
                break
        if not dominated:
            nondominated.append(i)
    seen: dict[tuple[int, ...], dict[str, Any]] = {}
    for index in nondominated:
        criteria, assignment, profile_id = entries[index]
        if criteria in seen:
            if profile_id is not None:
                profiles = seen[criteria].setdefault("profile_ids", [])
                if profile_id not in profiles:
                    profiles.append(profile_id)
            continue
        point: dict[str, Any] = {
            "criteria": list(criteria),
            "assignment": None if assignment is None else assignment.summary(),
            "profile_id": profile_id,
        }
        if profile_id is not None:
            point["profile_ids"] = [profile_id]
        seen[criteria] = point
    return [seen[criteria] for criteria in sorted(seen)]


def exact_primary_frontier(assignments: Sequence[TradeoffAssignment]) -> list[dict[str, Any]]:
    """Exact assignment frontier: legacy outcome (FEASIBLE>DEGRADED), worker-fit max."""
    entries: list[tuple[tuple[int, ...], TradeoffAssignment | None, str | None]] = []
    ordered = sorted(assignments, key=lambda a: _assignment_point_key(a))
    for assignment in ordered:
        if assignment.worker_fit_centi is None:
            continue
        assert assignment.outcome in OUTCOME_RANK
        entries.append(
            (
                (OUTCOME_RANK[assignment.outcome], assignment.worker_fit_centi),
                assignment,
                None,
            )
        )
    return _frontier(entries, maximize=(False, True), minimize=(True, False))


def exact_secondary_frontier(
    assignments: Sequence[TradeoffAssignment],
) -> list[dict[str, Any]]:
    """Exact assignment frontier: outcome, worker-fit max, comparable cost min."""
    entries: list[tuple[tuple[int, ...], TradeoffAssignment | None, str | None]] = []
    ordered = sorted(assignments, key=lambda a: _assignment_point_key(a))
    for assignment in ordered:
        if assignment.worker_fit_centi is None or not assignment.cost_comparable:
            continue
        assert assignment.outcome in OUTCOME_RANK
        entries.append(
            (
                (
                    OUTCOME_RANK[assignment.outcome],
                    assignment.worker_fit_centi,
                    assignment.cost_rank_sum,
                ),
                assignment,
                None,
            )
        )
    return _frontier(entries, maximize=(False, True, False), minimize=(True, False, True))


def observed_profile_frontier(
    results: Sequence[TradeoffResult], *, include_cost: bool
) -> list[dict[str, Any]]:
    """Frontier over observed profile winners; not labeled exact assignment frontier."""
    entries: list[tuple[tuple[int, ...], TradeoffAssignment | None, str | None]] = []
    maximize: tuple[bool, ...] = (False, True)
    minimize: tuple[bool, ...] = (True, False)
    selected_results = [
        result
        for result in results
        if result.selection_status == SELECTED and result.selected is not None
    ]
    selected_results.sort(key=lambda r: (r.profile.profile_id, r.result_digest))
    for result in selected_results:
        assignment = result.selected
        assert assignment is not None
        if assignment.worker_fit_centi is None:
            continue
        assert assignment.outcome in OUTCOME_RANK
        if include_cost:
            if not assignment.cost_comparable:
                continue
            criteria: tuple[int, ...] = (
                OUTCOME_RANK[assignment.outcome],
                assignment.worker_fit_centi,
                assignment.cost_rank_sum,
            )
            maximize = (False, True, False)
            minimize = (True, False, True)
        else:
            criteria = (OUTCOME_RANK[assignment.outcome], assignment.worker_fit_centi)
            maximize = (False, True)
            minimize = (True, False)
        entries.append((criteria, assignment, result.profile.profile_id))
    return _frontier(entries, maximize=maximize, minimize=minimize)


# --------------------------------------------------------------------------- scenario analysis


@dataclass(frozen=True)
class TradeoffAnalysis:
    """Scenario-level reference boundary, profile results, coverage and Pareto analysis."""

    scenario_name: str
    input_digest: str
    profiles: tuple[TradeoffProfile, ...]
    results: tuple[TradeoffResult, ...]
    assignments: tuple[TradeoffAssignment, ...]
    boundary: TradeoffBoundary
    search_stats: Mapping[str, Any]
    base_admissible_assignment_count: int
    known_worker_fit_assignment_count: int
    unknown_worker_fit_assignment_count: int
    feasible_assignment_count: int
    degraded_assignment_count: int
    known_feasible_assignment_count: int
    unknown_feasible_assignment_count: int
    known_degraded_assignment_count: int
    unknown_degraded_assignment_count: int
    comparable_cost_assignment_count: int
    incomparable_cost_assignment_count: int
    unknown_cost_assignment_count: int
    missing_required_role_assignment_count: int
    legacy_reference: LegacyReference | None
    legacy_degradation_avoidable: bool | None
    feasible_under_guardrail: bool | None
    exact_assignment_pareto_frontier: tuple[Mapping[str, Any], ...]
    exact_assignment_pareto_frontier_secondary: tuple[Mapping[str, Any], ...]
    observed_profile_pareto_frontier: tuple[Mapping[str, Any], ...]
    observed_profile_pareto_frontier_secondary: tuple[Mapping[str, Any], ...]
    pareto_coverage: Mapping[str, Any]
    transition: Mapping[str, Any] | None

    @property
    def search_complete(self) -> bool:
        return self.boundary.exact

    @property
    def optimality_proven(self) -> bool:
        return self.boundary.exact

    def result_for(self, profile_id: str) -> TradeoffResult:
        for result in self.results:
            if result.profile.profile_id == profile_id:
                return result
        raise KeyError(profile_id)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario_name": self.scenario_name,
            "input_digest": self.input_digest,
            "profile_count": len(self.profiles),
            "reference_boundary": self.boundary.as_dict(),
            "search": {
                **dict(self.search_stats),
                "search_complete": self.boundary.exact,
                "optimality_proven": self.boundary.exact,
            },
            "coverage": {
                "base_admissible_assignment_count": self.base_admissible_assignment_count,
                "known_worker_fit_assignment_count": (self.known_worker_fit_assignment_count),
                "unknown_worker_fit_assignment_count": (self.unknown_worker_fit_assignment_count),
                "feasible_assignment_count": self.feasible_assignment_count,
                "degraded_assignment_count": self.degraded_assignment_count,
                "known_feasible_assignment_count": self.known_feasible_assignment_count,
                "unknown_feasible_assignment_count": self.unknown_feasible_assignment_count,
                "known_degraded_assignment_count": self.known_degraded_assignment_count,
                "unknown_degraded_assignment_count": self.unknown_degraded_assignment_count,
                "comparable_cost_assignment_count": self.comparable_cost_assignment_count,
                "incomparable_cost_assignment_count": (self.incomparable_cost_assignment_count),
                "unknown_cost_assignment_count": self.unknown_cost_assignment_count,
                "missing_required_role_assignment_count": (
                    self.missing_required_role_assignment_count
                ),
            },
            "legacy_reference": (
                None if self.legacy_reference is None else self.legacy_reference.as_dict()
            ),
            "legacy_degradation_avoidable": self.legacy_degradation_avoidable,
            "feasible_under_guardrail": self.feasible_under_guardrail,
            "exact_assignment_pareto_frontier": [
                dict(point) for point in self.exact_assignment_pareto_frontier
            ],
            "exact_assignment_pareto_frontier_secondary": [
                dict(point) for point in self.exact_assignment_pareto_frontier_secondary
            ],
            "observed_profile_pareto_frontier": [
                dict(point) for point in self.observed_profile_pareto_frontier
            ],
            "observed_profile_pareto_frontier_secondary": [
                dict(point) for point in self.observed_profile_pareto_frontier_secondary
            ],
            "pareto_coverage": dict(self.pareto_coverage),
            "transition": None if self.transition is None else dict(self.transition),
            "results": [result.as_dict() for result in self.results],
        }


def _scenario_transition(
    analysis_name: str,
    results: Sequence[TradeoffResult],
    assignments: Sequence[TradeoffAssignment],
    boundary: TradeoffBoundary,
    legacy_reference: LegacyReference | None,
    search_complete: bool,
) -> dict[str, Any] | None:
    if legacy_reference is None or legacy_reference.outcome != "DEGRADED":
        return None
    legacy_result = next((result for result in results if result.profile.profile_id == "L"), None)
    if (
        legacy_result is None
        or legacy_result.selection_status != SELECTED
        or legacy_result.selected is None
        or legacy_result.selected.outcome != "FEASIBLE"
    ):
        return None
    optimizer = legacy_result.selected
    known_feasible = [
        a for a in assignments if a.outcome == "FEASIBLE" and a.worker_fit_centi is not None
    ]
    removed, added = _assurance_gap_diff(legacy_reference.assurance_gaps, optimizer.assurance_gaps)
    legacy_worker = legacy_reference.worker_fit_centi
    optimizer_worker = optimizer.worker_fit_centi
    observed_delta = (
        optimizer_worker - legacy_worker
        if optimizer_worker is not None and legacy_worker is not None
        else None
    )
    main_delta = (
        optimizer.main_fit_centi - legacy_reference.main_fit_centi
        if optimizer.main_fit_centi is not None and legacy_reference.main_fit_centi is not None
        else None
    )
    total_delta = (
        optimizer.total_role_fit_centi - legacy_reference.total_role_fit_centi
        if legacy_reference.total_role_fit_centi is not None
        else None
    )
    cost_delta: int | None = None
    cost_comparable: bool | None = None
    if legacy_reference.cost_rank_sum is not None and legacy_reference.cost_comparable is not None:
        cost_comparable = optimizer.cost_comparable and legacy_reference.cost_comparable
        if cost_comparable:
            cost_delta = optimizer.cost_rank_sum - legacy_reference.cost_rank_sum
    worker_first = next((result for result in results if result.profile.profile_id == "W"), None)
    feasible_fits = [a.worker_fit_centi for a in known_feasible if a.worker_fit_centi is not None]
    if legacy_worker is None or not feasible_fits:
        feasible_without_regression_vs_legacy: bool | None = None
    else:
        feasible_without_regression_vs_legacy = any(fit >= legacy_worker for fit in feasible_fits)
    if optimizer_worker is None or not feasible_fits:
        regression_avoidable_at_same_outcome: bool | None = None
    else:
        regression_avoidable_at_same_outcome = any(fit > optimizer_worker for fit in feasible_fits)
    regret = boundary.minimum_worker_regret_for_feasible_centi
    feasible_with_no_known_worker_regret: bool | None = None if regret is None else regret == 0
    guardrail_profiles = [profile for profile in UNIQUE_PROFILES if profile.guardrail.enabled]
    feasible_under_guardrail: bool | None = None
    if search_complete:
        feasible_under_guardrail = False
        for assignment in known_feasible:
            for profile in guardrail_profiles:
                if (
                    profile.guardrail.evaluate(
                        assignment.worker_fit_centi,
                        boundary.best_known_admissible_worker_fit_centi,
                    )
                    == GUARDRAIL_PASS
                ):
                    feasible_under_guardrail = True
                    break
            if feasible_under_guardrail:
                break
    worker_first_selected = None if worker_first is None else worker_first.selected
    return {
        "scenario": analysis_name,
        "legacy_reference_outcome": legacy_reference.outcome,
        "optimizer_outcome": optimizer.outcome,
        "legacy_worker_id": legacy_reference.worker_id,
        "optimizer_worker_id": optimizer.worker_id,
        "legacy_worker_fit_centi": legacy_worker,
        "optimizer_worker_fit_centi": optimizer_worker,
        "legacy_worker_role_fit": (None if legacy_worker is None else legacy_worker / 100),
        "optimizer_worker_role_fit": (None if optimizer_worker is None else optimizer_worker / 100),
        "best_known_admissible_worker_fit_centi": (boundary.best_known_admissible_worker_fit_centi),
        "best_known_feasible_worker_fit_centi": (boundary.best_known_feasible_worker_fit_centi),
        "observed_worker_delta_centi": observed_delta,
        "observed_worker_delta_role_fit": (
            None if observed_delta is None else observed_delta / 100
        ),
        "minimum_worker_regret_for_feasible_centi": regret,
        "worker_first_selection_status": (
            None if worker_first is None else worker_first.selection_status
        ),
        "worker_first_outcome": None if worker_first is None else worker_first.selected_outcome,
        "worker_first_worker_fit_centi": (
            None if worker_first_selected is None else worker_first_selected.worker_fit_centi
        ),
        "worker_first_main_fit_centi": (
            None if worker_first_selected is None else worker_first_selected.main_fit_centi
        ),
        "worker_first_total_role_fit_centi": (
            None if worker_first_selected is None else worker_first_selected.total_role_fit_centi
        ),
        "max_absolute_floor_preserving_feasible_centi": (
            boundary.max_absolute_floor_preserving_feasible_centi
        ),
        "minimum_relative_tolerance_for_feasible_centi": (
            boundary.minimum_relative_tolerance_for_feasible_centi
        ),
        "assurance_gaps_removed": list(removed),
        "assurance_gaps_added": list(added),
        "main_fit_delta_centi": main_delta,
        "total_role_fit_delta_centi": total_delta,
        "cost_rank_delta": cost_delta,
        "cost_comparable": cost_comparable,
        "legacy_cost_comparable": legacy_reference.cost_comparable,
        "optimizer_cost_comparable": optimizer.cost_comparable,
        "legacy_unknown_cost_roles": legacy_reference.unknown_cost_roles,
        "optimizer_unknown_cost_roles": optimizer.unknown_cost_roles,
        "legacy_degradation_avoidable": True,
        "feasible_under_guardrail": feasible_under_guardrail,
        "feasible_with_no_known_worker_regret": feasible_with_no_known_worker_regret,
        "feasible_without_worker_regression_vs_legacy": (feasible_without_regression_vs_legacy),
        "worker_regression_avoidable_at_same_outcome": (regression_avoidable_at_same_outcome),
    }


def _feasible_under_guardrail(
    assignments: Sequence[TradeoffAssignment],
    boundary: TradeoffBoundary,
    search_complete: bool,
) -> bool | None:
    if not search_complete:
        return None
    guardrail_profiles = [p for p in UNIQUE_PROFILES if p.guardrail.enabled]
    for assignment in assignments:
        if assignment.outcome != "FEASIBLE" or assignment.worker_fit_centi is None:
            continue
        for profile in guardrail_profiles:
            if (
                profile.guardrail.evaluate(
                    assignment.worker_fit_centi,
                    boundary.best_known_admissible_worker_fit_centi,
                )
                == GUARDRAIL_PASS
            ):
                return True
    return False


def analyze_scenario(
    listed: Sequence[Listed],
    *,
    scenario_name: str = "",
    profiles: Sequence[TradeoffProfile] = ALL_PROFILES,
    max_nodes: int | None = None,
    legacy_reference_answer: Mapping[str, Any] | None = None,
) -> TradeoffAnalysis:
    """Run the complete frozen profile matrix on one scenario input snapshot."""
    _validate_max_nodes(max_nodes)
    profile_tuple = tuple(profiles)
    if not profile_tuple:
        raise TradeoffConfigError("at least one profile is required")
    see_ids: set[str] = set()
    for profile in profile_tuple:
        _require_type(profile, TradeoffProfile, name="profile")
        if profile.profile_id in see_ids:
            raise TradeoffConfigError(f"duplicate profile_id: {profile.profile_id!r}")
        see_ids.add(profile.profile_id)
    rows = crew_optimizer._canonical_rows(listed)
    universe = enumerate_assignments(rows, max_nodes=max_nodes)
    assignments = universe.assignments
    boundary = reference_boundary(assignments, search_complete=universe.search_complete)
    legacy_reference = legacy_reference_for_answer(rows, legacy_reference_answer)
    analysis_digest = analysis_input_digest(rows, profile_tuple, max_nodes=max_nodes)

    raw_results = tuple(
        _evaluate_profile(scenario_name, rows, profile, universe, boundary, max_nodes=max_nodes)
        for profile in profile_tuple
    )
    legacy_optimizer = next(
        (result for result in raw_results if result.profile.profile_id == "L"), None
    )
    results = tuple(
        _enrich_result(result, boundary, legacy_reference, legacy_optimizer)
        for result in raw_results
    )

    known = [a for a in assignments if a.worker_fit_centi is not None]
    unknown = [a for a in assignments if a.worker_fit_centi is None]
    feasible = [a for a in assignments if a.outcome == "FEASIBLE"]
    degraded = [a for a in assignments if a.outcome == "DEGRADED"]
    known_feasible = [a for a in feasible if a.worker_fit_centi is not None]
    unknown_feasible = [a for a in feasible if a.worker_fit_centi is None]
    known_degraded = [a for a in degraded if a.worker_fit_centi is not None]
    unknown_degraded = [a for a in degraded if a.worker_fit_centi is None]
    comparable_cost = [a for a in assignments if a.cost_comparable]
    incomparable_cost = [a for a in assignments if not a.cost_comparable]
    unknown_cost = [a for a in assignments if a.unknown_cost_roles > 0]
    missing_required = [
        a for a in assignments if _unpick_count(a.objective.required_roles, a.picks) > 0
    ]

    primary = exact_primary_frontier(assignments)
    secondary = exact_secondary_frontier(assignments)
    unique_results = tuple(result for result in results if result.profile.alias_of is None)
    observed_primary = observed_profile_frontier(unique_results, include_cost=False)
    observed_secondary = observed_profile_frontier(unique_results, include_cost=True)
    pareto_coverage = {
        "exact_primary_scope": (
            "all C_s assignments with known worker role-fit; unknown worker-fit excluded "
            "from dominance and counted in coverage"
        ),
        "exact_secondary_scope": (
            "all C_s assignments with known worker role-fit and comparable cost; unknown "
            "worker-fit and incomparable cost excluded from dominance and counted in coverage"
        ),
        "observed_scope": (
            "observed profile winners only (12 unique profiles; aliases shown separately); "
            "not an exact assignment frontier"
        ),
        "total_assignments": len(assignments),
        "known_worker_fit_assignments": len(known),
        "unknown_worker_fit_assignments": len(unknown),
        "excluded_from_primary_due_unknown_worker_fit": len(unknown),
        "comparable_cost_assignments": len(comparable_cost),
        "incomparable_cost_assignments": len(incomparable_cost),
        "excluded_from_secondary_due_unknown_worker_fit_or_cost": (
            len(unknown) + len([a for a in known if not a.cost_comparable])
        ),
        "observed_selected_winners": sum(
            1 for result in unique_results if result.selection_status == SELECTED
        ),
        "observed_excluded_due_unknown_worker_fit": sum(
            1
            for result in unique_results
            if result.selection_status == SELECTED
            and result.selected is not None
            and result.selected.worker_fit_centi is None
        ),
        "observed_excluded_due_incomparable_cost": sum(
            1
            for result in unique_results
            if result.selection_status == SELECTED
            and result.selected is not None
            and not result.selected.cost_comparable
        ),
    }
    legacy_degradation_avoidable: bool | None
    if legacy_reference is None or legacy_reference.outcome != "DEGRADED":
        legacy_degradation_avoidable = None
    elif legacy_optimizer is not None and legacy_optimizer.selected_outcome == "FEASIBLE":
        legacy_degradation_avoidable = True
    elif universe.search_complete:
        legacy_degradation_avoidable = False
    else:
        legacy_degradation_avoidable = None
    transition = _scenario_transition(
        scenario_name,
        results,
        assignments,
        boundary,
        legacy_reference,
        universe.search_complete,
    )
    return TradeoffAnalysis(
        scenario_name=scenario_name,
        input_digest=analysis_digest,
        profiles=profile_tuple,
        results=results,
        assignments=assignments,
        boundary=boundary,
        search_stats=universe.as_dict(),
        base_admissible_assignment_count=len(assignments),
        known_worker_fit_assignment_count=len(known),
        unknown_worker_fit_assignment_count=len(unknown),
        feasible_assignment_count=len(feasible),
        degraded_assignment_count=len(degraded),
        known_feasible_assignment_count=len(known_feasible),
        unknown_feasible_assignment_count=len(unknown_feasible),
        known_degraded_assignment_count=len(known_degraded),
        unknown_degraded_assignment_count=len(unknown_degraded),
        comparable_cost_assignment_count=len(comparable_cost),
        incomparable_cost_assignment_count=len(incomparable_cost),
        unknown_cost_assignment_count=len(unknown_cost),
        missing_required_role_assignment_count=len(missing_required),
        legacy_reference=legacy_reference,
        legacy_degradation_avoidable=legacy_degradation_avoidable,
        feasible_under_guardrail=_feasible_under_guardrail(
            assignments, boundary, universe.search_complete
        ),
        exact_assignment_pareto_frontier=tuple(primary),
        exact_assignment_pareto_frontier_secondary=tuple(secondary),
        observed_profile_pareto_frontier=tuple(observed_primary),
        observed_profile_pareto_frontier_secondary=tuple(observed_secondary),
        pareto_coverage=pareto_coverage,
        transition=transition,
    )


def evaluate_tradeoff(request: TradeoffRequest) -> TradeoffResult:
    """Evaluate one request/profile; convenience wrapper over `analyze_scenario`."""
    _require_type(request, TradeoffRequest, name="request")
    analysis = analyze_scenario(
        request.listed,
        profiles=(request.profile,),
        max_nodes=request.max_nodes,
    )
    return analysis.results[0]


# --------------------------------------------------------------------------- multi-scenario


@dataclass(frozen=True)
class LabScenarioInput:
    """One frozen scenario input for the multi-scenario lab analysis."""

    name: str
    listed: Sequence[Listed]
    legacy_reference_answer: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class TradeoffLabAnalysis:
    """Multi-scenario PR-2 aggregate analysis (all 17 frozen scenarios)."""

    profiles: tuple[TradeoffProfile, ...]
    scenarios: tuple[TradeoffAnalysis, ...]
    analysis_version: str
    base_policy_version: str
    reference_population_version: str
    guardrail_version: str
    frozen_baseline_commit: str
    input_digests: Mapping[str, str]

    def scenario(self, name: str) -> TradeoffAnalysis:
        for item in self.scenarios:
            if item.scenario_name == name:
                return item
        raise KeyError(name)

    @property
    def unique_profiles(self) -> tuple[TradeoffProfile, ...]:
        return tuple(p for p in self.profiles if p.alias_of is None)

    @property
    def alias_profiles(self) -> tuple[TradeoffProfile, ...]:
        return tuple(p for p in self.profiles if p.alias_of is not None)

    def _aggregate_profile(self, profile: TradeoffProfile) -> dict[str, Any]:
        results = [item.result_for(profile.profile_id) for item in self.scenarios]
        statuses = [result.selection_status for result in results]
        feasible = [r for r in results if r.selected_outcome == "FEASIBLE"]
        degraded = [r for r in results if r.selected_outcome == "DEGRADED"]
        deltas = [
            result.worker_delta_vs_legacy_reference_centi
            for result in results
            if result.worker_delta_vs_legacy_reference_centi is not None
        ]
        optimizer_deltas = [
            result.worker_delta_vs_legacy_optimizer_centi
            for result in results
            if result.worker_delta_vs_legacy_optimizer_centi is not None
        ]
        regrets = [
            result.worker_regret_vs_best_known_centi
            for result in results
            if result.worker_regret_vs_best_known_centi is not None
        ]
        return {
            "profile_id": profile.profile_id,
            "label": profile.label,
            "alias_of": profile.alias_of,
            "evidence_mode": profile.evidence_mode,
            "guardrail": profile.guardrail.as_dict(),
            "objective_version": profile.objective_version,
            "profile_digest": profile_digest(profile),
            "selected_feasible": len(feasible),
            "selected_degraded": len(degraded),
            "selected_total": len(feasible) + len(degraded),
            "base_infeasible": statuses.count(BASE_INFEASIBLE),
            "evidence_blocked": statuses.count(INSUFFICIENT_EVIDENCE),
            "guardrail_blocked": statuses.count(NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT),
            "unresolved_incomplete": statuses.count(None),
            "worker_regressions_vs_legacy_reference": sum(
                1 for r in results if r.worker_regression_vs_legacy_reference is True
            ),
            "worker_improvements_vs_legacy_reference": sum(
                1
                for r in results
                if r.worker_delta_vs_legacy_reference_centi is not None
                and r.worker_delta_vs_legacy_reference_centi > 0
            ),
            "comparable_worker_vs_legacy_reference": len(deltas),
            "worst_worker_delta_vs_legacy_reference_centi": min(deltas) if deltas else None,
            "median_worker_delta_vs_legacy_reference_centi": (
                statistics.median(deltas) if deltas else None
            ),
            "worker_regressions_vs_legacy_optimizer": sum(
                1 for r in results if r.worker_regression_vs_legacy_optimizer is True
            ),
            "worker_improvements_vs_legacy_optimizer": sum(
                1
                for r in results
                if r.worker_delta_vs_legacy_optimizer_centi is not None
                and r.worker_delta_vs_legacy_optimizer_centi > 0
            ),
            "comparable_worker_vs_legacy_optimizer": len(optimizer_deltas),
            "worst_worker_delta_vs_legacy_optimizer_centi": (
                min(optimizer_deltas) if optimizer_deltas else None
            ),
            "median_worker_delta_vs_legacy_optimizer_centi": (
                statistics.median(optimizer_deltas) if optimizer_deltas else None
            ),
            "max_worker_regret_vs_best_known_centi": max(regrets) if regrets else None,
            "search_complete_count": sum(1 for r in results if r.search_complete),
            "optimality_proven_count": sum(1 for r in results if r.optimality_proven),
            "total_admissible_assignments": sum(r.admissible_assignment_count for r in results),
            "total_admissible_feasible_assignments": sum(
                r.admissible_feasible_assignment_count for r in results
            ),
        }

    def legacy_reference_matrix_row(self) -> dict[str, Any]:
        outcomes = [
            None if item.legacy_reference is None else item.legacy_reference.outcome
            for item in self.scenarios
        ]
        return {
            "profile_id": "legacy_reference",
            "label": "legacy reference (lab reference_answer, frozen PR-1 baseline)",
            "alias_of": None,
            "evidence_mode": "legacy",
            "guardrail": None,
            "objective_version": None,
            "selected_feasible": outcomes.count("FEASIBLE"),
            "selected_degraded": outcomes.count("DEGRADED"),
            "selected_total": outcomes.count("FEASIBLE") + outcomes.count("DEGRADED"),
            "base_infeasible": outcomes.count("INFEASIBLE"),
            "evidence_blocked": None,
            "guardrail_blocked": None,
            "unresolved_incomplete": None,
            "worker_regressions_vs_legacy_reference": None,
            "worker_improvements_vs_legacy_reference": None,
            "comparable_worker_vs_legacy_reference": None,
            "worst_worker_delta_vs_legacy_reference_centi": None,
            "median_worker_delta_vs_legacy_reference_centi": None,
            "worker_regressions_vs_legacy_optimizer": None,
            "worker_improvements_vs_legacy_optimizer": None,
            "comparable_worker_vs_legacy_optimizer": None,
            "worst_worker_delta_vs_legacy_optimizer_centi": None,
            "median_worker_delta_vs_legacy_optimizer_centi": None,
            "max_worker_regret_vs_best_known_centi": None,
            "search_complete_count": None,
            "optimality_proven_count": None,
            "total_admissible_assignments": None,
            "total_admissible_feasible_assignments": None,
        }

    def profile_matrix(self) -> list[dict[str, Any]]:
        rows = [self.legacy_reference_matrix_row()]
        for profile in self.profiles:
            rows.append(self._aggregate_profile(profile))
        return rows

    def _sensitivity_row(self, profile_id: str, threshold_centi: int) -> dict[str, Any]:
        profile = next(p for p in self.profiles if p.profile_id == profile_id)
        row = self._aggregate_profile(profile)
        results = [item.result_for(profile_id) for item in self.scenarios]
        selected = row["selected_total"]
        selected_feasible = row["selected_feasible"]
        row = dict(row)
        row.update(
            {
                "threshold_centi": threshold_centi,
                "threshold_fit_points": threshold_centi / 100,
                "total_scenario_denominator": len(self.scenarios),
                "selected_denominator": selected,
                "selected_feasible_over_total": (f"{selected_feasible}/{len(self.scenarios)}"),
                "selected_feasible_over_selected": (
                    f"{selected_feasible}/{selected}" if selected else None
                ),
                "feasible_selected_count": selected_feasible,
                "feasible_total_denominator": len(self.scenarios),
                "scenarios_with_admissible_feasible_assignment": sum(
                    1 for result in results if result.admissible_feasible_assignment_count > 0
                ),
                "blocked_total": row["evidence_blocked"] + row["guardrail_blocked"],
                "not_selected_total": len(self.scenarios) - selected,
                "comparable_worker_count": row["comparable_worker_vs_legacy_reference"],
                "worker_regression_count": row["worker_regressions_vs_legacy_reference"],
                "worst_worker_delta_centi": row["worst_worker_delta_vs_legacy_reference_centi"],
                "median_worker_delta_centi": row["median_worker_delta_vs_legacy_reference_centi"],
                "legacy_optimizer_regression_count": row["worker_regressions_vs_legacy_optimizer"],
                "worst_worker_delta_vs_legacy_optimizer_centi": row[
                    "worst_worker_delta_vs_legacy_optimizer_centi"
                ],
                "median_worker_delta_vs_legacy_optimizer_centi": row[
                    "median_worker_delta_vs_legacy_optimizer_centi"
                ],
            }
        )
        return row

    def _profile_id_for_threshold(self, preferred_alias: str, fallback_canonical: str) -> str:
        available = {profile.profile_id for profile in self.profiles}
        if preferred_alias in available:
            return preferred_alias
        return fallback_canonical

    def sensitivity_curves(self) -> dict[str, list[dict[str, Any]]]:
        floor_profiles = {0: self._profile_id_for_threshold("A(0)", "K")}
        for profile in FLOOR_UNIQUE_PROFILES:
            assert profile.guardrail.parameter_centi is not None
            floor_profiles[profile.guardrail.parameter_centi] = profile.profile_id
        tolerance_profiles = {
            0: self._profile_id_for_threshold("R(0)", "W"),
            10000: self._profile_id_for_threshold("R(10000)", "K"),
        }
        for profile in TOLERANCE_UNIQUE_PROFILES:
            assert profile.guardrail.parameter_centi is not None
            tolerance_profiles[profile.guardrail.parameter_centi] = profile.profile_id
        return {
            "absolute_floor": [
                self._sensitivity_row(floor_profiles[value], value) for value in FLOOR_GRID_CENTI
            ],
            "relative_tolerance": [
                self._sensitivity_row(tolerance_profiles[value], value)
                for value in TOLERANCE_GRID_CENTI
            ],
        }

    def boundary_table(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in self.scenarios:
            legacy = item.legacy_reference
            l_result = (
                item.result_for("L") if any(p.profile_id == "L" for p in item.profiles) else None
            )
            rows.append(
                {
                    "scenario": item.scenario_name,
                    "legacy_reference_outcome": None if legacy is None else legacy.outcome,
                    "legacy_reference_worker_fit_centi": (
                        None if legacy is None else legacy.worker_fit_centi
                    ),
                    "legacy_optimizer_outcome": (
                        None if l_result is None else l_result.selected_outcome
                    ),
                    "legacy_optimizer_worker_fit_centi": (
                        None if l_result is None else l_result.selected_worker_fit_centi
                    ),
                    **item.boundary.as_dict(),
                    "known_assignment_count": item.known_worker_fit_assignment_count,
                    "unknown_assignment_count": item.unknown_worker_fit_assignment_count,
                    "known_feasible_assignment_count": item.known_feasible_assignment_count,
                    "unknown_feasible_assignment_count": (item.unknown_feasible_assignment_count),
                    "search_complete": item.boundary.exact,
                    "optimality_proven": item.boundary.exact,
                }
            )
        return rows

    def transition_table(self) -> list[dict[str, Any]]:
        return [dict(item.transition) for item in self.scenarios if item.transition is not None]

    def evidence_coverage(self) -> dict[str, Any]:
        per_scenario: list[dict[str, Any]] = []
        guardrail_ids = [
            profile.profile_id for profile in self.unique_profiles if profile.guardrail.enabled
        ]
        for item in self.scenarios:
            guardrail_coverage: dict[str, Any] = {}
            for profile_id in guardrail_ids:
                result = item.result_for(profile_id)
                guardrail_coverage[profile_id] = {
                    "pass": result.guardrail_pass_count,
                    "fail": result.guardrail_fail_count,
                    "unknown": result.guardrail_unknown_count,
                    "total": item.base_admissible_assignment_count,
                }
            per_scenario.append(
                {
                    "scenario": item.scenario_name,
                    "input_digest": item.input_digest,
                    "base_admissible_assignment_count": (item.base_admissible_assignment_count),
                    "known_worker_fit_assignment_count": (item.known_worker_fit_assignment_count),
                    "unknown_worker_fit_assignment_count": (
                        item.unknown_worker_fit_assignment_count
                    ),
                    "feasible_assignment_count": item.feasible_assignment_count,
                    "degraded_assignment_count": item.degraded_assignment_count,
                    "known_feasible_assignment_count": (item.known_feasible_assignment_count),
                    "unknown_feasible_assignment_count": (item.unknown_feasible_assignment_count),
                    "known_degraded_assignment_count": (item.known_degraded_assignment_count),
                    "unknown_degraded_assignment_count": (item.unknown_degraded_assignment_count),
                    "comparable_cost_assignment_count": (item.comparable_cost_assignment_count),
                    "incomparable_cost_assignment_count": (item.incomparable_cost_assignment_count),
                    "search_complete": item.boundary.exact,
                    "optimality_proven": item.boundary.exact,
                    "search_stats": dict(item.search_stats),
                    "guardrail_counts": guardrail_coverage,
                    "profile_versions": {
                        profile_id: profile_digest(
                            next(p for p in item.profiles if p.profile_id == profile_id)
                        )
                        for profile_id in guardrail_ids
                    },
                }
            )
        totals = {
            "scenarios": len(self.scenarios),
            "total_base_admissible_assignments": sum(
                item.base_admissible_assignment_count for item in self.scenarios
            ),
            "total_known_worker_fit_assignments": sum(
                item.known_worker_fit_assignment_count for item in self.scenarios
            ),
            "total_unknown_worker_fit_assignments": sum(
                item.unknown_worker_fit_assignment_count for item in self.scenarios
            ),
            "total_feasible_assignments": sum(
                item.feasible_assignment_count for item in self.scenarios
            ),
            "total_degraded_assignments": sum(
                item.degraded_assignment_count for item in self.scenarios
            ),
            "total_known_feasible_assignments": sum(
                item.known_feasible_assignment_count for item in self.scenarios
            ),
            "total_unknown_feasible_assignments": sum(
                item.unknown_feasible_assignment_count for item in self.scenarios
            ),
            "total_comparable_cost_assignments": sum(
                item.comparable_cost_assignment_count for item in self.scenarios
            ),
            "total_incomparable_cost_assignments": sum(
                item.incomparable_cost_assignment_count for item in self.scenarios
            ),
            "scenarios_with_unknown_worker_fit": sum(
                1 for item in self.scenarios if item.unknown_worker_fit_assignment_count > 0
            ),
            "scenarios_with_complete_search": sum(
                1 for item in self.scenarios if item.boundary.exact
            ),
        }
        return {
            "note": (
                "Assignment counts are crew assignment counts within the declared legacy "
                "domain, not independent model counts."
            ),
            "totals": totals,
            "per_scenario": per_scenario,
        }

    def pareto_tables(self) -> dict[str, Any]:
        per_scenario: list[dict[str, Any]] = []
        for item in self.scenarios:
            per_scenario.append(
                {
                    "scenario": item.scenario_name,
                    "exact_assignment_pareto_frontier": [
                        dict(point) for point in item.exact_assignment_pareto_frontier
                    ],
                    "exact_assignment_pareto_frontier_secondary": [
                        dict(point) for point in item.exact_assignment_pareto_frontier_secondary
                    ],
                    "observed_profile_pareto_frontier": [
                        dict(point) for point in item.observed_profile_pareto_frontier
                    ],
                    "observed_profile_pareto_frontier_secondary": [
                        dict(point) for point in item.observed_profile_pareto_frontier_secondary
                    ],
                    "pareto_coverage": dict(item.pareto_coverage),
                }
            )
        return {
            "primary_axes": (
                "legacy outcome (FEASIBLE better than DEGRADED) and worker role-fit (maximize)"
            ),
            "secondary_axes": (
                "legacy outcome, worker role-fit (maximize), comparable cost rank sum "
                "(minimize); secondary frontier only where comparable cost exists"
            ),
            "assurance_utility": "none; assurance gaps are reported without arbitrary utility",
            "per_scenario": per_scenario,
        }

    def decision_inputs(self) -> list[dict[str, Any]]:
        transitions = self.transition_table()
        matrix = {row["profile_id"]: row for row in self.profile_matrix()}
        sensitivity = self.sensitivity_curves()
        coverage = self.evidence_coverage()
        l_results = {
            item.scenario_name: item.result_for("L")
            for item in self.scenarios
            if any(p.profile_id == "L" for p in item.profiles)
        }
        k_results = {
            item.scenario_name: item.result_for("K")
            for item in self.scenarios
            if any(p.profile_id == "K" for p in item.profiles)
        }
        w_results = {
            item.scenario_name: item.result_for("W")
            for item in self.scenarios
            if any(p.profile_id == "W" for p in item.profiles)
        }
        transition_names = [row["scenario"] for row in transitions]
        unavoidable = [
            row["scenario"]
            for row in transitions
            if row["minimum_worker_regret_for_feasible_centi"] is not None
            and row["minimum_worker_regret_for_feasible_centi"] > 0
        ]
        unknown_unavoidable = [
            row["scenario"]
            for row in transitions
            if row["minimum_worker_regret_for_feasible_centi"] is None
        ]
        excessive: list[str] = []
        excessive_detail: list[dict[str, Any]] = []
        for item in self.scenarios:
            l_result = l_results.get(item.scenario_name)
            if l_result is None or l_result.selected is None:
                continue
            selected_fit = l_result.selected_worker_fit_centi
            best_feasible = item.boundary.best_known_feasible_worker_fit_centi
            if (
                selected_fit is not None
                and best_feasible is not None
                and selected_fit < best_feasible
            ):
                excessive.append(item.scenario_name)
                excessive_detail.append(
                    {
                        "scenario": item.scenario_name,
                        "legacy_optimizer_worker_fit_centi": selected_fit,
                        "best_known_feasible_worker_fit_centi": best_feasible,
                        "gap_centi": best_feasible - selected_fit,
                    }
                )
        feasible_lost_preserving_worker: list[str] = []
        for item in self.scenarios:
            l_result = l_results.get(item.scenario_name)
            w_result = w_results.get(item.scenario_name)
            if (
                l_result is not None
                and w_result is not None
                and l_result.selected_outcome == "FEASIBLE"
                and w_result.selected_outcome != "FEASIBLE"
            ):
                feasible_lost_preserving_worker.append(item.scenario_name)
        floor_insufficiency: list[dict[str, Any]] = []
        for row in sensitivity["absolute_floor"]:
            floor_insufficiency.append(
                {
                    "threshold_centi": row["threshold_centi"],
                    "profile_id": row["profile_id"],
                    "guardrail_blocked": row["guardrail_blocked"],
                    "evidence_blocked": row["evidence_blocked"],
                    "selected_feasible": row["selected_feasible"],
                    "scenarios_with_admissible_feasible_assignment": row[
                        "scenarios_with_admissible_feasible_assignment"
                    ],
                }
            )
        tolerance_effect: list[dict[str, Any]] = []
        for row in sensitivity["relative_tolerance"]:
            tolerance_effect.append(
                {
                    "threshold_centi": row["threshold_centi"],
                    "profile_id": row["profile_id"],
                    "worker_regressions_vs_legacy_reference": row[
                        "worker_regressions_vs_legacy_reference"
                    ],
                    "selected_feasible": row["selected_feasible"],
                    "comparable_worker_count": row["comparable_worker_count"],
                }
            )
        assurance_removed: dict[str, list[str]] = {
            row["scenario"]: list(row["assurance_gaps_removed"]) for row in transitions
        }
        assurance_aggregate: dict[str, int] = {}
        for codes in assurance_removed.values():
            for code in codes:
                assurance_aggregate[code] = assurance_aggregate.get(code, 0) + 1
        cost_conflicts: list[str] = []
        for item in self.scenarios:
            known_comparable = [
                a for a in item.assignments if a.worker_fit_centi is not None and a.cost_comparable
            ]
            if not known_comparable:
                continue
            max_worker = max(
                int(a.worker_fit_centi) for a in known_comparable if a.worker_fit_centi is not None
            )
            min_cost = min(a.cost_rank_sum for a in known_comparable)
            max_worker_min_cost = min(
                a.cost_rank_sum for a in known_comparable if a.worker_fit_centi == max_worker
            )
            if max_worker_min_cost > min_cost:
                cost_conflicts.append(item.scenario_name)
        unknown_scenarios = [
            item.scenario_name
            for item in self.scenarios
            if item.unknown_worker_fit_assignment_count > 0
        ]
        policy_difference_scenarios = [
            name
            for name in l_results
            if name in k_results
            and (
                l_results[name].selection_status != k_results[name].selection_status
                or l_results[name].selected_worker_fit_centi
                != k_results[name].selected_worker_fit_centi
                or l_results[name].selected_outcome != k_results[name].selected_outcome
            )
        ]
        dominated_counts: dict[str, int] = {}
        for item in self.scenarios:
            primary_ids: set[str] = set()
            for point in item.observed_profile_pareto_frontier:
                for pid in point.get("profile_ids", []):
                    primary_ids.add(str(pid))
            for result in item.results:
                if result.profile.alias_of is not None:
                    continue
                if result.selection_status != SELECTED:
                    continue
                if result.selected is not None and result.selected.worker_fit_centi is None:
                    continue
                pid = result.profile.profile_id
                if pid not in primary_ids:
                    dominated_counts[pid] = dominated_counts.get(pid, 0) + 1
        never_on_primary_frontier = sorted(
            pid
            for pid in (p.profile_id for p in self.unique_profiles)
            if dominated_counts.get(pid, 0) == len(self.scenarios)
            or all(
                item.result_for(pid).selection_status != SELECTED
                or item.result_for(pid).selected is None
                or item.result_for(pid).selected_worker_fit_centi is None
                for item in self.scenarios
            )
        )
        rows = [
            {
                "question": (
                    "1. Of the current FEASIBLE gains, in how many is worker role-fit loss "
                    "unavoidable?"
                ),
                "answer": (
                    f"{len(unavoidable)} of {len(transition_names)} DEGRADED->FEASIBLE "
                    f"transitions have a positive exact minimum worker-fit regret for "
                    f"FEASIBLE: {unavoidable}."
                    + (
                        f" Unknown boundary evidence: {unknown_unavoidable}."
                        if unknown_unavoidable
                        else ""
                    )
                ),
                "data": {
                    "transition_scenarios": transition_names,
                    "positive_minimum_regret_scenarios": unavoidable,
                    "missing_boundary_scenarios": unknown_unavoidable,
                },
            },
            {
                "question": (
                    "2. In how many scenarios does the current objective lose more "
                    "worker role-fit than needed?"
                ),
                "answer": (
                    f"{len(excessive)} scenarios select a known worker role-fit below the "
                    "best known FEASIBLE worker role-fit; this is an objective-selection gap, "
                    f"not a constraint requirement: {excessive}."
                ),
                "data": excessive_detail,
            },
            {
                "question": (
                    "3. How many FEASIBLE outcomes are lost if worker role-fit is fully preserved?"
                ),
                "answer": (
                    f"W selects FEASIBLE in {matrix.get('W', {}).get('selected_feasible', 0)} "
                    f"of {len(self.scenarios)} scenarios vs L in "
                    f"{matrix.get('L', {}).get('selected_feasible', 0)}; "
                    f"{len(feasible_lost_preserving_worker)} L-FEASIBLE scenarios are not "
                    f"FEASIBLE under W: {feasible_lost_preserving_worker}."
                ),
                "data": {
                    "lost_scenarios": feasible_lost_preserving_worker,
                    "W_selected_feasible": matrix.get("W", {}).get("selected_feasible"),
                    "L_selected_feasible": matrix.get("L", {}).get("selected_feasible"),
                },
            },
            {
                "question": (
                    "4. Where does the absolute floor expose candidate-pool insufficiency?"
                ),
                "answer": (
                    "Absolute floor sweep: "
                    + "; ".join(
                        f"{row['profile_id']}={row['guardrail_blocked']} guardrail-blocked, "
                        f"{row['scenarios_with_admissible_feasible_assignment']}/17 scenarios "
                        "with an admissible FEASIBLE assignment"
                        for row in floor_insufficiency
                    )
                    + "."
                ),
                "data": floor_insufficiency,
            },
            {
                "question": (
                    "5. Where does relative tolerance prevent abandoning a strong worker "
                    "alternative?"
                ),
                "answer": (
                    "Relative tolerance sweep: "
                    + "; ".join(
                        f"{row['profile_id']}={row['selected_feasible']} FEASIBLE, "
                        f"{row['worker_regressions_vs_legacy_reference']} worker regressions, "
                        f"{row['comparable_worker_count']} comparable"
                        for row in tolerance_effect
                    )
                    + "."
                ),
                "data": tolerance_effect,
            },
            {
                "question": (
                    "6. Exactly which assurance gaps are removed in the FEASIBLE transitions?"
                ),
                "answer": (
                    "Resolved gap codes per transition: "
                    + "; ".join(
                        f"{name}={','.join(codes) or '-'}"
                        for name, codes in assurance_removed.items()
                    )
                    + f"; aggregate counts: {assurance_aggregate}."
                ),
                "data": {
                    "per_scenario": assurance_removed,
                    "aggregate": assurance_aggregate,
                },
            },
            {
                "question": ("7. In which scenarios do cost and worker role-fit conflict?"),
                "answer": (
                    f"{len(cost_conflicts)} scenarios have a comparable-cost assignment whose "
                    "maximum worker role-fit requires a strictly higher cost rank than the "
                    f"minimum available cost rank: {cost_conflicts}."
                ),
                "data": cost_conflicts,
            },
            {
                "question": ("8. Which policy decisions does unknown evidence make unreliable?"),
                "answer": (
                    f"{len(unknown_scenarios)} scenarios contain assignments with unknown "
                    f"worker role-fit: {unknown_scenarios}; "
                    f"{coverage['totals']['total_unknown_worker_fit_assignments']} assignments "
                    f"lack worker role-fit evidence in total. L vs K selection changes in "
                    f"{len(policy_difference_scenarios)} scenarios: {policy_difference_scenarios}."
                ),
                "data": {
                    "scenarios_with_unknown_worker_fit": unknown_scenarios,
                    "total_unknown_assignments": coverage["totals"][
                        "total_unknown_worker_fit_assignments"
                    ],
                    "L_vs_K_selection_change_scenarios": policy_difference_scenarios,
                },
            },
            {
                "question": "9. Which policy options are dominated on the current criteria?",
                "answer": (
                    "Observed profile Pareto dominance (not an exact assignment frontier): "
                    f"per-profile dominated-scenario counts are {dominated_counts}; profiles "
                    f"never on the observed primary frontier across all selected scenarios: "
                    f"{never_on_primary_frontier}. Dominance excludes unknown worker role-fit "
                    "and incomparable cost and is not a product preference."
                ),
                "data": {
                    "dominated_scenario_counts": dominated_counts,
                    "never_on_observed_primary_frontier": never_on_primary_frontier,
                },
            },
            {
                "question": (
                    "10. What additional evidence is needed before a production threshold decision?"
                ),
                "answer": (
                    "Threshold acceptability is not decided here; no production floor or "
                    "tolerance is recommended. Needed evidence includes: role-fit calibration "
                    "against real task outcomes (not available in this lab); independent or "
                    "new scenarios (these 17 scenarios are not a holdout); assurance-gap "
                    "severity semantics (undefined); a product justification for acceptable "
                    f"worker role-fit sacrifice; and resolution of unknown evidence in "
                    f"{len(unknown_scenarios)} scenarios "
                    f"({coverage['totals']['total_unknown_worker_fit_assignments']} unknown "
                    "assignment worker-fit values). Cost was incomparable in "
                    f"{coverage['totals']['total_incomparable_cost_assignments']} assignments."
                ),
                "data": {
                    "unknown_scenarios": unknown_scenarios,
                    "total_unknown_assignments": coverage["totals"][
                        "total_unknown_worker_fit_assignments"
                    ],
                    "total_incomparable_cost_assignments": coverage["totals"][
                        "total_incomparable_cost_assignments"
                    ],
                    "threshold_acceptability": "undecided",
                },
            },
        ]
        return rows

    def as_dict(self) -> dict[str, Any]:
        return {
            "analysis_version": self.analysis_version,
            "base_policy_version": self.base_policy_version,
            "reference_population_version": self.reference_population_version,
            "guardrail_version": self.guardrail_version,
            "frozen_baseline_commit": self.frozen_baseline_commit,
            "objective_versions": {
                "legacy": LEGACY_OBJECTIVE_VERSION,
                "worker_fit_first": WORKER_FIRST_OBJECTIVE_VERSION,
            },
            "profiles": [profile.as_dict() for profile in self.profiles],
            "unique_profile_count": len(self.unique_profiles),
            "alias_profile_count": len(self.alias_profiles),
            "scenario_count": len(self.scenarios),
            "unique_scenario_profile_evaluations": (
                len(self.unique_profiles) * len(self.scenarios)
            ),
            "input_digests": dict(self.input_digests),
            "profile_matrix": self.profile_matrix(),
            "sensitivity_curves": self.sensitivity_curves(),
            "tradeoff_boundary": self.boundary_table(),
            "transitions": self.transition_table(),
            "pareto": self.pareto_tables(),
            "evidence_coverage": self.evidence_coverage(),
            "decision_inputs": self.decision_inputs(),
            "scenarios": [item.as_dict() for item in self.scenarios],
        }


def analyze_tradeoffs(
    inputs: Sequence[LabScenarioInput],
    *,
    profiles: Sequence[TradeoffProfile] = ALL_PROFILES,
    max_nodes: int | None = None,
) -> TradeoffLabAnalysis:
    """Coordinate the frozen PR-2 profile matrix across scenario inputs."""
    _validate_max_nodes(max_nodes)
    profile_tuple = tuple(profiles)
    seen: set[str] = set()
    scenario_names: set[str] = set()
    analyses: list[TradeoffAnalysis] = []
    digests: dict[str, str] = {}
    for scenario_input in inputs:
        if scenario_input.name in scenario_names:
            raise TradeoffConfigError(f"duplicate scenario name: {scenario_input.name!r}")
        scenario_names.add(scenario_input.name)
        analysis = analyze_scenario(
            scenario_input.listed,
            scenario_name=scenario_input.name,
            profiles=profile_tuple,
            max_nodes=max_nodes,
            legacy_reference_answer=scenario_input.legacy_reference_answer,
        )
        analyses.append(analysis)
        digests[scenario_input.name] = analysis.input_digest
        for profile in profile_tuple:
            if profile.profile_id in seen:
                continue
            seen.add(profile.profile_id)
    return TradeoffLabAnalysis(
        profiles=profile_tuple,
        scenarios=tuple(analyses),
        analysis_version=ANALYSIS_VERSION,
        base_policy_version=BASE_POLICY_VERSION,
        reference_population_version=REFERENCE_POPULATION_VERSION,
        guardrail_version=GUARDRAIL_VERSION,
        frozen_baseline_commit=FROZEN_BASELINE_COMMIT,
        input_digests=digests,
    )


def default_profiles() -> tuple[TradeoffProfile, ...]:
    return ALL_PROFILES


__all__ = [
    "ALIAS_PROFILES",
    "ALL_PROFILES",
    "ANALYSIS_VERSION",
    "BASE_INFEASIBLE",
    "BASE_POLICY_VERSION",
    "EVIDENCE_KNOWN_REQUIRED",
    "EVIDENCE_LEGACY",
    "FLOOR_GRID_CENTI",
    "FLOOR_UNIQUE_PROFILES",
    "FROZEN_BASELINE_COMMIT",
    "GUARDRAIL_ABSOLUTE",
    "GUARDRAIL_FAIL",
    "GUARDRAIL_KINDS",
    "GUARDRAIL_NONE",
    "GUARDRAIL_PASS",
    "GUARDRAIL_RELATIVE",
    "GUARDRAIL_UNKNOWN",
    "GUARDRAIL_VERSION",
    "INSUFFICIENT_EVIDENCE",
    "KNOWN_ONLY_PROFILE",
    "LEGACY_OBJECTIVE_VERSION",
    "LEGACY_PROFILE",
    "NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT",
    "PROFILE_BY_ID",
    "REFERENCE_POPULATION_VERSION",
    "SELECTED",
    "SELECTION_STATUSES",
    "TOLERANCE_GRID_CENTI",
    "TOLERANCE_UNIQUE_PROFILES",
    "UNIQUE_PROFILES",
    "UNIQUE_PROFILE_BY_ID",
    "WORKER_FIRST_OBJECTIVE_VERSION",
    "WORKER_FIRST_PROFILE",
    "LabScenarioInput",
    "LegacyReference",
    "TradeoffAnalysis",
    "TradeoffAssignment",
    "TradeoffBoundary",
    "TradeoffConfigError",
    "TradeoffLabAnalysis",
    "TradeoffProfile",
    "TradeoffRequest",
    "TradeoffResult",
    "WorkerGuardrailConfig",
    "analysis_input_digest",
    "analyze_scenario",
    "analyze_tradeoffs",
    "default_profiles",
    "enumerate_assignments",
    "evaluate_tradeoff",
    "exact_primary_frontier",
    "exact_secondary_frontier",
    "input_digest",
    "legacy_reference_for_answer",
    "observed_profile_frontier",
    "profile_digest",
    "reference_boundary",
]
