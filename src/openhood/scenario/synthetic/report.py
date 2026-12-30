# ruff: noqa: E501
"""PR-3 synthetic report artifacts and 13-section Markdown rendering."""

from __future__ import annotations

import copy
import subprocess
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from openhood.core import crew_tradeoff
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.scenario.schema import list_scenarios
from openhood.scenario.synthetic import manifest as manifest_mod
from openhood.scenario.synthetic.analysis import build_analysis
from openhood.scenario.synthetic.certificates import build_tradeoff_certificates
from openhood.scenario.synthetic.evidence_map import build_evidence_map
from openhood.scenario.synthetic.gap_registry import (
    GAP_REGISTRY,
    NON_GAP_FIELDS,
    gap_registry,
)
from openhood.scenario.synthetic.manifest import (
    DESIGNATED_CANDIDATES_NOTE,
    PROTOCOL_COMMIT,
    PROTOCOL_SHA256,
    PROTOCOL_V1_COMMIT,
    PROTOCOL_V1_SHA256,
    PROTOCOL_V1_VERSION,
    SUITE_SCHEMA_VERSION,
    SUITE_VERSION,
    SyntheticSuite,
    load_suite,
    loaded_scenario_entry,
    manifest_hash,
    pair_diff_paths,
    profile_definition_digests,
    profile_definition_drift,
    profile_definitions_sha256,
    structural_fingerprint,
)
from openhood.scenario.synthetic.runner import (
    SuiteEvaluation,
    evaluate_suite,
    evaluation_artifact,
    frozen_baseline_verification,
)

REPORT_SCHEMA_VERSION = "synthetic-report-schema-v1"
SUITE_LABEL = "Independently constructed, protocol-frozen synthetic evaluation suite."
REPORT_LIMITATION_SENTENCE = (
    "Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of "
    "task success or output quality."
)
REPORT_TITLE = (
    "PR-3 — Independently constructed, protocol-frozen synthetic evaluation suite "
    "(lab-only evidence report)"
)
STATUS = (
    "lab-only evaluation and evidence framework; not production policy, threshold selection "
    "or a task-quality validation"
)

PRODUCTION_CHECKLIST: tuple[dict[str, str], ...] = (
    {
        "topic": "Default behavior",
        "pr3_delivery": (
            "Documentation and lab-only evidence only. Existing crew_proposal/reference_answer "
            "lab reference and production proposal flow are unchanged; optimizer and synthetic "
            "modules are not on any production selection path."
        ),
        "current_behavior_reference": (
            "Default scenario run/list and production proposal behavior remain the frozen "
            "PR-1/PR-2 baseline."
        ),
        "compatibility_requirement": "No default behavior change; production imports no lab package.",
        "rollback_needs": "No production code to roll back; delete lab-only opt-in command/modules if retired.",
        "observability_needs": "Future production policy needs selection/gap/unknown/blocking/cost telemetry.",
    },
    {
        "topic": "Policy opt-in",
        "pr3_delivery": (
            "PR-3 defines only the future opt-in boundary; there is no production opt-in config "
            "or feature flag."
        ),
        "current_behavior_reference": "Existing behavior is always the production path.",
        "compatibility_requirement": "Future activation must be explicit and separate from PR-3.",
        "rollback_needs": "Future opt-in flag/config removal must restore default behavior immediately.",
        "observability_needs": "Future opt-in must log which policy produced a selection.",
    },
    {
        "topic": "Configuration absence",
        "pr3_delivery": (
            "No new config key is added. When legacy config/plan files are absent the existing "
            "default behavior is preserved."
        ),
        "current_behavior_reference": "Missing plans/settings fall back exactly as before PR-3.",
        "compatibility_requirement": "No new default, fallback or schema key; existing config files load unchanged.",
        "rollback_needs": "No config migration is introduced, so no config rollback is needed.",
        "observability_needs": "Future policy config should report absent-vs-present settings explicitly.",
    },
    {
        "topic": "Unknown evidence",
        "pr3_delivery": (
            "Unknown worker-fit and cost evidence remain open product questions; existing "
            "behavior never converts unknown to zero, free, floor, PASS or FAIL."
        ),
        "current_behavior_reference": (
            "Frozen tri-state evidence semantics: known_required restricts to known evidence; "
            "strict guardrails select only PASS; UNKNOWN stays reported separately."
        ),
        "compatibility_requirement": "Future treatment of unknown evidence requires a product risk decision.",
        "rollback_needs": "Future evidence policy must be revertible to the existing conservative behavior.",
        "observability_needs": "Telemetry must count unknown worker-fit, unknown cost and UNKNOWN guardrail outcomes.",
    },
    {
        "topic": "Guardrail blocking",
        "pr3_delivery": (
            "Blocking is reported separately as NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT, not as success "
            "or failure; PR-3 adds no production fallback."
        ),
        "current_behavior_reference": "No production guardrail or new fallback behavior exists.",
        "compatibility_requirement": "Any future fallback policy must be explicit and separately testable.",
        "rollback_needs": "Future blocking/fallback policy must have a documented revert path.",
        "observability_needs": "Future telemetry needs guardrail PASS/FAIL/UNKNOWN counts and block reasons.",
    },
    {
        "topic": "No admissible assignment",
        "pr3_delivery": (
            "Lab/base infeasible and no-guardrail-admissible cases are separate statuses; PR-3 "
            "adds no production behavior for an absent valid proposal."
        ),
        "current_behavior_reference": "Existing lab behavior and production proposal validation are unchanged.",
        "compatibility_requirement": "Distinguish base infeasibility from evidence/guardrail blocking in any future policy.",
        "rollback_needs": "Future handling must revert to current validation behavior on rollback.",
        "observability_needs": "Telemetry should distinguish base infeasible, evidence blocked and guardrail blocked.",
    },
    {
        "topic": "Cost unknown",
        "pr3_delivery": (
            "Cost unknown is reported separately and is never free; relative cost-band behavior "
            "and unknown semantics are unchanged."
        ),
        "current_behavior_reference": "Existing relative cost-band mechanism remains production behavior.",
        "compatibility_requirement": "Future cost policy must preserve unknown-vs-free distinction.",
        "rollback_needs": "No cost behavior changed in PR-3, so no cost rollback is required.",
        "observability_needs": "Future telemetry needs unknown-cost role counts and comparable-cost indicators.",
    },
    {
        "topic": "Existing API/schema",
        "pr3_delivery": (
            "No production API or schema change. Frozen PR-1/PR-2 lab public APIs and existing "
            "CLI outputs remain unchanged; synthetic commands are lab-only additions."
        ),
        "current_behavior_reference": "Existing public contracts remain frozen.",
        "compatibility_requirement": "No production schema/CLI capability added.",
        "rollback_needs": "Remove lab-only synthetic package/data and CLI sub-app without touching production.",
        "observability_needs": "No production API instrumentation is added by PR-3.",
    },
    {
        "topic": "Rollback",
        "pr3_delivery": (
            "Lab-only artifacts can be removed without production migration; future production "
            "rollback requirements are documented for later decisions."
        ),
        "current_behavior_reference": "No production state is written by PR-3.",
        "compatibility_requirement": "Any future activation needs a clean path back to the frozen baseline.",
        "rollback_needs": (
            "Future config/flag removal, restore of the frozen selection path, and verification of "
            "unchanged default outputs."
        ),
        "observability_needs": "Rollback verification needs before/after selection counts and configuration version.",
    },
    {
        "topic": "Observability",
        "pr3_delivery": (
            "PR-3 adds no production telemetry; it lists the future evidence needed for a "
            "production decision."
        ),
        "current_behavior_reference": "Existing production observability is unchanged.",
        "compatibility_requirement": "Future telemetry must not change selection behavior.",
        "rollback_needs": "Telemetry can be disabled independently of selection logic.",
        "observability_needs": (
            "Selection/profile identity, gap codes, unknown worker-fit and cost evidence, guardrail "
            "blocking, cost rank, and task-outcome calibration data."
        ),
    },
)


