"""Synthetic suite invariants, materialization and frozen baseline tests."""

from __future__ import annotations

import dataclasses
import json
from typing import Any, cast

import pytest

from openhood.core import crew_proposal, crew_tradeoff
from openhood.core.crew_optimizer import COST_RANK
from openhood.scenario.evaluate import build_report
from openhood.scenario.schema import list_scenarios
from openhood.scenario.synthetic import manifest as m
from openhood.scenario.synthetic.runner import (
    evaluate_suite,
    frozen_baseline_verification,
    suite_world,
)
from openhood.scenario.world import world


@pytest.fixture(scope="module")
def suite() -> m.SyntheticSuite:
    return m.load_suite()


@pytest.fixture(scope="module")
def evaluation(suite: m.SyntheticSuite) -> Any:
    return evaluate_suite(suite)


@pytest.fixture(scope="module")
def frozen_verification() -> dict[str, Any]:
    return frozen_baseline_verification()


def _derive_evidence(
    record: m.SyntheticScenarioSpec,
    listed: tuple[Any, ...],
) -> dict[str, bool]:
    rows = {row.model: row for row in listed}
    declared = record.declared_candidates
    main_row = rows[declared["main_candidate"]]
    worker_row = rows[declared["worker_candidate"]]
    fits = {
        role: [row for row in listed if role not in row.refused]
        for role in crew_proposal.PROPOSAL_ROLES
    }
    return {
        "cost_known": worker_row.cost_band in COST_RANK,
        "worker_scored": (
            worker_row.role_scores.get("worker") is not None and worker_row.core_score is not None
        ),
        "quota_readable": not worker_row.quota_unreadable,
        "reviewer_admissible": crew_proposal._reviewer_possible(  # pyright: ignore[reportPrivateUsage]
            fits, main_row, worker_row
        ),
    }


def test_manifest_counts_unique_ids_and_profiles(suite: m.SyntheticSuite) -> None:
    assert len(suite.records) == 32
    assert len({record.scenario_id for record in suite.records}) == 32
    assert sum(1 for record in suite.records if record.scenario_family == "factorial") == 24
    assert sum(1 for record in suite.records if record.scenario_family == "evidence_pair") == 8
    assert (
        len({record.matched_pair.pair_id for record in suite.records if record.matched_pair}) == 4
    )
    assert len(crew_tradeoff.UNIQUE_PROFILES) == 12
    assert len(m.profile_definition_digests()) == 12
    digests = {p.profile_id: crew_tradeoff.profile_digest(p) for p in crew_tradeoff.UNIQUE_PROFILES}
    assert digests == m.profile_definition_digests()


def test_structural_duplicates_zero_vs_frozen_and_inside_suite(suite: m.SyntheticSuite) -> None:
    synthetic_hashes = [record.structural_fingerprint for record in suite.records]
    assert len(set(synthetic_hashes)) == 32
    frozen_hashes = {
        name: m.structural_fingerprint(m.loaded_scenario_entry(name)) for name in list_scenarios()
    }
    assert len(set(frozen_hashes.values())) == 17
    assert not set(synthetic_hashes).intersection(set(frozen_hashes.values()))
    for record in suite.records:
        assert record.structural_fingerprint == m.structural_fingerprint(record)
        assert record.input_fingerprint == m.scenario_input_fingerprint(record)


def test_evidence_availability_matches_materialized_input(suite: m.SyntheticSuite) -> None:
    for record in suite.records:
        with suite_world(record) as built:
            listed = tuple(built.listed)
        derived = _derive_evidence(record, listed)
        assert derived == record.evidence_availability, record.scenario_id
        assert all(isinstance(value, bool) for value in record.evidence_availability.values())


