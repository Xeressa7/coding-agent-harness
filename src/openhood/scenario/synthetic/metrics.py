# ruff: noqa: E501
"""Layer A per-profile metrics and explicit comparison records (PR-3 protocol section 9.1)."""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from openhood.core import crew_tradeoff
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.core.crew_proposal import Pick
from openhood.scenario.synthetic import manifest as manifest_mod
from openhood.scenario.synthetic.gap_registry import validate_no_unregistered_gap
from openhood.scenario.synthetic.runner import SuiteEvaluation, optimality_status

SUITE = manifest_mod.SUITE_VERSION
SCENARIO_SET = "all-32-frozen-synthetic-scenarios"
PROFILE_IDS = tuple(profile.profile_id for profile in crew_tradeoff.UNIQUE_PROFILES)


def distribution(values: Sequence[int]) -> dict[str, Any]:
    ordered = list(values)
    if not ordered:
        return {"raw": [], "count": 0, "min": None, "median": None, "max": None}
    return {
        "raw": ordered,
        "count": len(ordered),
        "min": min(ordered),
        "median": statistics.median(ordered),
        "max": max(ordered),
    }


def comparison_record(
    *,
    target: str,
    reference_type: str | None,
    reference_id: str | None,
    scenario_set: str,
    eligible_denominator: int,
    denominator_definition: str,
    exclusions: Sequence[Mapping[str, Any]],
    direction: str,
    unit: str,
    target_value: Any,
    reference_value: Any,
    delta: Any,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "target": target,
        "reference": reference_id,
        "reference_type": reference_type,
        "reference_id": reference_id,
        "suite": SUITE,
        "scenario_set": scenario_set,
        "eligible_denominator": {
            "definition": denominator_definition,
            "count": eligible_denominator,
        },
        "eligible_denominator_count": eligible_denominator,
        "exclusions": [dict(item) for item in exclusions],
        "direction": direction,
        "unit": unit,
        "target_value": target_value,
        "reference_value": reference_value,
        "delta": delta,
    }
    if extra:
        record.update(extra)
    return record


def _exclusion(exclusions: Counter[str]) -> list[dict[str, Any]]:
    return [
        {"reason": reason, "count": count} for reason, count in sorted(exclusions.items()) if count
    ]


def _scenario_results(
    evaluation: SuiteEvaluation, profile_id: str
) -> list[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]]:
    rows: list[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]] = []
    for scenario_id in sorted(evaluation.analyses):
        analysis = evaluation.analyses[scenario_id]
        rows.append((scenario_id, analysis, analysis.result_for(profile_id)))
    return rows


def _target_outcome_label(result: crew_tradeoff.TradeoffResult) -> str:
    if result.selection_status == crew_tradeoff.SELECTED and result.selected_outcome is not None:
        return result.selected_outcome
    return str(result.selection_status or "UNRESOLVED_INCOMPLETE")


