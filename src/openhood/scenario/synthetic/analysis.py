"""PR-3 Layer A + gap-specific opportunity-cost analysis orchestration."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.scenario.synthetic import manifest as manifest_mod
from openhood.scenario.synthetic.metrics import build_metrics, distribution
from openhood.scenario.synthetic.opportunity_cost import (
    COST_SCOPES,
    DECISION_OUTCOMES,
    OPPORTUNITY_OUTCOMES,
    STRUCTURAL_UNREACHABILITY_NOTE,
    STRUCTURALLY_UNREACHABLE_CLASSES,
    OpportunityRecord,
    analyze_opportunity_cost,
    witness_problems,
)
from openhood.scenario.synthetic.runner import SuiteEvaluation

REFERENCE_PROFILE_SEMANTICS = (
    "Reference assignment is the frozen profile W (worker_fit_first) selected assignment: "
    "under known_required evidence it maximizes known worker role-fit, with the legacy "
    "objective tuple and canonical tie-break breaking ties. It is not assumed to be a "
    "global maximum over the whole domain and carries the known/unknown evidence constraint."
)


def opportunity_cost_summary(records: Sequence[OpportunityRecord]) -> dict[str, Any]:
    by_scope_class: dict[str, dict[str, int]] = {}
    for scope in COST_SCOPES:
        counts = Counter(r.outcome_class for r in records if r.cost_scope == scope)
        by_scope_class[scope] = {
            outcome: counts.get(outcome, 0) for outcome in OPPORTUNITY_OUTCOMES
        }
    delta_by_scope_class: dict[str, dict[str, Any]] = {}
    for scope in COST_SCOPES:
        for outcome in DECISION_OUTCOMES:
            values = [
                r.delta_centi
                for r in records
                if r.cost_scope == scope
                and r.outcome_class == outcome
                and r.delta_centi is not None
            ]
            delta_by_scope_class[f"{scope}:{outcome}"] = distribution(values)
    gap_counts: dict[str, dict[str, int]] = {}
    for gap in (*ASSURANCE_GAP_ORDER, None):
        key = gap if gap is not None else "NONE_NO_TARGET_GAP"
        by_scope: dict[str, int] = {}
        for scope in COST_SCOPES:
            by_scope[scope] = sum(
                1 for r in records if r.target_gap_code == gap and r.cost_scope == scope
            )
        if any(by_scope.values()):
            gap_counts[key] = by_scope
    exact_count = sum(1 for r in records if r.exact)
    return {
        "total_records": len(records),
        "by_cost_scope_and_outcome_class": by_scope_class,
        "exact_true": exact_count,
        "exact_false": len(records) - exact_count,
        "unknown_evidence_count": sum(1 for r in records if r.outcome_class == "UNKNOWN_EVIDENCE"),
        "incomplete_domain_count": sum(
            1 for r in records if r.outcome_class == "INCOMPLETE_DOMAIN"
        ),
        "not_applicable_count": sum(1 for r in records if r.outcome_class == "NOT_APPLICABLE"),
        "no_comparable_alternative_count": sum(
            1 for r in records if r.outcome_class == "NO_COMPARABLE_ALTERNATIVE"
        ),
        "delta_distribution_by_scope_and_class": delta_by_scope_class,
        "gap_code_by_scope_counts": gap_counts,
        "same_model_critical_roles_by_scope_outcome": {
            scope: dict(
                sorted(
                    Counter(
                        r.outcome_class
                        for r in records
                        if r.target_gap_code == "same_model_critical_roles"
                        and r.cost_scope == scope
                    ).items()
                )
            )
            for scope in COST_SCOPES
        },
        "witness_examples": [r.as_dict() for r in records if r.outcome_class in DECISION_OUTCOMES][
            :5
        ],
        "note": (
            "This is a gap-specific opportunity-cost measurement inside the frozen declared "
            "domain in worker-fit centi units; it is not the real-world value of an assurance gap."
        ),
        "structural_unreachability_note": STRUCTURAL_UNREACHABILITY_NOTE,
        "structurally_unreachable_classes": list(STRUCTURALLY_UNREACHABLE_CLASSES),
    }


def build_analysis(
    evaluation: SuiteEvaluation,
    *,
    reference_profile_id: str = "W",
) -> dict[str, Any]:
    """Build Layer A metrics and per-scenario opportunity-cost records."""
    records: list[OpportunityRecord] = []
    invalid_witnesses: list[dict[str, Any]] = []
    validated = 0
    for scenario_id in sorted(evaluation.analyses):
        analysis = evaluation.analyses[scenario_id]
        scenario_records = analyze_opportunity_cost(
            analysis, reference_profile_id=reference_profile_id
        )
        records.extend(scenario_records)
        for record in scenario_records:
            problems = witness_problems(record, analysis)
            if problems:
                invalid_witnesses.append(
                    {
                        "scenario_id": record.scenario_id,
                        "target_gap_code": record.target_gap_code,
                        "cost_scope": record.cost_scope,
                        "outcome_class": record.outcome_class,
                        "problems": problems,
                    }
                )
            else:
                validated += 1
    return {
        "suite": manifest_mod.SUITE_VERSION,
        "schema_version": "synthetic-analysis-v1",
        "reference_profile_id": reference_profile_id,
        "reference_profile_semantics": REFERENCE_PROFILE_SEMANTICS,
        "metrics": build_metrics(evaluation),
        "opportunity_cost": {
            "reference_profile_id": reference_profile_id,
            "reference_profile_semantics": REFERENCE_PROFILE_SEMANTICS,
            "records": [record.as_dict() for record in records],
            "summary": opportunity_cost_summary(records),
            "witness_validation": {
                "checked_records": len(records),
                "validated_records": validated,
                "invalid_records": invalid_witnesses,
                "all_valid": not invalid_witnesses,
            },
            "cost_scopes": list(COST_SCOPES),
            "outcomes": list(OPPORTUNITY_OUTCOMES),
            "structurally_unreachable_classes": list(STRUCTURALLY_UNREACHABLE_CLASSES),
            "structural_unreachability_note": STRUCTURAL_UNREACHABILITY_NOTE,
            "validation_helper": "openhood.scenario.synthetic.opportunity_cost.validate_witness",
        },
    }


__all__ = [
    "REFERENCE_PROFILE_SEMANTICS",
    "build_analysis",
    "opportunity_cost_summary",
]
