# ruff: noqa: E501
"""PR-3 report artifact, 13-section Markdown, limitations and provenance tests."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from openhood.core import crew_tradeoff
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.scenario.synthetic import manifest as m
from openhood.scenario.synthetic.evidence_map import EVIDENCE_MAP_VERSION
from openhood.scenario.synthetic.report import (
    REPORT_LIMITATION_SENTENCE,
    SUITE_LABEL,
    format_synthetic_markdown,
    structural_coverage,
    synthetic_report,
)

EXPECTED_SECTIONS = [
    "## 1. Scope and non-goals",
    "## 2. Frozen baseline verification",
    "## 3. Synthetic protocol and provenance",
    "## 4. Structural coverage",
    "## 5. Profile-by-profile results",
    "## 6. Gap-specific opportunity costs",
    "## 7. Unknown evidence and blocking",
    "## 8. Matched-pair analysis",
    "## 9. Comparison with frozen observations",
    "## 10. Evidence limitations",
    "## 11. Open product decisions",
    "## 12. Production compatibility considerations",
    "## 13. Reproduction instructions",
]

FORBIDDEN_PROMOTIONAL = (
    "better model",
    "higher task quality",
    "safer crew",
    "more capable worker",
    "production-ready",
    "optimal product objective",
    "recommended threshold",
)
FORBIDDEN_SUITE_NAMING = (
    "independent holdout",
    "out-of-sample",
    "population sample",
)

COMPARISON_FIELDS = {
    "target",
    "reference_type",
    "reference_id",
    "suite",
    "scenario_set",
    "eligible_denominator",
    "exclusions",
    "direction",
    "unit",
}


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    return synthetic_report()


@pytest.fixture(scope="module")
def markdown(report: dict[str, Any]) -> str:
    return format_synthetic_markdown(report)


def _walk_keys(value: Any) -> list[str]:
    from typing import cast

    keys: list[str] = []
    if isinstance(value, dict):
        for key, item in cast(dict[Any, Any], value).items():
            keys.append(str(key))
            keys.extend(_walk_keys(item))
    elif isinstance(value, list):
        for item in cast(list[Any], value):
            keys.extend(_walk_keys(item))
    return keys


def test_markdown_13_sections_in_exact_order(markdown: str) -> None:
    headings = [line for line in markdown.splitlines() if line.startswith("## ")]
    assert headings == EXPECTED_SECTIONS
    positions = [markdown.index(section) for section in EXPECTED_SECTIONS]
    assert positions == sorted(positions)


def test_provenance_hashes_and_separate_suites(report: dict[str, Any]) -> None:
    provenance = report["provenance"]
    base = Path(__file__).resolve().parents[1] / "reports" / "crew-optimizer-pr3-2026-12-30"
    protocol_file = base / "protokol-v1.1.md"
    protocol_v1_file = base / "protokol.md"
    assert report["protocol_version"] == "crew-optimizer-pr3-protocol-v1.1"
    assert report["protocol_commit"] == "6c7efe0"
    assert provenance["protocol_version"] == "crew-optimizer-pr3-protocol-v1.1"
    assert provenance["protocol_commit"] == "6c7efe0"
    assert provenance["protocol_sha256"] == hashlib.sha256(protocol_file.read_bytes()).hexdigest()
    assert report["protocol_v1_version"] == "crew-optimizer-pr3-protocol-v1"
    assert report["protocol_v1_commit"] == "3fda3c9"
    assert provenance["protocol_v1_commit"] == "3fda3c9"
    assert (
        provenance["protocol_v1_sha256"]
        == hashlib.sha256(protocol_v1_file.read_bytes()).hexdigest()
    )
    suite = m.load_suite()
    assert provenance["manifest_sha256"] == m.manifest_hash(suite)
    assert report["manifest_sha256"] == m.manifest_hash(suite)
    assert report["manifest_sha256_verified"] is True
    assert provenance["profile_definitions_sha256"] == m.profile_definitions_sha256()
    assert len(provenance["profile_digests"]) == 12
    assert provenance["profile_digests"] == m.profile_definition_digests()
    assert report["profile_definitions"] and len(report["profile_definitions"]) == 12
    assert len(provenance["result_fingerprint"]) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", provenance["result_fingerprint"])
    assert provenance["suite_version"] == "synthetic-suite-v1"
    assert provenance["schema_version"] == "synthetic-report-schema-v1"
    assert provenance["evaluation_code_revision"]
    assert provenance["evaluation_code_revision"] != "3fda3c9"
    assert re.fullmatch(
        r"[0-9a-f]{7,}(-dirty)?|unavailable", provenance["evaluation_code_revision"]
    )
    assert provenance["evaluation_code_dirty"] == provenance["evaluation_code_revision"].endswith(
        "-dirty"
    )
    assert len(report["evaluations"]) == 384
    assert report["evaluation_count"] == 384
    assert report["scenario_manifest"]["result_fingerprint"] == provenance["result_fingerprint"]
    assert len(report["scenario_manifest"]["scenarios"]) == 32
    assert len(report["scenario_manifest"]["profile_definitions"]) == 12
    # Frozen 204 and synthetic 384 remain separate; no combined success ratio key.
    frozen = report["frozen_baseline_verification"]
    assert frozen["frozen_scenarios"] == 17
    assert frozen["frozen_unique_evaluations"] == 204
    assert frozen["golden_source_commit"] == "69ac163"
    assert frozen["golden_not_a_new_golden"] is True
    assert report["synthetic_evaluation_summary"]["scenario_count"] == 32
    assert report["synthetic_evaluation_summary"]["evaluation_count"] == 384
    keys = _walk_keys(report)
    assert not any("success_rate" in key or "success_ratio" in key for key in keys)
    assert not any("combined" in key.lower() and "rate" in key.lower() for key in keys)


def test_layer_a_profile_comparison_records_have_explicit_fields(
    report: dict[str, Any],
) -> None:
    profiles = report["metrics"]["profiles"]
    assert len(profiles) == 12
    assert set(profiles) == {profile.profile_id for profile in crew_tradeoff.UNIQUE_PROFILES}
    for profile_id, metrics in profiles.items():
        assert metrics["profile_id"] == profile_id
        assert len(metrics["profile_digest"]) == 64
        for key in (
            "outcome_counts",
            "selection_blocked",
            "transitions_vs_legacy_reference",
            "transitions_vs_profile_L",
            "worker_fit_regret",
            "gap_change_vs_legacy_reference",
            "gap_change_vs_profile_L",
            "cost_delta_vs_legacy_reference",
            "cost_delta_vs_profile_L",
            "guardrail_decisions",
            "enumeration_optimality",
            "selected_assignment_difference_vs_profile_L",
            "selected_assignment_difference_vs_legacy_reference",
            "worker_fit_distribution",
            "worker_fit_unknown",
        ):
            assert key in metrics, (profile_id, key)
            record = metrics[key]
            assert set(record) >= COMPARISON_FIELDS, (profile_id, key, record.keys())
        assert metrics["transitions_vs_legacy_reference"]["reference_type"] == "legacy_reference"
        assert metrics["transitions_vs_legacy_reference"]["reference_id"] == "legacy_reference"
        assert metrics["transitions_vs_profile_L"]["reference_type"] == "profile:L"
        assert metrics["transitions_vs_profile_L"]["reference_id"] == "L"
        assert metrics["gap_change_vs_legacy_reference"]["reference_type"] == "legacy_reference"
        assert metrics["gap_change_vs_profile_L"]["reference_type"] == "profile:L"
        assert metrics["worker_fit_regret"]["reference_type"] == "best_known_admissible_boundary"
        assert metrics["worker_fit_regret"]["unit"] == "centi"
        assert metrics["worker_fit_distribution"]["unit"] == "centi"
        assert metrics["selection_blocked"]["eligible_denominator_count"] == 32
        assert (
            metrics["outcome_counts"]["counts"]["FEASIBLE"]
            + metrics["outcome_counts"]["counts"]["DEGRADED"]
            + metrics["selection_blocked"]["total"]
            == 32
        )
        assert metrics["enumeration_optimality"]["optimality_status_counts"]["PROVEN"] == 32
    # L and K are distinct targets; neither replaces legacy_reference.
    l_metrics = profiles["L"]
    k_metrics = profiles["K"]
    assert l_metrics["evidence_mode"] == "legacy"
    assert k_metrics["evidence_mode"] == "known_required"
    assert l_metrics["profile_digest"] != k_metrics["profile_digest"]
    assert l_metrics["transitions_vs_profile_L"]["delta"] == {"FEASIBLE": 0, "DEGRADED": 0}
    global_metrics = report["metrics"]["global"]
    assert global_metrics["evaluation_count"] == 384
    assert global_metrics["missing_evaluation_records"] == 0
    assert global_metrics["unexpected_evaluation_errors"] == 0
    assert global_metrics["unexplained_exclusions"] == 0
    assert global_metrics["exclusion_classification"]["recorded_valid_slots"] == 384
    assert global_metrics["exclusion_reasons"] == {}
    assert global_metrics["strict_unknown_to_pass_violations"] == 0
    assert global_metrics["unregistered_emitted_gap_codes"] == []
    assert global_metrics["profile_definition_drift"] == 0
    assert global_metrics["optimality_status_counts"] == {
        "PROVEN": 384,
        "NOT_APPLICABLE": 0,
        "NOT_PROVEN": 0,
    }


def test_layer_b_certificates_and_layer_c_evidence_map(report: dict[str, Any]) -> None:
    certificates = report["certificates"]
    assert certificates
    assert report["tradeoff_certificates"] == certificates
    required = {
        "certificate_type",
        "scenario_id",
        "reference_type",
        "reference_id",
        "chosen_assignment",
        "rejected_assignment",
        "worker_fit_delta_centi",
        "cost_comparable",
        "gaps_removed",
        "gaps_added",
        "before_gap_set",
        "after_gap_set",
        "lower_loss_comparable_alternative_exists",
        "minimum_loss_exact",
        "guardrail_blocked",
        "guardrail_blocking_reason",
        "open_product_preference",
        "utility_or_ranking",
    }
    for certificate in certificates:
        assert required <= set(certificate)
        assert certificate["utility_or_ranking"] is None
        assert certificate["open_product_preference"]
        assert certificate["reference_type"] in ("profile:L", "profile:W")
    assert any(c["certificate_type"] == "guardrail_blocking" for c in certificates)
    assert any(c["certificate_type"] == "selection_difference" for c in certificates)
    assert any(c["certificate_type"] == "gap_opportunity_cost" for c in certificates)
    for certificate in certificates:
        if certificate["certificate_type"] == "guardrail_blocking":
            assert certificate["guardrail_blocked"] is True
            reason = certificate["guardrail_blocking_reason"]
            assert reason and "semantics" in reason
            assert reason["kind"] in ("absolute", "relative", "evidence")
        if certificate["certificate_type"] == "gap_opportunity_cost":
            assert certificate["outcome_class"] in (
                "POSITIVE_FIT_LOSS",
                "ZERO_FIT_LOSS",
                "FIT_IMPROVEMENT_AVAILABLE",
            )
            assert certificate["minimum_loss_exact"] is True
            assert certificate["utility_or_ranking"] is None

    evidence = report["evidence_map"]
    assert evidence["version"] == EVIDENCE_MAP_VERSION
    assert len(evidence["rows"]) >= 6
    for row in evidence["rows"]:
        assert row["decision_status"] == "Undecided"
        assert row["question"]
        assert row["current_evidence"]
        assert row["missing_evidence"]
    assert evidence["ranking_or_utility"] is None
    assert evidence["recommended_threshold"] is None


def test_opportunity_cost_section_data(report: dict[str, Any]) -> None:
    opportunity = report["opportunity_cost"]
    assert opportunity["reference_profile_id"] == "W"
    assert (
        "worker_fit_first" in opportunity["reference_profile_semantics"]
        or "W" in opportunity["reference_profile_semantics"]
    )
    summary = opportunity["summary"]
    assert summary["total_records"] == len(opportunity["records"])
    assert summary["total_records"] > 0
    assert set(summary["by_cost_scope_and_outcome_class"]) == {
        "unconstrained",
        "non_increasing",
    }
    for _scope, counts in summary["by_cost_scope_and_outcome_class"].items():
        assert set(counts) == {
            "NOT_APPLICABLE",
            "INCOMPLETE_DOMAIN",
            "UNKNOWN_EVIDENCE",
            "NO_COMPARABLE_ALTERNATIVE",
            "FIT_IMPROVEMENT_AVAILABLE",
            "ZERO_FIT_LOSS",
            "POSITIVE_FIT_LOSS",
        }
        assert all(value >= 0 for value in counts.values())
    assert opportunity["witness_validation"]["all_valid"] is True
    assert opportunity["witness_validation"]["invalid_records"] == []
    assert summary["exact_true"] + summary["exact_false"] == summary["total_records"]
    assert "real" in summary["note"].lower() and "assurance" in summary["note"].lower()
    for record in opportunity["records"]:
        assert record["cost_scope"] in ("unconstrained", "non_increasing")
        assert "comparison_domain" in record and record["comparison_domain"] == "C_s"
        if record["exact"]:
            assert record["witness_assignment"] is not None
            assert record["delta_centi"] is not None
        else:
            assert record["delta_centi"] is None


def test_matched_pair_analysis(report: dict[str, Any]) -> None:
    pairs = report["matched_pair_analysis"]["pairs"]
    assert len(pairs) == 4
    for pair in pairs:
        assert pair["matches_exactly_one_path"] is True
        assert len(pair["changed_input_paths_diff"]) == 1
        assert pair["changed_input_path"] == pair["changed_input_paths_diff"][0]
        assert pair["atomic_change_scope"]
        assert pair["derived_effects"]
        assert pair["control_evidence_availability"] != pair["intervention_evidence_availability"]
        assert len(pair["profile_results"]) == 12
        for row in pair["profile_results"]:
            assert "outcome_changed" in row and "worker_fit_changed" in row


def test_structural_coverage_and_frozen_comparison(report: dict[str, Any]) -> None:
    structural = report["structural_coverage"]
    assert structural["scenario_count"] == 32
    assert structural["unique_scenario_ids"] == 32
    assert structural["main_factorial_cells"] == 24
    assert structural["matched_pairs"] == 4
    assert structural["evidence_pair_scenarios"] == 8
    assert structural["intra_suite_exact_structural_duplicates"] == 0
    assert structural["frozen_exact_structural_duplicates"] == 0
    assert structural["zero_exact_structural_duplicate"] is True
    assert structural["profile_count"] == 12
    assert structural["profile_definition_drift"] == 0
    comparison = report["comparison_with_frozen_observations"]
    assert comparison["separate_suites"] == ["frozen-pr2-17", "synthetic-suite-v1"]
    assert comparison["comparison_is_descriptive"] is True
    assert comparison["frozen_observations"]["scenario_count"] == 17
    assert comparison["synthetic_observations"]["scenario_count"] == 32
    assert "not a paired delta" in comparison["note"] or "descriptive only" in comparison["note"]
    assert "combined" in comparison["note"] and "success" in comparison["note"]


def test_profile_definition_drift_compares_manifest_declared_to_current() -> None:
    suite = m.load_suite()
    assert m.profile_definition_drift(suite)["drift"] == 0
    tampered_manifest = copy.deepcopy(dict(suite.manifest))
    first = tampered_manifest["profile_definitions"][0]
    tampered_manifest["profile_definitions"][0] = {
        **first,
        "profile_digest": "0" * 64,
    }
    tampered = m.SyntheticSuite(tampered_manifest, suite.path)
    drift = m.profile_definition_drift(tampered)
    assert drift["drift"] == 1
    assert drift["mismatched_profile_ids"] == [first["profile_id"]]
    coverage = structural_coverage(tampered)
    assert coverage["profile_definition_drift"] == 1
    assert coverage["profile_definition_drift_details"]["mismatched_profile_ids"] == [
        first["profile_id"]
    ]


def test_markdown_surfaces_raw_worker_fit_regret_and_worst_values(
    report: dict[str, Any], markdown: str
) -> None:
    assert "Raw selected worker-fit centi" in markdown
    assert "Raw regret centi" in markdown
    assert "Worst regret (max)" in markdown
    for profile_id in ("L", "W", "K"):
        pm = report["metrics"]["profiles"][profile_id]
        fit_raw = pm["worker_fit_distribution"]["distribution"]["raw"]
        regret_raw = pm["worker_fit_regret"]["regret_distribution"]["raw"]
        assert fit_raw and regret_raw
        assert ", ".join(str(value) for value in fit_raw) in markdown
        assert ", ".join(str(value) for value in regret_raw) in markdown
        assert str(pm["worker_fit_regret"]["regret_distribution"]["max"]) in markdown


def test_opportunity_cost_structural_unreachability_note(
    report: dict[str, Any], markdown: str
) -> None:
    opportunity = report["opportunity_cost"]
    note = opportunity["structural_unreachability_note"]
    assert note == opportunity["summary"]["structural_unreachability_note"]
    lower = note.lower()
    assert "profile w" in lower or "reference w" in lower or " w " in lower
    assert "zero_fit_loss" in lower and "fit_improvement_available" in lower
    assert "structurally unreachable" in lower
    assert "theorem" in lower and "empirical" in lower
    assert "oracle" in lower
    assert set(opportunity["structurally_unreachable_classes"]) == {
        "ZERO_FIT_LOSS",
        "FIT_IMPROVEMENT_AVAILABLE",
    }
    assert "Structural unreachability" in markdown
    assert "ZERO_FIT_LOSS" in markdown and "FIT_IMPROVEMENT_AVAILABLE" in markdown
    assert "theorem" in markdown and "oracle" in markdown


def test_markdown_references_v1_1_superseded_v1_and_golden_snapshot(markdown: str) -> None:
    assert "crew-optimizer-pr3-protocol-v1.1" in markdown
    assert "6c7efe0" in markdown
    assert "superseded" in markdown.lower()
    assert "v1 internal results are superseded" in markdown
    assert "verification snapshot, not a new golden" in markdown


def test_limitations_forbidden_terms_and_required_sentence(
    report: dict[str, Any], markdown: str
) -> None:
    assert REPORT_LIMITATION_SENTENCE == (
        "Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of "
        "task success or output quality."
    )
    assert report["report_limitation_sentence"] == REPORT_LIMITATION_SENTENCE
    assert report["limitations"]["required_sentence"] == REPORT_LIMITATION_SENTENCE
    assert REPORT_LIMITATION_SENTENCE in markdown
    assert SUITE_LABEL in markdown
    blob = (markdown + "\n" + json.dumps(report, ensure_ascii=False)).lower()
    for phrase in FORBIDDEN_PROMOTIONAL + FORBIDDEN_SUITE_NAMING:
        assert phrase not in blob, phrase
    assert "no production threshold" in markdown.lower()
    assert "undecided" in markdown.lower()
    assert "evidence limitations" in markdown.lower()


def test_production_checklist_ten_topics_and_no_production_change(
    report: dict[str, Any], markdown: str
) -> None:
    checklist = report["production_checklist"]
    assert checklist == report["production_decisions"]
    assert len(checklist) == 10
    topics = [item["topic"] for item in checklist]
    assert topics == [
        "Default behavior",
        "Policy opt-in",
        "Configuration absence",
        "Unknown evidence",
        "Guardrail blocking",
        "No admissible assignment",
        "Cost unknown",
        "Existing API/schema",
        "Rollback",
        "Observability",
    ]
    for item in checklist:
        for key in (
            "topic",
            "pr3_delivery",
            "current_behavior_reference",
            "compatibility_requirement",
            "rollback_needs",
            "observability_needs",
        ):
            assert item[key].strip()
    text = json.dumps(checklist, ensure_ascii=False).lower()
    assert "no new config" in text or "no new config key" in text
    assert "no production behavior change" in text or "no default behavior change" in text
    assert "production compatibility considerations" in markdown.lower()
    for item in checklist:
        assert item["topic"] in markdown


def test_gap_registry_artifact_in_report(report: dict[str, Any]) -> None:
    registry = report["gap_registry"]
    assert registry["gap_count"] == 12
    assert len(registry["registry"]) == 12
    assert tuple(item["code"] for item in registry["registry"]) == ASSURANCE_GAP_ORDER
    assert all(item["product_severity"] is None for item in registry["registry"])
    assert "unknown_cost" in registry["non_gap_fields"]
    assert "quota_unreadable" in registry["non_gap_fields"]
    assert "cost_unknown" in registry["non_gap_fields"]
    assert "unscored_role" in registry["non_gap_fields"]
    assert report["reproduction"]["commands"]
    assert "uv run openhood scenario synthetic run --json" in report["reproduction"]["commands"]
