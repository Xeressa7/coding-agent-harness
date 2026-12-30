# ruff: noqa: E501
"""Gap-specific opportunity-cost tests: M6 classes, M7 witnesses and scope discipline."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

import pytest

from openhood.core import crew_tradeoff
from openhood.core.crew_proposal import PROPOSAL_ROLES, Listed
from openhood.scenario.synthetic import manifest as manifest_mod
from openhood.scenario.synthetic import opportunity_cost as oc
from openhood.scenario.synthetic.opportunity_cost import (
    DECISION_OUTCOMES,
    OPPORTUNITY_OUTCOMES,
    analyze_opportunity_cost,
    validate_witness,
)
from openhood.scenario.synthetic.runner import SuiteEvaluation, evaluate_suite

ROLES = PROPOSAL_ROLES


def _row(
    provider: str,
    model: str,
    roles: Mapping[str, float | None],
    *,
    core: float = 70.0,
    band: str = "cheap",
    quota_unreadable: bool = False,
) -> Listed:
    refused = {role: "training" for role in ROLES if role not in roles}
    return Listed(
        provider=provider,
        model=model,
        line=f"{provider}/{model}",
        efforts=("medium",),
        refused=refused,
        quota_unreadable=quota_unreadable,
        capability=None,
        role_scores=dict(roles),
        core_score=core,
        cost_band=band,
        cost_text=f"cost: {band}",
        effort_hints={role: "medium" for role in ROLES},
    )


def _oracle_rows(
    *,
    high_fit: float = 90.0,
    low_fit: float = 80.0,
    include_low: bool = True,
    low_unknown: bool = False,
    low_band: str = "cheap",
    include_reviewer: bool = True,
    low_main_none: bool = True,
) -> list[Listed]:
    rows = [
        _row(
            "p1",
            "solaris-shared",
            {"main": 90.0, "worker": high_fit, "designer": 80.0},
        )
    ]
    if include_reviewer:
        rows.append(_row("p3", "vega-review", {"reviewer": 80.0}))
    if include_low:
        low_roles: dict[str, float | None] = {"worker": None if low_unknown else low_fit}
        rows.append(_row("p2", "solaris-worker", low_roles, band=low_band))
    return rows


def _analysis(
    rows: list[Listed], *, max_nodes: int | None = None
) -> crew_tradeoff.TradeoffAnalysis:
    return crew_tradeoff.analyze_scenario(
        rows,
        profiles=crew_tradeoff.UNIQUE_PROFILES,
        max_nodes=max_nodes,
    )


def _with_selected(
    analysis: crew_tradeoff.TradeoffAnalysis,
    profile_id: str,
    assignment: crew_tradeoff.TradeoffAssignment,
) -> crew_tradeoff.TradeoffAnalysis:
    """Oracle helper: set the reference selection for a class-coverage fixture."""
    new_results: list[crew_tradeoff.TradeoffResult] = []
    for result in analysis.results:
        if result.profile.profile_id == profile_id:
            new_results.append(
                dataclasses.replace(
                    result,
                    selected=assignment,
                    selection_status=crew_tradeoff.SELECTED,
                )
            )
        else:
            new_results.append(result)
    return dataclasses.replace(analysis, results=tuple(new_results))


def _assignment_with_gap(
    analysis: crew_tradeoff.TradeoffAnalysis,
) -> crew_tradeoff.TradeoffAssignment:
    return next(
        a for a in analysis.assignments if "same_model_critical_roles" in a.assurance_gap_codes
    )


@pytest.fixture(scope="module")
def synthetic_evaluation() -> SuiteEvaluation:
    return evaluate_suite(manifest_mod.load_suite())


def _two_scope(records: list[oc.OpportunityRecord]) -> dict[str, oc.OpportunityRecord]:
    by_scope = {record.cost_scope: record for record in records}
    assert set(by_scope) == {"unconstrained", "non_increasing"}
    return by_scope


def test_m6_positive_fit_loss_both_scopes() -> None:
    analysis = _analysis(_oracle_rows(high_fit=90.0, low_fit=80.0))
    ref = analysis.result_for("W").selected
    assert ref is not None
    assert "same_model_critical_roles" in ref.assurance_gap_codes
    records = _two_scope(analyze_opportunity_cost(analysis))
    for _scope, record in records.items():
        assert record.scenario_id == ""
        assert record.reference_profile_id == "W"
        assert record.target_gap_code == "same_model_critical_roles"
        assert record.outcome_class == oc.POSITIVE_FIT_LOSS
        assert record.delta_centi == 1000
        assert record.best_alt_fit_centi == 8000
        assert record.exact is True
        assert record.search_complete is True
        assert record.eligible_assignment_count == 1
        assert record.comparable_candidate_count == 1
        assert record.exclusion_reasons == ()
        assert validate_witness(record, analysis) is True
        assert record.witness is not None
        assert record.witness.witness_kind == "exact"


def test_m6_zero_fit_loss_both_scopes_with_oracle_reference() -> None:
    analysis = _analysis(_oracle_rows(high_fit=90.0, low_fit=90.0))
    gap_assignment = _assignment_with_gap(analysis)
    oracle = _with_selected(analysis, "W", gap_assignment)
    records = _two_scope(analyze_opportunity_cost(oracle))
    for record in records.values():
        assert record.outcome_class == oc.ZERO_FIT_LOSS
        assert record.delta_centi == 0
        assert record.best_alt_fit_centi == 9000
        assert record.exact is True
        assert validate_witness(record, oracle) is True
        assert record.witness is not None
    assert "same_model_critical_roles" not in list(records.values())[0].witness_gap_set


def test_m6_fit_improvement_available_both_scopes() -> None:
    analysis = _analysis(_oracle_rows(high_fit=80.0, low_fit=90.0))
    gap_assignment = _assignment_with_gap(analysis)
    oracle = _with_selected(analysis, "W", gap_assignment)
    records = _two_scope(analyze_opportunity_cost(oracle))
    for record in records.values():
        assert record.outcome_class == oc.FIT_IMPROVEMENT_AVAILABLE
        assert record.delta_centi == -1000
        assert record.best_alt_fit_centi == 9000
        assert record.exact is True
        assert validate_witness(record, oracle) is True


def test_m6_not_applicable_when_reference_gap_absent() -> None:
    analysis = _analysis(_oracle_rows(high_fit=80.0, low_fit=90.0))
    reference = analysis.result_for("W").selected
    assert reference is not None
    assert reference.assurance_gap_codes == ()
    records = analyze_opportunity_cost(analysis)
    assert len(records) == 2
    for record in records:
        assert record.outcome_class == oc.NOT_APPLICABLE
        assert record.target_gap_code is None
        assert record.reference_status == "no_target_gap"
        assert record.delta_centi is None
        assert record.exact is False
        assert record.witness_assignment is None


def test_m6_not_applicable_when_reference_assignment_absent() -> None:
    analysis = _analysis([])
    assert analysis.result_for("W").selection_status == crew_tradeoff.BASE_INFEASIBLE
    records = analyze_opportunity_cost(analysis)
    assert len(records) == 2
    for record in records:
        assert record.outcome_class == oc.NOT_APPLICABLE
        assert record.target_gap_code is None
        assert record.reference_status == "base_infeasible"
        assert record.reference_assignment is None
        assert record.exact is False
        assert record.delta_centi is None


def test_m6_incomplete_domain_both_scopes_never_exact() -> None:
    analysis = _analysis(_oracle_rows(high_fit=90.0, low_fit=80.0), max_nodes=1)
    assert analysis.search_complete is False
    reference = analysis.result_for("W").selected
    assert reference is not None
    assert reference.assurance_gap_codes
    records = _two_scope(analyze_opportunity_cost(analysis))
    for record in records.values():
        assert record.outcome_class == oc.INCOMPLETE_DOMAIN
        assert record.exact is False
        assert record.delta_centi is None
        assert record.search_complete is False
        assert "search_incomplete" in record.exclusion_reasons
        assert record.witness_kind in (None, "best_known")
        assert validate_witness(record, analysis) is True


def test_m6_unknown_evidence_both_scopes() -> None:
    analysis = _analysis(_oracle_rows(high_fit=90.0, low_unknown=True))
    reference = analysis.result_for("W").selected
    assert reference is not None
    assert reference.assurance_gap_codes
    records = _two_scope(analyze_opportunity_cost(analysis))
    for record in records.values():
        assert record.outcome_class == oc.UNKNOWN_EVIDENCE
        assert record.delta_centi is None
        assert record.best_alt_fit_centi is None
        assert record.exact is False
        assert record.excluded_unknown_worker_fit_count == 1
        assert "unknown_worker_fit:1" in record.exclusion_reasons
        assert record.witness_assignment is None
    # Unknown cost blocks only the strict non_increasing scope, never the unconstrained scope.
    cost_unknown = _analysis(_oracle_rows(high_fit=90.0, low_fit=80.0, low_band="unknown"))
    by_scope = _two_scope(analyze_opportunity_cost(cost_unknown))
    assert by_scope["unconstrained"].outcome_class == oc.POSITIVE_FIT_LOSS
    assert by_scope["unconstrained"].delta_centi == 1000
    assert by_scope["non_increasing"].outcome_class == oc.UNKNOWN_EVIDENCE
    assert by_scope["non_increasing"].excluded_unknown_cost_count == 1
    assert by_scope["non_increasing"].delta_centi is None


def test_m6_no_comparable_alternative_both_scopes() -> None:
    analysis = _analysis(_oracle_rows(include_low=False))
    reference = analysis.result_for("W").selected
    assert reference is not None
    assert reference.assurance_gap_codes == ("same_model_critical_roles",)
    records = _two_scope(analyze_opportunity_cost(analysis))
    for record in records.values():
        assert record.outcome_class == oc.NO_COMPARABLE_ALTERNATIVE
        assert record.delta_centi is None
        assert record.best_alt_fit_centi is None
        assert record.exact is False
        assert record.eligible_assignment_count == 0
        assert record.comparable_candidate_count == 0
        assert validate_witness(record, analysis) is True


def test_m7_synthetic_exact_witnesses_independently_verified(
    synthetic_evaluation: SuiteEvaluation,
) -> None:
    exact_count = 0
    for scenario_id in sorted(synthetic_evaluation.analyses):
        analysis = synthetic_evaluation.analyses[scenario_id]
        for record in analyze_opportunity_cost(analysis):
            assert record.scenario_id == scenario_id
            assert record.reference_profile_id == "W"
            assert record.cost_scope in ("unconstrained", "non_increasing")
            assert record.outcome_class in OPPORTUNITY_OUTCOMES
            assert record.comparison_domain == "C_s"
            assert record.search_complete == analysis.search_complete
            if record.outcome_class in DECISION_OUTCOMES:
                exact_count += 1
                assert record.exact is True
                assert record.witness_assignment is not None
                assert record.delta_centi is not None
                # Independent brute-force verification from C_s (test-side logic).
                reference = analysis.result_for("W").selected
                assert reference is not None
                assert reference.worker_fit_centi is not None
                ref_gaps = set(reference.assurance_gap_codes)
                assert record.target_gap_code in ref_gaps
                raw: list[crew_tradeoff.TradeoffAssignment] = []
                for assignment in analysis.assignments:
                    gaps = set(assignment.assurance_gap_codes)
                    if record.target_gap_code in gaps:
                        continue
                    if gaps - ref_gaps:
                        continue
                    if assignment.worker_fit_centi is None:
                        continue
                    if record.cost_scope == "non_increasing" and not (
                        assignment.cost_comparable
                        and reference.cost_comparable
                        and assignment.cost_rank_sum <= reference.cost_rank_sum
                    ):
                        continue
                    raw.append(assignment)
                assert raw
                best_fit = max(
                    int(a.worker_fit_centi) for a in raw if a.worker_fit_centi is not None
                )
                assert record.best_alt_fit_centi == best_fit
                assert record.delta_centi == reference.worker_fit_centi - best_fit
                assert record.comparable_candidate_count == len(raw)
                witness = record.witness
                assert witness is not None
                assert witness.worker_fit_centi == best_fit
                assert set(record.witness_gap_set) == set(witness.assurance_gap_codes)
                assert record.target_gap_code not in record.witness_gap_set
                assert not (set(record.witness_gap_set) - ref_gaps)
                assert record.witness_cost is not None
                assert validate_witness(record, analysis) is True
                if record.outcome_class == oc.POSITIVE_FIT_LOSS:
                    assert record.delta_centi > 0
                elif record.outcome_class == oc.ZERO_FIT_LOSS:
                    assert record.delta_centi == 0
                else:
                    assert record.delta_centi < 0
            else:
                assert record.exact is False
                assert record.delta_centi is None
                assert validate_witness(record, analysis) is True
    assert exact_count > 0


def test_m7_tampered_witness_is_rejected(synthetic_evaluation: SuiteEvaluation) -> None:
    found = None
    for analysis in synthetic_evaluation.analyses.values():
        for record in analyze_opportunity_cost(analysis):
            if record.outcome_class == oc.POSITIVE_FIT_LOSS and record.witness_assignment:
                found = (analysis, record)
                break
        if found:
            break
    assert found is not None
    analysis, record = found
    assert validate_witness(record, analysis) is True
    assert record.delta_centi is not None
    bad = dataclasses.replace(record, delta_centi=record.delta_centi + 1)
    assert validate_witness(bad, analysis) is False
    bad_outcome = dataclasses.replace(record, outcome_class=oc.ZERO_FIT_LOSS)
    assert validate_witness(bad_outcome, analysis) is False
    bad_exact = dataclasses.replace(record, exact=False)
    assert validate_witness(bad_exact, analysis) is False


def test_added_gap_candidates_are_excluded_and_counted(
    synthetic_evaluation: SuiteEvaluation,
) -> None:
    added_gap_records: list[tuple[crew_tradeoff.TradeoffAnalysis, oc.OpportunityRecord]] = []
    for analysis in synthetic_evaluation.analyses.values():
        for record in analyze_opportunity_cost(analysis):
            if record.excluded_added_gap_count > 0:
                added_gap_records.append((analysis, record))
    assert added_gap_records
    analysis, record = added_gap_records[0]
    assert record.excluded_added_gap_count > 0
    assert f"added_gap:{record.excluded_added_gap_count}" in record.exclusion_reasons
    reference = analysis.result_for("W").selected
    assert reference is not None
    if record.exact:
        assert record.witness_assignment is not None
        assert record.target_gap_code not in record.witness_gap_set
        assert not (set(record.witness_gap_set) - set(reference.assurance_gap_codes))
        assert validate_witness(record, analysis) is True


def test_cost_scopes_never_mix_and_null_semantics(
    synthetic_evaluation: SuiteEvaluation,
) -> None:
    seen_scopes: set[str] = set()
    for analysis in synthetic_evaluation.analyses.values():
        records = analyze_opportunity_cost(analysis)
        keys = [(record.target_gap_code, record.cost_scope) for record in records]
        assert len(keys) == len(set(keys))
        for record in records:
            seen_scopes.add(record.cost_scope)
            assert record.cost_scope in ("unconstrained", "non_increasing")
            if record.outcome_class in DECISION_OUTCOMES:
                assert record.exact is True
                assert record.delta_centi is not None
                assert record.witness_assignment is not None
            else:
                assert record.exact is False
                assert record.delta_centi is None
            if record.outcome_class == oc.UNKNOWN_EVIDENCE:
                assert record.witness_assignment is None
                assert record.best_alt_fit_centi is None
                assert record.exclusion_reasons
            if record.outcome_class == oc.NO_COMPARABLE_ALTERNATIVE:
                assert record.witness_assignment is None
                assert record.comparable_candidate_count == 0
    assert seen_scopes == {"unconstrained", "non_increasing"}


def test_structural_unreachability_note_states_theorem_not_empirical() -> None:
    note = oc.STRUCTURAL_UNREACHABILITY_NOTE
    lower = note.lower()
    assert set(oc.STRUCTURALLY_UNREACHABLE_CLASSES) == {
        oc.ZERO_FIT_LOSS,
        oc.FIT_IMPROVEMENT_AVAILABLE,
    }
    assert "profile w" in lower
    assert "structurally unreachable" in lower
    assert "theorem" in lower and "empirical" in lower
    assert "oracle" in lower
    # The zero counts in the suite are a theorem for W; the classes stay contract-defined
    # and the independent oracle fixtures above verify both of them.


def test_denominators_counters_exclusion_reasons_are_consistent(
    synthetic_evaluation: SuiteEvaluation,
) -> None:
    for analysis in synthetic_evaluation.analyses.values():
        for record in analyze_opportunity_cost(analysis):
            assert record.eligible_assignment_count >= record.comparable_candidate_count
            assert record.eligible_assignment_count >= record.excluded_unknown_worker_fit_count
            assert record.eligible_assignment_count >= record.excluded_unknown_cost_count
            assert record.eligible_assignment_count >= record.excluded_cost_constraint_count
            assert record.excluded_added_gap_count <= record.total_assignment_count
            if record.cost_scope == "unconstrained":
                assert record.excluded_unknown_cost_count == 0
                assert record.excluded_cost_constraint_count == 0
            assert record.witness_gap_set == (
                () if record.witness_assignment is None else record.witness_gap_set
            )
            assert isinstance(record.exclusion_reasons, tuple)
            assert all(isinstance(reason, str) and reason for reason in record.exclusion_reasons)