def _git_read(args: Sequence[str], repo_root: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def evaluation_code_revision() -> str:
    """Best-effort git revision of the Phase B evaluation code (read-only, no network)."""
    repo_root = Path(__file__).resolve().parents[4]
    head = _git_read(["rev-parse", "--short", "HEAD"], repo_root)
    if not head:
        return "unavailable"
    dirty = _git_read(
        [
            "status",
            "--porcelain",
            "--",
            "src/openhood/scenario/synthetic",
            "src/openhood/scenario/data/synthetic",
            "src/openhood/scenario/cli.py",
            "src/openhood/scenario/world.py",
            "tests/test_synthetic_protocol.py",
            "tests/test_synthetic_suite.py",
            "tests/test_synthetic_gap_registry.py",
            "tests/test_synthetic_opportunity_cost.py",
            "tests/test_synthetic_metamorphic.py",
            "tests/test_synthetic_report.py",
            "tests/test_synthetic_isolation.py",
        ],
        repo_root,
    )
    if dirty is None:
        return head
    return f"{head}-dirty" if dirty else head


def production_checklist() -> list[dict[str, str]]:
    return [dict(item) for item in PRODUCTION_CHECKLIST]


def gap_registry_artifact() -> dict[str, Any]:
    return {
        "schema_version": "synthetic-gap-registry-v1",
        "canonical_order": list(ASSURANCE_GAP_ORDER),
        "gap_count": len(GAP_REGISTRY),
        "product_severity": "null for all registered codes (undetermined; not normative ranking)",
        "registry": list(gap_registry()),
        "non_gap_fields": copy.deepcopy(NON_GAP_FIELDS),
    }


def manifest_artifact(
    suite: SyntheticSuite | None = None, evaluation: SuiteEvaluation | None = None
) -> dict[str, Any]:
    frozen = load_suite() if suite is None else suite
    artifact = copy.deepcopy(dict(frozen.manifest))
    artifact["manifest_sha256"] = manifest_hash(frozen)
    if evaluation is not None:
        artifact["result_fingerprint"] = evaluation.result_fingerprint
    return artifact


def evaluations_artifact(evaluation: SuiteEvaluation) -> dict[str, Any]:
    return evaluation_artifact(evaluation)


def structural_coverage(suite: SyntheticSuite) -> dict[str, Any]:
    synthetic_hashes = {
        record.scenario_id: record.structural_fingerprint for record in suite.records
    }
    frozen_hashes = {
        name: structural_fingerprint(loaded_scenario_entry(name)) for name in list_scenarios()
    }
    synthetic_set = set(synthetic_hashes.values())
    frozen_set = set(frozen_hashes.values())
    duplicates_inside = len(synthetic_hashes) - len(synthetic_set)
    frozen_exact_duplicates = sorted(
        scenario_id
        for scenario_id, fingerprint in synthetic_hashes.items()
        if fingerprint in frozen_set
    )
    model_counts = Counter(len(record.models) for record in suite.records)
    provider_counts = Counter(len(record.providers) for record in suite.records)
    frozen_model_counts = Counter(
        len(loaded_scenario_entry(name)["models"]) for name in list_scenarios()
    )
    drift = profile_definition_drift(suite)
    return {
        "suite": SUITE_VERSION,
        "scenario_count": len(suite.records),
        "unique_scenario_ids": len({record.scenario_id for record in suite.records}),
        "main_factorial_cells": sum(
            1 for record in suite.records if record.scenario_family == "factorial"
        ),
        "matched_pairs": len(
            {
                record.matched_pair.pair_id
                for record in suite.records
                if record.matched_pair is not None
            }
        ),
        "evidence_pair_scenarios": sum(
            1 for record in suite.records if record.scenario_family == "evidence_pair"
        ),
        "unique_structural_fingerprints_synthetic": len(synthetic_set),
        "intra_suite_exact_structural_duplicates": duplicates_inside,
        "frozen_scenario_count": len(frozen_hashes),
        "unique_structural_fingerprints_frozen": len(frozen_set),
        "frozen_exact_structural_duplicates": len(frozen_exact_duplicates),
        "frozen_exact_structural_duplicate_scenarios": frozen_exact_duplicates,
        "zero_exact_structural_duplicate": bool(
            not frozen_exact_duplicates and duplicates_inside == 0
        ),
        "structural_similarity_note": (
            "Zero exact structural duplicates is required. Structural similarity is not required "
            "to be zero; descriptive feature distributions are reported below without claiming "
            "independence from frozen designs."
        ),
        "synthetic_model_count_distribution": {
            str(key): value for key, value in sorted(model_counts.items())
        },
        "frozen_model_count_distribution": {
            str(key): value for key, value in sorted(frozen_model_counts.items())
        },
        "synthetic_provider_count_distribution": {
            str(key): value for key, value in sorted(provider_counts.items())
        },
        "profile_count": len(crew_tradeoff.UNIQUE_PROFILES),
        "profile_definition_drift": drift["drift"],
        "profile_definition_drift_details": drift,
        "profile_digests": profile_definition_digests(),
        "input_fingerprint_count": len({record.input_fingerprint for record in suite.records}),
        "input_fingerprints_unique": len({record.input_fingerprint for record in suite.records})
        == len(suite.records),
    }


def _matched_pair_analysis(suite: SyntheticSuite, evaluation: SuiteEvaluation) -> dict[str, Any]:
    pairs: list[dict[str, Any]] = []
    for pair_id in ("E1", "E2", "E3", "E4"):
        control_id = f"syn-{pair_id.lower()}-control"
        intervention_id = f"syn-{pair_id.lower()}-intervention"
        control = suite.by_id[control_id]
        intervention = suite.by_id[intervention_id]
        paths = pair_diff_paths(control, intervention)
        control_analysis = evaluation.analyses.get(control_id)
        intervention_analysis = evaluation.analyses.get(intervention_id)
        profile_rows: list[dict[str, Any]] = []
        if control_analysis is not None and intervention_analysis is not None:
            for profile in evaluation.profiles:
                if profile.alias_of is not None:
                    continue
                left = control_analysis.result_for(profile.profile_id)
                right = intervention_analysis.result_for(profile.profile_id)
                profile_rows.append(
                    {
                        "profile_id": profile.profile_id,
                        "control_selection_status": left.selection_status,
                        "control_outcome": left.selected_outcome,
                        "control_worker_fit_centi": left.selected_worker_fit_centi,
                        "control_gap_codes": (
                            [] if left.selected is None else list(left.selected.assurance_gap_codes)
                        ),
                        "intervention_selection_status": right.selection_status,
                        "intervention_outcome": right.selected_outcome,
                        "intervention_worker_fit_centi": right.selected_worker_fit_centi,
                        "intervention_gap_codes": (
                            []
                            if right.selected is None
                            else list(right.selected.assurance_gap_codes)
                        ),
                        "outcome_changed": (
                            left.selection_status != right.selection_status
                            or left.selected_outcome != right.selected_outcome
                        ),
                        "worker_fit_changed": (
                            left.selected_worker_fit_centi != right.selected_worker_fit_centi
                        ),
                    }
                )
        pair_meta = control.matched_pair
        pairs.append(
            {
                "pair_id": pair_id,
                "control_id": control_id,
                "intervention_id": intervention_id,
                "control_evidence_availability": control.evidence_availability,
                "intervention_evidence_availability": intervention.evidence_availability,
                "changed_input_path": (None if pair_meta is None else pair_meta.changed_input_path),
                "changed_input_paths_diff": paths,
                "matches_exactly_one_path": len(paths) == 1
                and pair_meta is not None
                and paths == [pair_meta.changed_input_path],
                "atomic_change_scope": None if pair_meta is None else pair_meta.atomic_change_scope,
                "derived_effects": [] if pair_meta is None else list(pair_meta.derived_effects),
                "profile_results": profile_rows,
                "outcome_changed_profile_count": sum(
                    1 for row in profile_rows if row["outcome_changed"]
                ),
                "worker_fit_changed_profile_count": sum(
                    1 for row in profile_rows if row["worker_fit_changed"]
                ),
            }
        )
    return {
        "pair_count": len(pairs),
        "pairs": pairs,
        "note": (
            "Each pair changes exactly one atomic input path; derived evidence and outcomes are "
            "reported separately. E4 uses documented reviewer capability admissibility, not gap injection."
        ),
    }


def _frozen_comparison(evaluation: SuiteEvaluation, frozen: Mapping[str, Any]) -> dict[str, Any]:
    l_rows = [evaluation.analyses[sid].result_for("L") for sid in sorted(evaluation.analyses)]
    l_feasible = sum(
        1
        for result in l_rows
        if result.selection_status == "SELECTED" and result.selected_outcome == "FEASIBLE"
    )
    l_reaches = 0
    for scenario_id in sorted(evaluation.analyses):
        analysis = evaluation.analyses[scenario_id]
        result = analysis.result_for("L")
        if (
            result.selection_status == "SELECTED"
            and result.selected_outcome == "FEASIBLE"
            and result.selected is not None
            and result.selected.worker_fit_centi is not None
            and analysis.boundary.best_known_feasible_worker_fit_centi is not None
            and result.selected.worker_fit_centi
            == analysis.boundary.best_known_feasible_worker_fit_centi
        ):
            l_reaches += 1
    profile_l = build_analysis(evaluation)["metrics"]["profiles"]["L"]
    transitions = profile_l["transitions_vs_legacy_reference"]
    frozen_actual = frozen["actual_invariants"]
    return {
        "note": (
            "Frozen PR-2 (17 scenarios / 204 unique evaluations) and synthetic suite v1 "
            "(32 scenarios / 384 evaluations) are separate suites; no combined success ratio or "
            "pooled rate is computed. This side-by-side table is descriptive only, not a replication claim."
        ),
        "separate_suites": ["frozen-pr2-17", "synthetic-suite-v1"],
        "frozen_observations": {
            "suite": "frozen-pr2-17",
            "scenario_count": frozen_actual["frozen_scenarios"],
            "unique_evaluations": frozen_actual["frozen_unique_evaluations"],
            "legacy_reference_outcomes": frozen_actual["legacy_reference"],
            "L_outcomes": frozen_actual["legacy_optimizer_L"],
            "complete_enumeration": frozen_actual["complete_enumeration"],
            "total_admissible_assignments": frozen_actual["total_admissible_assignments"],
            "unknown_worker_fit_assignments": frozen_actual["total_unknown_worker_fit_assignments"],
            "degraded_to_feasible_transitions": frozen_actual["transitions_degraded_to_feasible"],
            "positive_exact_minimum_regret": frozen_actual["positive_exact_minimum_regret"],
            "L_reaches_best_known_feasible": frozen_actual["L_reaches_best_known_feasible"],
            "objective_selection_gap": frozen_actual["objective_selection_gap"],
            "L_vs_K_difference_scenarios": frozen_actual["L_vs_K_selection_difference_scenarios"],
        },
        "synthetic_observations": {
            "suite": SUITE_VERSION,
            "scenario_count": len(evaluation.analyses),
            "unique_evaluations": len(evaluation.records),
            "L_outcomes": {
                "FEASIBLE": l_feasible,
                "DEGRADED": sum(
                    1
                    for result in l_rows
                    if result.selection_status == "SELECTED"
                    and result.selected_outcome == "DEGRADED"
                ),
                "BASE_INFEASIBLE": sum(
                    1 for result in l_rows if result.selection_status == "BASE_INFEASIBLE"
                ),
            },
            "complete_enumeration": sum(
                1 for analysis in evaluation.analyses.values() if analysis.search_complete
            ),
            "total_admissible_assignments": sum(
                analysis.base_admissible_assignment_count
                for analysis in evaluation.analyses.values()
            ),
            "unknown_worker_fit_assignments": sum(
                analysis.unknown_worker_fit_assignment_count
                for analysis in evaluation.analyses.values()
            ),
            "L_transitions_vs_legacy_reference": {
                "delta": transitions["delta"],
                "transitions": transitions["transitions"],
            },
            "L_worker_fit_regret": {
                "positive_count": profile_l["worker_fit_regret"]["positive_regret_count"],
                "denominator": profile_l["worker_fit_regret"]["eligible_denominator_count"],
                "distribution": profile_l["worker_fit_regret"]["regret_distribution"],
            },
            "L_reaches_best_known_feasible": f"{l_reaches}/{l_feasible}",
            "objective_selection_gap": f"{l_feasible - l_reaches}/{l_feasible}",
        },
        "comparison_is_descriptive": True,
    }


def synthetic_report() -> dict[str, Any]:
    """Run the frozen synthetic evaluation and assemble every PR-3 artifact."""
    suite = load_suite()
    evaluation = evaluate_suite(suite)
    analysis = build_analysis(evaluation)
    opportunities = analysis["opportunity_cost"]["records"]
    certificates = build_tradeoff_certificates(
        evaluation,
        opportunities,
        references={
            "reference_profile_id": "L",
            "opportunity_reference_profile_id": "W",
        },
    )
    evidence_map = build_evidence_map(analysis)
    frozen = frozen_baseline_verification()
    structural = structural_coverage(suite)
    matched_pairs = _matched_pair_analysis(suite, evaluation)
    frozen_comparison = _frozen_comparison(evaluation, frozen)
    checklist = production_checklist()
    digests = profile_definition_digests()
    revision = evaluation_code_revision()
    provenance = {
        "protocol_version": manifest_mod.PROTOCOL_VERSION,
        "protocol_commit": PROTOCOL_COMMIT,
        "protocol_sha256": PROTOCOL_SHA256,
        "protocol_v1_version": PROTOCOL_V1_VERSION,
        "protocol_v1_commit": PROTOCOL_V1_COMMIT,
        "protocol_v1_sha256": PROTOCOL_V1_SHA256,
        "manifest_sha256": manifest_hash(suite),
        "profile_definitions_sha256": profile_definitions_sha256(),
        "profile_digests": digests,
        "evaluation_code_revision": revision,
        "evaluation_code_dirty": revision.endswith("-dirty"),
        "schema_version": REPORT_SCHEMA_VERSION,
        "suite_version": SUITE_VERSION,
        "suite_schema_version": SUITE_SCHEMA_VERSION,
        "result_fingerprint": evaluation.result_fingerprint,
    }
    manifest_with_result = manifest_artifact(suite, evaluation)
    global_metrics = analysis["metrics"]["global"]
    report: dict[str, Any] = {
        "report_title": REPORT_TITLE,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "status": STATUS,
        "suite_label": SUITE_LABEL,
        "suite_id": SUITE_VERSION,
        "suite_version": SUITE_VERSION,
        "suite_schema_version": SUITE_SCHEMA_VERSION,
        "protocol_version": manifest_mod.PROTOCOL_VERSION,
        "protocol_commit": PROTOCOL_COMMIT,
        "protocol_sha256": PROTOCOL_SHA256,
        "protocol_v1_version": PROTOCOL_V1_VERSION,
        "protocol_v1_commit": PROTOCOL_V1_COMMIT,
        "protocol_v1_sha256": PROTOCOL_V1_SHA256,
        "protocol_status_note": (
            "Protocol v1.1 is a corrected protocol frozen after internal evaluation and before "
            "publication; it is not an independent preregistration and does not claim that no "
            "results were seen before the correction."
        ),
        "profile_comparison_note": (
            "Equal outcome counts across profiles do not prove profile equivalence; W selecting "
            "fewer FEASIBLE outcomes is not by itself proof of a worse optimizer; A(6000+) "
            "blocking is a negative boundary result for this synthetic pool (known worker-fit "
            "maximum 5775 centi < 6000), not a production threshold recommendation."
        ),
        "opportunity_interpretation_note": (
            "The 66 opportunity-cost records are scenario x target-gap x cost-scope records, not "
            "66 independent comparisons; one assignment comparison may appear under both cost "
            "scopes. NOT_APPLICABLE, NO_COMPARABLE_ALTERNATIVE and UNKNOWN_EVIDENCE are not "
            "zero-cost results. Only 15 records are exact witness-backed comparisons; 51 "
            "non-exact records materially limit generalization."
        ),
        "guardrail_decision_level_note": (
            "Guardrail PASS/FAIL/UNKNOWN counts are assignment-level decisions across each "
            "profile's evaluated admissible assignments (for example A(6000+): 0 PASS / 814 "
            "FAIL / 6 UNKNOWN per profile). Guardrail-blocking certificates are scenario x "
            "profile selection-level records when no known assignment passes the guardrail "
            "(A(6000+): 32 scenario blocks per profile x 3 profiles = 96 certificates). They are "
            "different evaluation levels and predicates, not contradictory counts."
        ),
        "manifest_sha256": manifest_hash(suite),
        "profile_definitions_sha256": profile_definitions_sha256(),
        "profile_definitions": [
            {"profile_id": profile_id, "profile_digest": digest}
            for profile_id, digest in digests.items()
        ],
        "profile_digests": digests,
        "result_fingerprint": evaluation.result_fingerprint,
        "evaluation_code_revision": revision,
        "evaluation_code_dirty": revision.endswith("-dirty"),
        "provenance": provenance,
        "scenario_manifest": manifest_with_result,
        "manifest_sha256_verified": manifest_with_result["manifest_sha256"] == manifest_hash(suite),
        "frozen_baseline_verification": frozen,
        "synthetic_evaluation_summary": {
            "scenario_count": len(suite.records),
            "profile_count": len(evaluation.profiles),
            "evaluation_count": len(evaluation.records),
            "expected_evaluation_count": evaluation.expected_evaluation_count,
            "missing_evaluation_count": global_metrics["missing_evaluation_records"],
            "error_count": global_metrics["unexpected_evaluation_errors"],
            "unexplained_exclusions": global_metrics["unexplained_exclusions"],
            "exclusion_classification": global_metrics["exclusion_classification"],
            "exclusion_reasons": global_metrics["exclusion_reasons"],
            "strict_unknown_to_pass_violations": global_metrics[
                "strict_unknown_to_pass_violations"
            ],
            "unregistered_emitted_gap_codes": global_metrics["unregistered_emitted_gap_codes"],
            "profile_definition_drift": global_metrics["profile_definition_drift"],
            "optimality_status_counts": global_metrics["optimality_status_counts"],
            "total_admissible_assignments": global_metrics["total_admissible_assignments"],
            "result_fingerprint": evaluation.result_fingerprint,
        },
        "evaluations": list(evaluation.records),
        "evaluation_count": len(evaluation.records),
        "certificates": certificates,
        "tradeoff_certificates": certificates,
        "certificate_count": len(certificates),
        "gap_registry": gap_registry_artifact(),
        "evidence_map": evidence_map,
        "production_checklist": checklist,
        "production_decisions": checklist,
        "metrics": analysis["metrics"],
        "opportunity_cost": analysis["opportunity_cost"],
        "matched_pair_analysis": matched_pairs,
        "structural_coverage": structural,
        "comparison_with_frozen_observations": frozen_comparison,
        "limitations": {
            "required_sentence": REPORT_LIMITATION_SENTENCE,
            "not_independent_holdout": (
                "This is an independently constructed, protocol-frozen synthetic evaluation suite; "
                "it is not a real-task validation set and does not validate population behavior."
            ),
            "task_type_deferred": (
                "No task-type labels, task-type policies, heuristic minimum worker-fit thresholds "
                "or task-success calibration are defined or evaluated."
            ),
            "no_threshold_recommendation": (
                "No production threshold, floor, tolerance, default policy or GO/NO-GO is "
                "recommended; the evidence map rows remain Undecided."
            ),
            "evidence_scope": (
                "Opportunity cost is measured in worker-fit centi inside the declared frozen "
                "domain, not as the real-world monetary or quality value of assurance."
            ),
        },
        "report_limitation_sentence": REPORT_LIMITATION_SENTENCE,
        "reproduction": {
            "commands": [
                "uv run openhood scenario synthetic run --json",
                "uv run openhood scenario synthetic report --json",
                "uv run openhood scenario synthetic report",
                "uv run openhood scenario synthetic manifest --json",
            ],
            "tests": [
                "tests/test_synthetic_protocol.py",
                "tests/test_synthetic_suite.py",
                "tests/test_synthetic_gap_registry.py",
                "tests/test_synthetic_opportunity_cost.py",
                "tests/test_synthetic_metamorphic.py",
                "tests/test_synthetic_report.py",
            ],
            "determinism_note": (
                "Same frozen manifest and profiles produce the same canonical evaluation and "
                "result_fingerprint; evaluation requires no clock-dependent decision, network, or home write."
            ),
        },
    }
    return report


def _fmt(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _fmt_values(values: Sequence[Any]) -> str:
    if not values:
        return "-"
    return ", ".join(_fmt(value) for value in values)


def _markdown_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(cell) for cell in row) + " |")
    return lines


