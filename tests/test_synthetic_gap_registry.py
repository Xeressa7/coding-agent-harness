"""Gap registry tests: code-verified 12 codes, non-gap fields and source conditions."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from openhood.core import crew_optimizer, crew_proposal
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.core.crew_proposal import Listed, Pick, Target
from openhood.scenario.synthetic import gap_registry as gr
from openhood.scenario.synthetic.manifest import load_suite
from openhood.scenario.synthetic.runner import evaluate_suite, suite_world

ROLES = crew_proposal.PROPOSAL_ROLES


def _row(
    provider: str,
    model: str,
    roles: Mapping[str, float | None],
    *,
    core_score: float | None = 70.0,
    refused_extra: Mapping[str, str] | None = None,
) -> Listed:
    refused = {role: "training" for role in ROLES if role not in roles}
    if refused_extra:
        refused.update(refused_extra)
    return Listed(
        provider=provider,
        model=model,
        line=f"{provider}/{model}",
        efforts=("medium",),
        refused=refused,
        quota_unreadable=False,
        capability=None,
        role_scores=dict(roles),
        core_score=core_score,
        cost_band="cheap",
        cost_text="cost: cheap",
        effort_hints={role: "medium" for role in ROLES},
    )


def _pick(row: Listed) -> Pick:
    return Pick(Target(row.provider, row.model, "medium"), "fixture reason")


def test_registry_matches_assurance_gap_order_and_fields() -> None:
    assert tuple(record["code"] for record in gr.GAP_REGISTRY) == ASSURANCE_GAP_ORDER
    assert len(gr.GAP_REGISTRY) == 12
    assert len(set(ASSURANCE_GAP_ORDER)) == 12
    assert gr.validate_gap_registry() is True
    for record in gr.GAP_REGISTRY:
        assert record["product_severity"] is None
        assert record["level"] == "assignment"
        assert record["source_condition"]
        assert record["descriptive_category"]
        assert record["open_product_question"]
        assert record["source_functions"] == ("assess_outcome", "assess_legacy")
        assert "severity_score" not in record
        assert "rank" not in record


def test_non_gap_fields_are_not_gap_codes() -> None:
    for name in (
        "unknown_cost",
        "cost_unknown",
        "unscored_role",
        "quota_unreadable",
        "leader_fallback_unused",
        "orphan_designer",
        "researcher_unavailable_no_web",
        "validation_problems",
    ):
        assert name in gr.NON_GAP_FIELDS
        assert name not in ASSURANCE_GAP_ORDER
        assert name not in {record["code"] for record in gr.GAP_REGISTRY}
        assert gr.NON_GAP_FIELDS[name]["is_gap_code"] is False
    assert gr.validate_gap_registry() is True
    with pytest.raises(gr.GapRegistryError):
        gr.validate_no_unregistered_gap(["unknown_cost"])
    with pytest.raises(gr.GapRegistryError):
        gr.validate_no_unregistered_gap(["same_model_critical_roles", "made_up_gap"])
    assert gr.validate_no_unregistered_gap(ASSURANCE_GAP_ORDER) is True


def test_same_model_critical_roles_uses_model_id_not_family() -> None:
    rows = [
        _row("p1", "solaris-main", {"main": 80.0, "designer": 80.0}),
        _row("p2", "vega-review", {"reviewer": 80.0}),
    ]
    picks = {
        "main": _pick(rows[0]),
        "worker": _pick(rows[0]),
        "reviewer": _pick(rows[1]),
        "designer": _pick(rows[0]),
    }
    codes = gr.emitted_gap_codes(rows, picks, [])
    assert "same_model_critical_roles" in codes
    # Equal family but different model id strings do not trigger the code.
    rows2 = [
        _row("p1", "solaris-main", {"main": 80.0, "designer": 80.0}),
        _row("p2", "solaris-worker", {"worker": 80.0}),
        _row("p3", "solaris-review", {"reviewer": 80.0}),
    ]
    picks2 = {
        "main": _pick(rows2[0]),
        "worker": _pick(rows2[1]),
        "reviewer": _pick(rows2[2]),
        "designer": _pick(rows2[0]),
    }
    assert "same_model_critical_roles" not in gr.emitted_gap_codes(rows2, picks2, [])


def test_reviewer_conflict_vs_not_independent() -> None:
    base_rows = [
        _row("p1", "solaris-main", {"main": 80.0, "designer": 80.0}),
        _row("p2", "solaris-worker", {"worker": 80.0}),
        _row("p3", "solaris-review", {"reviewer": 80.0}),
    ]
    picks = {
        "main": _pick(base_rows[0]),
        "worker": _pick(base_rows[1]),
        "reviewer": _pick(base_rows[2]),
        "designer": _pick(base_rows[0]),
    }
    # No independent family candidate exists -> reviewer_not_independent.
    codes = gr.emitted_gap_codes(base_rows, picks, [])
    assert "reviewer_not_independent" in codes
    assert "reviewer_family_conflict" not in codes
    # An independent family candidate exists -> reviewer_family_conflict.
    with_independent = [
        *base_rows,
        _row("p4", "vega-review", {"reviewer": 75.0}),
    ]
    codes2 = gr.emitted_gap_codes(with_independent, picks, [])
    assert "reviewer_family_conflict" in codes2
    assert "reviewer_not_independent" not in codes2


def test_vision_missing_precondition_is_refusal_subset() -> None:
    rows = [
        _row(
            "p1",
            "solaris-main",
            {"main": 80.0, "worker": 80.0},
            refused_extra={"designer": "needs_image"},
        ),
        _row("p2", "vega-review", {"reviewer": 80.0}, refused_extra={"designer": "image_unknown"}),
    ]
    picks = {"main": _pick(rows[0]), "worker": _pick(rows[0]), "reviewer": _pick(rows[1])}
    # Worker/main same model triggers same_model, but vision precondition is satisfied.
    codes = gr.emitted_gap_codes(rows, picks, [])
    assert "missing_designer" in codes
    assert "vision_missing" in codes
    rows_other = [
        _row(
            "p1",
            "solaris-main",
            {"main": 80.0, "worker": 80.0},
            refused_extra={"designer": "needs_image"},
        ),
        _row("p2", "vega-review", {"reviewer": 80.0}, refused_extra={"designer": "training"}),
    ]
    codes_other = gr.emitted_gap_codes(rows_other, picks, [])
    assert "missing_designer" in codes_other
    assert "vision_missing" not in codes_other


def test_unscored_and_quota_flags_are_not_gap_codes() -> None:
    rows = [
        _row("p1", "solaris-main", {"main": 80.0, "designer": 80.0}),
        _row("p2", "solaris-worker", {"worker": None}, core_score=None),
        _row("p3", "vega-review", {"reviewer": 80.0}),
    ]
    picks = {
        "main": _pick(rows[0]),
        "worker": _pick(rows[1]),
        "reviewer": _pick(rows[2]),
        "designer": _pick(rows[0]),
    }
    codes = gr.emitted_gap_codes(rows, picks, [])
    assert "missing_verified_benchmark_worker" in codes
    assert "leader_worker_unverified" in codes
    for forbidden in ("unknown_cost", "cost_unknown", "unscored_role", "quota_unreadable"):
        assert forbidden not in codes


def test_synthetic_emitted_codes_are_all_registered_and_match_assignment() -> None:
    suite = load_suite()
    evaluation = evaluate_suite(suite)
    for scenario_id in sorted(evaluation.analyses):
        record = suite.scenario(scenario_id)
        analysis = evaluation.analyses[scenario_id]
        with suite_world(record) as built:
            listed = tuple(built.listed)
        for assignment in analysis.assignments:
            picks, problems = crew_proposal.check(assignment.answer, listed)
            codes = gr.emitted_gap_codes(listed, picks, problems)
            assert tuple(assignment.assurance_gap_codes) == codes
            assert set(codes) <= set(ASSURANCE_GAP_ORDER)
            gr.validate_no_unregistered_gap(codes)
        assert analysis.legacy_reference is not None
        gr.validate_no_unregistered_gap(analysis.legacy_reference.assurance_gap_codes)


def test_registry_categories_are_descriptive_not_normative() -> None:
    categories = [record["descriptive_category"] for record in gr.GAP_REGISTRY]
    assert len(set(categories)) >= 8
    assert all(record["product_severity"] is None for record in gr.GAP_REGISTRY)
    assert all(isinstance(record["descriptive_category"], str) for record in gr.GAP_REGISTRY)
    assert {record["code"] for record in gr.GAP_REGISTRY} == set(crew_optimizer.ASSURANCE_GAP_ORDER)