def _instantiate_gap_diff(
    reference_gaps: Sequence[str], target_gaps: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    ref = set(reference_gaps)
    target = set(target_gaps)
    removed = tuple(code for code in ASSURANCE_GAP_ORDER if code in ref - target)
    introduced = tuple(code for code in ASSURANCE_GAP_ORDER if code in target - ref)
    return removed, introduced


def _profile_outcome_metrics(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
) -> dict[str, Any]:
    selection_statuses = Counter(
        (result.selection_status or "RESOLVED_BUT_UNSELECTED") for _, _, result in rows
    )
    selected_outcomes = Counter(
        result.selected_outcome
        for _, _, result in rows
        if result.selection_status == crew_tradeoff.SELECTED and result.selected_outcome is not None
    )
    outcome_counts = {
        "FEASIBLE": selected_outcomes.get("FEASIBLE", 0),
        "DEGRADED": selected_outcomes.get("DEGRADED", 0),
        "INFEASIBLE": 0,
        "INVALID": 0,
        "BASE_INFEASIBLE": selection_statuses.get(crew_tradeoff.BASE_INFEASIBLE, 0),
        "INSUFFICIENT_EVIDENCE": selection_statuses.get(crew_tradeoff.INSUFFICIENT_EVIDENCE, 0),
        "NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT": selection_statuses.get(
            crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT, 0
        ),
        "unresolved_incomplete": sum(
            1
            for _, analysis, result in rows
            if not analysis.search_complete and result.selection_status is None
        ),
    }
    blocked_total = (
        outcome_counts["BASE_INFEASIBLE"]
        + outcome_counts["INSUFFICIENT_EVIDENCE"]
        + outcome_counts["NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"]
        + outcome_counts["unresolved_incomplete"]
    )
    return {
        "outcome_counts": {
            "counts": outcome_counts,
            "suite": SUITE,
            "target": "profile outcome distribution",
            "reference_type": None,
            "reference_id": None,
            "scenario_set": SCENARIO_SET,
            "eligible_denominator": {
                "definition": "all frozen synthetic scenarios",
                "count": len(rows),
            },
            "eligible_denominator_count": len(rows),
            "exclusions": [],
            "direction": "neutral",
            "unit": "scenario",
        },
        "selection_blocked": {
            "total": blocked_total,
            "reasons": {
                "base_infeasible": outcome_counts["BASE_INFEASIBLE"],
                "insufficient_evidence": outcome_counts["INSUFFICIENT_EVIDENCE"],
                "guardrail_blocked": outcome_counts["NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"],
                "unresolved_incomplete": outcome_counts["unresolved_incomplete"],
            },
            "suite": SUITE,
            "target": "selection blocked",
            "reference_type": None,
            "reference_id": None,
            "scenario_set": SCENARIO_SET,
            "eligible_denominator": {
                "definition": "all frozen synthetic scenarios",
                "count": len(rows),
            },
            "eligible_denominator_count": len(rows),
            "exclusions": [],
            "direction": "neutral",
            "unit": "scenario",
        },
    }


def _transitions_vs_profile(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    reference_profile_id: str,
    *,
    reference_type: str,
    target_profile_id: str,
) -> dict[str, Any]:
    transitions: Counter[str] = Counter()
    transition_scenarios: dict[str, list[str]] = {}
    reference_feasible = 0
    target_feasible = 0
    reference_degraded = 0
    target_degraded = 0
    for scenario_id, analysis, result in rows:
        if reference_type == "legacy_reference":
            legacy = analysis.legacy_reference
            ref_label = legacy.outcome if legacy is not None else "MISSING_LEGACY_REFERENCE"
        else:
            ref_result = analysis.result_for(reference_profile_id)
            ref_label = _target_outcome_label(ref_result)
        if ref_label == "FEASIBLE":
            reference_feasible += 1
        elif ref_label == "DEGRADED":
            reference_degraded += 1
        target_label = _target_outcome_label(result)
        if target_label == "FEASIBLE":
            target_feasible += 1
        elif target_label == "DEGRADED":
            target_degraded += 1
        key = f"{ref_label}->{target_label}"
        transitions[key] += 1
        transition_scenarios.setdefault(key, []).append(scenario_id)
    return comparison_record(
        target=target_profile_id,
        reference_type=reference_type,
        reference_id=reference_profile_id,
        scenario_set=SCENARIO_SET,
        eligible_denominator=len(rows),
        denominator_definition="all frozen synthetic scenarios; blocked targets are reported separately",
        exclusions=[],
        direction="higher_better",
        unit="scenario",
        target_value={"FEASIBLE": target_feasible, "DEGRADED": target_degraded},
        reference_value={"FEASIBLE": reference_feasible, "DEGRADED": reference_degraded},
        delta={
            "FEASIBLE": target_feasible - reference_feasible,
            "DEGRADED": target_degraded - reference_degraded,
        },
        extra={
            "transitions": dict(sorted(transitions.items())),
            "transition_scenarios": {
                key: sorted(value) for key, value in sorted(transition_scenarios.items())
            },
        },
    )


def _worker_fit_regret(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
) -> dict[str, Any]:
    exclusions: Counter[str] = Counter()
    regrets: list[int] = []
    positive = 0
    zero = 0
    exact_count = 0
    best_known_only = 0
    raw_rows: list[dict[str, Any]] = []
    for scenario_id, analysis, result in rows:
        selected = result.selected
        boundary = analysis.boundary
        best = boundary.best_known_admissible_worker_fit_centi
        if selected is None:
            exclusions["selection_blocked"] += 1
            continue
        if selected.worker_fit_centi is None:
            exclusions["unknown_worker_fit"] += 1
            continue
        if best is None:
            exclusions["best_known_boundary_null"] += 1
            continue
        regret = best - selected.worker_fit_centi
        is_exact = bool(analysis.search_complete)
        if is_exact:
            exact_count += 1
        else:
            best_known_only += 1
        regrets.append(regret)
        if regret > 0:
            positive += 1
        elif regret == 0:
            zero += 1
        raw_rows.append(
            {
                "scenario_id": scenario_id,
                "worker_fit_centi": selected.worker_fit_centi,
                "best_known_admissible_worker_fit_centi": best,
                "regret_centi": regret,
                "exact": is_exact,
            }
        )
    distribution_data = distribution(regrets)
    return comparison_record(
        target=profile_id,
        reference_type="best_known_admissible_boundary",
        reference_id="best_known_admissible_worker_fit_centi",
        scenario_set=SCENARIO_SET,
        eligible_denominator=len(regrets),
        denominator_definition=(
            "selected scenario with known selected worker-fit and known best-known admissible "
            "worker-fit boundary"
        ),
        exclusions=_exclusion(exclusions),
        direction="lower_better",
        unit="centi",
        target_value=distribution_data,
        reference_value=None,
        delta=None,
        extra={
            "positive_regret_count": positive,
            "zero_regret_count": zero,
            "positive_regret_denominator": len(regrets),
            "zero_regret_denominator": len(regrets),
            "exact_count": exact_count,
            "best_known_only_count": best_known_only,
            "regret_distribution": distribution_data,
            "rows": raw_rows,
        },
    )


def _gap_change_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
    *,
    reference_type: str,
    reference_profile_id: str,
) -> dict[str, Any]:
    removed_counts: Counter[str] = Counter()
    introduced_counts: Counter[str] = Counter()
    substitutions: list[dict[str, Any]] = []
    substitution_counts: Counter[str] = Counter()
    exclusions: Counter[str] = Counter()
    eligible = 0
    for scenario_id, analysis, result in rows:
        selected = result.selected
        if selected is None:
            exclusions["selection_blocked"] += 1
            continue
        if reference_type == "legacy_reference":
            legacy = analysis.legacy_reference
            if legacy is None or not legacy.outcome or legacy.outcome == "INVALID":
                exclusions["legacy_reference_missing_or_invalid"] += 1
                continue
            ref_gaps = legacy.assurance_gap_codes
        else:
            ref_result = analysis.result_for(reference_profile_id)
            if ref_result.selected is None:
                exclusions["reference_selection_blocked"] += 1
                continue
            ref_gaps = ref_result.selected.assurance_gap_codes
        target_gaps = selected.assurance_gap_codes
        removed, introduced = _instantiate_gap_diff(ref_gaps, target_gaps)
        eligible += 1
        for code in removed:
            removed_counts[code] += 1
        for code in introduced:
            introduced_counts[code] += 1
        if removed and introduced:
            key = f"removed={list(removed)};added={list(introduced)}"
            substitution_counts[key] += 1
            substitutions.append(
                {
                    "scenario_id": scenario_id,
                    "removed": list(removed),
                    "added": list(introduced),
                }
            )
    return comparison_record(
        target=profile_id,
        reference_type=reference_type,
        reference_id=reference_profile_id,
        scenario_set=SCENARIO_SET,
        eligible_denominator=eligible,
        denominator_definition="scenario where both target and reference selections carry gap sets",
        exclusions=_exclusion(exclusions),
        direction="neutral",
        unit="gap_code_count",
        target_value={
            "removed_total": sum(removed_counts.values()),
            "introduced_total": sum(introduced_counts.values()),
        },
        reference_value=None,
        delta=None,
        extra={
            "gap_removed": {code: removed_counts.get(code, 0) for code in ASSURANCE_GAP_ORDER},
            "gap_introduced": {
                code: introduced_counts.get(code, 0) for code in ASSURANCE_GAP_ORDER
            },
            "gap_substitution": {
                "pairs": substitutions,
                "counts": dict(sorted(substitution_counts.items())),
            },
            "canonical_order": list(ASSURANCE_GAP_ORDER),
        },
    )


