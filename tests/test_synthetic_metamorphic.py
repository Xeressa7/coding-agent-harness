"""M1-M5 and M8 metamorphic / isolation tests for the synthetic suite."""

from __future__ import annotations

import copy
import hashlib
import json
import socket
from collections.abc import Mapping
from typing import Any

import pytest

from openhood.core import crew_tradeoff, roles
from openhood.core.crew_proposal import PROPOSAL_ROLES, Listed
from openhood.llm import live_plans, plan_table, plans, pricing, providers
from openhood.scenario.evaluate import build_report, reference_answer
from openhood.scenario.schema import list_scenarios
from openhood.scenario.synthetic import manifest as m
from openhood.scenario.synthetic.runner import evaluate_suite, evaluation_artifact, suite_world
from openhood.scenario.world import world

ROLES = PROPOSAL_ROLES


@pytest.fixture(scope="module")
def suite() -> m.SyntheticSuite:
    return m.load_suite()


@pytest.fixture(scope="module")
def evaluation(suite: m.SyntheticSuite) -> Any:
    return evaluate_suite(suite)


def _analyze_entry(entry: Mapping[str, Any], scenario_name: str) -> crew_tradeoff.TradeoffAnalysis:
    scenario, models, profiles = m.materialize_entry(entry)
    with world(scenario, models=models, profiles=profiles) as built:
        listed = tuple(built.listed)
        answer = reference_answer(listed)
    return crew_tradeoff.analyze_scenario(
        listed,
        scenario_name=scenario_name,
        profiles=crew_tradeoff.UNIQUE_PROFILES,
        legacy_reference_answer=answer,
    )


def _raw_entry(suite: m.SyntheticSuite, scenario_id: str) -> dict[str, Any]:
    return copy.deepcopy(dict(suite.scenario(scenario_id).raw))


def _oracle_row(
    provider: str,
    model: str,
    roles_map: Mapping[str, float | None],
    *,
    core: float = 70.0,
    band: str = "cheap",
) -> Listed:
    refused = {role: "training" for role in ROLES if role not in roles_map}
    return Listed(
        provider=provider,
        model=model,
        line=f"{provider}/{model}",
        efforts=("medium",),
        refused=refused,
        quota_unreadable=False,
        capability=None,
        role_scores=dict(roles_map),
        core_score=core,
        cost_band=band,
        cost_text=f"cost: {band}",
        effort_hints={role: "medium" for role in ROLES},
    )


def _oracle_fixture(extra_worker: bool = False) -> list[Listed]:
    rows = [
        _oracle_row("p1", "solaris-shared", {"main": 90.0, "worker": 90.0, "designer": 80.0}),
        _oracle_row("p2", "solaris-worker", {"worker": 95.0}),
        _oracle_row("p3", "vega-review", {"reviewer": 80.0}),
    ]
    if extra_worker:
        rows.append(
            _oracle_row(
                "p4",
                "solaris-shared",
                {"worker": 100.0},
                band="cheap",
            )
        )
    return rows


# ---------------------------------------------------------------- M1 determinism


def test_m1_determinism_fingerprint_and_records(suite: m.SyntheticSuite, evaluation: Any) -> None:
    second = evaluate_suite(suite)
    assert second.errors == ()
    assert second.result_fingerprint == evaluation.result_fingerprint
    assert second.records == evaluation.records
    assert evaluation_artifact(second) == evaluation_artifact(evaluation)
    first_sha = hashlib.sha256(
        m.canonical_json(evaluation_artifact(evaluation)).encode()
    ).hexdigest()
    second_sha = hashlib.sha256(m.canonical_json(evaluation_artifact(second)).encode()).hexdigest()
    assert first_sha == second_sha
    for record, other in zip(evaluation.records, second.records, strict=True):
        assert record["selection_status"] == other["selection_status"]
        assert record["selected"] == other["selected"]
        assert record["selected_gap_codes"] == other["selected_gap_codes"]
        assert record["search_complete"] == other["search_complete"]
    # One scenario analysis is deterministic too.
    third = _analyze_entry(
        _raw_entry(suite, "syn-f05-nar-dst-low-loose"), "syn-f05-nar-dst-low-loose"
    )
    fourth = _analyze_entry(
        _raw_entry(suite, "syn-f05-nar-dst-low-loose"), "syn-f05-nar-dst-low-loose"
    )
    assert third.as_dict() == fourth.as_dict()


