"""Legacy-policy exact CrewOptimizer reference for the scenario lab.

This module is a deterministic lab reference, not the product selector. It searches the declared
legacy assignment domain, completes mandatory fallbacks, validates every returned crew with the
unchanged `crew_proposal.check`, and ranks valid crews with a versioned lab objective. It makes
no network or LLM calls and reads no clock.

Declared PR-1 domain (version `legacy-v1`):

- Primary assignments are enumerated over rows eligible for a role (`role not in refused`),
  subject to sound main+worker partial pruning and the `max_nodes` primary-node budget.
- Effort is fixed by the row's legacy effort hint for that role (or null when unsupported).
- Roles with no eligible row are omitted exactly as `check()` skips them; the reviewer may also
  be omitted when the legacy rules allow it.
- Mandatory fallbacks are resolved over every cross-provider eligible row for `main` and for
  any picked role with unreadable quota whenever another provider has a fit. Readable-quota
  optional fallbacks are outside the declared domain and are never emitted.
- No dominance pruning is applied. `max_nodes` truncates only primary assignment enumeration;
  fallback completion attempts are not bounded by it.

Exactness contract:

For a fixed primary assignment `P`, every fallback choice affects only `tie_break` in
`ObjectiveScore`; outcome, assurance gaps, required-role scoring, role fit and cost are computed
from primary picks only. Role fallback validity in `check()` depends only on the fixed primary
rows and the candidate row itself, so canonical constraint-directed backtracking returns the
lexicographically smallest valid fallback completion. The objective is therefore
`O(P, F) = (A(P), T(P, F))`; retaining `F*(P) = argmin T(P, F)` is sufficient to find the
global optimum over the declared primary domain. The main+worker partial filter prunes only
the fixed-primary problems listed in `_prunable_primary_problem`; no completion can repair them.

The optimal result is the optimal validator-accepted assignment within this declared legacy lab
search domain, not a global best across effort levels, policies, or deployments outside the
frozen listed snapshot.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from openhood.core import crew_proposal, effort_policy
from openhood.core.crew_proposal import Listed, Pick, Target

POLICY_VERSION = "legacy-v1"
OBJECTIVE_VERSION = "legacy-lab-objective-v1"
DEFAULT_MAX_NODES = 200_000
DEFAULT_MAX_ALTERNATIVES = 2

ROLES = crew_proposal.PROPOSAL_ROLES
CORE_ROLES = ("main", "worker")

# Fixed severity order for meaningful legacy assurance gaps. A crew with an earlier gap loses to
# one without it before any later gap is compared; this is deliberately not len(degraded_reasons).
ASSURANCE_GAP_ORDER = (
    "missing_main",
    "missing_worker",
    "same_model_critical_roles",
    "reviewer_not_independent",
    "reviewer_family_conflict",
    "missing_verified_benchmark_leader",
    "missing_verified_benchmark_worker",
    "leader_worker_unverified",
    "missing_verified_benchmark_reviewer",
    "missing_reviewer",
    "missing_designer",
    "vision_missing",
)

COST_RANK = {"free": 0, "cheap": 1, "mid": 2, "expensive": 3}
_PRIMARY_REASON = "legacy lab reference: deterministic policy selection"
_FALLBACK_REASON = "legacy lab reference: cross-provider fallback"
_NO_EFFORT_RANK = -1
_UNKNOWN_EFFORT_RANK = len(effort_policy.EFFORT_ORDER)


class OptimizerError(ValueError):
    """Unsupported optimizer contract input."""


@dataclass(frozen=True)
class OptimizationRequest:
    """Minimal versioned optimizer input: a frozen listed snapshot and policy versions."""

    listed: Sequence[Listed]
    policy_version: str = POLICY_VERSION
    objective_version: str = OBJECTIVE_VERSION
    max_nodes: int = DEFAULT_MAX_NODES
    max_alternatives: int = DEFAULT_MAX_ALTERNATIVES


@dataclass(frozen=True)
class OutcomeAssessment:
    """Legacy lab outcome taxonomy, mirroring `scenario.evaluate.assess_outcome`."""

    valid: bool
    feasible: bool
    degraded_reasons: tuple[str, ...]
    outcome: str
    informational_reasons: tuple[str, ...]
    validation_problems: tuple[str, ...]


@dataclass(frozen=True)
class ObjectiveScore:
    """Versioned lexicographic legacy-lab objective components."""

    version: str
    outcome: str
    outcome_rank: int
    assurance_gaps: tuple[int, ...]
    required_roles: tuple[str, ...]
    scored_required_roles: int
    unscored_required_roles: int
    role_fit_sum_centi: int
    unknown_cost_roles: int
    cost_rank_sum: int
    tie_break: tuple[tuple[tuple[str, str, int, str], tuple[str, str, int, str]], ...]

    def sort_key(self) -> tuple[Any, ...]:
        return (
            self.outcome_rank,
            self.assurance_gaps,
            self.unscored_required_roles,
            -self.role_fit_sum_centi,
            self.unknown_cost_roles,
            self.cost_rank_sum,
            self.tie_break,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "outcome": self.outcome,
            "outcome_rank": self.outcome_rank,
            "assurance_gaps": list(self.assurance_gaps),
            "assurance_gap_codes": [
                code
                for code, flag in zip(ASSURANCE_GAP_ORDER, self.assurance_gaps, strict=False)
                if flag
            ],
            "required_roles": list(self.required_roles),
            "scored_required_roles": self.scored_required_roles,
            "unscored_required_roles": self.unscored_required_roles,
            "role_fit_sum_centi": self.role_fit_sum_centi,
            "unknown_cost_roles": self.unknown_cost_roles,
            "cost_rank_sum": self.cost_rank_sum,
        }


@dataclass(frozen=True)
class CrewCandidate:
    """One check-valid crew with its assessment and objective."""

    answer: Mapping[str, Any]
    picks: Mapping[str, Pick]
    assessment: OutcomeAssessment
    objective: ObjectiveScore
    primary_signature: tuple[tuple[str, str] | None, ...]

    @property
    def outcome(self) -> str:
        return self.assessment.outcome


@dataclass(frozen=True)
class SearchStats:
    """Deterministic search counters.

    `nodes`, `primary_total`, `primary_valid` and `pruned_primary` count primary assignments.
    `max_nodes` (`node_limit`) bounds only primary nodes; fallback completion attempts are
    unbounded by it. `validator_calls` counts every `crew_proposal.check` call (partial
    main+worker prefilter, fallback completion attempts, and final re-verification).
    `full_validator_calls` counts completed-crew checks only. `fallback_completion_attempts`
    counts completed-crew check attempts whose answer included at least one fallback.
    """

    nodes: int
    primary_total: int
    primary_valid: int
    pruned_primary: int
    primary_prefilter_calls: int
    validator_calls: int
    full_validator_calls: int
    fallback_completion_attempts: int
    node_limit: int
    truncated: bool
    budget_exhausted_reason: str | None

    def as_dict(self) -> dict[str, int | bool | str | None]:
        return {
            "nodes": self.nodes,
            "primary_total": self.primary_total,
            "primary_valid": self.primary_valid,
            "pruned_primary": self.pruned_primary,
            "primary_prefilter_calls": self.primary_prefilter_calls,
            "validator_calls": self.validator_calls,
            "full_validator_calls": self.full_validator_calls,
            "fallback_completion_attempts": self.fallback_completion_attempts,
            "node_limit": self.node_limit,
            "truncated": self.truncated,
            "budget_exhausted_reason": self.budget_exhausted_reason,
        }


@dataclass(frozen=True)
class OptimizationResult:
    """Best valid legacy crew, distinct alternatives, stats and replay identity."""

    best: CrewCandidate | None
    alternatives: tuple[CrewCandidate, ...]
    status: str
    search_stats: SearchStats
    search_complete: bool
    optimality_proven: bool
    input_digest: str
    policy_version: str
    objective_version: str
    validation_problems: tuple[str, ...]
    declared_domain: Mapping[str, Any]


@dataclass(frozen=True)
class CrewEvaluation:
    """Result of validating and scoring one answer with the legacy validator."""

    valid: bool
    problems: tuple[str, ...]
    picks: Mapping[str, Pick]
    assessment: OutcomeAssessment
    objective: ObjectiveScore | None


# --------------------------------------------------------------------------- canonical input


def _num(value: Any) -> Any:
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        return round(value, 6)
    return value


def _capability_payload(capability: Any) -> dict[str, Any] | None:
    if capability is None:
        return None
    design = getattr(capability, "design_arena", None)
    return {
        "model": getattr(capability, "model", ""),
        "aa_intelligence": _num(getattr(capability, "aa_intelligence", None)),
        "aa_coding_agent": _num(getattr(capability, "aa_coding_agent", None)),
        "terminal_bench": _num(getattr(capability, "terminal_bench", None)),
        "terminal_bench_agent": getattr(capability, "terminal_bench_agent", ""),
        "terminal_bench_as_of": getattr(capability, "terminal_bench_as_of", ""),
        "terminal_bench_benchmark": getattr(capability, "terminal_bench_benchmark", ""),
        "design_arena": None
        if design is None
        else {
            "best_elo": _num(getattr(design, "best_elo", None)),
            "categories": getattr(design, "categories", 0),
            "rows": getattr(design, "rows", 0),
        },
        "context": getattr(capability, "context", None),
        "inputs": list(getattr(capability, "inputs", ())),
        "aliases": list(getattr(capability, "aliases", ())),
        "sources": list(getattr(capability, "sources", ())),
        "notes": list(getattr(capability, "notes", ())),
    }


def _row_payload(row: Listed) -> dict[str, Any]:
    return {
        "provider": row.provider,
        "model": row.model,
        "line": row.line,
        "efforts": list(row.efforts),
        "refused": {key: row.refused[key] for key in sorted(row.refused)},
        "quota_unreadable": bool(row.quota_unreadable),
        "capability": _capability_payload(row.capability),
        "role_scores": {role: _num(value) for role, value in sorted(row.role_scores.items())},
        "core_score": _num(row.core_score),
        "cost_band": row.cost_band,
        "cost_text": row.cost_text,
        "effort_hints": {key: row.effort_hints[key] for key in sorted(row.effort_hints)},
    }


def _row_canonical(row: Listed) -> str:
    return json.dumps(_row_payload(row), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonical_rows(listed: Sequence[Listed]) -> tuple[Listed, ...]:
    return tuple(sorted(listed, key=lambda row: (row.provider, row.model, _row_canonical(row))))


def _request_digest(request: OptimizationRequest) -> str:
    rows = _canonical_rows(request.listed)
    payload = {
        "policy_version": request.policy_version,
        "objective_version": request.objective_version,
        "max_nodes": request.max_nodes,
        "max_alternatives": request.max_alternatives,
        "listed": [_row_payload(row) for row in rows],
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def input_digest(request: OptimizationRequest) -> str:
    """Replay digest over the canonical listed snapshot and versioned search config."""
    _validate_request(request)
    return _request_digest(request)


def _validate_request(request: OptimizationRequest) -> None:
    if request.policy_version != POLICY_VERSION:
        raise OptimizerError(f"unsupported policy_version: {request.policy_version!r}")
    if request.objective_version != OBJECTIVE_VERSION:
        raise OptimizerError(f"unsupported objective_version: {request.objective_version!r}")
    if request.max_nodes < 1:
        raise OptimizerError("max_nodes must be at least 1")
    if request.max_alternatives < 0:
        raise OptimizerError("max_alternatives must not be negative")


# --------------------------------------------------------------------------- legacy semantics


def _effort_for(row: Listed, role: str) -> str | None:
    hint = row.effort_hints.get(role)
    if hint in row.efforts:
        return hint
    return None


def _fits(listed: Sequence[Listed]) -> dict[str, list[Listed]]:
    return {role: [row for row in listed if role not in row.refused] for role in ROLES}


def assess_legacy(
    listed: Sequence[Listed],
    picks: Mapping[str, Pick],
    problems: Sequence[str],
) -> OutcomeAssessment:
    """Compute the legacy lab outcome taxonomy without changing `crew_proposal.check`."""
    by_id = {row.id: row for row in listed}
    picked: dict[str, Listed] = {}
    for role, pick in picks.items():
        row = by_id.get(pick.target.label)
        if row is not None:
            picked[role] = row
    reasons: list[str] = []
    informational: list[str] = []
    if "main" not in picked:
        reasons.append("missing_main")
    if "worker" not in picked:
        reasons.append("missing_worker")
    if "reviewer" not in picked:
        reasons.append("missing_reviewer")
    if "designer" not in picked:
        reasons.append("missing_designer")
        designer_refusals = {
            row.refused.get("designer") for row in listed if "designer" in row.refused
        }
        if listed and designer_refusals and designer_refusals <= {"needs_image", "image_unknown"}:
            reasons.append("vision_missing")
    for role, code in (
        ("main", "missing_verified_benchmark_leader"),
        ("worker", "missing_verified_benchmark_worker"),
        ("reviewer", "missing_verified_benchmark_reviewer"),
    ):
        row = picked.get(role)
        if row is not None and row.core_score is None:
            reasons.append(code)
    if any((row := picked.get(role)) is not None and row.core_score is None for role in CORE_ROLES):
        reasons.append("leader_worker_unverified")
    critical = [picked[role] for role in ("main", "worker", "reviewer") if role in picked]
    if len(critical) >= 2 and len({row.model for row in critical}) < len(critical):
        reasons.append("same_model_critical_roles")
    reviewer = picked.get("reviewer")
    if reviewer is not None:
        reviewer_family = crew_proposal.family(reviewer.model)
        avoid = {
            crew_proposal.family(row.model)
            for row in (picked.get("main"), picked.get("worker"))
            if row is not None
        }
        if reviewer_family in avoid:
            reviewer_fits = [row for row in listed if "reviewer" not in row.refused]
            independent = any(crew_proposal.family(row.model) not in avoid for row in reviewer_fits)
            reasons.append(
                "reviewer_family_conflict" if independent else "reviewer_not_independent"
            )
    if listed and any(row.refused.get("researcher") == "no_web" for row in listed):
        informational.append("researcher_unavailable_no_web")
    valid = not problems
    feasible = all(role in picked for role in CORE_ROLES)
    if not valid:
        outcome = "INVALID"
    elif not feasible:
        outcome = "INFEASIBLE"
    elif reasons:
        outcome = "DEGRADED"
    else:
        outcome = "FEASIBLE"
    return OutcomeAssessment(
        valid=valid,
        feasible=feasible,
        degraded_reasons=tuple(dict.fromkeys(reasons)),
        outcome=outcome,
        informational_reasons=tuple(dict.fromkeys(informational)),
        validation_problems=tuple(problems),
    )


def _effort_rank(effort: str | None) -> tuple[int, str]:
    if effort is None:
        return _NO_EFFORT_RANK, ""
    try:
        return effort_policy.EFFORT_ORDER.index(effort), effort
    except ValueError:
        return _UNKNOWN_EFFORT_RANK, effort


def _assignment_key(target: Target) -> tuple[str, str, int, str]:
    rank, name = _effort_rank(target.effort)
    return f"{target.provider}/{target.model}", target.model, rank, name


def _absent_key() -> tuple[str, str, int, str]:
    return "", "", _NO_EFFORT_RANK, ""


def _tie_break(
    picks: Mapping[str, Pick],
) -> tuple[tuple[tuple[str, str, int, str], tuple[str, str, int, str]], ...]:
    out: list[tuple[tuple[str, str, int, str], tuple[str, str, int, str]]] = []
    for role in ROLES:
        pick = picks.get(role)
        if pick is None:
            out.append((_absent_key(), _absent_key()))
            continue
        fallback = _assignment_key(pick.fallback) if pick.fallback is not None else _absent_key()
        out.append((_assignment_key(pick.target), fallback))
    return tuple(out)


def objective_for(
    listed: Sequence[Listed],
    picks: Mapping[str, Pick],
    assessment: OutcomeAssessment,
) -> ObjectiveScore:
    """Score one valid crew under `OBJECTIVE_VERSION` (legacy-lab-objective-v1).

    Lexicographic components: legacy outcome, fixed-order meaningful assurance gaps, required
    role fit (fewer unscored roles, then higher fixed-point sum), comparable cost (fewer unknown
    cost bands, then lower band-rank sum of primary assignments), and canonical tie-break.
    Subscription monthly fees are never counted as task usage cost.
    """
    fits = _fits(listed)
    by_id = {row.id: row for row in listed}
    required_roles = tuple(role for role in ROLES if fits[role])
    degraded = set(assessment.degraded_reasons)
    assurance_gaps = tuple(1 if code in degraded else 0 for code in ASSURANCE_GAP_ORDER)
    scored = 0
    unscored = 0
    fit_sum = 0
    unknown_cost = 0
    cost_sum = 0
    for role in required_roles:
        pick = picks.get(role)
        row = by_id.get(pick.target.label) if pick is not None else None
        score = row.role_scores.get(role) if row is not None else None
        if score is None:
            unscored += 1
        else:
            scored += 1
            fit_sum += int(round(score * 100))
        if row is not None:
            rank = COST_RANK.get(row.cost_band)
            if rank is None:
                unknown_cost += 1
            else:
                cost_sum += rank
    outcome_rank = {"FEASIBLE": 0, "DEGRADED": 1, "INFEASIBLE": 2, "INVALID": 3}[assessment.outcome]
    return ObjectiveScore(
        version=OBJECTIVE_VERSION,
        outcome=assessment.outcome,
        outcome_rank=outcome_rank,
        assurance_gaps=assurance_gaps,
        required_roles=required_roles,
        scored_required_roles=scored,
        unscored_required_roles=unscored,
        role_fit_sum_centi=fit_sum,
        unknown_cost_roles=unknown_cost,
        cost_rank_sum=cost_sum,
        tie_break=_tie_break(picks),
    )


def evaluate_answer(answer: Mapping[str, Any] | None, listed: Sequence[Listed]) -> CrewEvaluation:
    """Validate one answer with the real `check` and score it under the lab objective."""
    picks, problems = crew_proposal.check(answer, listed)
    assessment = assess_legacy(listed, picks, problems)
    objective = objective_for(listed, picks, assessment) if assessment.valid else None
    return CrewEvaluation(
        valid=assessment.valid,
        problems=tuple(problems),
        picks=picks,
        assessment=assessment,
        objective=objective,
    )


def _delta_entry(
    dimension: str,
    legacy: Any,
    optimizer: Any,
    delta: int | None,
    *,
    better_when: str | None,
    field: str | None = None,
) -> dict[str, Any]:
    if better_when is None or delta is None:
        return {
            "dimension": dimension,
            **({"field": field} if field is not None else {}),
            "legacy": legacy,
            "optimizer": optimizer,
            "delta": delta,
            "direction": "tie_break_only",
            "improved": None,
            "better_when": None,
            "meaningful": False,
        }
    improved = delta > 0 if better_when == "higher" else delta < 0
    return {
        "dimension": dimension,
        **({"field": field} if field is not None else {}),
        "legacy": legacy,
        "optimizer": optimizer,
        "delta": delta,
        "direction": "improved" if improved else "regressed",
        "improved": improved,
        "better_when": better_when,
        "meaningful": True,
    }


def objective_delta(
    legacy: ObjectiveScore | None, optimizer: ObjectiveScore | None
) -> dict[str, Any] | None:
    """First meaningful objective difference, with direction and tie-break-only labeling.

    A tie-break difference is not an improvement; it only demonstrates deterministic canonical
    ordering of previously equal objective tuples.
    """
    if legacy is None or optimizer is None:
        return None
    if legacy.sort_key() == optimizer.sort_key():
        return None
    if legacy.outcome != optimizer.outcome:
        return _delta_entry(
            "outcome",
            legacy.outcome,
            optimizer.outcome,
            optimizer.outcome_rank - legacy.outcome_rank,
            better_when="lower",
        )
    if legacy.assurance_gaps != optimizer.assurance_gaps:
        for index, code in enumerate(ASSURANCE_GAP_ORDER):
            if legacy.assurance_gaps[index] != optimizer.assurance_gaps[index]:
                return _delta_entry(
                    "assurance_gaps",
                    bool(legacy.assurance_gaps[index]),
                    bool(optimizer.assurance_gaps[index]),
                    optimizer.assurance_gaps[index] - legacy.assurance_gaps[index],
                    better_when="lower",
                    field=code,
                )
    if legacy.unscored_required_roles != optimizer.unscored_required_roles:
        return _delta_entry(
            "role_fit_unscored_roles",
            legacy.unscored_required_roles,
            optimizer.unscored_required_roles,
            optimizer.unscored_required_roles - legacy.unscored_required_roles,
            better_when="lower",
        )
    if legacy.role_fit_sum_centi != optimizer.role_fit_sum_centi:
        return _delta_entry(
            "role_fit_sum_centi",
            legacy.role_fit_sum_centi,
            optimizer.role_fit_sum_centi,
            optimizer.role_fit_sum_centi - legacy.role_fit_sum_centi,
            better_when="higher",
        )
    if legacy.unknown_cost_roles != optimizer.unknown_cost_roles:
        return _delta_entry(
            "cost_unknown_roles",
            legacy.unknown_cost_roles,
            optimizer.unknown_cost_roles,
            optimizer.unknown_cost_roles - legacy.unknown_cost_roles,
            better_when="lower",
        )
    if legacy.cost_rank_sum != optimizer.cost_rank_sum:
        return _delta_entry(
            "cost_rank_sum",
            legacy.cost_rank_sum,
            optimizer.cost_rank_sum,
            optimizer.cost_rank_sum - legacy.cost_rank_sum,
            better_when="lower",
        )
    return _delta_entry("tie_break", None, None, None, better_when=None)


# --------------------------------------------------------------------------- search


def _row_option_key(row: Listed, role: str) -> tuple[str, str, int, str, str]:
    rank, name = _effort_rank(_effort_for(row, role))
    return (f"{row.provider}/{row.model}", row.model, rank, name, _row_canonical(row))


def _sorted_options(rows: Sequence[Listed], role: str) -> tuple[Listed | None, ...]:
    ordered = sorted(rows, key=lambda row: _row_option_key(row, role))
    return tuple(ordered)


def _role_options(fits: Mapping[str, Sequence[Listed]]) -> dict[str, tuple[Listed | None, ...]]:
    options: dict[str, tuple[Listed | None, ...]] = {}
    for role in ROLES:
        eligible = fits[role]
        if not eligible:
            options[role] = (None,)
        elif role == "reviewer":
            # Legacy check accepts omitting the reviewer when no capable independent candidate
            # exists; include omission and let `check` accept or reject it independently.
            options[role] = (*_sorted_options(eligible, role), None)
        else:
            options[role] = _sorted_options(eligible, role)
    return options


def _entry(row: Listed, role: str, *, fallback: bool) -> dict[str, Any]:
    return {
        "model": row.id,
        "effort": _effort_for(row, role),
        "reason": _FALLBACK_REASON if fallback else _PRIMARY_REASON,
    }


def _answer_for(
    primary: Mapping[str, Listed | None],
    fallbacks: Mapping[str, Listed | None],
) -> dict[str, Any]:
    answer: dict[str, Any] = {}
    for role in ROLES:
        row = primary.get(role)
        if row is None:
            continue
        entry = _entry(row, role, fallback=False)
        spare = fallbacks.get(role)
        if spare is not None:
            entry["fallback"] = _entry(spare, role, fallback=True)
        answer[role] = entry
    return answer


def _fallback_options(
    fits: Mapping[str, Sequence[Listed]],
    role: str,
    primary: Listed,
) -> tuple[Listed | None, ...]:
    cross = tuple(row for row in fits[role] if row.provider != primary.provider)
    if not cross:
        return (None,)
    if role != "main" and not primary.quota_unreadable:
        # Optional readable-quota fallbacks are outside the declared PR-1 search domain.
        # Omission is canonical and check() never requires a fallback for a readable quota.
        return (None,)
    return _sorted_options(cross, role)


@dataclass(frozen=True)
class _Completion:
    answer: dict[str, Any] | None
    picks: dict[str, Pick] | None
    problems: list[str]
    validator_calls: int
    fallback_calls: int


def _complete_crew(
    listed: Sequence[Listed],
    fits: Mapping[str, Sequence[Listed]],
    primary: Mapping[str, Listed | None],
) -> _Completion:
    """Canonical constraint-directed fallback completion for one fixed primary assignment.

    Each role's options are sorted by the same canonical assignment key used in the objective
    tie-break (absence sorts first). For a fixed primary assignment, `check()` fallback rules
    are independent per role: a non-reviewer fallback only has to be a valid cross-provider
    entry, and reviewer fallback validity depends only on the fixed main/worker rows and the
    candidate row. Therefore the first valid completion found by advancing only roles named by
    fallback problems is the lexicographically smallest valid fallback completion. Any such
    completion preserves every non-tie-break objective component because outcome, assurance,
    role fit and cost are computed from primary picks only.
    """
    options: dict[str, tuple[Listed | None, ...]] = {}
    indexes: dict[str, int] = {}
    for role in ROLES:
        row = primary.get(role)
        if row is None:
            options[role] = (None,)
        else:
            options[role] = _fallback_options(fits, role, row)
        indexes[role] = 0
    validator_calls = 0
    fallback_calls = 0
    while True:
        fallbacks = {role: options[role][indexes[role]] for role in ROLES}
        answer = _answer_for(primary, fallbacks)
        picks, problems = crew_proposal.check(answer, listed)
        validator_calls += 1
        if any(spare is not None for spare in fallbacks.values()):
            fallback_calls += 1
        if not problems:
            return _Completion(answer, picks, problems, validator_calls, fallback_calls)
        advanced = False
        for role in ROLES:
            prefix = f"{role} fallback"
            if any(problem.startswith(prefix) for problem in problems):
                if indexes[role] + 1 < len(options[role]):
                    indexes[role] += 1
                    advanced = True
                else:
                    return _Completion(None, None, problems, validator_calls, fallback_calls)
        if not advanced:
            return _Completion(None, None, problems, validator_calls, fallback_calls)


# Problems that are invariant once the main/worker primary rows are fixed. A completion can add
# fallbacks and other roles, but it can never repair these:
# - a missing core role when the declared domain has no eligible row for it;
# - invalid primary row entry (unknown id, refused role, unsupported effort, invalid reason);
# - capability constraints between the fixed main/worker rows and the static candidate pools.
# Missing other roles, missing fallbacks and reviewer independence/capability problems are
# intentionally excluded; those are resolved or rejected after building a full answer.
_PRIMARY_ENTRY_PROBLEM_FRAGMENTS = (
    "is not an id from the list",
    "is not allowed",
    "effort of ",
    "reason is missing",
    "reason claims unsupported superiority",
    "quota of ",
)
_MAIN_CAPABILITY_PROBLEM_FRAGMENTS = (
    "leader is weaker than worker",
    "leader is too far below the best scored candidate",
    "leader has no verified benchmark score while scored candidates exist",
)
_WORKER_CAPABILITY_PROBLEM_FRAGMENTS = (
    "a same-cost candidate has higher verified worker fit",
    "takes half the work; a cheaper candidate with close verified worker fit",
)


def _prunable_primary_problem(problem: str) -> bool:
    """Return True only for fixed-primary main/worker problems that no completion can repair."""
    if "fallback" in problem:
        return False
    role, sep, _ = problem.partition(":")
    if not sep or role not in CORE_ROLES:
        return False
    if problem == f"{role}: missing":
        return True
    if any(fragment in problem for fragment in _PRIMARY_ENTRY_PROBLEM_FRAGMENTS):
        return True
    if role == "main" and any(
        fragment in problem for fragment in _MAIN_CAPABILITY_PROBLEM_FRAGMENTS
    ):
        return True
    return role == "worker" and any(
        fragment in problem for fragment in _WORKER_CAPABILITY_PROBLEM_FRAGMENTS
    )


def _primary_worker_valid_pairs(
    listed: Sequence[Listed],
    fits: Mapping[str, Sequence[Listed]],
    options: Mapping[str, Sequence[Listed | None]],
) -> dict[tuple[str | None, str | None], bool]:
    """Partial `check` filter on main+worker only using the explicit sound pruning allowlist."""
    valid: dict[tuple[str | None, str | None], bool] = {}
    for main in options["main"]:
        for worker in options["worker"]:
            answer: dict[str, Any] = {}
            if main is not None:
                answer["main"] = _entry(main, "main", fallback=False)
            if worker is not None:
                answer["worker"] = _entry(worker, "worker", fallback=False)
            _, problems = crew_proposal.check(answer, listed)
            blocked = any(_prunable_primary_problem(problem) for problem in problems)
            valid[(main.id if main else None, worker.id if worker else None)] = not blocked
    return valid


def _primary_signature(
    primary: Mapping[str, Listed | None],
) -> tuple[tuple[str, str] | None, ...]:
    return tuple(
        None if primary.get(role) is None else (primary[role].provider, primary[role].model)  # type: ignore[union-attr]
        for role in ROLES
    )


def _exact_search_contract_satisfied(request: OptimizationRequest, *, truncated: bool) -> bool:
    """Optimality claims require the supported exact contract and an untruncated search."""
    return (
        request.policy_version == POLICY_VERSION
        and request.objective_version == OBJECTIVE_VERSION
        and not truncated
    )


def optimize(request: OptimizationRequest) -> OptimizationResult:
    """Run the deterministic exact legacy-policy reference within the declared search domain."""
    _validate_request(request)
    listed = _canonical_rows(request.listed)
    digest = _request_digest(request)
    fits = _fits(listed)
    options = _role_options(fits)
    option_lists = [options[role] for role in ROLES]
    primary_total = 1
    for items in option_lists:
        primary_total *= len(items)
    pair_valid = _primary_worker_valid_pairs(listed, fits, options)
    primary_prefilter_calls = len(pair_valid)
    validator_calls = primary_prefilter_calls
    full_validator_calls = 0

    best_any: CrewCandidate | None = None
    best_valid: CrewCandidate | None = None
    top: list[CrewCandidate] = []
    nodes = 0
    primary_valid = 0
    pruned_primary = 0
    fallback_completion_attempts = 0
    truncated = False

    for combination in itertools.product(*option_lists):
        if nodes >= request.max_nodes:
            truncated = True
            break
        nodes += 1
        primary = dict(zip(ROLES, combination, strict=True))
        main_row, worker_row = primary.get("main"), primary.get("worker")
        pair_key = (
            main_row.id if main_row is not None else None,
            worker_row.id if worker_row is not None else None,
        )
        if not pair_valid.get(pair_key, False):
            pruned_primary += 1
            continue
        completed = _complete_crew(listed, fits, primary)
        validator_calls += completed.validator_calls
        full_validator_calls += completed.validator_calls
        fallback_completion_attempts += completed.fallback_calls
        if completed.answer is None or completed.picks is None:
            continue
        answer, picks = completed.answer, completed.picks
        # Re-run check as independent validation of the completed answer.
        final_picks, final_problems = crew_proposal.check(answer, listed)
        validator_calls += 1
        full_validator_calls += 1
        if final_problems:
            continue
        problems = final_problems
        picks = final_picks
        assessment = assess_legacy(listed, picks, problems)
        objective = objective_for(listed, picks, assessment)
        candidate = CrewCandidate(
            answer=answer,
            picks=picks,
            assessment=assessment,
            objective=objective,
            primary_signature=_primary_signature(primary),
        )
        primary_valid += 1
        if best_any is None or objective.sort_key() < best_any.objective.sort_key():
            best_any = candidate
        if assessment.outcome in ("FEASIBLE", "DEGRADED"):
            if best_valid is None or objective.sort_key() < best_valid.objective.sort_key():
                best_valid = candidate
            top.append(candidate)
            top.sort(key=lambda item: item.objective.sort_key())
            if len(top) > request.max_alternatives + 1:
                top = top[: request.max_alternatives + 1]

    search_complete = not truncated
    optimality_proven = _exact_search_contract_satisfied(request, truncated=truncated)
    alternatives: list[CrewCandidate] = []
    if best_valid is not None:
        seen = {best_valid.primary_signature}
        for candidate in top:
            if candidate.primary_signature in seen:
                continue
            if candidate.objective.sort_key() == best_valid.objective.sort_key() and (
                candidate.primary_signature == best_valid.primary_signature
            ):
                continue
            seen.add(candidate.primary_signature)
            alternatives.append(candidate)
            if len(alternatives) >= request.max_alternatives:
                break

    if best_valid is not None:
        best: CrewCandidate | None = best_valid
        status = best_valid.outcome
        validation_problems: tuple[str, ...] = ()
    elif best_any is not None and best_any.outcome == "INFEASIBLE" and search_complete:
        best = None
        status = "INFEASIBLE"
        validation_problems = ()
    elif not search_complete:
        best = None
        status = "UNKNOWN"
        validation_problems = ()
    else:
        best = None
        status = "INFEASIBLE"
        validation_problems = ()

    if best is not None:
        _, problems = crew_proposal.check(best.answer, listed)
        validation_problems = tuple(problems)

    budget_exhausted_reason = "primary_node_limit" if truncated else None
    stats = SearchStats(
        nodes=nodes,
        primary_total=primary_total,
        primary_valid=primary_valid,
        pruned_primary=pruned_primary,
        primary_prefilter_calls=primary_prefilter_calls,
        validator_calls=validator_calls,
        full_validator_calls=full_validator_calls,
        fallback_completion_attempts=fallback_completion_attempts,
        node_limit=request.max_nodes,
        truncated=truncated,
        budget_exhausted_reason=budget_exhausted_reason,
    )
    declared = {
        "policy_version": POLICY_VERSION,
        "objective_version": OBJECTIVE_VERSION,
        "optimality_scope": (
            "optimal validator-accepted assignment within the declared legacy lab search "
            "domain; not a global best across effort levels, policies, or deployments outside "
            "the frozen listed snapshot"
        ),
        "primary_assignments": (
            "enumerated over role-eligible listed rows within declared domain, subject to "
            "sound main+worker partial pruning and max_nodes primary-node budget"
        ),
        "effort": "fixed by legacy effort hints for each role (null when unsupported)",
        "fallback": (
            "canonical constraint-directed backtracking over cross-provider eligible rows for "
            "mandatory legacy fallbacks (main and unreadable-quota roles); readable-quota "
            "optional fallbacks are outside the declared domain and never emitted"
        ),
        "fallback_invariance": (
            "for a fixed primary assignment, fallback choices affect only canonical tie-break; "
            "outcome, assurance gaps, role fit, and cost use primary picks only"
        ),
        "reviewer": "eligible rows plus omission option validated by check",
        "pruning": (
            "sound main+worker partial check allowlist only (fixed-primary entry/capability "
            "problems); no dominance pruning"
        ),
        "node_limit": (
            "max_nodes bounds primary assignments only (reported as primary_node_limit when "
            "truncated); fallback completion attempts are not bounded by max_nodes"
        ),
        "search_strategy": (
            "primary assignments enumerated within declared domain; mandatory fallbacks resolved "
            "by canonical constraint-directed backtracking; first canonical valid completion per "
            "primary retained because fallback non-tie-break invariance holds"
        ),
        "alternatives": (
            "ranked distinct primary assignments, each represented by its canonical optimal "
            "mandatory-fallback completion; not global next-best complete crews"
        ),
        "optimality_proven": (
            "true only for a fully completed exact search under the supported legacy-v1 / "
            "legacy-lab-objective-v1 contract; false on primary-node budget truncation or "
            "unsupported solver contract; refers to the best solution/objective, not to "
            "alternatives ranking completeness"
        ),
        "legacy_no_worse": (
            "no-worse-than-legacy is observed on the 17 scenarios, not a universal theorem when "
            "the legacy reference can select outside the declared search domain"
        ),
        "scope_note": (
            "PR-1 legacy lab reference only; not a claim of global optimum over effort ladders, "
            "policy v2 rules or deployments not present in the listed snapshot"
        ),
    }
    return OptimizationResult(
        best=best,
        alternatives=tuple(alternatives),
        status=status,
        search_stats=stats,
        search_complete=search_complete,
        optimality_proven=optimality_proven,
        input_digest=digest,
        policy_version=request.policy_version,
        objective_version=request.objective_version,
        validation_problems=validation_problems,
        declared_domain=declared,
    )


__all__ = [
    "ASSURANCE_GAP_ORDER",
    "COST_RANK",
    "DEFAULT_MAX_ALTERNATIVES",
    "DEFAULT_MAX_NODES",
    "OBJECTIVE_VERSION",
    "POLICY_VERSION",
    "ROLES",
    "CrewCandidate",
    "CrewEvaluation",
    "ObjectiveScore",
    "OptimizationRequest",
    "OptimizationResult",
    "OptimizerError",
    "OutcomeAssessment",
    "SearchStats",
    "assess_legacy",
    "evaluate_answer",
    "input_digest",
    "objective_delta",
    "objective_for",
    "optimize",
]
