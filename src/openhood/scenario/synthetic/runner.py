"""Deterministic lab-only evaluation runner for the frozen PR-3 synthetic suite."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from openhood.core import crew_tradeoff
from openhood.core.crew_proposal import Pick
from openhood.core.crew_tradeoff import TradeoffAnalysis, TradeoffAssignment, TradeoffProfile
from openhood.scenario.evaluate import reference_answer, tradeoff_report
from openhood.scenario.synthetic import manifest as manifest_mod
from openhood.scenario.synthetic.manifest import (
    GOLDEN_FILE,
    SyntheticScenarioSpec,
    SyntheticSuite,
    canonical_json,
    materialize_entry,
    sha256_payload,
)
from openhood.scenario.world import World, world

OPTIMALITY_PROVEN = "PROVEN"
OPTIMALITY_NOT_APPLICABLE = "NOT_APPLICABLE"
OPTIMALITY_NOT_PROVEN = "NOT_PROVEN"


def picks_payload(picks: Mapping[str, Pick]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role in ("main", "worker", "researcher", "designer", "reviewer"):
        pick = picks.get(role)
        if pick is None:
            out[role] = None
            continue
        out[role] = {
            "target": [pick.target.provider, pick.target.model, pick.target.effort],
            "fallback": (
                None
                if pick.fallback is None
                else [pick.fallback.provider, pick.fallback.model, pick.fallback.effort]
            ),
        }
    return out


def assignment_payload(assignment: TradeoffAssignment | None) -> dict[str, Any] | None:
    if assignment is None:
        return None
    summary = assignment.summary()
    summary["picks"] = picks_payload(assignment.picks)
    return summary


def optimality_status(analysis: TradeoffAnalysis) -> str:
    """Derived PR-3 optimality status; existing `optimality_proven` is left untouched."""
    if not analysis.search_complete:
        return OPTIMALITY_NOT_PROVEN
    if not analysis.assignments:
        return OPTIMALITY_NOT_APPLICABLE
    return OPTIMALITY_PROVEN


@contextmanager
def suite_world(entry: SyntheticScenarioSpec) -> Generator[World, None, None]:
    """Build one synthetic scenario world with its own materialized models/profiles."""
    scenario, models, profiles = materialize_entry(entry)
    with world(scenario, models=models, profiles=profiles) as built:
        yield built


@dataclass(frozen=True)
class SuiteEvaluation:
    suite: SyntheticSuite
    profiles: tuple[TradeoffProfile, ...]
    max_nodes: int | None
    analyses: Mapping[str, TradeoffAnalysis]
    records: tuple[dict[str, Any], ...]
    errors: tuple[dict[str, Any], ...]
    result_fingerprint: str

    @property
    def evaluations(self) -> tuple[dict[str, Any], ...]:
        return self.records

    @property
    def scenario_ids(self) -> tuple[str, ...]:
        return tuple(self.analyses)

    def analysis_for(self, scenario_id: str) -> TradeoffAnalysis:
        return self.analyses[scenario_id]

    @property
    def expected_evaluation_count(self) -> int:
        return len(self.suite.records) * len(self.profiles)


def _record_for(
    entry: SyntheticScenarioSpec,
    analysis: TradeoffAnalysis,
    result: Any,
) -> dict[str, Any]:
    selected: TradeoffAssignment | None = result.selected
    boundary = analysis.boundary
    regret = result.worker_regret_vs_best_known_centi
    regret_exact = bool(
        analysis.search_complete
        and selected is not None
        and selected.worker_fit_centi is not None
        and boundary.best_known_admissible_worker_fit_centi is not None
        and regret is not None
    )
    stats = dict(analysis.search_stats)
    return {
        "scenario_id": entry.scenario_id,
        "profile_id": result.profile.profile_id,
        "suite_id": manifest_mod.SUITE_VERSION,
        "suite_schema_version": manifest_mod.SUITE_SCHEMA_VERSION,
        "profile_digest": crew_tradeoff.profile_digest(result.profile),
        "scenario_input_fingerprint": entry.input_fingerprint,
        "structural_fingerprint": entry.structural_fingerprint,
        "analysis_input_digest": analysis.input_digest,
        "evaluation_input_digest": result.input_digest,
        "result_digest": result.result_digest,
        "selection_status": result.selection_status,
        "legacy_outcome_status": result.legacy_outcome_status,
        "selected": assignment_payload(selected),
        "selected_outcome": result.selected_outcome,
        "selected_worker_fit_centi": result.selected_worker_fit_centi,
        "selected_gap_codes": (list(selected.assurance_gap_codes) if selected is not None else []),
        "selected_cost": (
            None
            if selected is None
            else {
                "unknown_cost_roles": selected.unknown_cost_roles,
                "cost_rank_sum": selected.cost_rank_sum,
                "cost_comparable": selected.cost_comparable,
                "worker_cost_band": selected.worker_cost_band,
                "main_cost_band": selected.main_cost_band,
            }
        ),
        "guardrail": result.profile.guardrail.as_dict(),
        "guardrail_pass_count": result.guardrail_pass_count,
        "guardrail_fail_count": result.guardrail_fail_count,
        "guardrail_unknown_count": result.guardrail_unknown_count,
        "admissible_assignment_count": result.admissible_assignment_count,
        "admissible_feasible_assignment_count": result.admissible_feasible_assignment_count,
        "admissible_degraded_assignment_count": result.admissible_degraded_assignment_count,
        "known_assignment_count": result.known_assignment_count,
        "unknown_assignment_count": result.unknown_assignment_count,
        "worker_regret_vs_best_known_centi": regret,
        "worker_regret_exact": regret_exact,
        "assurance_gaps_removed_vs_legacy_reference": list(
            result.assurance_gaps_removed_vs_legacy_reference
        ),
        "assurance_gaps_added_vs_legacy_reference": list(
            result.assurance_gaps_added_vs_legacy_reference
        ),
        "search_complete": analysis.search_complete,
        "optimality_proven": result.optimality_proven,
        "optimality_status": optimality_status(analysis),
        "search_stats": {
            "nodes": stats.get("nodes"),
            "primary_total": stats.get("primary_total"),
            "primary_valid": stats.get("primary_valid"),
            "pruned_primary": stats.get("pruned_primary"),
            "truncated": stats.get("truncated"),
        },
        "reference_boundary": boundary.as_dict(),
        "legacy_reference": (
            None if analysis.legacy_reference is None else analysis.legacy_reference.as_dict()
        ),
        "base_admissible_assignment_count": analysis.base_admissible_assignment_count,
        "unknown_worker_fit_assignment_count": analysis.unknown_worker_fit_assignment_count,
        "unknown_cost_assignment_count": analysis.unknown_cost_assignment_count,
        "incomparable_cost_assignment_count": analysis.incomparable_cost_assignment_count,
        "comparable_cost_assignment_count": analysis.comparable_cost_assignment_count,
        "legacy_degradation_avoidable": result.legacy_degradation_avoidable,
    }


def result_fingerprint(evaluation: SuiteEvaluation) -> str:
    """Canonical full-results SHA-256, independent of input/permutation order."""
    records = sorted(
        evaluation.records,
        key=lambda row: (str(row.get("scenario_id")), str(row.get("profile_id"))),
    )
    payload = {
        "suite_version": manifest_mod.SUITE_VERSION,
        "suite_schema_version": manifest_mod.SUITE_SCHEMA_VERSION,
        "protocol_version": manifest_mod.PROTOCOL_VERSION,
        "manifest_sha256": manifest_mod.manifest_hash(evaluation.suite),
        "profile_definitions": [
            {
                "profile_id": profile.profile_id,
                "profile_digest": crew_tradeoff.profile_digest(profile),
            }
            for profile in evaluation.profiles
        ],
        "max_nodes": evaluation.max_nodes,
        "evaluations": records,
        "errors": sorted(evaluation.errors, key=lambda row: str(row.get("scenario_id", ""))),
    }
    return sha256_payload(payload)


def evaluate_suite(
    suite: SyntheticSuite,
    *,
    profiles: Sequence[TradeoffProfile] = crew_tradeoff.UNIQUE_PROFILES,
    max_nodes: int | None = None,
) -> SuiteEvaluation:
    """Evaluate every frozen synthetic scenario against the frozen unique profiles."""
    manifest_mod.validate_manifest(suite)
    profile_tuple = tuple(profiles)
    analyses: dict[str, TradeoffAnalysis] = {}
    records: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for entry in sorted(suite.records, key=lambda item: item.scenario_id):
        try:
            scenario, models, profile_map = materialize_entry(entry)
            with world(scenario, models=models, profiles=profile_map) as built:
                listed = tuple(built.listed)
                legacy_answer = reference_answer(listed)
            analysis = crew_tradeoff.analyze_scenario(
                listed,
                scenario_name=entry.scenario_id,
                profiles=profile_tuple,
                max_nodes=max_nodes,
                legacy_reference_answer=legacy_answer,
            )
        except Exception as exc:  # keep the record gap visible instead of hiding it
            errors.append(
                {
                    "scenario_id": entry.scenario_id,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
            continue
        analyses[entry.scenario_id] = analysis
        for result in analysis.results:
            records.append(_record_for(entry, analysis, result))
    evaluation = SuiteEvaluation(
        suite=suite,
        profiles=profile_tuple,
        max_nodes=max_nodes,
        analyses=analyses,
        records=tuple(records),
        errors=tuple(errors),
        result_fingerprint="",
    )
    fingerprint = result_fingerprint(evaluation)
    return SuiteEvaluation(
        suite=evaluation.suite,
        profiles=evaluation.profiles,
        max_nodes=evaluation.max_nodes,
        analyses=evaluation.analyses,
        records=evaluation.records,
        errors=evaluation.errors,
        result_fingerprint=fingerprint,
    )


def _golden_hashes(report: Mapping[str, Any]) -> tuple[str, dict[str, str], dict[str, str]]:
    report_hash = sha256_payload(report)
    scenario_hashes: dict[str, str] = {}
    selection_hashes: dict[str, str] = {}
    for scenario in report.get("scenarios", []):
        name = str(scenario["scenario_name"])
        scenario_hashes[name] = sha256_payload(scenario)
        selected: dict[str, Any] = {}
        for result in scenario.get("results", []):
            profile_id = str(result["profile"]["profile_id"])
            selected[profile_id] = {
                "selection_status": result.get("selection_status"),
                "selected": result.get("selected"),
                "guardrail_pass_count": result.get("guardrail_pass_count"),
                "guardrail_fail_count": result.get("guardrail_fail_count"),
                "guardrail_unknown_count": result.get("guardrail_unknown_count"),
            }
        selection_hashes[name] = sha256_payload(selected)
    return report_hash, scenario_hashes, selection_hashes


def _actual_invariants(report: Mapping[str, Any]) -> dict[str, Any]:
    scenarios = cast_list(report.get("scenarios"))
    matrix = {str(row["profile_id"]): row for row in cast_list(report.get("profile_matrix"))}
    coverage = _as_mapping(report.get("evidence_coverage"))
    totals = _as_mapping(coverage.get("totals"))
    legacy_row = matrix["legacy_reference"]
    l_row = matrix["L"]
    transitions = cast_list(report.get("transitions"))
    transition_names = [str(row["scenario"]) for row in transitions]
    transition_regret = {
        str(row["scenario"]): row.get("minimum_worker_regret_for_feasible_centi")
        for row in transitions
    }
    transition_positive = sum(
        1 for value in transition_regret.values() if isinstance(value, int) and value > 0
    )
    regret_values = [value for value in transition_regret.values() if isinstance(value, int)]
    l_results: dict[str, Mapping[str, Any]] = {}
    k_results: dict[str, Mapping[str, Any]] = {}
    l_feasible_selections = 0
    l_reaches_fs = 0
    for scenario in scenarios:
        name = str(scenario["scenario_name"])
        boundary = _as_mapping(scenario["reference_boundary"])
        for result in cast_list(scenario.get("results")):
            profile_id = str(result["profile"]["profile_id"])
            if profile_id == "L":
                l_results[name] = result
            elif profile_id == "K":
                k_results[name] = result
        l_result = l_results.get(name)
        if (
            l_result is not None
            and l_result.get("selection_status") == "SELECTED"
            and l_result.get("selected_outcome") == "FEASIBLE"
        ):
            l_feasible_selections += 1
            if l_result.get("selected_worker_fit_centi") == boundary.get(
                "best_known_feasible_worker_fit_centi"
            ):
                l_reaches_fs += 1
    l_vs_k_names = sorted(
        name
        for name, l_result in l_results.items()
        if name in k_results
        and (
            l_result.get("selection_status") != k_results[name].get("selection_status")
            or l_result.get("selected_worker_fit_centi")
            != k_results[name].get("selected_worker_fit_centi")
            or l_result.get("selected_outcome") != k_results[name].get("selected_outcome")
        )
    )
    unknown_scenarios = sorted(
        str(row["scenario"])
        for row in cast_list(coverage.get("per_scenario"))
        if row.get("unknown_worker_fit_assignment_count", 0) > 0
    )
    return {
        "frozen_scenarios": len(scenarios),
        "unique_profiles": report.get("unique_profile_count"),
        "visible_alias_profiles": report.get("alias_profile_count"),
        "frozen_unique_evaluations": report.get("unique_scenario_profile_evaluations"),
        "legacy_reference": {
            "FEASIBLE": legacy_row.get("selected_feasible"),
            "DEGRADED": legacy_row.get("selected_degraded"),
            "INFEASIBLE": legacy_row.get("base_infeasible"),
            "INVALID": 0,
        },
        "legacy_optimizer_L": {
            "FEASIBLE": l_row.get("selected_feasible"),
            "DEGRADED": l_row.get("selected_degraded"),
            "INFEASIBLE": l_row.get("base_infeasible"),
            "INVALID": 0,
        },
        "complete_enumeration": totals.get("scenarios_with_complete_search"),
        "optimality_proven": sum(
            1
            for row in cast_list(report.get("tradeoff_boundary"))
            if row.get("optimality_proven") is True
        ),
        "total_admissible_assignments": totals.get("total_base_admissible_assignments"),
        "total_known_worker_fit_assignments": totals.get("total_known_worker_fit_assignments"),
        "total_unknown_worker_fit_assignments": totals.get("total_unknown_worker_fit_assignments"),
        "scenarios_with_unknown_worker_fit": totals.get("scenarios_with_unknown_worker_fit"),
        "unknown_worker_fit_scenarios": unknown_scenarios,
        "transitions_degraded_to_feasible": len(transitions),
        "transition_scenarios": transition_names,
        "transition_min_regret_centi": transition_regret,
        "positive_exact_minimum_regret": (f"{transition_positive}/{len(transitions)}"),
        "regret_2500_cases": sum(1 for value in regret_values if value == 2500),
        "regret_4141_cases": sum(1 for value in regret_values if value == 4141),
        "L_reaches_best_known_feasible": f"{l_reaches_fs}/{l_feasible_selections}",
        "objective_selection_gap": (
            f"{l_feasible_selections - l_reaches_fs}/{l_feasible_selections}"
        ),
        "L_vs_K_selection_difference_scenarios": len(l_vs_k_names),
        "L_vs_K_difference_scenario_names": l_vs_k_names,
        "L_reaches_Fs_star_feasible_selections": l_reaches_fs,
        "total_feasible_assignments": totals.get("total_feasible_assignments"),
        "total_degraded_assignments": totals.get("total_degraded_assignments"),
        "total_known_feasible_assignments": totals.get("total_known_feasible_assignments"),
        "total_unknown_feasible_assignments": totals.get("total_unknown_feasible_assignments"),
        "total_comparable_cost_assignments": totals.get("total_comparable_cost_assignments"),
        "total_incomparable_cost_assignments": totals.get("total_incomparable_cost_assignments"),
    }


def cast_list(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [cast_mapping(item) for item in cast(list[Any], value) if isinstance(item, dict)]


def cast_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, dict):
        return {str(key): item for key, item in cast(dict[Any, Any], value).items()}
    return {}


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return cast_mapping(value)


def frozen_baseline_verification() -> dict[str, Any]:
    """Canonical full-output comparison against the frozen PR-2 golden artifact."""
    golden = json.loads(Path(GOLDEN_FILE).read_text(encoding="utf-8"))
    report = tradeoff_report()
    report_hash, scenario_hashes, selection_hashes = _golden_hashes(report)
    expected_scenario_hashes = golden["scenario_analysis_sha256"]
    expected_selection_hashes = golden["scenario_selection_guardrail_sha256"]
    mismatched_scenarios = sorted(
        name
        for name in sorted(set(scenario_hashes) | set(expected_scenario_hashes))
        if scenario_hashes.get(name) != expected_scenario_hashes.get(name)
    )
    mismatched_selection = sorted(
        name
        for name in sorted(set(selection_hashes) | set(expected_selection_hashes))
        if selection_hashes.get(name) != expected_selection_hashes.get(name)
    )
    actual = _actual_invariants(report)
    expected = golden["invariants"]
    invariant_checks: dict[str, Any] = {}
    for key, expected_value in expected.items():
        actual_value = actual.get(key)
        invariant_checks[key] = {
            "expected": expected_value,
            "actual": actual_value,
            "match": actual_value == expected_value,
        }
    full_match = report_hash == golden["report_sha256"]
    analysis_match = not mismatched_scenarios
    selection_match = not mismatched_selection
    all_invariants = all(item["match"] for item in invariant_checks.values())
    return {
        "golden_schema_version": golden["schema_version"],
        "golden_source_commit": golden["source_commit"],
        "golden_pr1_commit": golden["pr1_frozen_commit"],
        "golden_not_a_new_golden": bool(golden.get("not_a_new_golden") is True),
        "golden_provenance_note": (
            f"Verification snapshot derived from frozen PR-2 at source commit "
            f"{golden['source_commit']}; it is not a new golden artifact."
        ),
        "golden_path": "src/openhood/scenario/data/synthetic/frozen_pr2_golden.json",
        "canonicalization": golden["canonicalization"],
        "report_sha256": report_hash,
        "expected_report_sha256": golden["report_sha256"],
        "canonical_full_output_match": full_match,
        "scenario_analysis_match": analysis_match,
        "mismatched_scenarios": mismatched_scenarios,
        "selection_guardrail_match": selection_match,
        "mismatched_selection_scenarios": mismatched_selection,
        "invariant_checks": invariant_checks,
        "all_invariants_match": all_invariants,
        "frozen_golden_unchanged": bool(
            full_match and analysis_match and selection_match and all_invariants
        ),
        "frozen_scenarios": actual["frozen_scenarios"],
        "frozen_unique_evaluations": actual["frozen_unique_evaluations"],
        "actual_invariants": actual,
    }


def evaluation_artifact(evaluation: SuiteEvaluation) -> dict[str, Any]:
    return {
        "schema_version": "synthetic-evaluations-v1",
        "suite_id": manifest_mod.SUITE_ID,
        "suite_version": manifest_mod.SUITE_VERSION,
        "suite_schema_version": manifest_mod.SUITE_SCHEMA_VERSION,
        "protocol_version": manifest_mod.PROTOCOL_VERSION,
        "protocol_commit": manifest_mod.PROTOCOL_COMMIT,
        "protocol_sha256": manifest_mod.PROTOCOL_SHA256,
        "manifest_sha256": manifest_mod.manifest_hash(evaluation.suite),
        "profile_definitions": [
            {
                "profile_id": profile.profile_id,
                "profile_digest": crew_tradeoff.profile_digest(profile),
            }
            for profile in evaluation.profiles
        ],
        "result_fingerprint": evaluation.result_fingerprint,
        "scenario_count": len(evaluation.suite.records),
        "profile_count": len(evaluation.profiles),
        "expected_evaluation_count": evaluation.expected_evaluation_count,
        "evaluation_count": len(evaluation.records),
        "missing_evaluation_count": max(
            0, evaluation.expected_evaluation_count - len(evaluation.records)
        ),
        "error_count": len(evaluation.errors),
        "errors": list(evaluation.errors),
        "evaluations": list(evaluation.records),
    }


def canonical_result_sha(evaluation: SuiteEvaluation) -> str:
    return hashlib.sha256(
        canonical_json(evaluation_artifact(evaluation)).encode("utf-8")
    ).hexdigest()


__all__ = [
    "OPTIMALITY_NOT_APPLICABLE",
    "OPTIMALITY_NOT_PROVEN",
    "OPTIMALITY_PROVEN",
    "SuiteEvaluation",
    "assignment_payload",
    "canonical_result_sha",
    "evaluate_suite",
    "evaluation_artifact",
    "frozen_baseline_verification",
    "optimality_status",
    "picks_payload",
    "result_fingerprint",
    "suite_world",
]