def test_every_pool_row_is_admissible_for_all_critical_roles(
    suite: m.SyntheticSuite,
) -> None:
    assert m.critical_role_admissibility_problems(suite) == []
    for record in suite.records:
        with suite_world(record) as built:
            listed = tuple(built.listed)
            assert {row.model for row in listed} == set(record.models)
            for row in listed:
                for role in ("main", "worker", "reviewer"):
                    assert role not in row.refused, (record.scenario_id, row.model, role)
            for rows in built.rows.values():
                for candidate in rows:
                    for role in ("main", "worker", "reviewer"):
                        assert crew_proposal.fact_against(role, candidate, {}) == "", (
                            record.scenario_id,
                            candidate.model,
                            role,
                        )


def test_critical_role_swaps_from_designated_seeds_are_legitimate(
    suite: m.SyntheticSuite, evaluation: Any
) -> None:
    swaps: list[tuple[str, str, str, str, str]] = []
    for record in evaluation.records:
        if record["selection_status"] != crew_tradeoff.SELECTED or record["selected"] is None:
            continue
        entry = suite.scenario(record["scenario_id"])
        declared = entry.declared_candidates
        picks = cast(dict[str, Any], record["selected"].get("picks") or {})
        for role, field in (
            ("main", "main_candidate"),
            ("worker", "worker_candidate"),
            ("reviewer", "reviewer_candidate"),
        ):
            pick = picks.get(role)
            if not isinstance(pick, dict):
                continue
            pick_map = cast(dict[str, Any], pick)
            target = cast(list[Any], pick_map.get("target", []))
            if len(target) < 2:
                continue
            chosen_model = str(target[1])
            if chosen_model != declared[field]:
                swaps.append(
                    (
                        record["scenario_id"],
                        record["profile_id"],
                        role,
                        chosen_model,
                        declared[field],
                    )
                )
    assert swaps
    assert {swap[2] for swap in swaps} >= {"main", "worker", "reviewer"}
    assert any(swap[3] in {"solaris-worker-alt", "orion-review"} for swap in swaps)
    for scenario_id, _profile_id, role, chosen_model, _designated in swaps[:5]:
        entry = suite.scenario(scenario_id)
        assert chosen_model in entry.models
        assert "may differ" in entry.designated_candidates_note
        assert m.validate_manifest(suite) is True
        # A swap is a valid selected assignment, not a manifest contradiction.
        assert f"{role}_candidate" in entry.declared_candidates


def test_manifest_contains_no_role_exclusive_wording(suite: m.SyntheticSuite) -> None:
    blob = m.SUITE_FILE.read_text(encoding="utf-8").lower()
    for phrase in (
        "worker-only",
        "reviewer-only",
        "not a candidate",
        "not a designated",
        "worker değildir",
        "reviewer değildir",
        "adayı değil",
    ):
        assert phrase not in blob, phrase
    for record in suite.records:
        assert record.designated_candidates_note == m.DESIGNATED_CANDIDATES_NOTE


def test_materialized_models_are_direct_synthetic_modelspecs(suite: m.SyntheticSuite) -> None:
    for record in suite.records:
        models = m.materialize_models(record)
        assert set(models) == set(record.models)
        for model in models.values():
            assert model.synthetic is True
            assert model.bench_source == "synthetic-scenario"
            assert model.evidence
            assert model.evidence[0]["source"] == "synthetic-scenario"
            assert model.id == model.name
        scenario, profiles, _ = (
            m.materialize_scenario(record),
            m.materialize_profile(
                {
                    **dict(next(iter(record.providers.values())).raw),
                    "id": next(iter(record.providers)),
                },
                models,
            ),
            None,
        )
        assert scenario.capability_mode == "synthetic"
        assert profiles.id in record.providers
        assert scenario.now.isoformat() == "2026-12-30T12:00:00+00:00"