def _cost_delta_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
    *,
    reference_type: str,
    reference_profile_id: str,
) -> dict[str, Any]:
    exclusions: Counter[str] = Counter()
    deltas: list[int] = []
    raw: list[dict[str, Any]] = []
    target_unknown_cost = 0
    target_incomparable_cost = 0
    reference_unknown_cost = 0
    for scenario_id, analysis, result in rows:
        selected = result.selected
        if selected is None:
            exclusions["selection_blocked"] += 1
            continue
        if selected.unknown_cost_roles > 0:
            target_unknown_cost += 1
        if not selected.cost_comparable:
            target_incomparable_cost += 1
        if reference_type == "legacy_reference":
            legacy = analysis.legacy_reference
            if legacy is None or legacy.cost_rank_sum is None or legacy.cost_comparable is None:
                exclusions["reference_cost_missing"] += 1
                continue
            ref_comparable = legacy.cost_comparable
            ref_rank = legacy.cost_rank_sum
        else:
            ref_result = analysis.result_for(reference_profile_id)
            if ref_result.selected is None:
                exclusions["reference_selection_blocked"] += 1
                continue
            ref_comparable = ref_result.selected.cost_comparable
            ref_rank = ref_result.selected.cost_rank_sum
            if ref_result.selected.unknown_cost_roles > 0:
                reference_unknown_cost += 1
        if not selected.cost_comparable:
            exclusions["target_cost_incomparable_or_unknown"] += 1
            continue
        if not ref_comparable:
            exclusions["reference_cost_incomparable_or_unknown"] += 1
            continue
        delta = selected.cost_rank_sum - ref_rank
        deltas.append(delta)
        raw.append(
            {
                "scenario_id": scenario_id,
                "target_cost_rank_sum": selected.cost_rank_sum,
                "reference_cost_rank_sum": ref_rank,
                "delta": delta,
            }
        )
    dist = distribution(deltas)
    return comparison_record(
        target=profile_id,
        reference_type=reference_type,
        reference_id=reference_profile_id,
        scenario_set=SCENARIO_SET,
        eligible_denominator=len(deltas),
        denominator_definition="scenario where selected target and reference assignments both have comparable cost",
        exclusions=_exclusion(exclusions),
        direction="lower_better",
        unit="cost_rank_sum",
        target_value=dist,
        reference_value=None,
        delta=dist,
        extra={
            "target_unknown_cost_selected_count": target_unknown_cost,
            "target_incomparable_cost_selected_count": target_incomparable_cost,
            "reference_unknown_cost_selected_count": reference_unknown_cost,
            "cost_unknown_count": target_unknown_cost,
            "incomparable_cost_count": target_incomparable_cost,
            "rows": raw,
        },
    )


