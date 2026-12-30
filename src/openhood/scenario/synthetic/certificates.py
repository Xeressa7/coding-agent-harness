# ruff: noqa: E501
"""Layer B assignment-level trade-off certificates (no new objective or utility)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from openhood.core import crew_tradeoff
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.core.crew_tradeoff import TradeoffAssignment
from openhood.scenario.synthetic.opportunity_cost import (
    DECISION_OUTCOMES,
    OpportunityRecord,
)
from openhood.scenario.synthetic.runner import SuiteEvaluation, assignment_payload

OPEN_PRODUCT_PREFERENCE = (
    "Whether the assurance-change is worth the worker-fit delta is an open product preference; "
    "this certificate reports evidence, not a recommendation."
)


def _opportunity_event(record: OpportunityRecord | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(record, OpportunityRecord):
        return record.as_dict()
    return dict(record)


def _gap_diff(before: Sequence[str], after: Sequence[str]) -> tuple[list[str], list[str]]:
    before_set = set(before)
    after_set = set(after)
    removed = [code for code in ASSURANCE_GAP_ORDER if code in before_set - after_set]
    added = [code for code in ASSURANCE_GAP_ORDER if code in after_set - before_set]
    return removed, added


def _assignment_view(
    assignment: TradeoffAssignment | None,
) -> dict[str, Any] | None:
    return assignment_payload(assignment)


def _selection_certificate(
    scenario_id: str,
    target_profile_id: str,
    reference_profile_id: str,
    result: crew_tradeoff.TradeoffResult,
    reference_result: crew_tradeoff.TradeoffResult,
    opportunities: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    chosen = result.selected
    rejected = reference_result.selected
    assert chosen is not None and rejected is not None
    removed, added = _gap_diff(rejected.assurance_gap_codes, chosen.assurance_gap_codes)
    worker_delta = (
        chosen.worker_fit_centi - rejected.worker_fit_centi
        if chosen.worker_fit_centi is not None and rejected.worker_fit_centi is not None
        else None
    )
    cost_comparable = bool(chosen.cost_comparable and rejected.cost_comparable)
    cost_delta = chosen.cost_rank_sum - rejected.cost_rank_sum if cost_comparable else None
    related = [
        record
        for record in opportunities
        if record.get("scenario_id") == scenario_id
        and record.get("cost_scope") == "unconstrained"
        and record.get("target_gap_code") in set(removed)
    ]
    exact_records = [record for record in related if record.get("exact") is True]
    lower_loss = None
    if exact_records:
        lower_loss = any(
            record.get("outcome_class")
            in ("ZERO_FIT_LOSS", "FIT_IMPROVEMENT_AVAILABLE", "POSITIVE_FIT_LOSS")
            for record in exact_records
        )
    guardrail_reason = None
    if result.selection_status == crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT:
        guardrail_reason = {
            "kind": result.profile.guardrail.kind,
            "parameter_centi": result.profile.guardrail.parameter_centi,
            "pass": result.guardrail_pass_count,
            "fail": result.guardrail_fail_count,
            "unknown": result.guardrail_unknown_count,
            "semantics": (
                "Only guardrail PASS assignments are admissible; UNKNOWN and FAIL are not passed."
            ),
        }
    elif result.selection_status == crew_tradeoff.INSUFFICIENT_EVIDENCE:
        guardrail_reason = {
            "kind": "evidence",
            "parameter_centi": None,
            "pass": result.guardrail_pass_count,
            "fail": result.guardrail_fail_count,
            "unknown": result.guardrail_unknown_count,
            "semantics": "known_required evidence left no known-worker-fit admissible assignment.",
        }
    return {
        "certificate_type": "selection_difference",
        "scenario_id": scenario_id,
        "target_profile_id": target_profile_id,
        "reference_profile_id": reference_profile_id,
        "reference_type": f"profile:{reference_profile_id}",
        "reference_id": reference_profile_id,
        "suite": "synthetic-suite-v1",
        "chosen_assignment": _assignment_view(chosen),
        "rejected_assignment": _assignment_view(rejected),
        "chosen_assignment_signature": [
            None if item is None else list(item) for item in chosen.primary_signature
        ],
        "rejected_assignment_signature": [
            None if item is None else list(item) for item in rejected.primary_signature
        ],
        "worker_fit_delta_centi": worker_delta,
        "main_fit_delta_centi": (
            chosen.main_fit_centi - rejected.main_fit_centi
            if chosen.main_fit_centi is not None and rejected.main_fit_centi is not None
            else None
        ),
        "cost_comparable": cost_comparable,
        "cost_delta_known": cost_comparable,
        "cost_delta_rank_sum": cost_delta,
        "chosen_cost_band": chosen.worker_cost_band,
        "rejected_cost_band": rejected.worker_cost_band,
        "before_gap_set": list(rejected.assurance_gap_codes),
        "after_gap_set": list(chosen.assurance_gap_codes),
        "gaps_removed": removed,
        "gaps_added": added,
        "lower_loss_comparable_alternative_exists": lower_loss,
        "minimum_loss_exact": bool(exact_records) if exact_records else None,
        "guardrail_blocked": guardrail_reason is not None,
        "guardrail_blocking_reason": guardrail_reason,
        "open_product_preference": OPEN_PRODUCT_PREFERENCE,
        "exactness": (
            "assignment outputs from complete declared-domain enumeration; no new objective"
        ),
        "utility_or_ranking": None,
    }


def _opportunity_certificate(record: Mapping[str, Any]) -> dict[str, Any]:
    reference_assignment = record.get("reference_assignment")
    witness_assignment = record.get("witness_assignment")
    reference_gaps = list(record.get("reference_gap_set") or [])
    witness_gaps = list(record.get("witness_gap_set") or [])
    removed, added = _gap_diff(reference_gaps, witness_gaps)
    ref_cost = record.get("reference_cost_comparable")
    raw_witness_cost = record.get("witness_cost")
    witness_cost: Mapping[str, Any] = (
        cast(Mapping[str, Any], raw_witness_cost) if isinstance(raw_witness_cost, Mapping) else {}
    )
    cost_comparable = bool(ref_cost is True and witness_cost.get("cost_comparable") is True)
    cost_delta = None
    ref_cost_rank = record.get("reference_cost_rank_sum")
    witness_cost_rank = witness_cost.get("cost_rank_sum")
    if cost_comparable and ref_cost_rank is not None and witness_cost_rank is not None:
        cost_delta = int(witness_cost_rank) - int(ref_cost_rank)
    return {
        "certificate_type": "gap_opportunity_cost",
        "scenario_id": record.get("scenario_id"),
        "target_profile_id": record.get("reference_profile_id"),
        "reference_profile_id": record.get("reference_profile_id"),
        "reference_type": f"profile:{record.get('reference_profile_id')}",
        "reference_id": record.get("reference_profile_id"),
        "target_gap_code": record.get("target_gap_code"),
        "cost_scope": record.get("cost_scope"),
        "outcome_class": record.get("outcome_class"),
        "suite": "synthetic-suite-v1",
        "chosen_assignment": witness_assignment,
        "rejected_assignment": reference_assignment,
        "chosen_assignment_signature": None,
        "rejected_assignment_signature": None,
        "worker_fit_delta_centi": record.get("delta_centi"),
        "main_fit_delta_centi": None,
        "cost_comparable": cost_comparable,
        "cost_delta_known": cost_comparable,
        "cost_delta_rank_sum": cost_delta,
        "chosen_cost_band": witness_cost.get("worker_cost_band"),
        "rejected_cost_band": None,
        "before_gap_set": reference_gaps,
        "after_gap_set": witness_gaps,
        "gaps_removed": removed,
        "gaps_added": added,
        "lower_loss_comparable_alternative_exists": False if record.get("exact") else None,
        "minimum_loss_exact": bool(record.get("exact")),
        "guardrail_blocked": False,
        "guardrail_blocking_reason": None,
        "open_product_preference": OPEN_PRODUCT_PREFERENCE,
        "exactness": "exact_witness" if record.get("exact") else "not_exact",
        "witness_kind": record.get("witness_kind"),
        "utility_or_ranking": None,
    }


def _guardrail_certificate(
    scenario_id: str,
    result: crew_tradeoff.TradeoffResult,
) -> dict[str, Any]:
    reason = {
        "selection_status": result.selection_status,
        "kind": result.profile.guardrail.kind,
        "parameter_centi": result.profile.guardrail.parameter_centi,
        "guardrail_version": result.profile.guardrail.version,
        "pass": result.guardrail_pass_count,
        "fail": result.guardrail_fail_count,
        "unknown": result.guardrail_unknown_count,
        "semantics": (
            "Only guardrail PASS assignments are admissible; UNKNOWN is not PASS and FAIL is not "
            "admissible. Blocking is reported separately from outcome and is not selection success."
        ),
    }
    return {
        "certificate_type": "guardrail_blocking",
        "scenario_id": scenario_id,
        "target_profile_id": result.profile.profile_id,
        "reference_profile_id": "L",
        "reference_type": "profile:L",
        "reference_id": "L",
        "suite": "synthetic-suite-v1",
        "chosen_assignment": None,
        "rejected_assignment": None,
        "chosen_assignment_signature": None,
        "rejected_assignment_signature": None,
        "worker_fit_delta_centi": None,
        "main_fit_delta_centi": None,
        "cost_comparable": None,
        "cost_delta_known": None,
        "cost_delta_rank_sum": None,
        "chosen_cost_band": None,
        "rejected_cost_band": None,
        "before_gap_set": None,
        "after_gap_set": None,
        "gaps_removed": [],
        "gaps_added": [],
        "lower_loss_comparable_alternative_exists": None,
        "minimum_loss_exact": False,
        "guardrail_blocked": True,
        "guardrail_blocking_reason": reason,
        "open_product_preference": (
            "Whether to block or offer a fallback under this guardrail is an open product preference."
        ),
        "exactness": "selection blocked; no selected assignment to compare",
        "utility_or_ranking": None,
    }


def build_tradeoff_certificates(
    evaluation: SuiteEvaluation,
    opportunities: Sequence[OpportunityRecord | Mapping[str, Any]],
    references: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Derive assignment-level explanation records from frozen results and opportunities."""
    ref_cfg = dict(references or {})
    reference_profile = ref_cfg.get("reference_profile_id", "L")
    opportunity_ref = ref_cfg.get("opportunity_reference_profile_id", "W")
    opp_dicts = [_opportunity_event(record) for record in opportunities]
    certificates: list[dict[str, Any]] = []

    for scenario_id in sorted(evaluation.analyses):
        analysis = evaluation.analyses[scenario_id]
        reference_result = analysis.result_for(reference_profile)
        for result in analysis.results:
            profile = result.profile
            if profile.alias_of is not None:
                continue
            if profile.profile_id == reference_profile:
                continue
            if (
                result.selected is not None
                and reference_result.selected is not None
                and result.selected.primary_signature != reference_result.selected.primary_signature
            ):
                certificates.append(
                    _selection_certificate(
                        scenario_id,
                        profile.profile_id,
                        reference_profile,
                        result,
                        reference_result,
                        opp_dicts,
                    )
                )
            if result.selection_status in (
                crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT,
                crew_tradeoff.INSUFFICIENT_EVIDENCE,
            ):
                certificates.append(_guardrail_certificate(scenario_id, result))

    for record in opp_dicts:
        if (
            record.get("reference_profile_id") == opportunity_ref
            and record.get("outcome_class") in DECISION_OUTCOMES
            and record.get("exact") is True
        ):
            certificates.append(_opportunity_certificate(record))
    return certificates


__all__ = [
    "OPEN_PRODUCT_PREFERENCE",
    "build_tradeoff_certificates",
]