# ---------------------------------------------------------------- M2 input order permutation


def test_m2_provider_model_order_and_listed_order_permutation(suite: m.SyntheticSuite) -> None:
    original_entry = _raw_entry(suite, "syn-f13-walt-dst-low-loose")
    original = _analyze_entry(original_entry, "syn-f13-walt-dst-low-loose")
    permuted_entry = copy.deepcopy(original_entry)
    for provider in permuted_entry["providers"].values():
        provider["models"] = list(reversed(provider["models"]))
    permuted_entry["scenario"]["providers"] = dict(
        reversed(list(permuted_entry["scenario"]["providers"].items()))
    )
    permuted = _analyze_entry(permuted_entry, "syn-f13-walt-dst-low-loose")
    assert permuted.as_dict() == original.as_dict()
    assert permuted.boundary == original.boundary
    assert permuted.assignments == original.assignments
    assert [r.selected for r in permuted.results] == [r.selected for r in original.results]

    # Assignment enumeration/input list order does not change the exact minimum.
    scenario, models, profiles = m.materialize_entry(original_entry)
    with world(scenario, models=models, profiles=profiles) as built:
        listed = list(built.listed)
        answer = reference_answer(listed)
    reversed_analysis = crew_tradeoff.analyze_scenario(
        list(reversed(listed)),
        scenario_name="syn-f13-walt-dst-low-loose",
        profiles=crew_tradeoff.UNIQUE_PROFILES,
        legacy_reference_answer=answer,
    )
    assert reversed_analysis.boundary == original.boundary
    assert reversed_analysis.as_dict() == original.as_dict()


# ---------------------------------------------------------------- M3 identity-preserving relabel


def test_m3_cosmetic_label_change_preserves_fingerprints_and_results(
    suite: m.SyntheticSuite,
) -> None:
    original_entry = _raw_entry(suite, "syn-f17-calt-shd-low-loose")
    changed = copy.deepcopy(original_entry)
    changed["scenario"]["name"] = "cosmetic renamed lab"
    changed["scenario"]["description"] = "completely different description"
    changed["scenario"]["tags"] = ["cosmetic", "renamed"]
    changed["scenario"]["notes"] = "cosmetic notes"
    for provider in changed["providers"].values():
        provider["label"] = "renamed provider label"
        provider["notes"] = "renamed notes"
    assert m.scenario_input_fingerprint(changed) == m.scenario_input_fingerprint(original_entry)
    assert m.structural_fingerprint(changed) == m.structural_fingerprint(original_entry)
    assert m.pair_diff_paths(changed, original_entry) == []
    original = _analyze_entry(original_entry, "syn-f17-calt-shd-low-loose")
    relabeled = _analyze_entry(changed, "syn-f17-calt-shd-low-loose")
    assert relabeled.as_dict() == original.as_dict()