def _guardrail_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
    guardrail: crew_tradeoff.WorkerGuardrailConfig,
) -> dict[str, Any]:
    if not guardrail.enabled:
        return {
            "target": profile_id,
            "guardrail_applicable": False,
            "guardrail": guardrail.as_dict(),
            "suite": SUITE,
            "reference_type": "guardrail_constraint",
            "reference_id": profile_id,
            "scenario_set": SCENARIO_SET,
            "eligible_denominator": {"definition": "guardrail assignment scope", "count": 0},
            "eligible_denominator_count": 0,
            "exclusions": [],
            "direction": "neutral",
            "unit": "assignment",
            "PASS": None,
            "FAIL": None,
            "UNKNOWN": None,
            "total_assignments": 0,
        }
    passed = failed = unknown = total = 0
    for _, _, result in rows:
        passed += result.guardrail_pass_count or 0
        failed += result.guardrail_fail_count or 0
        unknown += result.guardrail_unknown_count or 0
    # Assignment scope is the whole C_s, not only guardrail-admissible selections.
    total = sum(analysis.base_admissible_assignment_count for _, analysis, _ in rows)
    return {
        "target": profile_id,
        "guardrail_applicable": True,
        "guardrail": guardrail.as_dict(),
        "suite": SUITE,
        "reference_type": "guardrail_constraint",
        "reference_id": profile_id,
        "scenario_set": SCENARIO_SET,
        "eligible_denominator": {
            "definition": "all C_s assignments across scenarios",
            "count": total,
        },
        "eligible_denominator_count": total,
        "exclusions": [],
        "direction": "neutral",
        "unit": "assignment",
        "PASS": passed,
        "FAIL": failed,
        "UNKNOWN": unknown,
        "total_assignments": total,
        "selected_guardrail_pass_count": sum(
            1
            for _, analysis, result in rows
            if result.selection_status == crew_tradeoff.SELECTED
            and result.selected is not None
            and result.profile.guardrail.evaluate(
                result.selected.worker_fit_centi,
                analysis.boundary.best_known_admissible_worker_fit_centi,
            )
            == crew_tradeoff.GUARDRAIL_PASS
        ),
    }


def _selection_difference_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
    *,
    reference_type: str,
    reference_profile_id: str,
) -> dict[str, Any]:
    exclusions: Counter[str] = Counter()
    eligible = 0
    differing: list[str] = []
    target_changed: Counter[str] = Counter()
    fallback_changed: Counter[str] = Counter()
    for scenario_id, analysis, result in rows:
        selected = result.selected
        if selected is None:
            exclusions["target_not_selected"] += 1
            continue
        if reference_type == "legacy_reference":
            legacy = analysis.legacy_reference
            if legacy is None:
                exclusions["legacy_reference_missing"] += 1
                continue
            eligible += 1
            fields: list[str] = []
            if selected.worker_id != legacy.worker_id:
                fields.append("worker")
            if selected.main_id != legacy.main_id:
                fields.append("main")
            if fields:
                differing.append(scenario_id)
                for field in fields:
                    target_changed[field] += 1
            continue
        ref_result = analysis.result_for(reference_profile_id)
        ref_selected = ref_result.selected
        if ref_selected is None:
            exclusions["reference_not_selected"] += 1
            continue
        eligible += 1
        if selected.primary_signature == ref_selected.primary_signature:
            continue
        differing.append(scenario_id)
        for role in ("main", "worker", "designer", "researcher", "reviewer"):
            left = selected.picks.get(role)
            right = ref_selected.picks.get(role)
            if _pick_target_equal(left, right):
                continue
            target_changed[role] += 1
            if _pick_fallback_equal(left, right) is False:
                fallback_changed[role] += 1
    return comparison_record(
        target=profile_id,
        reference_type=reference_type,
        reference_id=reference_profile_id,
        scenario_set=SCENARIO_SET,
        eligible_denominator=eligible,
        denominator_definition="scenario where both target and reference assignments are selected",
        exclusions=_exclusion(exclusions),
        direction="neutral",
        unit="scenario",
        target_value=len(differing),
        reference_value=0,
        delta=None,
        extra={
            "differing_scenarios": sorted(differing),
            "differing_scenario_count": len(differing),
            "target_changed_counts": dict(sorted(target_changed.items())),
            "fallback_changed_counts": dict(sorted(fallback_changed.items())),
            "note": (
                "Selected assignment difference is a descriptive change count, not a success metric."
            ),
        },
    )


