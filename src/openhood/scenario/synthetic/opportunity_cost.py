# ruff: noqa: E501
"""Gap-specific worker-fit opportunity-cost analysis (protocol section 10)."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from openhood.core import crew_tradeoff
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.core.crew_tradeoff import TradeoffAnalysis, TradeoffAssignment
from openhood.scenario.synthetic.runner import assignment_payload

CostScope = Literal["unconstrained", "non_increasing"]
COST_SCOPES: tuple[CostScope, ...] = ("unconstrained", "non_increasing")

NOT_APPLICABLE = "NOT_APPLICABLE"
INCOMPLETE_DOMAIN = "INCOMPLETE_DOMAIN"
UNKNOWN_EVIDENCE = "UNKNOWN_EVIDENCE"
NO_COMPARABLE_ALTERNATIVE = "NO_COMPARABLE_ALTERNATIVE"
FIT_IMPROVEMENT_AVAILABLE = "FIT_IMPROVEMENT_AVAILABLE"
ZERO_FIT_LOSS = "ZERO_FIT_LOSS"
POSITIVE_FIT_LOSS = "POSITIVE_FIT_LOSS"

OPPORTUNITY_OUTCOMES: tuple[str, ...] = (
    NOT_APPLICABLE,
    INCOMPLETE_DOMAIN,
    UNKNOWN_EVIDENCE,
    NO_COMPARABLE_ALTERNATIVE,
    FIT_IMPROVEMENT_AVAILABLE,
    ZERO_FIT_LOSS,
    POSITIVE_FIT_LOSS,
)
DECISION_OUTCOMES = (
    FIT_IMPROVEMENT_AVAILABLE,
    ZERO_FIT_LOSS,
    POSITIVE_FIT_LOSS,
)
STRUCTURALLY_UNREACHABLE_CLASSES = (ZERO_FIT_LOSS, FIT_IMPROVEMENT_AVAILABLE)
STRUCTURAL_UNREACHABILITY_NOTE = (
    "Structural unreachability: for frozen reference profile W (max known worker-fit, then "
    "legacy objective and canonical tie-break), ZERO_FIT_LOSS and FIT_IMPROVEMENT_AVAILABLE are "
    "structurally unreachable for a target gap. An equal-or-higher worker-fit alternative that "
    "removes the target gap without adding a gap would already have outranked W's selected "
    "assignment. Zero observed counts for these two classes are therefore a theorem about the "
    "W reference, not an empirical finding. Both classes remain contract-defined and are verified "
    "by independent oracle fixture tests; the 32-scenario suite is not modified to produce them."
)


@dataclass(frozen=True)
class OpportunityWitness:
    """Best alternative assignment (exact or best-known when domain is incomplete)."""

    assignment: Mapping[str, Any]
    primary_signature: tuple[tuple[str, str] | None, ...]
    worker_fit_centi: int
    main_fit_centi: int | None
    outcome: str
    assurance_gap_codes: tuple[str, ...]
    cost_comparable: bool
    cost_rank_sum: int
    worker_cost_band: str | None
    main_cost_band: str | None
    witness_kind: str = "exact"

    def as_dict(self) -> dict[str, Any]:
        return {
            "assignment": dict(self.assignment),
            "primary_signature": [
                None if item is None else list(item) for item in self.primary_signature
            ],
            "worker_fit_centi": self.worker_fit_centi,
            "main_fit_centi": self.main_fit_centi,
            "outcome": self.outcome,
            "assurance_gap_codes": list(self.assurance_gap_codes),
            "cost_comparable": self.cost_comparable,
            "cost_rank_sum": self.cost_rank_sum,
            "worker_cost_band": self.worker_cost_band,
            "main_cost_band": self.main_cost_band,
            "witness_kind": self.witness_kind,
        }


@dataclass(frozen=True)
class OpportunityRecord:
    scenario_id: str
    reference_profile_id: str
    reference_status: str | None
    reference_assignment: Mapping[str, Any] | None
    target_gap_code: str | None
    cost_scope: str
    outcome_class: str
    delta_centi: int | None
    best_alt_fit_centi: int | None
    witness_assignment: Mapping[str, Any] | None
    witness_gap_set: tuple[str, ...]
    witness_cost: Mapping[str, Any] | None
    comparison_domain: str
    search_complete: bool
    exact: bool
    eligible_assignment_count: int
    comparable_candidate_count: int
    excluded_unknown_worker_fit_count: int
    excluded_unknown_cost_count: int
    excluded_added_gap_count: int
    excluded_cost_constraint_count: int
    exclusion_reasons: tuple[str, ...]
    reference_worker_fit_centi: int | None
    reference_gap_set: tuple[str, ...]
    reference_cost_comparable: bool | None
    reference_cost_rank_sum: int | None
    total_assignment_count: int
    witness_kind: str | None
    witness: OpportunityWitness | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "reference_profile_id": self.reference_profile_id,
            "reference_status": self.reference_status,
            "reference_assignment": (
                None if self.reference_assignment is None else dict(self.reference_assignment)
            ),
            "target_gap_code": self.target_gap_code,
            "cost_scope": self.cost_scope,
            "outcome_class": self.outcome_class,
            "delta_centi": self.delta_centi,
            "best_alt_fit_centi": self.best_alt_fit_centi,
            "witness_assignment": (
                None if self.witness_assignment is None else dict(self.witness_assignment)
            ),
            "witness_gap_set": list(self.witness_gap_set),
            "witness_cost": None if self.witness_cost is None else dict(self.witness_cost),
            "comparison_domain": self.comparison_domain,
            "search_complete": self.search_complete,
            "exact": self.exact,
            "eligible_assignment_count": self.eligible_assignment_count,
            "comparable_candidate_count": self.comparable_candidate_count,
            "excluded_unknown_worker_fit_count": self.excluded_unknown_worker_fit_count,
            "excluded_unknown_cost_count": self.excluded_unknown_cost_count,
            "excluded_added_gap_count": self.excluded_added_gap_count,
            "excluded_cost_constraint_count": self.excluded_cost_constraint_count,
            "exclusion_reasons": list(self.exclusion_reasons),
            "reference_worker_fit_centi": self.reference_worker_fit_centi,
            "reference_gap_set": list(self.reference_gap_set),
            "reference_cost_comparable": self.reference_cost_comparable,
            "reference_cost_rank_sum": self.reference_cost_rank_sum,
            "total_assignment_count": self.total_assignment_count,
            "witness_kind": self.witness_kind,
            "witness": None if self.witness is None else self.witness.as_dict(),
        }


def _reference_status(result: crew_tradeoff.TradeoffResult, search_complete: bool) -> str | None:
    status = result.selection_status
    if status == crew_tradeoff.SELECTED:
        return None
    if status == crew_tradeoff.BASE_INFEASIBLE:
        return "base_infeasible"
    if status == crew_tradeoff.INSUFFICIENT_EVIDENCE:
        return "insufficient_evidence"
    if status == crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT:
        return "no_admissible_assignment"
    if not search_complete:
        return "incomplete"
    return "incomplete"


def _witness_from_assignment(assignment: TradeoffAssignment, *, kind: str) -> OpportunityWitness:
    assert assignment.worker_fit_centi is not None
    return OpportunityWitness(
        assignment=assignment_payload(assignment) or {},
        primary_signature=assignment.primary_signature,
        worker_fit_centi=assignment.worker_fit_centi,
        main_fit_centi=assignment.main_fit_centi,
        outcome=assignment.outcome,
        assurance_gap_codes=assignment.assurance_gap_codes,
        cost_comparable=assignment.cost_comparable,
        cost_rank_sum=assignment.cost_rank_sum,
        worker_cost_band=assignment.worker_cost_band,
        main_cost_band=assignment.main_cost_band,
        witness_kind=kind,
    )


def _witness_cost(assignment: TradeoffAssignment) -> dict[str, Any]:
    return {
        "cost_comparable": assignment.cost_comparable,
        "cost_rank_sum": assignment.cost_rank_sum,
        "unknown_cost_roles": assignment.unknown_cost_roles,
        "worker_cost_band": assignment.worker_cost_band,
        "main_cost_band": assignment.main_cost_band,
    }


def _witness_sort_key(assignment: TradeoffAssignment) -> tuple[Any, ...]:
    return (
        -(assignment.worker_fit_centi if assignment.worker_fit_centi is not None else -1),
        assignment.objective.sort_key(),
        tuple(
            "" if item is None else f"{item[0]}/{item[1]}" for item in assignment.primary_signature
        ),
        str(assignment.worker_id),
        str(assignment.main_id),
    )


def _gap_sets(assignment: TradeoffAssignment) -> set[str]:
    return set(assignment.assurance_gap_codes)


def _base_record(
    analysis: TradeoffAnalysis,
    result: crew_tradeoff.TradeoffResult,
    reference: TradeoffAssignment | None,
    ref_gaps: set[str],
    target_gap_code: str | None,
    scope: CostScope,
) -> OpportunityRecord:
    return OpportunityRecord(
        scenario_id=analysis.scenario_name,
        reference_profile_id=result.profile.profile_id,
        reference_status=_reference_status(result, analysis.search_complete),
        reference_assignment=assignment_payload(reference),
        comparison_domain="C_s",
        search_complete=analysis.search_complete,
        reference_worker_fit_centi=(None if reference is None else reference.worker_fit_centi),
        reference_gap_set=tuple(code for code in ASSURANCE_GAP_ORDER if code in ref_gaps),
        reference_cost_comparable=(None if reference is None else reference.cost_comparable),
        reference_cost_rank_sum=(None if reference is None else reference.cost_rank_sum),
        total_assignment_count=len(analysis.assignments),
        target_gap_code=target_gap_code,
        cost_scope=scope,
        outcome_class=NOT_APPLICABLE,
        delta_centi=None,
        best_alt_fit_centi=None,
        witness_assignment=None,
        witness_gap_set=(),
        witness_cost=None,
        exact=False,
        eligible_assignment_count=0,
        comparable_candidate_count=0,
        excluded_unknown_worker_fit_count=0,
        excluded_unknown_cost_count=0,
        excluded_added_gap_count=0,
        excluded_cost_constraint_count=0,
        exclusion_reasons=(),
        witness_kind=None,
        witness=None,
    )


def _not_applicable_record(
    analysis: TradeoffAnalysis,
    result: crew_tradeoff.TradeoffResult,
    scope: CostScope,
    *,
    reference_status: str,
    target_gap_code: str | None,
    reference: TradeoffAssignment | None = None,
) -> OpportunityRecord:
    ref_gaps: set[str] = _gap_sets(reference) if reference is not None else set()
    base = _base_record(analysis, result, reference, ref_gaps, target_gap_code, scope)
    return dataclasses.replace(
        base,
        reference_status=reference_status,
        exclusion_reasons=(reference_status,),
    )


def _analyze_one(
    analysis: TradeoffAnalysis,
    result: crew_tradeoff.TradeoffResult,
    reference: TradeoffAssignment,
    target_gap: str,
    scope: CostScope,
) -> OpportunityRecord:
    ref_gaps = _gap_sets(reference)
    ref_fit = reference.worker_fit_centi
    ref_cost_ok = reference.cost_comparable
    assignments = analysis.assignments

    no_target = [a for a in assignments if target_gap not in _gap_sets(a)]
    added_gap = [a for a in no_target if _gap_sets(a) - ref_gaps]
    raw = [a for a in no_target if not (_gap_sets(a) - ref_gaps)]
    excluded_added_gap_count = len(added_gap)

    excluded_unknown_worker = 0
    excluded_unknown_cost = 0
    excluded_cost_constraint = 0
    comparable: list[TradeoffAssignment] = []
    for assignment in raw:
        if assignment.worker_fit_centi is None:
            excluded_unknown_worker += 1
            continue
        if scope == "non_increasing":
            if not assignment.cost_comparable:
                excluded_unknown_cost += 1
                continue
            if not ref_cost_ok:
                # Reference cost evidence is unknown; the candidate itself is cost-known.
                continue
            if assignment.cost_rank_sum > reference.cost_rank_sum:
                excluded_cost_constraint += 1
                continue
        comparable.append(assignment)

    reasons: list[str] = []
    if not analysis.search_complete:
        reasons.append("search_incomplete")
    if excluded_added_gap_count:
        reasons.append(f"added_gap:{excluded_added_gap_count}")
    if ref_fit is None:
        reasons.append("reference_worker_fit_unknown")
    if scope == "non_increasing" and not ref_cost_ok:
        reasons.append("reference_cost_not_comparable")
    if excluded_unknown_worker:
        reasons.append(f"unknown_worker_fit:{excluded_unknown_worker}")
    if scope == "non_increasing" and excluded_unknown_cost:
        reasons.append(f"unknown_cost:{excluded_unknown_cost}")
    if excluded_cost_constraint:
        reasons.append(f"cost_above_reference:{excluded_cost_constraint}")

    common = dataclasses.replace(
        _base_record(analysis, result, reference, ref_gaps, target_gap, scope),
        eligible_assignment_count=len(raw),
        comparable_candidate_count=len(comparable),
        excluded_unknown_worker_fit_count=excluded_unknown_worker,
        excluded_unknown_cost_count=excluded_unknown_cost,
        excluded_added_gap_count=excluded_added_gap_count,
        excluded_cost_constraint_count=excluded_cost_constraint,
        exclusion_reasons=tuple(reasons),
    )

    if not analysis.search_complete:
        witness: OpportunityWitness | None = None
        if comparable:
            best_known = min(comparable, key=_witness_sort_key)
            witness = _witness_from_assignment(best_known, kind="best_known")
        return dataclasses.replace(
            common,
            outcome_class=INCOMPLETE_DOMAIN,
            delta_centi=None,
            best_alt_fit_centi=None if witness is None else witness.worker_fit_centi,
            witness_assignment=None if witness is None else witness.assignment,
            witness_gap_set=() if witness is None else witness.assurance_gap_codes,
            witness_cost=None if witness is None else _witness_cost_by_sig(comparable, witness),
            exact=False,
            witness_kind="best_known" if witness is not None else None,
            witness=witness,
        )

    unknown_blocker = (
        ref_fit is None
        or (scope == "non_increasing" and not ref_cost_ok)
        or excluded_unknown_worker > 0
        or (scope == "non_increasing" and excluded_unknown_cost > 0)
    )
    if unknown_blocker:
        return dataclasses.replace(
            common,
            outcome_class=UNKNOWN_EVIDENCE,
            delta_centi=None,
            best_alt_fit_centi=None,
            witness_assignment=None,
            witness_gap_set=(),
            witness_cost=None,
            exact=False,
            witness_kind=None,
            witness=None,
        )

    if not comparable:
        return dataclasses.replace(
            common,
            outcome_class=NO_COMPARABLE_ALTERNATIVE,
            delta_centi=None,
            best_alt_fit_centi=None,
            witness_assignment=None,
            witness_gap_set=(),
            witness_cost=None,
            exact=False,
            witness_kind=None,
            witness=None,
        )

    assert ref_fit is not None
    best = min(comparable, key=_witness_sort_key)
    assert best.worker_fit_centi is not None
    best_fit = best.worker_fit_centi
    delta = ref_fit - best_fit
    if delta < 0:
        outcome = FIT_IMPROVEMENT_AVAILABLE
    elif delta == 0:
        outcome = ZERO_FIT_LOSS
    else:
        outcome = POSITIVE_FIT_LOSS
    witness = _witness_from_assignment(best, kind="exact")
    return dataclasses.replace(
        common,
        outcome_class=outcome,
        delta_centi=delta,
        best_alt_fit_centi=best_fit,
        witness_assignment=witness.assignment,
        witness_gap_set=witness.assurance_gap_codes,
        witness_cost=_witness_cost(best),
        exact=True,
        witness_kind="exact",
        witness=witness,
    )


def _witness_cost_by_sig(
    comparable: Sequence[TradeoffAssignment], witness: OpportunityWitness
) -> dict[str, Any] | None:
    for assignment in comparable:
        if assignment.primary_signature == witness.primary_signature:
            return _witness_cost(assignment)
    return None


def analyze_opportunity_cost(
    analysis: TradeoffAnalysis, *, reference_profile_id: str = "W"
) -> list[OpportunityRecord]:
    """Analyze all reference-gap/cost-scope records for one scenario analysis."""
    result = analysis.result_for(reference_profile_id)
    reference = (
        result.selected
        if result.selection_status == crew_tradeoff.SELECTED and result.selected is not None
        else None
    )
    if reference is None:
        status = _reference_status(result, analysis.search_complete) or "incomplete"
        return [
            _not_applicable_record(
                analysis,
                result,
                scope,
                reference_status=status,
                target_gap_code=None,
            )
            for scope in COST_SCOPES
        ]
    ref_gaps = _gap_sets(reference)
    if not ref_gaps:
        return [
            _not_applicable_record(
                analysis,
                result,
                scope,
                reference_status="no_target_gap",
                target_gap_code=None,
                reference=reference,
            )
            for scope in COST_SCOPES
        ]
    records: list[OpportunityRecord] = []
    for gap in ASSURANCE_GAP_ORDER:
        if gap not in ref_gaps:
            continue
        for scope in COST_SCOPES:
            records.append(_analyze_one(analysis, result, reference, gap, scope))
    return records


def _find_witness_assignment(
    record: OpportunityRecord, analysis: TradeoffAnalysis
) -> TradeoffAssignment | None:
    if record.witness_assignment is None:
        return None
    raw_sig = record.witness_assignment.get("primary_signature")
    if not isinstance(raw_sig, list):
        return None
    signature = tuple(
        None if item is None else (str(item[0]), str(item[1])) for item in cast(list[Any], raw_sig)
    )
    matches = [a for a in analysis.assignments if a.primary_signature == signature]
    if len(matches) != 1:
        return None
    return matches[0]


def _reference_assignment(
    record: OpportunityRecord, analysis: TradeoffAnalysis
) -> TradeoffAssignment | None:
    result = analysis.result_for(record.reference_profile_id)
    if result.selection_status != crew_tradeoff.SELECTED:
        return None
    return result.selected


def witness_problems(record: OpportunityRecord, analysis: TradeoffAnalysis) -> list[str]:
    problems: list[str] = []
    ref = _reference_assignment(record, analysis)
    if record.outcome_class not in DECISION_OUTCOMES:
        if record.exact:
            problems.append("non-decision class must not claim exact=true")
        if record.delta_centi is not None:
            problems.append("non-decision class must carry delta_centi=null")
        if (
            record.outcome_class == NOT_APPLICABLE
            and record.target_gap_code is not None
            and ref is not None
            and record.target_gap_code in set(ref.assurance_gap_codes)
        ):
            problems.append("NOT_APPLICABLE but reference carries target gap")
        return problems

    if not record.exact:
        problems.append("decision class must have exact=true")
    if not analysis.search_complete:
        problems.append("exact claim on incomplete domain")
    if ref is None:
        problems.append("decision class without reference assignment")
        return problems
    if record.target_gap_code is None or record.target_gap_code not in set(ref.assurance_gap_codes):
        problems.append("target gap not present on reference assignment")
    witness = _find_witness_assignment(record, analysis)
    if witness is None:
        problems.append("witness assignment not found in declared domain")
        return problems
    if witness.outcome not in ("FEASIBLE", "DEGRADED"):
        problems.append("witness is not in C_s (FEASIBLE/DEGRADED)")
    if witness.worker_fit_centi is None or ref.worker_fit_centi is None:
        problems.append("witness/reference worker-fit evidence unknown")
        return problems
    witness_gaps = _gap_sets(witness)
    ref_gaps = _gap_sets(ref)
    if record.target_gap_code in witness_gaps:
        problems.append("witness still carries target gap")
    if witness_gaps - ref_gaps:
        problems.append("witness adds a gap not present on reference")
    if record.cost_scope == "non_increasing":
        if not witness.cost_comparable or not ref.cost_comparable:
            problems.append("non_increasing scope requires comparable cost on both sides")
        elif witness.cost_rank_sum > ref.cost_rank_sum:
            problems.append("witness exceeds reference cost rank sum")
    expected_delta = ref.worker_fit_centi - witness.worker_fit_centi
    if record.delta_centi != expected_delta:
        problems.append("delta_centi does not equal reference - witness worker-fit")
    if expected_delta < 0 and record.outcome_class != FIT_IMPROVEMENT_AVAILABLE:
        problems.append("negative delta must be FIT_IMPROVEMENT_AVAILABLE")
    elif expected_delta == 0 and record.outcome_class != ZERO_FIT_LOSS:
        problems.append("zero delta must be ZERO_FIT_LOSS")
    elif expected_delta > 0 and record.outcome_class != POSITIVE_FIT_LOSS:
        problems.append("positive delta must be POSITIVE_FIT_LOSS")
    if record.best_alt_fit_centi != witness.worker_fit_centi:
        problems.append("best_alt_fit_centi must equal witness worker-fit")

    # Independent brute-force check over the declared domain.
    comparable: list[TradeoffAssignment] = []
    for assignment in analysis.assignments:
        if record.target_gap_code in _gap_sets(assignment):
            continue
        if _gap_sets(assignment) - ref_gaps:
            continue
        if assignment.worker_fit_centi is None:
            continue
        if record.cost_scope == "non_increasing":
            if not assignment.cost_comparable or not ref.cost_comparable:
                continue
            if assignment.cost_rank_sum > ref.cost_rank_sum:
                continue
        comparable.append(assignment)
    if not comparable:
        problems.append("independent enumeration found no comparable assignment")
    else:
        max_fit = max(int(a.worker_fit_centi) for a in comparable if a.worker_fit_centi is not None)
        if witness.worker_fit_centi != max_fit:
            problems.append("a better comparable alternative exists than the witness")
        if record.comparable_candidate_count != len(comparable):
            problems.append("comparable_candidate_count mismatch")
    if record.outcome_class == POSITIVE_FIT_LOSS and (record.delta_centi or 0) <= 0:
        problems.append("POSITIVE_FIT_LOSS requires positive delta")
    return problems


def validate_witness(record: OpportunityRecord, analysis: TradeoffAnalysis) -> bool:
    return not witness_problems(record, analysis)


__all__ = [
    "COST_SCOPES",
    "DECISION_OUTCOMES",
    "FIT_IMPROVEMENT_AVAILABLE",
    "INCOMPLETE_DOMAIN",
    "NOT_APPLICABLE",
    "NO_COMPARABLE_ALTERNATIVE",
    "OPPORTUNITY_OUTCOMES",
    "POSITIVE_FIT_LOSS",
    "STRUCTURALLY_UNREACHABLE_CLASSES",
    "STRUCTURAL_UNREACHABILITY_NOTE",
    "UNKNOWN_EVIDENCE",
    "ZERO_FIT_LOSS",
    "CostScope",
    "OpportunityRecord",
    "OpportunityWitness",
    "analyze_opportunity_cost",
    "validate_witness",
    "witness_problems",
]