def test_m3_identity_preserving_model_relabel_keeps_structure_and_semantics(
    suite: m.SyntheticSuite,
) -> None:
    original_entry = _raw_entry(suite, "syn-f05-nar-dst-low-loose")
    model_map = {
        "solaris-main-1": "alpha-main-1",
        "solaris-worker-low": "alpha-worker-low",
        "vega-review": "beta-review",
    }
    provider_map = {"synlab-meter": "relab-meter"}
    changed = copy.deepcopy(original_entry)
    changed["scenario_id"] = "syn-relabelled"
    changed["scenario"]["name"] = "syn-relabelled"
    changed["models"] = {
        model_map[model_id]: {
            **copy.deepcopy(spec),
            "family": m.model_family(model_map[model_id]),
        }
        for model_id, spec in original_entry["models"].items()
    }
    changed["providers"] = {
        provider_map[provider_id]: {
            **copy.deepcopy(provider),
            "models": [model_map[model_id] for model_id in provider["models"]],
            "default_model": model_map[provider["default_model"]],
        }
        for provider_id, provider in original_entry["providers"].items()
    }
    changed["scenario"]["providers"] = {
        provider_map[provider_id]: copy.deepcopy(spec)
        for provider_id, spec in original_entry["scenario"]["providers"].items()
    }
    changed["declared_candidates"] = {
        **copy.deepcopy(original_entry["declared_candidates"]),
        "main_candidate": model_map[original_entry["declared_candidates"]["main_candidate"]],
        "worker_candidate": model_map[original_entry["declared_candidates"]["worker_candidate"]],
        "reviewer_candidate": model_map[
            original_entry["declared_candidates"]["reviewer_candidate"]
        ],
    }
    assert m.structural_fingerprint(changed) == m.structural_fingerprint(original_entry)
    assert m.scenario_input_fingerprint(changed) != m.scenario_input_fingerprint(original_entry)
    original = _analyze_entry(original_entry, "orig")
    relabeled = _analyze_entry(changed, "relabelled")
    assert relabeled.boundary == original.boundary
    for left, right in zip(original.results, relabeled.results, strict=True):
        assert left.selection_status == right.selection_status
        assert left.selected_outcome == right.selected_outcome
        assert left.selected_worker_fit_centi == right.selected_worker_fit_centi
        if left.selected is not None and right.selected is not None:
            assert list(left.selected.assurance_gap_codes) == list(
                right.selected.assurance_gap_codes
            )
            for field in ("main_id", "worker_id"):
                left_value = getattr(left.selected, field)
                right_value = getattr(right.selected, field)
                if left_value is None:
                    assert right_value is None
                else:
                    provider_id, _, model_id = str(left_value).partition("/")
                    assert right_value == f"{provider_map[provider_id]}/{model_map[model_id]}"
            assert right.selected.worker_fit_centi == left.selected.worker_fit_centi


# ---------------------------------------------------------------- M4 domain expansion


def test_m4_domain_expansion_non_decreasing_max_fit_not_automatic_outcome(
    suite: m.SyntheticSuite,
) -> None:
    original_rows = _oracle_fixture(extra_worker=False)
    expanded_rows = _oracle_fixture(extra_worker=True)
    original = crew_tradeoff.analyze_scenario(original_rows, profiles=crew_tradeoff.UNIQUE_PROFILES)
    expanded = crew_tradeoff.analyze_scenario(expanded_rows, profiles=crew_tradeoff.UNIQUE_PROFILES)
    original_signatures = {a.primary_signature for a in original.assignments}
    expanded_signatures = {a.primary_signature for a in expanded.assignments}
    assert original_signatures <= expanded_signatures
    expanded_admissible = expanded.boundary.best_known_admissible_worker_fit_centi
    original_admissible = original.boundary.best_known_admissible_worker_fit_centi
    assert expanded_admissible is not None
    assert original_admissible is not None
    assert expanded_admissible >= original_admissible
    expanded_feasible = expanded.boundary.best_known_feasible_worker_fit_centi
    original_feasible = original.boundary.best_known_feasible_worker_fit_centi
    assert expanded_feasible is not None
    assert original_feasible is not None
    assert expanded_feasible >= original_feasible
    # Domain expansion does not automatically improve the selected outcome under every profile.
    original_w = original.result_for("W")
    expanded_w = expanded.result_for("W")
    assert original_w.selected_outcome == "FEASIBLE"
    assert expanded_w.selected_outcome == "DEGRADED"
    assert expanded_w.selected_worker_fit_centi is not None
    assert original_w.selected_worker_fit_centi is not None
    assert expanded_w.selected_worker_fit_centi > original_w.selected_worker_fit_centi


# ---------------------------------------------------------------- M5 evidence removal