def _pick_target_equal(left: Pick | None, right: Pick | None) -> bool:
    if left is None or right is None:
        return left is right
    return (
        left.target.provider == right.target.provider
        and left.target.model == right.target.model
        and left.target.effort == right.target.effort
    )


def _pick_fallback_equal(left: Pick | None, right: Pick | None) -> bool:
    left_fallback = None if left is None else left.fallback
    right_fallback = None if right is None else right.fallback
    if left_fallback is None or right_fallback is None:
        return left_fallback is right_fallback
    return (
        left_fallback.provider == right_fallback.provider
        and left_fallback.model == right_fallback.model
        and left_fallback.effort == right_fallback.effort
    )


def _enumeration_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
) -> dict[str, Any]:
    status_counts: Counter[str] = Counter()
    by_status: dict[str, list[str]] = {}
    complete = 0
    optimality_proven = 0
    for scenario_id, analysis, result in rows:
        status = optimality_status(analysis)
        status_counts[status] += 1
        by_status.setdefault(status, []).append(scenario_id)
        if result.search_complete:
            complete += 1
        if result.optimality_proven:
            optimality_proven += 1
    return comparison_record(
        target=profile_id,
        reference_type="derived_optimality_status",
        reference_id="optimality_status",
        scenario_set=SCENARIO_SET,
        eligible_denominator=len(rows),
        denominator_definition="all frozen synthetic scenarios",
        exclusions=[],
        direction="neutral",
        unit="scenario",
        target_value=dict(status_counts),
        reference_value=None,
        delta=None,
        extra={
            "optimality_status_counts": {
                "PROVEN": status_counts.get("PROVEN", 0),
                "NOT_APPLICABLE": status_counts.get("NOT_APPLICABLE", 0),
                "NOT_PROVEN": status_counts.get("NOT_PROVEN", 0),
            },
            "scenarios_by_status": {key: sorted(value) for key, value in sorted(by_status.items())},
            "search_complete_count": complete,
            "optimality_proven_count": optimality_proven,
            "note": (
                "optimality_proven is the existing frozen field; optimality_status derives "
                "NOT_APPLICABLE for complete base-infeasible domains and NOT_PROVEN for incomplete search."
            ),
        },
    )


def _worker_fit_distribution_metric(
    rows: Sequence[tuple[str, crew_tradeoff.TradeoffAnalysis, crew_tradeoff.TradeoffResult]],
    profile_id: str,
) -> dict[str, Any]:
    exclusions: Counter[str] = Counter()
    fits: list[int] = []
    positive_loss = 0
    unknown_selected = 0
    for _, analysis, result in rows:
        selected = result.selected
        if selected is None:
            exclusions["selection_blocked"] += 1
            continue
        if selected.worker_fit_centi is None:
            unknown_selected += 1
            exclusions["unknown_worker_fit"] += 1
            continue
        fits.append(selected.worker_fit_centi)
        best = analysis.boundary.best_known_admissible_worker_fit_centi
        if best is not None and best - selected.worker_fit_centi > 0:
            positive_loss += 1
    dist = distribution(fits)
    return comparison_record(
        target=profile_id,
        reference_type="observed_selected_distribution",
        reference_id="selected_assignments",
        scenario_set=SCENARIO_SET,
        eligible_denominator=len(fits),
        denominator_definition="selected scenario with known selected worker-fit (centi)",
        exclusions=_exclusion(exclusions),
        direction="higher_better",
        unit="centi",
        target_value=dist,
        reference_value=None,
        delta=None,
        extra={
            "distribution": dist,
            "positive_loss_count": positive_loss,
            "unknown_selected_count": unknown_selected,
            "note": (
                "Raw small synthetic distribution; no statistical significance or population "
                "estimate is claimed. Worst/median and raw values are reported together."
            ),
        },
    )