def test_pair_minimal_change_single_path_and_equal_without_path(suite: m.SyntheticSuite) -> None:
    expected_paths = {
        "E1": "models.aster-worker.price",
        "E2": "models.brine-worker.bench",
        "E3": "scenario.providers.px-e3-sub.windows",
        "E4": "models.zephyr-review.bench",
    }
    for pair_id, path in expected_paths.items():
        control = suite.scenario(f"syn-{pair_id.lower()}-control")
        intervention = suite.scenario(f"syn-{pair_id.lower()}-intervention")
        assert m.pair_diff_paths(control, intervention) == [path]
        left_hash, right_hash = m.pair_canonical_fingerprint_without_path(
            control, intervention, path
        )
        assert left_hash == right_hash
        assert control.structural_fingerprint != intervention.structural_fingerprint
        assert control.matched_pair is not None and intervention.matched_pair is not None
        assert control.matched_pair.changed_input_path == path
        assert intervention.matched_pair.changed_input_path == path
        assert control.matched_pair.atomic_change_scope
        assert control.matched_pair.derived_effects
        assert control.evidence_availability != intervention.evidence_availability


def test_evaluation_has_384_complete_records_zero_errors(
    suite: m.SyntheticSuite, evaluation: Any
) -> None:
    assert evaluation.expected_evaluation_count == 384
    assert len(evaluation.records) == 384
    assert evaluation.errors == ()
    assert len(evaluation.analyses) == 32
    assert all(record["search_complete"] is True for record in evaluation.records)
    assert all(record["optimality_proven"] is True for record in evaluation.records)
    assert all(record["optimality_status"] == "PROVEN" for record in evaluation.records)
    assert all(record["selection_status"] is not None for record in evaluation.records)
    assert all(
        record["selection_status"]
        in {
            crew_tradeoff.SELECTED,
            crew_tradeoff.BASE_INFEASIBLE,
            crew_tradeoff.INSUFFICIENT_EVIDENCE,
            crew_tradeoff.NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT,
        }
        for record in evaluation.records
    )
    keys = {(record["scenario_id"], record["profile_id"]) for record in evaluation.records}
    assert len(keys) == 384
    assert {record["scenario_id"] for record in evaluation.records} == {
        record.scenario_id for record in suite.records
    }
    assert {record["profile_id"] for record in evaluation.records} == {
        profile.profile_id for profile in crew_tradeoff.UNIQUE_PROFILES
    }
    for record in evaluation.records:
        assert "input_digest" not in record  # explicit analysis/evaluation digests used
        assert len(record["analysis_input_digest"]) == 64
        assert len(record["evaluation_input_digest"]) == 64
        assert len(record["result_digest"]) == 64
        assert record["suite_id"] == "synthetic-suite-v1"
        assert record["profile_digest"] == m.profile_definition_digests()[record["profile_id"]]


def test_strict_unknown_never_pass_and_no_unregistered_gaps(
    evaluation: Any,
) -> None:
    from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
    from openhood.scenario.synthetic.gap_registry import validate_no_unregistered_gap
    from openhood.scenario.synthetic.metrics import global_metrics

    globals_ = global_metrics(evaluation)
    assert globals_["strict_unknown_to_pass_violations"] == 0
    assert globals_["unregistered_emitted_gap_codes"] == []
    assert globals_["profile_definition_drift"] == 0
    assert globals_["unexplained_exclusions"] == 0
    for record in evaluation.records:
        validate_no_unregistered_gap(record["selected_gap_codes"])
        assert set(record["selected_gap_codes"]) <= set(ASSURANCE_GAP_ORDER)
        if (
            record["selection_status"] == crew_tradeoff.SELECTED
            and record["guardrail"]["kind"] != "none"
        ):
            guardrail = crew_tradeoff.UNIQUE_PROFILE_BY_ID[record["profile_id"]].guardrail
            analysis = evaluation.analyses[record["scenario_id"]]
            selected = analysis.result_for(record["profile_id"]).selected
            assert selected is not None
            decision = guardrail.evaluate(
                selected.worker_fit_centi,
                analysis.boundary.best_known_admissible_worker_fit_centi,
            )
            assert decision == crew_tradeoff.GUARDRAIL_PASS