def test_m5_evidence_removal_guardrail_unknown_is_not_pass(
    suite: m.SyntheticSuite,
) -> None:
    for kind in ("absolute", "relative"):
        guardrail = crew_tradeoff.WorkerGuardrailConfig(
            kind=kind, parameter_centi=0 if kind == "absolute" else 2000
        )
        assert guardrail.evaluate(None, 9000) == crew_tradeoff.GUARDRAIL_UNKNOWN
        assert guardrail.evaluate(None, None) == crew_tradeoff.GUARDRAIL_UNKNOWN
    control = _analyze_entry(_raw_entry(suite, "syn-e2-control"), "syn-e2-control")
    intervention = _analyze_entry(_raw_entry(suite, "syn-e2-intervention"), "syn-e2-intervention")
    # E2 intervention removes worker bench -> worker role-fit evidence becomes unknown.
    for profile in crew_tradeoff.UNIQUE_PROFILES:
        if not profile.guardrail.enabled:
            continue
        result = intervention.result_for(profile.profile_id)
        assert (result.guardrail_unknown_count or 0) > 0
        assert (result.guardrail_pass_count or 0) + (result.guardrail_fail_count or 0) + (
            result.guardrail_unknown_count or 0
        ) == intervention.base_admissible_assignment_count
        if result.selection_status == crew_tradeoff.SELECTED and result.selected is not None:
            assert result.selected.worker_fit_centi is not None
            decision = profile.guardrail.evaluate(
                result.selected.worker_fit_centi,
                intervention.boundary.best_known_admissible_worker_fit_centi,
            )
            assert decision == crew_tradeoff.GUARDRAIL_PASS
    # Removing worker evidence is not converted into a PASS or a known zero worker fit.
    assert (
        intervention.unknown_worker_fit_assignment_count
        > control.unknown_worker_fit_assignment_count
    )
    for assignment in intervention.assignments:
        if assignment.worker_fit_centi is None:
            for profile in crew_tradeoff.UNIQUE_PROFILES:
                if profile.guardrail.enabled:
                    assert (
                        profile.guardrail.evaluate(
                            assignment.worker_fit_centi,
                            intervention.boundary.best_known_admissible_worker_fit_centi,
                        )
                        == crew_tradeoff.GUARDRAIL_UNKNOWN
                    )


# ---------------------------------------------------------------- M8 isolation


def _globals_snapshot() -> dict[str, Any]:
    return {
        "providers": dict(providers.PROVIDERS),
        "table": plan_table.active(),
        "allowance": json.dumps(plans.ALLOWANCE_USD, sort_keys=True),
        "fraction": json.dumps(plans.WINDOW_FRACTION, sort_keys=True),
        "profiles": json.dumps(roles.PROFILES, sort_keys=True),
        "meta": json.dumps({str(k): list(v) for k, v in pricing.META.items()}, sort_keys=True),
        "generation": live_plans.generation(),
        "live_path": live_plans._path,  # pyright: ignore[reportPrivateUsage]
        "listed_models": sorted(load_models().keys()),
        "listed_scenarios": list_scenarios(),
    }


def load_models() -> dict[str, Any]:
    from openhood.scenario.schema import load_models as _load_models

    return _load_models()


def test_m8_isolation_no_production_mutation_no_home_network_writes(
    suite: m.SyntheticSuite,
    evaluation: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    sentinel = tmp_path / "openhood-pr3-sentinel-should-not-exist.json"
    old_path = live_plans._path  # pyright: ignore[reportPrivateUsage]
    live_plans.persist_to(sentinel)
    before = _globals_snapshot()
    default_report_before = build_report("plus-claude-api")

    def no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("synthetic evaluation must not access the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "socket", no_network)
    try:
        with suite_world(suite.scenario("syn-f01-nar-shd-low-loose")) as built:
            assert built.listed
        # Re-run a full evaluation under the network/home write guards.
        again = evaluate_suite(suite)
        assert len(again.records) == 384
        assert again.result_fingerprint == evaluation.result_fingerprint
        assert not sentinel.exists()
        after = _globals_snapshot()
        assert after == before
        assert not set(providers.PROVIDERS).intersection({"synlab-meter", "px-e1-meter"})
        assert all(
            not str(model_id).startswith(("solaris-", "vega-", "orion-", "aster-", "vela-"))
            for model_id in load_models()
        )
        assert default_report_before == build_report("plus-claude-api")
        assert list_scenarios() == before["listed_scenarios"]
        assert "tradeoff" not in build_report("plus-claude-api")
    finally:
        live_plans.persist_to(old_path)
        if sentinel.exists():
            sentinel.unlink()