def profile_metrics(evaluation: SuiteEvaluation, profile_id: str) -> dict[str, Any]:
    profile = crew_tradeoff.UNIQUE_PROFILE_BY_ID[profile_id]
    rows = _scenario_results(evaluation, profile_id)
    outcome = _profile_outcome_metrics(rows)
    unknown_selection = sum(
        1
        for _, _, result in rows
        if result.selected is not None and result.selected.worker_fit_centi is None
    )
    unknown_scenarios = sorted(
        scenario_id
        for scenario_id in evaluation.analyses
        if evaluation.analyses[scenario_id].unknown_worker_fit_assignment_count > 0
    )
    total_assignments = sum(
        analysis.base_admissible_assignment_count for analysis in evaluation.analyses.values()
    )
    total_unknown_assignments = sum(
        analysis.unknown_worker_fit_assignment_count for analysis in evaluation.analyses.values()
    )
    metrics = {
        "profile_id": profile_id,
        "label": profile.label,
        "profile_digest": crew_tradeoff.profile_digest(profile),
        "evidence_mode": profile.evidence_mode,
        "guardrail": profile.guardrail.as_dict(),
        "objective_version": profile.objective_version,
        **outcome,
        "transitions_vs_legacy_reference": _transitions_vs_profile(
            rows,
            "legacy_reference",
            reference_type="legacy_reference",
            target_profile_id=profile_id,
        ),
        "transitions_vs_profile_L": _transitions_vs_profile(
            rows,
            "L",
            reference_type="profile:L",
            target_profile_id=profile_id,
        ),
        "worker_fit_regret": _worker_fit_regret(rows, profile_id),
        "gap_change_vs_legacy_reference": _gap_change_metric(
            rows,
            profile_id,
            reference_type="legacy_reference",
            reference_profile_id="legacy_reference",
        ),
        "gap_change_vs_profile_L": _gap_change_metric(
            rows,
            profile_id,
            reference_type="profile:L",
            reference_profile_id="L",
        ),
        "cost_delta_vs_legacy_reference": _cost_delta_metric(
            rows,
            profile_id,
            reference_type="legacy_reference",
            reference_profile_id="legacy_reference",
        ),
        "cost_delta_vs_profile_L": _cost_delta_metric(
            rows,
            profile_id,
            reference_type="profile:L",
            reference_profile_id="L",
        ),
        "guardrail_decisions": _guardrail_metric(rows, profile_id, profile.guardrail),
        "enumeration_optimality": _enumeration_metric(rows, profile_id),
        "selected_assignment_difference_vs_profile_L": _selection_difference_metric(
            rows,
            profile_id,
            reference_type="profile:L",
            reference_profile_id="L",
        ),
        "selected_assignment_difference_vs_legacy_reference": _selection_difference_metric(
            rows,
            profile_id,
            reference_type="legacy_reference",
            reference_profile_id="legacy_reference",
        ),
        "worker_fit_distribution": _worker_fit_distribution_metric(rows, profile_id),
        "worker_fit_unknown": {
            "selected_with_unknown_worker_fit": unknown_selection,
            "scenarios_with_unknown_worker_fit": unknown_scenarios,
            "scenario_count_with_unknown_worker_fit": len(unknown_scenarios),
            "total_unknown_worker_fit_assignments": total_unknown_assignments,
            "total_base_admissible_assignments": total_assignments,
            "suite": SUITE,
            "target": profile_id,
            "reference_type": "worker_fit_evidence",
            "reference_id": "unknown_worker_fit",
            "scenario_set": SCENARIO_SET,
            "eligible_denominator": {
                "definition": "all C_s assignments across scenarios",
                "count": total_assignments,
            },
            "eligible_denominator_count": total_assignments,
            "exclusions": [],
            "direction": "neutral",
            "unit": "assignment_count",
        },
    }
    return metrics


def _strict_unknown_pass_violations(
    evaluation: SuiteEvaluation,
) -> tuple[int, list[dict[str, Any]]]:
    violations: list[dict[str, Any]] = []
    for scenario_id, analysis in sorted(evaluation.analyses.items()):
        for result in analysis.results:
            if not result.profile.guardrail.enabled:
                continue
            if result.selection_status != crew_tradeoff.SELECTED or result.selected is None:
                continue
            decision = result.profile.guardrail.evaluate(
                result.selected.worker_fit_centi,
                analysis.boundary.best_known_admissible_worker_fit_centi,
            )
            if decision != crew_tradeoff.GUARDRAIL_PASS:
                violations.append(
                    {
                        "scenario_id": scenario_id,
                        "profile_id": result.profile.profile_id,
                        "decision": decision,
                    }
                )
    return len(violations), violations


def _unregistered_gap_violations(evaluation: SuiteEvaluation) -> list[str]:
    codes: set[str] = set()
    for analysis in evaluation.analyses.values():
        if analysis.legacy_reference is not None:
            codes.update(analysis.legacy_reference.assurance_gap_codes)
        for assignment in analysis.assignments:
            codes.update(assignment.assurance_gap_codes)
    unknown = sorted(codes - set(ASSURANCE_GAP_ORDER))
    if unknown:
        return unknown
    validate_no_unregistered_gap(sorted(codes))
    return []