def test_unexplained_exclusions_ledger_is_derived_and_can_be_nonzero(
    evaluation: Any,
) -> None:
    from openhood.scenario.synthetic.metrics import global_metrics

    base = global_metrics(evaluation)
    assert base["unexplained_exclusions"] == 0
    ledger = base["exclusion_classification"]
    assert ledger["expected_evaluation_slots"] == 384
    assert ledger["recorded_valid_slots"] == 384
    assert ledger["reasons"]["recorded_evaluation"] == 384
    assert ledger["exclusion_reasons"] == {}
    assert base["exclusion_reasons"] == {}

    corrupted = dict(evaluation.records[0])
    corrupted["selection_status"] = "BOGUS_STATUS"
    perturbed = dataclasses.replace(evaluation, records=(corrupted, *evaluation.records[1:]))
    perturbed_metrics = global_metrics(perturbed)
    assert perturbed_metrics["unexplained_exclusions"] == 1
    assert perturbed_metrics["exclusion_classification"]["unexplained_reasons"] == {
        "unknown_selection_status": 1
    }
    assert perturbed_metrics["exclusion_reasons"] == {"unknown_selection_status": 1}

    duplicated = dataclasses.replace(
        evaluation, records=(*evaluation.records, evaluation.records[0])
    )
    duplicated_metrics = global_metrics(duplicated)
    assert duplicated_metrics["unexplained_exclusions"] == 1
    assert duplicated_metrics["exclusion_classification"]["unexplained_reasons"] == {
        "duplicate_evaluation_record": 1
    }

    dropped = dataclasses.replace(evaluation, records=evaluation.records[:-1])
    dropped_metrics = global_metrics(dropped)
    assert dropped_metrics["missing_evaluation_records"] == 1
    assert dropped_metrics["unexplained_exclusions"] == 0
    assert dropped_metrics["exclusion_reasons"] == {"missing_evaluation_record": 1}


def test_optimality_status_base_infeasible_and_not_proven_rules(
    suite: m.SyntheticSuite,
) -> None:
    # A tiny synthetic fixture with an entirely unavailable core domain proves NOT_APPLICABLE.
    # The frozen suite itself has no base-infeasible scenario; test the derived rule directly.
    from typing import cast

    from openhood.scenario.synthetic.runner import optimality_status

    class _FakeAnalysis:
        def __init__(self, complete: bool, assignments: list[Any]) -> None:
            self.search_complete = complete
            self.assignments = tuple(assignments)

    assert optimality_status(cast(Any, _FakeAnalysis(True, [object()]))) == "PROVEN"
    assert optimality_status(cast(Any, _FakeAnalysis(True, []))) == "NOT_APPLICABLE"
    assert optimality_status(cast(Any, _FakeAnalysis(False, [object()]))) == "NOT_PROVEN"
    assert optimality_status(cast(Any, _FakeAnalysis(False, []))) == "NOT_PROVEN"
    # A truncated suite evaluation yields NOT_PROVEN, never an exact claim.
    truncated = evaluate_suite(suite, max_nodes=1)
    assert all(record["optimality_status"] == "NOT_PROVEN" for record in truncated.records)
    assert all(record["search_complete"] is False for record in truncated.records)