def format_synthetic_markdown(report: Mapping[str, Any]) -> str:
    """Render the 13-section PR-3 report in the frozen section order."""
    prov = report["provenance"]
    frozen = report["frozen_baseline_verification"]
    metrics = report["metrics"]
    global_metrics = metrics["global"]
    structural = report["structural_coverage"]
    opportunities = report["opportunity_cost"]
    opp_summary = opportunities["summary"]
    lines: list[str] = [
        f"# {report['report_title']}",
        "",
        f"**Status:** {report['status']}  ",
        f"**Suite:** `{report['suite_label']}`  ",
        f"**Protocol:** `{report['protocol_version']}`  ",
        f"**Protocol commit:** `{report['protocol_commit']}`  ",
        f"**Protocol SHA-256:** `{report['protocol_sha256']}`  ",
        f"**Superseded protocol (v1):** `{report['protocol_v1_version']}` at `{report['protocol_v1_commit']}` (`{report['protocol_v1_sha256']}`)  ",
        f"**Manifest SHA-256:** `{report['manifest_sha256']}`  ",
        f"**Profile definitions SHA-256:** `{report['profile_definitions_sha256']}`  ",
        f"**Result fingerprint:** `{report['result_fingerprint']}`  ",
        f"**Evaluation code revision:** `{report['evaluation_code_revision']}`"
        + (
            " (uncommitted evaluation-code changes; final artifact is regenerated after commit)"
            if report.get("evaluation_code_dirty")
            else ""
        ),
        "",
        "## 1. Scope and non-goals",
        "",
        f"This report is the lab-only PR-3 evaluation of the **{report['suite_label']}** "
        "(32 frozen scenarios × 12 frozen unique profiles = 384 evaluations). It measures "
        "profile behavior and gap-specific worker-fit opportunity cost within the frozen "
        "declared domain.",
        "",
        f"Required limitation sentence: **{report.get('report_limitation_sentence', REPORT_LIMITATION_SENTENCE)}**",
        "",
        "Non-goals: no production policy, no new threshold grid or threshold recommendation, no new "
        "objective or profile grid, no assurance-gap severity weighting/ranking, no composite utility, "
        "no task-type policy, no real task-quality claim, no production config/flag/fallback/schema/API "
        "change, and no change to frozen PR-1/PR-2 public contracts. The frozen 17-scenario PR-2 suite "
        "and the 32-scenario synthetic suite are reported separately and are never combined into a "
        "single success ratio.",
        "",
        "## 2. Frozen baseline verification",
        "",
        f"Canonical full-output comparison against the frozen PR-2 golden artifact: "
        f"`{frozen['golden_path']}` (source commit `{frozen['golden_source_commit']}`). "
        f"{frozen.get('golden_provenance_note', '')}",
        "",
        f"- Artifact is a verification snapshot, not a new golden: "
        f"**{_fmt(frozen.get('golden_not_a_new_golden'))}** "
        f"(source commit `{frozen['golden_source_commit']}`)",
        f"- Canonical full-output SHA-256 match: **{_fmt(frozen['canonical_full_output_match'])}** "
        f"(`{frozen['report_sha256']}`)",
        f"- Per-scenario analysis canonical hash match: **{_fmt(frozen['scenario_analysis_match'])}** "
        f"(mismatches: {frozen['mismatched_scenarios'] or '-'})",
        f"- Selection/guardrail canonical hash match: **{_fmt(frozen['selection_guardrail_match'])}** "
        f"(mismatches: {frozen['mismatched_selection_scenarios'] or '-'})",
        f"- All frozen invariants match: **{_fmt(frozen['all_invariants_match'])}**",
        f"- Frozen suite unchanged: **{_fmt(frozen['frozen_golden_unchanged'])}**",
        "",
    ]
    inv_rows = [
        (key, _fmt(item["expected"]), _fmt(item["actual"]), _fmt(item["match"]))
        for key, item in frozen["invariant_checks"].items()
    ]
    lines += _markdown_table(["Invariant", "Expected", "Actual", "Match"], inv_rows)
    lines += [
        "",
        "Frozen PR-2 remains 17 scenarios / 204 unique evaluations (plus 3 visible alias profiles) "
        "and is reported only as baseline verification; it is not merged with the synthetic 384.",
        "",
        "## 3. Synthetic protocol and provenance",
        "",
        f"- Suite version / schema: `{report['suite_version']}` / `{report['suite_schema_version']}`",
        f"- Protocol: `{report['protocol_version']}` at commit `{report['protocol_commit']}` "
        f"(`{prov['protocol_sha256']}`). {report['protocol_status_note']}",
        f"- Protocol v1.1 errata supersedes v1: v1 was `{report['protocol_v1_version']}` at commit "
        f"`{report['protocol_v1_commit']}` (`{report['protocol_v1_sha256']}`). v1 internal "
        "results are superseded and invalid; v1.1 is a corrected protocol frozen before "
        "publication after internal evaluation, not an independent preregistration.",
        "- Candidate semantics (v1.1): `candidate_topology` is pool composition, not role "
        "admissibility; every row in the attached provider pool is eligible for main, worker and "
        "reviewer roles. `declared_candidates` names designated seed rows only; selected roles may "
        "differ from the designated seeds.",
        f"- Designated-candidate note carried by every manifest record: {DESIGNATED_CANDIDATES_NOTE}",
        f"- Manifest SHA-256: `{prov['manifest_sha256']}`; profile definitions SHA-256: "
        f"`{prov['profile_definitions_sha256']}`",
        f"- Result fingerprint: `{prov['result_fingerprint']}`; evaluation code revision: "
        f"`{prov['evaluation_code_revision']}`; evaluation code dirty at run: "
        f"`{_fmt(prov.get('evaluation_code_dirty'))}`",
        "- Manifest is an explicit repository JSON file with 24 factorial cells "
        "(`factorial-template-v1`: 3×2×2×2 axes) and 4 matched evidence pairs "
        "(`pair-template-E1-v1`…`E4-v1`, 8 scenarios). No random sampling or seed is used.",
        "- Levels are input-side definitions only: candidate pool composition, model id/family "
        "relationship, documented bench vectors, price/list input, scenario window usage, "
        "subscription allowances and provider model lists. PR-2 regret values are not fixture inputs.",
        "- All 32 scenarios use `capability_mode=synthetic`, `web=false`, empty held/roles/fallbacks/"
        "fallback policy, `handover_stage=none`, and fixed `now=2026-12-30T12:00:00Z`.",
        "- Synthetic model IDs use a separate family prefix namespace and are materialized directly "
        "as `ModelSpec(synthetic=True, bench_source='synthetic-scenario', evidence=(...))`; production "
        "providers/models/snapshot/lab records are not used and default `scenario list/run` do not see them.",
        "- Provenance flags: `no_production_records=true`, `no_frozen_scenario_copy=true`, "
        "`regret_values_not_inputs=true`, generator version `synthetic-suite-v1`.",
        "",
        "## 4. Structural coverage",
        "",
        f"- Manifest size: **{structural['scenario_count']}**; unique IDs: "
        f"**{structural['unique_scenario_ids']}**; factorial cells: "
        f"**{structural['main_factorial_cells']}/24**; matched pairs: **{structural['matched_pairs']}** "
        f"(**{structural['evidence_pair_scenarios']}** scenarios)",
        f"- Synthetic structural fingerprints: unique **{structural['unique_structural_fingerprints_synthetic']}/32**; "
        f"intra-suite exact duplicates: **{structural['intra_suite_exact_structural_duplicates']}**",
        f"- Frozen 17 structural fingerprints: unique **{structural['unique_structural_fingerprints_frozen']}/17**; "
        f"exact duplicates vs frozen suite: **{structural['frozen_exact_structural_duplicates']}**",
        f"- Zero exact structural duplicate gate: **{_fmt(structural['zero_exact_structural_duplicate'])}**",
        f"- Profile count: **{structural['profile_count']}**; profile definition drift: "
        f"**{structural['profile_definition_drift']}** "
        f"(mismatched profile ids: {structural['profile_definition_drift_details']['mismatched_profile_ids'] or '-'}; "
        "compared manifest-declared digests against current profile_definition_digests())",
        f"- Input fingerprint count (unique): **{structural['input_fingerprints_unique']}/32**; "
        f"input fingerprint count value: **{structural['input_fingerprint_count']}**",
        f"- {structural['structural_similarity_note']}",
        f"- Synthetic model-count distribution: {structural['synthetic_model_count_distribution']}; "
        f"frozen model-count distribution: {structural['frozen_model_count_distribution']}",
        f"- Synthetic provider-count distribution: {structural['synthetic_provider_count_distribution']}",
        "",
        "## 5. Profile-by-profile results",
        "",
        "Layer A reports each of the 12 frozen unique profiles separately; no profile ranking or "
        "composite success ratio is produced. Every delta/comparison record carries target, explicit "
        "`reference_type`/`reference_id` (`legacy_reference`, `profile:L`, `profile:K`, or the named "
        "boundary/constraint), `suite`, `scenario_set`, eligible denominator, exclusions, direction "
        "and unit.",
        "",
    ]
    profile_rows: list[list[Any]] = []
    for profile_id in [p.profile_id for p in crew_tradeoff.UNIQUE_PROFILES]:
        pm = metrics["profiles"][profile_id]
        counts = pm["outcome_counts"]["counts"]
        dist = pm["worker_fit_distribution"]["distribution"]
        profile_rows.append(
            [
                f"`{profile_id}`",
                counts["FEASIBLE"],
                counts["DEGRADED"],
                counts["BASE_INFEASIBLE"],
                counts["INSUFFICIENT_EVIDENCE"],
                counts["NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"],
                pm["selection_blocked"]["total"],
                dist["min"],
                dist["median"],
                dist["max"],
                pm["selected_assignment_difference_vs_profile_L"]["differing_scenario_count"],
                pm["worker_fit_regret"]["positive_regret_count"],
                pm["worker_fit_regret"]["eligible_denominator_count"],
                pm["enumeration_optimality"]["optimality_status_counts"]["PROVEN"],
                pm["enumeration_optimality"]["optimality_status_counts"]["NOT_APPLICABLE"],
                pm["enumeration_optimality"]["optimality_status_counts"]["NOT_PROVEN"],
            ]
        )
    lines += _markdown_table(
        [
            "Profile",
            "Sel F",
            "Sel D",
            "Base I",
            "Evidence blocked",
            "Guardrail blocked",
            "Blocked total",
            "Min fit",
            "Median fit",
            "Max fit",
            "Diff vs L",
            "Positive regret",
            "Regret denom",
            "PROVEN",
            "NOT_APPLICABLE",
            "NOT_PROVEN",
        ],
        profile_rows,
    )
    raw_rows: list[list[Any]] = []
    for profile_id in [p.profile_id for p in crew_tradeoff.UNIQUE_PROFILES]:
        pm = metrics["profiles"][profile_id]
        fit_dist = pm["worker_fit_distribution"]["distribution"]
        regret_dist = pm["worker_fit_regret"]["regret_distribution"]
        raw_rows.append(
            [
                f"`{profile_id}`",
                _fmt_values(fit_dist["raw"]),
                fit_dist["min"],
                fit_dist["median"],
                fit_dist["max"],
                _fmt_values(regret_dist["raw"]),
                regret_dist["min"],
                regret_dist["median"],
                regret_dist["max"],
                f"{pm['worker_fit_regret']['positive_regret_count']}/{pm['worker_fit_regret']['eligible_denominator_count']}",
                pm["worker_fit_distribution"]["unknown_selected_count"],
            ]
        )
    lines += [
        "",
        "Raw selected worker-fit and worker-fit regret distributions (centi; worst = maximum):",
        "",
    ]
    lines += _markdown_table(
        [
            "Profile",
            "Raw selected worker-fit centi",
            "Fit min",
            "Fit median",
            "Fit max",
            "Raw regret centi",
            "Regret min",
            "Regret median",
            "Worst regret (max)",
            "Positive regret / denom",
            "Unknown selected fit",
        ],
        raw_rows,
    )
    lines += [
        "",
        f"- Global synthetic counts: expected evaluations **{global_metrics['expected_evaluation_count']}**, "
        f"present **{global_metrics['evaluation_count']}**, missing **{global_metrics['missing_evaluation_records']}**, "
        f"errors **{global_metrics['unexpected_evaluation_errors']}**, unexplained exclusions "
        f"**{global_metrics['unexplained_exclusions']}** (derived from expected-vs-record/error ledger; "
        f"exclusion reasons/counts: {global_metrics['exclusion_reasons'] or {}})",
        f"- Total admissible assignments (experiment output, not preset): "
        f"**{global_metrics['total_admissible_assignments']}**; search-complete scenarios: "
        f"**{global_metrics['search_complete_scenarios']}/32**; base-infeasible scenarios: "
        f"**{global_metrics['base_infeasible_scenarios']}**",
        f"- Optimality status (derived; existing `optimality_proven` field preserved): "
        f"{global_metrics['optimality_status_counts']}",
        f"- Strict UNKNOWN→PASS violations: **{global_metrics['strict_unknown_to_pass_violations']}**; "
        f"unregistered emitted gap codes: **{global_metrics['unregistered_emitted_gap_codes'] or 0}**; "
        f"profile definition drift: **{global_metrics['profile_definition_drift']}**",
        "- Worker-fit regret is reported as exact when search is complete and evidence known, otherwise "
        "best-known; null is never zero. Selected assignment difference is a descriptive change count, "
        "not a success metric. The raw, minimum, median, maximum and worst values above are small "
        "synthetic groups; no statistical significance or population estimate is claimed.",
        f"- Profile comparison interpretation (required): {report['profile_comparison_note']}",
        "",
        "## 6. Gap-specific opportunity costs",
        "",
        f"Reference: `profile:W` — {opportunities['reference_profile_semantics']}",
        "",
        f"- Records: **{opp_summary['total_records']}** across cost scopes `unconstrained` and "
        f"`non_increasing`; exact=true **{opp_summary['exact_true']}**, exact=false "
        f"**{opp_summary['exact_false']}**; witness validation all valid: "
        f"**{_fmt(opportunities['witness_validation']['all_valid'])}**",
        f"- Outcome classes per cost scope: {opp_summary['by_cost_scope_and_outcome_class']}",
        f"- Gap-code × scope counts: {opp_summary['gap_code_by_scope_counts']}",
        f"- `same_model_critical_roles` by scope/outcome: "
        f"{opp_summary['same_model_critical_roles_by_scope_outcome']}",
        f"- Signed delta distributions (centi, reference minus best alternative): "
        f"{opp_summary['delta_distribution_by_scope_and_class']}",
        f"- Measurement scope note: {opp_summary['note']}",
        f"- Interpretation limit (required): {report['opportunity_interpretation_note']}",
        f"- Structural unreachability note (required): {opportunities['structural_unreachability_note']}",
        f"- Structurally unreachable classes for reference W: "
        f"{opportunities['structurally_unreachable_classes']}; observed zero counts for these classes "
        "are a theorem, not an empirical finding; both classes remain contract-defined and "
        "oracle-tested.",
        "",
    ]
    witness_rows = [
        [
            item["scenario_id"],
            item["target_gap_code"],
            item["cost_scope"],
            item["outcome_class"],
            item["delta_centi"],
            item["best_alt_fit_centi"],
            item["exact"],
            item["witness_kind"],
        ]
        for item in opp_summary["witness_examples"]
    ]
    if witness_rows:
        lines += _markdown_table(
            [
                "Scenario",
                "Gap",
                "Cost scope",
                "Outcome class",
                "Delta centi",
                "Best alt fit",
                "Exact",
                "Witness kind",
            ],
            witness_rows,
        )
    else:
        lines.append("No exact opportunity-cost witness examples were produced.")
    lines += [
        "",
        "Alternative exclusions add up to reported counts: target gap present, added gap, unknown "
        "worker-fit evidence, unknown/incomparable cost, cost above reference, and incomplete domain. "
        "No alternative means no comparable alternative (not infinite regret); unknown evidence never "
        "becomes zero loss; added gaps are never free improvement; cost scopes are never mixed.",
        "",
        "## 7. Unknown evidence and blocking",
        "",
    ]
    blocking_rows: list[list[Any]] = []
    for profile_id in [p.profile_id for p in crew_tradeoff.UNIQUE_PROFILES]:
        pm = metrics["profiles"][profile_id]
        gd = pm["guardrail_decisions"]
        unk = pm["worker_fit_unknown"]
        blocking_rows.append(
            [
                f"`{profile_id}`",
                pm["selection_blocked"]["total"],
                pm["selection_blocked"]["reasons"]["base_infeasible"],
                pm["selection_blocked"]["reasons"]["insufficient_evidence"],
                pm["selection_blocked"]["reasons"]["guardrail_blocked"],
                pm["selection_blocked"]["reasons"]["unresolved_incomplete"],
                unk["selected_with_unknown_worker_fit"],
                unk["total_unknown_worker_fit_assignments"],
                gd.get("PASS"),
                gd.get("FAIL"),
                gd.get("UNKNOWN"),
            ]
        )
    lines += _markdown_table(
        [
            "Profile",
            "Blocked total",
            "Base infeasible",
            "Evidence blocked",
            "Guardrail blocked",
            "Incomplete",
            "Selected unknown fit",
            "Unknown fit assignments",
            "Guardrail PASS",
            "Guardrail FAIL",
            "Guardrail UNKNOWN",
        ],
        blocking_rows,
    )
    lines += [
        "",
        f"- Synthetic scenarios with unknown worker-fit assignments: "
        f"**{sum(1 for item in metrics['scenarios'] if item['unknown_worker_fit_assignment_count'] > 0)}/32**; "
        f"total unknown worker-fit assignments: **{sum(item['unknown_worker_fit_assignment_count'] for item in metrics['scenarios'])}**; "
        f"unknown cost assignments: **{sum(item['unknown_cost_assignment_count'] for item in metrics['scenarios'])}**; "
        f"incomparable cost assignments: **{sum(item['incomparable_cost_assignment_count'] for item in metrics['scenarios'])}**",
        "- Guardrail decisions are three-valued PASS/FAIL/UNKNOWN; UNKNOWN is never silently promoted to PASS, "
        "and blocking is reported separately from outcome and is not selection success.",
        f"- Decision-level interpretation (required): {report['guardrail_decision_level_note']}",
        "- `quota_unreadable` is a listed-row evidence flag, not a gap code; `unknown_cost_roles` and "
        "`unscored_required_roles` are objective counters, not gap codes.",
        "",
        "## 8. Matched-pair analysis",
        "",
        "Each pair changes exactly one atomic evaluation-relevant input path; cosmetic labels and "
        "derived evidence are separate. Derived effects listed in the manifest are report metadata.",
        "",
    ]
    pair_rows: list[list[Any]] = []
    for pair in report["matched_pair_analysis"]["pairs"]:
        pair_rows.append(
            [
                pair["pair_id"],
                pair["control_id"],
                pair["intervention_id"],
                pair["changed_input_path"],
                pair["changed_input_paths_diff"],
                pair["matches_exactly_one_path"],
                pair["control_evidence_availability"],
                pair["intervention_evidence_availability"],
                pair["outcome_changed_profile_count"],
                pair["worker_fit_changed_profile_count"],
            ]
        )
    lines += _markdown_table(
        [
            "Pair",
            "Control",
            "Intervention",
            "Changed path",
            "Diff paths",
            "Single-path match",
            "Control evidence",
            "Intervention evidence",
            "Outcome-changed profiles",
            "Worker-fit-changed profiles",
        ],
        pair_rows,
    )
    for pair in report["matched_pair_analysis"]["pairs"]:
        lines.append("")
        lines.append(f"- `{pair['pair_id']}` atomic scope: {pair['atomic_change_scope']}")
        lines.append(f"  Derived effects: {'; '.join(pair['derived_effects']) or '-'}")
    lines += [
        "",
        "## 9. Comparison with frozen observations",
        "",
        report["comparison_with_frozen_observations"]["note"],
        "",
    ]
    comp = report["comparison_with_frozen_observations"]
    fo = comp["frozen_observations"]
    so = comp["synthetic_observations"]
    comp_rows = [
        ["Suite", fo["suite"], so["suite"]],
        ["Scenarios", fo["scenario_count"], so["scenario_count"]],
        ["Unique evaluations", fo["unique_evaluations"], so["unique_evaluations"]],
        ["Legacy reference outcomes", fo["legacy_reference_outcomes"], None],
        ["L outcomes", fo["L_outcomes"], so["L_outcomes"]],
        ["Complete enumeration", fo["complete_enumeration"], so["complete_enumeration"]],
        [
            "Total admissible assignments",
            fo["total_admissible_assignments"],
            so["total_admissible_assignments"],
        ],
        [
            "Unknown worker-fit assignments",
            fo["unknown_worker_fit_assignments"],
            so["unknown_worker_fit_assignments"],
        ],
        [
            "DEGRADED→FEASIBLE transitions (L vs legacy reference)",
            fo["degraded_to_feasible_transitions"],
            so["L_transitions_vs_legacy_reference"]["transitions"],
        ],
        [
            "L positive regret count / denominator",
            fo["positive_exact_minimum_regret"],
            f"{so['L_worker_fit_regret']['positive_count']}/{so['L_worker_fit_regret']['denominator']}",
        ],
        [
            "L reaches best-known feasible",
            fo["L_reaches_best_known_feasible"],
            so["L_reaches_best_known_feasible"],
        ],
        ["Objective-selection gap", fo["objective_selection_gap"], so["objective_selection_gap"]],
        ["L vs K selection differences", fo["L_vs_K_difference_scenarios"], None],
    ]
    lines += _markdown_table(
        ["Observation", "Frozen PR-2 (17 scenarios)", "Synthetic v1 (32 scenarios)"], comp_rows
    )
    lines += [
        "",
        "These suites differ in scenario count and design; side-by-side values are descriptive only, "
        "not a paired delta, not a replication claim, and not a combined success rate. Frozen results "
        "are baseline verification only; the new results are the separate 384 synthetic evaluations.",
        "",
        "## 10. Evidence limitations",
        "",
        f"**{REPORT_LIMITATION_SENTENCE}**",
        "",
        "- This is an independently constructed, protocol-frozen synthetic evaluation suite, not a "
        "real-task validation set and not a population-valid sample.",
        "- Worker role-fit is a declared scoring proxy; higher worker role-fit is not measured task "
        "success or output quality. Synthetic model facts are illustrative, not third-party verified.",
        "- Task-type policies, task-type labels and heuristic minimum worker-fit thresholds are "
        "deferred; no task-success calibration data is available in PR-3.",
        "- Opportunity cost is a measurement inside the frozen declared domain in centi units, not the "
        "real-world assurance benefit or a monetary/quality equivalent.",
        "- Small synthetic groups do not support statistical significance or population estimates; "
        "raw, minimum, median and maximum values are reported together without hiding worst cases.",
        "- Unknown/null values are never zero, free, floor, PASS or FAIL. Evidence map decisions remain "
        "Undecided because they require product risk tolerance and real task-outcome evidence.",
        "- No production threshold or default policy is recommended; no promotional conclusion is "
        "drawn for any profile, including A(4000).",
        "",
        "## 11. Open product decisions",
        "",
        f"Version: `{report['evidence_map']['version']}`. Decision status remains `Undecided` "
        "(an open decision is not a failure):",
        "",
    ]
    ev_rows = [
        [
            row["question"],
            row["current_evidence"],
            row["missing_evidence"],
            row["decision_status"],
        ]
        for row in report["evidence_map"]["rows"]
    ]
    lines += _markdown_table(
        ["Product question", "Current evidence", "Missing evidence", "Decision status"], ev_rows
    )
    lines += [
        "",
        report["evidence_map"]["evidence_vs_preference_boundary"],
        "No weighted score, composite utility, policy ranking, threshold recommendation, default policy "
        "candidate, Pareto winner claim or automatic GO/NO-GO is produced.",
        "",
        "## 12. Production compatibility considerations",
        "",
        "PR-3 makes no production behavior, config, flag, default, fallback, import-chain, schema or "
        "API change. The ten checklist topics are:",
        "",
    ]
    check_rows = [
        [
            item["topic"],
            item["pr3_delivery"],
            item["current_behavior_reference"],
        ]
        for item in report["production_checklist"]
    ]
    lines += _markdown_table(["Topic", "PR-3 delivery", "Current behavior / reference"], check_rows)
    lines += [
        "",
        "Additional requirements: no new config key, no production feature flag, no new default, no "
        "new fallback, no production import of lab modules, no production schema change, and no "
        "unused production abstraction. Rollback and observability needs are recorded per topic.",
        "",
        "## 13. Reproduction instructions",
        "",
        "Run from the repository root (all commands are lab-only and require no network, no LLM and "
        "no writes under `~/.openhood`):",
        "",
        "```bash",
        "uv run openhood scenario synthetic run --json",
        "uv run openhood scenario synthetic report --json",
        "uv run openhood scenario synthetic report",
        "uv run openhood scenario synthetic manifest --json",
        "```",
        "",
        "Targeted tests: `uv run pytest tests/test_synthetic_protocol.py tests/test_synthetic_suite.py "
        "tests/test_synthetic_gap_registry.py tests/test_synthetic_opportunity_cost.py "
        "tests/test_synthetic_metamorphic.py tests/test_synthetic_report.py tests/test_synthetic_isolation.py`",
        "",
        f"Expected identity: protocol commit `{report['protocol_commit']}`, protocol SHA-256 "
        f"`{report['protocol_sha256']}`, manifest SHA-256 `{report['manifest_sha256']}`, profile "
        f"definitions SHA-256 `{report['profile_definitions_sha256']}`, result fingerprint "
        f"`{report['result_fingerprint']}`. Running the same frozen inputs twice produces the same "
        "canonical evaluation and result fingerprint.",
        "",
        "Frozen PR-2 remains separately reproducible with `uv run openhood scenario tradeoff --json`; "
        "default `openhood scenario list/run` outputs are unchanged.",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "PRODUCTION_CHECKLIST",
    "REPORT_LIMITATION_SENTENCE",
    "REPORT_SCHEMA_VERSION",
    "REPORT_TITLE",
    "STATUS",
    "SUITE_LABEL",
    "evaluation_code_revision",
    "evaluations_artifact",
    "format_synthetic_markdown",
    "gap_registry_artifact",
    "manifest_artifact",
    "production_checklist",
    "structural_coverage",
    "synthetic_report",
]