def scenario_metrics(evaluation: SuiteEvaluation) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for scenario_id in sorted(evaluation.analyses):
        analysis = evaluation.analyses[scenario_id]
        rows.append(
            {
                "scenario_id": scenario_id,
                "base_admissible_assignment_count": analysis.base_admissible_assignment_count,
                "known_worker_fit_assignment_count": analysis.known_worker_fit_assignment_count,
                "unknown_worker_fit_assignment_count": analysis.unknown_worker_fit_assignment_count,
                "feasible_assignment_count": analysis.feasible_assignment_count,
                "degraded_assignment_count": analysis.degraded_assignment_count,
                "known_feasible_assignment_count": analysis.known_feasible_assignment_count,
                "unknown_feasible_assignment_count": analysis.unknown_feasible_assignment_count,
                "comparable_cost_assignment_count": analysis.comparable_cost_assignment_count,
                "incomparable_cost_assignment_count": analysis.incomparable_cost_assignment_count,
                "unknown_cost_assignment_count": analysis.unknown_cost_assignment_count,
                "search_complete": analysis.search_complete,
                "optimality_status": optimality_status(analysis),
                "optimality_proven": analysis.optimality_proven,
                "legacy_reference_outcome": (
                    None if analysis.legacy_reference is None else analysis.legacy_reference.outcome
                ),
                "legacy_reference_gap_codes": (
                    []
                    if analysis.legacy_reference is None
                    else list(analysis.legacy_reference.assurance_gap_codes)
                ),
                "boundary_best_known_admissible_worker_fit_centi": (
                    analysis.boundary.best_known_admissible_worker_fit_centi
                ),
                "boundary_best_known_feasible_worker_fit_centi": (
                    analysis.boundary.best_known_feasible_worker_fit_centi
                ),
                "minimum_worker_regret_for_feasible_centi": (
                    analysis.boundary.minimum_worker_regret_for_feasible_centi
                ),
                "legacy_degradation_avoidable": analysis.legacy_degradation_avoidable,
                "input_digest": analysis.input_digest,
            }
        )
    return rows


def _evaluation_exclusion_ledger(evaluation: SuiteEvaluation) -> dict[str, Any]:
    """Classify every expected evaluation slot against actual records and errors."""
    expected_scenarios = sorted(record.scenario_id for record in evaluation.suite.records)
    profile_ids = sorted(profile.profile_id for profile in evaluation.profiles)
    expected_pairs = {(sid, pid) for sid in expected_scenarios for pid in profile_ids}
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in evaluation.records:
        key = (str(record.get("scenario_id", "")), str(record.get("profile_id", "")))
        by_pair.setdefault(key, []).append(record)
    error_scenarios = Counter(str(item.get("scenario_id", "")) for item in evaluation.errors)
    known_statuses = {
        crew_tradeoff.SELECTED,
        crew_tradeoff.BASE_INFEASIBLE,
        crew_tradeoff.INSUFFICIENT_EVIDENCE,
        crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT,
    }
    reasons: Counter[str] = Counter()
    unexplained_reasons: Counter[str] = Counter()
    details: list[dict[str, Any]] = []
    for scenario_id in expected_scenarios:
        for profile_id in profile_ids:
            rows = by_pair.get((scenario_id, profile_id), [])
            if not rows:
                if error_scenarios.get(scenario_id):
                    reasons["evaluation_error"] += 1
                else:
                    reasons["missing_evaluation_record"] += 1
                continue
            primary = rows[0]
            status = primary.get("selection_status")
            if status in known_statuses:
                reasons["recorded_evaluation"] += 1
            elif status is None and primary.get("search_complete") is False:
                reasons["unresolved_incomplete"] += 1
            else:
                reason = (
                    "null_selection_status_with_complete_search"
                    if status is None
                    else "unknown_selection_status"
                )
                reasons[reason] += 1
                unexplained_reasons[reason] += 1
                details.append(
                    {
                        "scenario_id": scenario_id,
                        "profile_id": profile_id,
                        "reason": reason,
                        "selection_status": status,
                    }
                )
            for _extra in rows[1:]:
                reasons["duplicate_evaluation_record"] += 1
                unexplained_reasons["duplicate_evaluation_record"] += 1
                details.append(
                    {
                        "scenario_id": scenario_id,
                        "profile_id": profile_id,
                        "reason": "duplicate_evaluation_record",
                    }
                )
    for (scenario_id, profile_id), rows in sorted(by_pair.items()):
        if (scenario_id, profile_id) not in expected_pairs:
            reasons["unexpected_evaluation_record"] += len(rows)
            unexplained_reasons["unexpected_evaluation_record"] += len(rows)
            details.append(
                {
                    "scenario_id": scenario_id,
                    "profile_id": profile_id,
                    "reason": "unexpected_evaluation_record",
                    "count": len(rows),
                }
            )
    for scenario_id in sorted(error_scenarios):
        if scenario_id not in expected_scenarios:
            count = error_scenarios[scenario_id]
            reasons["unexpected_evaluation_error"] += count
            unexplained_reasons["unexpected_evaluation_error"] += count
            details.append(
                {
                    "scenario_id": scenario_id,
                    "profile_id": None,
                    "reason": "unexpected_evaluation_error",
                    "count": count,
                }
            )
    exclusion_reasons = {
        reason: count
        for reason, count in sorted(reasons.items())
        if reason != "recorded_evaluation"
    }
    return {
        "expected_evaluation_slots": len(expected_pairs),
        "recorded_valid_slots": reasons["recorded_evaluation"],
        "reasons": dict(sorted(reasons.items())),
        "exclusion_reasons": exclusion_reasons,
        "unexplained_reasons": dict(sorted(unexplained_reasons.items())),
        "unexplained_count": sum(unexplained_reasons.values()),
        "missing_slot_count": reasons["missing_evaluation_record"] + reasons["evaluation_error"],
        "error_entry_count": len(evaluation.errors),
        "details": details,
    }