def test_frozen_baseline_canonical_full_output_and_invariants(
    frozen_verification: dict[str, Any],
) -> None:
    result = frozen_verification
    assert result["canonical_full_output_match"] is True
    assert result["scenario_analysis_match"] is True
    assert result["selection_guardrail_match"] is True
    assert result["all_invariants_match"] is True
    assert result["frozen_golden_unchanged"] is True
    assert result["frozen_scenarios"] == 17
    assert result["frozen_unique_evaluations"] == 204
    assert result["mismatched_scenarios"] == []
    assert result["mismatched_selection_scenarios"] == []
    invariants = result["actual_invariants"]
    assert invariants["legacy_reference"] == {
        "FEASIBLE": 6,
        "DEGRADED": 10,
        "INFEASIBLE": 1,
        "INVALID": 0,
    }
    assert invariants["legacy_optimizer_L"] == {
        "FEASIBLE": 11,
        "DEGRADED": 5,
        "INFEASIBLE": 1,
        "INVALID": 0,
    }
    assert invariants["total_admissible_assignments"] == 2056
    assert invariants["total_unknown_worker_fit_assignments"] == 288
    assert invariants["scenarios_with_unknown_worker_fit"] == 4
    assert invariants["transitions_degraded_to_feasible"] == 5
    assert invariants["positive_exact_minimum_regret"] == "5/5"
    assert invariants["regret_2500_cases"] == 2
    assert invariants["regret_4141_cases"] == 3
    assert invariants["L_reaches_best_known_feasible"] == "11/11"
    assert invariants["objective_selection_gap"] == "0/11"
    assert invariants["L_vs_K_selection_difference_scenarios"] == 1


def test_frozen_pr2_golden_provenance_is_verification_snapshot(
    frozen_verification: dict[str, Any],
) -> None:
    golden = json.loads(m.GOLDEN_FILE.read_text(encoding="utf-8"))
    assert golden["source_commit"] == "69ac163"
    assert golden["not_a_new_golden"] is True
    assert frozen_verification["golden_source_commit"] == "69ac163"
    assert frozen_verification["golden_not_a_new_golden"] is True
    assert "not a new golden" in frozen_verification["golden_provenance_note"].lower()
    assert "verification snapshot" in frozen_verification["golden_provenance_note"].lower()


def test_default_frozen_report_unchanged_and_opt_in(
    frozen_verification: dict[str, Any],
) -> None:
    default = build_report("plus-claude-api")
    assert "tradeoff" not in default
    assert "analysis_version" not in default
    assert default["outcome"] == "FEASIBLE"
    from openhood.scenario.evaluate import tradeoff_report

    live = tradeoff_report()
    digest = m.sha256_payload(live)
    golden = json.loads(m.GOLDEN_FILE.read_text(encoding="utf-8"))
    assert digest == golden["report_sha256"]
    assert frozen_verification["report_sha256"] == golden["report_sha256"]


def test_no_production_or_lab_world_state_leak(suite: m.SyntheticSuite) -> None:
    from openhood.core import roles
    from openhood.llm import live_plans, plan_table, plans, pricing, providers

    def snapshot() -> dict[str, Any]:
        return {
            "providers": dict(providers.PROVIDERS),
            "table": plan_table.active(),
            "allowance": json.dumps(plans.ALLOWANCE_USD, sort_keys=True),
            "fraction": json.dumps(plans.WINDOW_FRACTION, sort_keys=True),
            "profiles": json.dumps(roles.PROFILES, sort_keys=True),
            "meta": json.dumps({str(k): list(v) for k, v in pricing.META.items()}, sort_keys=True),
            "generation": live_plans.generation(),
        }

    before = snapshot()
    with suite_world(suite.records[0]) as built:
        assert built.listed
        assert set(suite.records[0].providers) <= set(providers.PROVIDERS)
        assert all(
            provider_id not in suite.records[0].providers for provider_id in before["providers"]
        )
        assert set(before["providers"]) <= set(providers.PROVIDERS)
    state = snapshot()
    assert state == before
    # Default world(path) remains unchanged and does not see synthetic providers.
    with world(
        m.materialize_scenario(suite.records[0]),
        models=m.materialize_models(suite.records[0]),
        profiles={
            pid: m.materialize_profile(
                {**dict(provider.raw), "id": pid}, m.materialize_models(suite.records[0])
            )
            for pid, provider in suite.records[0].providers.items()
        },
    ) as built:
        assert built.listed
    assert dict(providers.PROVIDERS) == before["providers"]