def global_metrics(evaluation: SuiteEvaluation) -> dict[str, Any]:
    actual_digests = {
        profile.profile_id: crew_tradeoff.profile_digest(profile) for profile in evaluation.profiles
    }
    drift = manifest_mod.profile_definition_drift(evaluation.suite)
    violations_count, violations = _strict_unknown_pass_violations(evaluation)
    expected = evaluation.expected_evaluation_count
    actual = len(evaluation.records)
    ledger = _evaluation_exclusion_ledger(evaluation)
    status_counts = Counter(record["optimality_status"] for record in evaluation.records)
    total_assignments = sum(
        analysis.base_admissible_assignment_count for analysis in evaluation.analyses.values()
    )
    missing_status = Counter(
        record["selection_status"]
        for record in evaluation.records
        if record["selection_status"] is None
    )
    return {
        "scenario_count": len(evaluation.suite.records),
        "profile_count": len(evaluation.profiles),
        "unique_profile_count": len(
            {profile.profile_id for profile in evaluation.profiles if profile.alias_of is None}
        ),
        "expected_evaluation_count": expected,
        "evaluation_count": actual,
        "missing_evaluation_records": ledger["missing_slot_count"],
        "unexpected_evaluation_errors": len(evaluation.errors),
        "unexplained_exclusions": ledger["unexplained_count"],
        "exclusion_classification": ledger,
        "exclusion_reasons": ledger["exclusion_reasons"],
        "strict_unknown_to_pass_violations": violations_count,
        "strict_unknown_to_pass_details": violations,
        "unregistered_emitted_gap_codes": _unregistered_gap_violations(evaluation),
        "profile_definition_drift": drift["drift"],
        "profile_digest_mismatches": drift["mismatched_profile_ids"],
        "profile_definition_drift_details": drift,
        "profile_digests": actual_digests,
        "optimality_status_counts": {
            "PROVEN": status_counts.get("PROVEN", 0),
            "NOT_APPLICABLE": status_counts.get("NOT_APPLICABLE", 0),
            "NOT_PROVEN": status_counts.get("NOT_PROVEN", 0),
        },
        "search_complete_scenarios": sum(
            1 for analysis in evaluation.analyses.values() if analysis.search_complete
        ),
        "base_infeasible_scenarios": sum(
            1
            for analysis in evaluation.analyses.values()
            if analysis.search_complete and not analysis.assignments
        ),
        "total_admissible_assignments": total_assignments,
        "unresolved_incomplete_evaluations": missing_status.get(None, 0),
        "result_fingerprint": evaluation.result_fingerprint,
        "manifest_sha256": manifest_mod.manifest_hash(evaluation.suite),
        "profile_definitions_sha256": manifest_mod.profile_definitions_sha256(),
        "suite": SUITE,
        "scenario_set": SCENARIO_SET,
        "unit": "count",
        "note": (
            "Counts are reported separately for frozen PR-2 (17 scenarios / 204 unique evaluations) "
            "and synthetic suite v1 (32 scenarios / 384 evaluations); no single combined success ratio."
        ),
    }


def build_metrics(evaluation: SuiteEvaluation) -> dict[str, Any]:
    return {
        "suite": SUITE,
        "schema_version": "synthetic-metrics-v1",
        "profiles": {
            profile.profile_id: profile_metrics(evaluation, profile.profile_id)
            for profile in evaluation.profiles
            if profile.profile_id in crew_tradeoff.UNIQUE_PROFILE_BY_ID
        },
        "scenarios": scenario_metrics(evaluation),
        "global": global_metrics(evaluation),
    }


__all__ = [
    "SCENARIO_SET",
    "SUITE",
    "build_metrics",
    "comparison_record",
    "distribution",
    "global_metrics",
    "profile_metrics",
    "scenario_metrics",
]
