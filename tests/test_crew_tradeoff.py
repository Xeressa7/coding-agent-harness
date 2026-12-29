"""PR-2 lab-only worker-fit guardrail sensitivity & objective trade-off tests."""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from openhood.core import crew_optimizer, crew_proposal, crew_tradeoff
from openhood.core.crew_proposal import Listed
from openhood.scenario.evaluate import (
    build_report,
    format_tradeoff_markdown,
    reference_answer,
    tradeoff_report,
)
from openhood.scenario.schema import list_scenarios, load_scenario
from openhood.scenario.world import world

ROLES = crew_proposal.PROPOSAL_ROLES

FROZEN_LEGACY_REFERENCE = {
    "both-held-no-fallback": "INFEASIBLE",
    "claude-api-local-ollama": "DEGRADED",
    "claude-api-opencode-go": "DEGRADED",
    "goat-opencode-go-claude-api": "DEGRADED",
    "goat-opencode-go-vision-gap": "DEGRADED",
    "goat-plus": "FEASIBLE",
    "google-ultra-opencode-go": "FEASIBLE",
    "plus-claude-api": "FEASIBLE",
    "plus-google-ultra-claude-api": "FEASIBLE",
    "plus-opencode-go-cold": "DEGRADED",
    "plus-opencode-go-tight-quota": "DEGRADED",
    "pro200-claude-api": "FEASIBLE",
    "pro200-leader-exhausted-fallback": "DEGRADED",
    "pro200-mid-task-handover": "FEASIBLE",
    "pro200-opencode-go": "DEGRADED",
    "single-chatgpt-plus": "DEGRADED",
    "single-opencode-go": "DEGRADED",
}

EXPECTED_TRANSITIONS = {
    "claude-api-opencode-go",
    "goat-opencode-go-claude-api",
    "plus-opencode-go-cold",
    "plus-opencode-go-tight-quota",
    "pro200-opencode-go",
}

FROZEN_LEGACY_DIGESTS = {
    "both-held-no-fallback": ("8ef94c945656659af97927c10bf87ce9df9119db720f16159de909b6eeb1a978"),
    "claude-api-local-ollama": ("2f831b1ac94137b9b562147b2225f8e8152daf4c99c4fb132c2c2107c29e1149"),
    "claude-api-opencode-go": ("031c63683af6720d94187048d64ec4b8b0e1f252ed6e9b5572cd4756525c764f"),
    "goat-opencode-go-claude-api": (
        "ed5b1eee951d4f4263fdbd3656c84729ca24cbefc907b04fc92ea0b318a55085"
    ),
    "goat-opencode-go-vision-gap": (
        "5ae7be949c40f658dbd96677beccc60a22dc81398594830038fbb49b47a22634"
    ),
    "goat-plus": ("c25a5edd991c054a28c43c5324f3e0efa8ef1c4828973ffc0fe905c7a28d5ea6"),
    "google-ultra-opencode-go": (
        "6b4fd57edc63b222cdef570f8d3a719fc3853fe92b74f469d367e93aca9fc5eb"
    ),
    "plus-claude-api": ("676d6a9d429546cfa554db3d9fc6a5f3e5a54597a4fdf6b2f2c0394048ce3c0b"),
    "plus-google-ultra-claude-api": (
        "e8e39947d0260385902400a3fb981236ef6b5bacc82d7ca0c7586ade31c260cc"
    ),
    "plus-opencode-go-cold": ("894821dc961e8ceeb019e41e20f6cfc7ff6ba97eb67a1eb07e78acb87287b3e6"),
    "plus-opencode-go-tight-quota": (
        "256041f99caeef5ed0d55c65fc3d4b3e338d73c6018cf714ca0508b31c9bce0d"
    ),
    "pro200-claude-api": ("a8084d6071658c40aea36fe10eebe88da15810ccc5442fee75ac1713473d82b7"),
    "pro200-leader-exhausted-fallback": (
        "a4fb4a35edff83f45dfdff55b9d83959b51f1cc87297a4f778ceb376c0e40f76"
    ),
    "pro200-mid-task-handover": (
        "a8084d6071658c40aea36fe10eebe88da15810ccc5442fee75ac1713473d82b7"
    ),
    "pro200-opencode-go": ("1da7c09aa810a89f97996fbc1e254eb56d14b3a029912eb071be82b5b7d37914"),
    "single-chatgpt-plus": ("d9e27b52cb819dc16fa016f50b9986dac4267a9e32621145754083d97b5076ba"),
    "single-opencode-go": ("f861a90c6946710ca97ac6a09a67904e71c441c5005e1048f76b200954ec7481"),
}


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    return tradeoff_report()


@pytest.fixture(scope="module")
def pr1_optimized() -> dict[str, crew_optimizer.OptimizationResult]:
    out: dict[str, crew_optimizer.OptimizationResult] = {}
    for name in list_scenarios():
        with world(load_scenario(name)) as w:
            listed = list(w.listed)
        out[name] = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=listed))
    return out


def _row(
    provider: str,
    model: str,
    roles: Mapping[str, float | None],
    *,
    core_score: float | None = 60.0,
    cost_band: str = "cheap",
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
        core_score=core_score,
        cost_band=cost_band,
        cost_text=f"cost: {cost_band}",
        effort_hints={role: "medium" for role in ROLES},
    )


def _four_condition_fixture(
    *,
    include_impossible: bool = False,
    unknown_cost_for_degraded: bool = False,
    include_invalid_first: bool = False,
) -> list[Listed]:
    """Highest worker DEGRADED; 3 FEASIBLE; legacy objective picks lower worker FEASIBLE."""
    rows = [
        _row("p1", "m-high", {"main": 70.0}, core_score=90.0),
        _row("p1", "m-low", {"main": 95.0}, core_score=70.0),
        _row("p2", "w-high", {"worker": 60.0}, core_score=90.0, cost_band="expensive"),
        _row("p3", "w-low", {"worker": 40.0}, core_score=60.0),
        _row(
            "p4",
            "w-deg",
            {"worker": 90.0},
            core_score=None,
            cost_band="unknown" if unknown_cost_for_degraded else "mid",
        ),
        _row("p5", "r-rev", {"reviewer": 80.0}, core_score=90.0),
        _row("p6", "d-des", {"designer": 70.0}, core_score=90.0),
    ]
    if include_impossible:
        rows.append(
            _row(
                "p2",
                "w-impossible",
                {"worker": 100.0},
                core_score=95.0,
                cost_band="mid",
            )
        )
    if include_invalid_first:
        rows.append(_row("p1", "a-too-low", {"main": 10.0}, core_score=10.0))
    return rows


def _all_unknown_fixture() -> list[Listed]:
    return [
        _row("p1", "m-main", {"main": 85.0}, core_score=90.0),
        _row("p2", "u-worker", {"worker": None}, core_score=85.0),
        _row("p3", "r-rev", {"reviewer": 80.0}, core_score=90.0),
        _row("p4", "d-des", {"designer": 70.0}, core_score=90.0),
    ]


def _known_and_unknown_fixture() -> list[Listed]:
    return [
        _row("p1", "m-main", {"main": 85.0}, core_score=90.0),
        _row("p2", "k-known", {"worker": 30.0}, core_score=80.0),
        _row("p3", "u-unknown", {"worker": None}, core_score=80.0),
        _row("p4", "r-rev", {"reviewer": 80.0}, core_score=90.0),
        _row("p5", "d-des", {"designer": 70.0}, core_score=90.0),
    ]


def _evidence_effect_fixture() -> list[Listed]:
    """L picks FEASIBLE unknown; K cannot and picks known DEGRADED."""
    return [
        _row("p1", "m-main", {"main": 85.0}, core_score=90.0),
        _row("p2", "u-unknown", {"worker": None}, core_score=80.0),
        _row("p3", "k-degraded", {"worker": 50.0}, core_score=None),
        _row("p4", "r-rev", {"reviewer": 80.0}, core_score=90.0),
        _row("p5", "d-des", {"designer": 70.0}, core_score=90.0),
    ]


def _degraded_only_fixture() -> list[Listed]:
    return [
        _row("p1", "m-main", {"main": 85.0}, core_score=90.0),
        _row("p2", "w-worker", {"worker": 70.0}, core_score=80.0),
    ]


def _custom_profile(
    profile_id: str,
    *,
    kind: str = "absolute",
    parameter: int | None = 0,
    evidence_mode: str = "known_required",
    objective_version: str = "legacy-lab-objective-v1",
) -> crew_tradeoff.TradeoffProfile:
    return crew_tradeoff.TradeoffProfile(
        profile_id=profile_id,
        label=profile_id,
        evidence_mode=evidence_mode,
        guardrail=crew_tradeoff.WorkerGuardrailConfig(kind=kind, parameter_centi=parameter),
        objective_version=objective_version,
    )


def _result(report: Mapping[str, Any], scenario: str, profile_id: str) -> Mapping[str, Any]:
    for item in report["scenarios"]:
        if item["scenario_name"] != scenario:
            continue
        for result in item["results"]:
            if result["profile"]["profile_id"] == profile_id:
                return result
    raise KeyError((scenario, profile_id))


def _matrix_row(report: Mapping[str, Any], profile_id: str) -> Mapping[str, Any]:
    for row in report["profile_matrix"]:
        if row["profile_id"] == profile_id:
            return row
    raise KeyError(profile_id)


def _oracle_assignments(listed: Sequence[Listed]) -> list[dict[str, Any]]:
    """Independent declared-domain brute force: primary x mandatory fallback Cartesian."""
    fits = {role: [row for row in listed if role not in row.refused] for role in ROLES}
    options: dict[str, list[Listed | None]] = {}
    for role in ROLES:
        if not fits[role]:
            options[role] = [None]
        elif role == "reviewer":
            options[role] = [*fits[role], None]
        else:
            options[role] = list(fits[role])
    by_id = {row.id: row for row in listed}
    out: list[dict[str, Any]] = []
    for combo in itertools.product(*(options[role] for role in ROLES)):
        primary = dict(zip(ROLES, combo, strict=True))
        fallback_lists: list[list[Listed | None]] = []
        for role in ROLES:
            row = primary[role]
            if row is None or not fits[role]:
                fallback_lists.append([None])
                continue
            cross = [m for m in fits[role] if m.provider != row.provider]
            if not cross:
                fallback_lists.append([None])
            elif role == "main" or row.quota_unreadable:
                fallback_lists.append(list(cross))
            else:
                fallback_lists.append([None])
        for fallback_combo in itertools.product(*fallback_lists):
            fallbacks = dict(zip(ROLES, fallback_combo, strict=True))
            answer: dict[str, Any] = {}
            for role in ROLES:
                row = primary[role]
                if row is None:
                    continue
                hint = row.effort_hints.get(role)
                entry: dict[str, Any] = {
                    "model": row.id,
                    "effort": hint if hint in row.efforts else None,
                    "reason": "oracle",
                }
                spare = fallbacks[role]
                if spare is not None:
                    spare_hint = spare.effort_hints.get(role)
                    entry["fallback"] = {
                        "model": spare.id,
                        "effort": spare_hint if spare_hint in spare.efforts else None,
                        "reason": "oracle fallback",
                    }
                answer[role] = entry
            picks, problems = crew_proposal.check(answer, listed)
            if problems:
                continue
            assessment = crew_optimizer.assess_legacy(listed, picks, problems)
            if assessment.outcome not in ("FEASIBLE", "DEGRADED"):
                continue
            objective = crew_optimizer.objective_for(listed, picks, assessment)
            worker_pick = picks.get("worker")
            worker_row = by_id.get(worker_pick.target.label) if worker_pick is not None else None
            worker_score = worker_row.role_scores.get("worker") if worker_row is not None else None
            worker_fit = None if worker_score is None else int(round(worker_score * 100))
            required = objective.required_roles
            unpicked = sum(1 for role in required if picks.get(role) is None)
            out.append(
                {
                    "outcome": assessment.outcome,
                    "worker_fit_centi": worker_fit,
                    "total_role_fit_centi": objective.role_fit_sum_centi,
                    "cost_rank_sum": objective.cost_rank_sum,
                    "unknown_cost_roles": objective.unknown_cost_roles,
                    "cost_comparable": objective.unknown_cost_roles == 0 and unpicked == 0,
                    "sort_key": objective.sort_key(),
                    "knowledgeable": worker_fit is not None,
                }
            )
    return out


def _oracle_frontier(
    entries: Sequence[tuple[tuple[int | float, ...], tuple[bool, ...]]],
) -> list[tuple[int | float, ...]]:
    """Entries are (criteria, (maximize? per dim)); minimize otherwise."""
    unique: set[tuple[int | float, ...]] = set()
    for criteria, directions in entries:
        dominated = False
        for other, other_dirs in entries:
            if other == criteria:
                continue
            assert directions == other_dirs
            better_or_equal = True
            strict = False
            for a, b, maximize in zip(criteria, other, directions, strict=True):
                if maximize:
                    if b < a:
                        better_or_equal = False
                        break
                    if b > a:
                        strict = True
                else:
                    if b > a:
                        better_or_equal = False
                        break
                    if b < a:
                        strict = True
            if better_or_equal and strict:
                dominated = True
                break
        if not dominated:
            unique.add(criteria)
    return sorted(unique)


# --------------------------------------------------------------------------- golden compatibility


def test_legacy_optimizer_golden_unchanged(
    pr1_optimized: dict[str, crew_optimizer.OptimizationResult],
) -> None:
    statuses = [result.status for result in pr1_optimized.values()]
    assert statuses.count("FEASIBLE") == 11
    assert statuses.count("DEGRADED") == 5
    assert statuses.count("INFEASIBLE") == 1
    assert statuses.count("INVALID") == 0
    for name, result in pr1_optimized.items():
        assert result.search_complete is True, name
        assert result.optimality_proven is True, name
        assert result.search_stats.budget_exhausted_reason is None
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=(), policy_version="legacy-v2")
        )
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(
                listed=(), objective_version="worker-fit-first-lab-v1"
            )
        )


def test_l_profile_matches_pr1_legacy_optimizer(
    report: dict[str, Any], pr1_optimized: dict[str, crew_optimizer.OptimizationResult]
) -> None:
    for name, result in pr1_optimized.items():
        profile_result = _result(report, name, "L")
        if result.status == "INFEASIBLE":
            assert profile_result["selection_status"] == "BASE_INFEASIBLE"
            assert profile_result["legacy_outcome_status"] == "INFEASIBLE"
            assert profile_result["selected"] is None
            continue
        assert profile_result["selection_status"] == "SELECTED"
        assert profile_result["legacy_outcome_status"] == result.status
        selected = profile_result["selected"]
        assert selected is not None
        assert result.best is not None
        assert selected["primary_signature"] == [
            None if item is None else list(item) for item in result.best.primary_signature
        ]
        assert selected["outcome"] == result.best.outcome
        assert selected["total_role_fit_centi"] == result.best.objective.role_fit_sum_centi
        assert selected["cost_rank_sum"] == result.best.objective.cost_rank_sum
        worker_pick = result.best.picks.get("worker")
        worker_fit = None
        if worker_pick is not None:
            with world(load_scenario(name)) as w:
                row = next((m for m in w.listed if m.id == worker_pick.target.label), None)
            if row is not None:
                score = row.role_scores.get("worker")
                if score is not None:
                    worker_fit = int(round(score * 100))
        assert selected["worker_fit_centi"] == worker_fit


def test_legacy_reference_baseline_and_all_five_transitions_unchanged(
    report: dict[str, Any],
) -> None:
    legacy_row = _matrix_row(report, "legacy_reference")
    assert legacy_row["selected_feasible"] == 6
    assert legacy_row["selected_degraded"] == 10
    assert legacy_row["base_infeasible"] == 1
    assert legacy_row["selected_total"] == 16
    l_row = _matrix_row(report, "L")
    assert l_row["selected_feasible"] == 11
    assert l_row["selected_degraded"] == 5
    assert l_row["base_infeasible"] == 1
    assert l_row["search_complete_count"] == 17
    assert l_row["optimality_proven_count"] == 17
    transitions = {row["scenario"]: row for row in report["transitions"]}
    assert set(transitions) == EXPECTED_TRANSITIONS
    for name in EXPECTED_TRANSITIONS:
        row = transitions[name]
        assert row["legacy_reference_outcome"] == "DEGRADED"
        assert row["optimizer_outcome"] == "FEASIBLE"
        assert row["legacy_degradation_avoidable"] is True
        assert _result(report, name, "L")["legacy_degradation_avoidable"] is True
        assert row["assurance_gaps_removed"] == ["same_model_critical_roles"]
        assert row["observed_worker_delta_centi"] < 0
        assert row["legacy_worker_fit_centi"] > row["optimizer_worker_fit_centi"]
    expected_workers = {
        "claude-api-opencode-go": (
            "lab-opencode-go/deepseek-v4.1-flash",
            "lab-anthropic-api/claude-haiku-5-5",
            5079,
            2579,
        ),
        "goat-opencode-go-claude-api": (
            "lab-commandcode-goat/deepseek-v4.1-flash",
            "lab-anthropic-api/claude-haiku-5-5",
            5079,
            2579,
        ),
        "plus-opencode-go-cold": (
            "lab-chatgpt-plus/gpt-6.3-astra",
            "lab-chatgpt-plus/gpt-6-luna",
            6213,
            2072,
        ),
        "plus-opencode-go-tight-quota": (
            "lab-chatgpt-plus/gpt-6.3-astra",
            "lab-chatgpt-plus/gpt-6-luna",
            6213,
            2072,
        ),
        "pro200-opencode-go": (
            "lab-chatgpt-pro-200/gpt-6.3-astra",
            "lab-chatgpt-pro-200/gpt-6-luna",
            6213,
            2072,
        ),
    }
    for name, (
        legacy_worker,
        optimizer_worker,
        legacy_fit,
        optimizer_fit,
    ) in expected_workers.items():
        row = transitions[name]
        assert row["legacy_worker_id"] == legacy_worker
        assert row["optimizer_worker_id"] == optimizer_worker
        assert row["legacy_worker_fit_centi"] == legacy_fit
        assert row["optimizer_worker_fit_centi"] == optimizer_fit
        assert row["observed_worker_delta_centi"] == optimizer_fit - legacy_fit
        assert row["minimum_worker_regret_for_feasible_centi"] == legacy_fit - optimizer_fit


def test_legacy_digest_unchanged() -> None:
    for name in list_scenarios():
        with world(load_scenario(name)) as w:
            listed = list(w.listed)
        request = crew_optimizer.OptimizationRequest(listed=listed)
        digest = crew_optimizer.input_digest(request)
        assert digest == FROZEN_LEGACY_DIGESTS[name]
        reversed_digest = crew_optimizer.input_digest(
            crew_optimizer.OptimizationRequest(listed=list(reversed(listed)))
        )
        assert reversed_digest == digest
    assert crew_optimizer.POLICY_VERSION == "legacy-v1"
    assert crew_optimizer.OBJECTIVE_VERSION == "legacy-lab-objective-v1"


def test_tradeoff_analysis_is_explicit_opt_in(report: dict[str, Any]) -> None:
    default = build_report("plus-claude-api")
    assert "tradeoff" not in default
    assert "analysis_version" not in default
    assert default["outcome"] == "FEASIBLE"
    assert default["reference"]["outcome"] == "FEASIBLE"
    assert default["comparison"]["selectors"]["legacy_reference"]["status"] == "FEASIBLE"
    assert report["analysis_version"] == crew_tradeoff.ANALYSIS_VERSION
    assert report["frozen_baseline_commit"] == "ebeaf6c"
    from openhood.scenario.cli import app

    command_names = {command.name for command in app.registered_commands}
    assert "run" in command_names
    assert "tradeoff" in command_names


def test_production_paths_do_not_select_lab_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("production/default paths must not call lab tradeoff analysis")

    monkeypatch.setattr(crew_tradeoff, "analyze_scenario", boom)
    monkeypatch.setattr(crew_tradeoff, "analyze_tradeoffs", boom)
    with world(load_scenario("plus-claude-api")) as w:
        listed = list(w.listed)
        answer = reference_answer(listed)
    assert answer
    report = build_report("plus-claude-api")
    assert report["outcome"] == "FEASIBLE"
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=listed))
    assert result.status == "FEASIBLE"
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(
                listed=listed, objective_version=crew_tradeoff.WORKER_FIRST_OBJECTIVE_VERSION
            )
        )


# --------------------------------------------------------------------------- guardrail bounds


def test_absolute_floor_accepts_exact_boundary_and_rejects_one_centi_below() -> None:
    guardrail = crew_tradeoff.WorkerGuardrailConfig(
        kind=crew_tradeoff.GUARDRAIL_ABSOLUTE, parameter_centi=6000
    )
    assert guardrail.evaluate(6000, 9000) == crew_tradeoff.GUARDRAIL_PASS
    assert guardrail.evaluate(5999, 9000) == crew_tradeoff.GUARDRAIL_FAIL
    rows = _four_condition_fixture()
    analysis = crew_tradeoff.analyze_scenario(
        rows,
        scenario_name="boundary",
        profiles=(
            _custom_profile("A6000", parameter=6000),
            _custom_profile("A6001", parameter=6001),
        ),
    )
    exact = analysis.result_for("A6000")
    below = analysis.result_for("A6001")
    assert exact.selection_status == "SELECTED"
    assert exact.selected is not None
    assert exact.selected.worker_fit_centi == 6000
    assert exact.selected.outcome == "FEASIBLE"
    assert below.selected is not None
    assert below.selected.worker_fit_centi == 9000
    assert below.selected.outcome == "DEGRADED"


def test_relative_tolerance_accepts_exact_boundary_and_rejects_one_centi_excess() -> None:
    guardrail = crew_tradeoff.WorkerGuardrailConfig(
        kind=crew_tradeoff.GUARDRAIL_RELATIVE, parameter_centi=3000
    )
    assert guardrail.evaluate(6000, 9000) == crew_tradeoff.GUARDRAIL_PASS
    assert guardrail.evaluate(5999, 9000) == crew_tradeoff.GUARDRAIL_FAIL
    rows = _four_condition_fixture()
    analysis = crew_tradeoff.analyze_scenario(
        rows,
        scenario_name="relative-boundary",
        profiles=(
            _custom_profile("R3000", kind="relative", parameter=3000),
            _custom_profile("R2999", kind="relative", parameter=2999),
        ),
    )
    exact = analysis.result_for("R3000")
    excess = analysis.result_for("R2999")
    assert exact.selection_status == "SELECTED"
    assert exact.selected is not None
    assert exact.selected.worker_fit_centi == 6000
    assert exact.selected.outcome == "FEASIBLE"
    assert excess.selected is not None
    assert excess.selected.worker_fit_centi == 9000
    assert excess.selected.outcome == "DEGRADED"


def test_guardrail_rejects_out_of_range_parameters() -> None:
    for value in (-1, 10001, 4000.0, True, "4000"):
        with pytest.raises(crew_tradeoff.TradeoffConfigError):
            crew_tradeoff.WorkerGuardrailConfig(
                kind=crew_tradeoff.GUARDRAIL_ABSOLUTE,
                parameter_centi=value,  # type: ignore[arg-type]
            )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.WorkerGuardrailConfig(kind=crew_tradeoff.GUARDRAIL_NONE, parameter_centi=0)
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.WorkerGuardrailConfig(
            kind=crew_tradeoff.GUARDRAIL_ABSOLUTE, parameter_centi=None
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffRequest(listed=(), profile=crew_tradeoff.LEGACY_PROFILE, max_nodes=0)
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffRequest(
            listed=(),
            profile=crew_tradeoff.LEGACY_PROFILE,
            max_nodes=True,  # type: ignore[arg-type]
        )


def test_guardrail_rejects_ambiguous_configuration() -> None:
    absolute = crew_tradeoff.WorkerGuardrailConfig(
        kind=crew_tradeoff.GUARDRAIL_ABSOLUTE, parameter_centi=4000
    )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffProfile(
            profile_id="legacy-with-guardrail",
            label="x",
            evidence_mode="legacy",
            guardrail=absolute,
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffProfile(
            profile_id="worker-first-with-guardrail",
            label="x",
            evidence_mode="known_required",
            guardrail=absolute,
            objective_version=crew_tradeoff.WORKER_FIRST_OBJECTIVE_VERSION,
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffProfile(
            profile_id="legacy-worker-first",
            label="x",
            evidence_mode="legacy",
            objective_version=crew_tradeoff.WORKER_FIRST_OBJECTIVE_VERSION,
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffProfile(
            profile_id="unknown-objective",
            label="x",
            objective_version="balanced-weighted-v1",
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.TradeoffProfile(
            profile_id="unknown-version",
            label="x",
            base_policy_version="legacy-v2",
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.WorkerGuardrailConfig(
            kind="combined",
            parameter_centi=4000,  # type: ignore[arg-type]
        )
    with pytest.raises(crew_tradeoff.TradeoffConfigError):
        crew_tradeoff.analyze_scenario(
            _four_condition_fixture(),
            profiles=(crew_tradeoff.LEGACY_PROFILE, crew_tradeoff.LEGACY_PROFILE),
        )


def test_best_worker_reference_excludes_structurally_impossible_assignments() -> None:
    rows = _four_condition_fixture(include_impossible=True)
    analysis = crew_tradeoff.analyze_scenario(rows, scenario_name="impossible")
    assert analysis.base_admissible_assignment_count == 5
    assert analysis.boundary.best_known_admissible_worker_fit_centi == 9000
    assert all(a.worker_id != "p7/w-impossible" for a in analysis.assignments)


def test_best_worker_reference_includes_degraded_assignments() -> None:
    analysis = crew_tradeoff.analyze_scenario(
        _four_condition_fixture(), scenario_name="degraded-reference"
    )
    assert analysis.boundary.best_known_admissible_worker_fit_centi == 9000
    assert analysis.boundary.best_known_feasible_worker_fit_centi == 6000
    assert analysis.boundary.minimum_worker_regret_for_feasible_centi == 3000
    best = [a for a in analysis.assignments if a.worker_fit_centi == 9000]
    assert best and all(a.outcome == "DEGRADED" for a in best)


# --------------------------------------------------------------------------- unknown evidence


def test_unknown_worker_fit_is_not_zero() -> None:
    analysis = crew_tradeoff.analyze_scenario(_all_unknown_fixture(), scenario_name="all-unknown")
    assert analysis.base_admissible_assignment_count == 1
    assert analysis.known_worker_fit_assignment_count == 0
    assert analysis.unknown_worker_fit_assignment_count == 1
    assert analysis.boundary.best_known_admissible_worker_fit_centi is None
    assert analysis.boundary.best_known_feasible_worker_fit_centi is None
    assert analysis.boundary.minimum_worker_regret_for_feasible_centi is None
    legacy = analysis.result_for("L")
    assert legacy.selection_status == "SELECTED"
    assert legacy.selected is not None
    assert legacy.selected.worker_fit_centi is None
    assert legacy.selected_outcome == "FEASIBLE"
    assert legacy.worker_regret_vs_best_known_centi is None
    assert analysis.exact_assignment_pareto_frontier == ()


def test_unknown_worker_fit_does_not_pass_guardrail() -> None:
    rows = _known_and_unknown_fixture()
    analysis = crew_tradeoff.analyze_scenario(
        rows,
        scenario_name="unknown-guardrail",
        profiles=(
            _custom_profile("A0", parameter=0),
            _custom_profile("A3000", parameter=3000),
            _custom_profile("A4000", parameter=4000),
        ),
    )
    zero_floor = analysis.result_for("A0")
    assert zero_floor.guardrail_pass_count == 1
    assert zero_floor.guardrail_fail_count == 0
    assert zero_floor.guardrail_unknown_count == 1
    assert zero_floor.selected is not None
    assert zero_floor.selected.worker_fit_centi == 3000
    exact = analysis.result_for("A3000")
    assert exact.selected is not None
    assert exact.selected.worker_fit_centi == 3000
    assert exact.guardrail_unknown_count == 1
    assert exact.selected is not None and exact.selected.worker_fit_centi != 0


def test_unknown_distinguished_from_known_below_floor() -> None:
    analysis = crew_tradeoff.analyze_scenario(
        _known_and_unknown_fixture(),
        scenario_name="distinguish",
        profiles=(_custom_profile("A4000", parameter=4000),),
    )
    result = analysis.result_for("A4000")
    assert result.selection_status == "NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"
    assert result.legacy_outcome_status is None
    assert result.guardrail_pass_count == 0
    assert result.guardrail_fail_count == 1
    assert result.guardrail_unknown_count == 1
    assert result.admissible_assignment_count == 0


def test_all_unknown_returns_insufficient_evidence() -> None:
    analysis = crew_tradeoff.analyze_scenario(_all_unknown_fixture(), scenario_name="all-unknown")
    for profile_id in ("K", "W", "A(2000)", "A(6000)", "R(2000)", "R(4000)"):
        result = analysis.result_for(profile_id)
        assert result.selection_status == "INSUFFICIENT_EVIDENCE", profile_id
        assert result.legacy_outcome_status is None
        assert result.selected is None
        if result.guardrail_pass_count is not None:
            assert result.guardrail_pass_count == 0
            assert result.guardrail_fail_count == 0
            assert result.guardrail_unknown_count == 1


def test_known_only_control_isolates_evidence_effect() -> None:
    analysis = crew_tradeoff.analyze_scenario(
        _evidence_effect_fixture(), scenario_name="evidence-effect"
    )
    legacy = analysis.result_for("L")
    known = analysis.result_for("K")
    assert legacy.selected_outcome == "FEASIBLE"
    assert legacy.selected is not None and legacy.selected.worker_fit_centi is None
    assert known.selected_outcome == "DEGRADED"
    assert known.selected is not None and known.selected.worker_fit_centi == 5000
    assert legacy.admissible_assignment_count == 2
    assert known.admissible_assignment_count == 1
    assert legacy.selection_status == "SELECTED"
    assert known.selection_status == "SELECTED"


def test_no_admissible_assignment_is_not_legacy_invalid() -> None:
    analysis = crew_tradeoff.analyze_scenario(
        _four_condition_fixture(),
        scenario_name="no-admissible",
        profiles=(_custom_profile("A10000", parameter=10000),),
    )
    result = analysis.result_for("A10000")
    assert analysis.base_admissible_assignment_count == 5
    assert analysis.legacy_reference is None
    assert result.selection_status == "NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT"
    assert result.legacy_outcome_status is None
    assert result.selected is None
    assert result.admissible_assignment_count == 0
    assert result.search_complete is True
    assert result.optimality_proven is True
    assert result.guardrail_pass_count == 0
    assert result.guardrail_fail_count == 5


def test_incomplete_search_does_not_claim_nonexistence() -> None:
    rows = _four_condition_fixture(include_invalid_first=True)
    legacy_answer = {
        "main": {"model": "p1/m-high", "effort": "medium", "reason": "synthetic"},
        "worker": {"model": "p4/w-deg", "effort": "medium", "reason": "synthetic"},
        "reviewer": {"model": "p5/r-rev", "effort": "medium", "reason": "synthetic"},
        "designer": {"model": "p6/d-des", "effort": "medium", "reason": "synthetic"},
    }
    analysis = crew_tradeoff.analyze_scenario(
        rows,
        scenario_name="incomplete",
        max_nodes=1,
        legacy_reference_answer=legacy_answer,
    )
    assert analysis.search_complete is False
    assert analysis.optimality_proven is False
    assert analysis.legacy_reference is not None
    assert analysis.legacy_reference.outcome == "DEGRADED"
    assert analysis.legacy_degradation_avoidable is None
    assert analysis.transition is None
    assert analysis.boundary.exact is False
    for field in (
        "best_known_admissible_worker_fit_centi",
        "best_known_feasible_worker_fit_centi",
        "minimum_worker_regret_for_feasible_centi",
        "max_absolute_floor_preserving_feasible_centi",
        "minimum_relative_tolerance_for_feasible_centi",
    ):
        assert getattr(analysis.boundary, field) is None, field
    for result in analysis.results:
        assert result.search_complete is False
        assert result.optimality_proven is False
        assert result.selection_status is None
        assert result.legacy_outcome_status is None
        assert result.selected is None
    complete = crew_tradeoff.analyze_scenario(rows, scenario_name="complete")
    assert complete.search_complete is True
    assert complete.optimality_proven is True
    assert complete.base_admissible_assignment_count == 5
    assert complete.result_for("L").selection_status == "SELECTED"


# --------------------------------------------------------------------------- metamorphic


def test_metamorphic_aliases_and_monotonicity(report: dict[str, Any]) -> None:
    aliases = {"A(0)": "K", "R(10000)": "K", "R(0)": "W"}
    for alias_id, canonical_id in aliases.items():
        for scenario in report["scenarios"]:
            alias = _result(report, scenario["scenario_name"], alias_id)
            canonical = _result(report, scenario["scenario_name"], canonical_id)
            assert alias["selection_status"] == canonical["selection_status"]
            assert alias["legacy_outcome_status"] == canonical["legacy_outcome_status"]
            assert alias["selected_worker_fit_centi"] == canonical["selected_worker_fit_centi"]
            assert alias["selected_outcome"] == canonical["selected_outcome"]
            if alias_id != "R(0)":
                assert (
                    alias["admissible_assignment_count"] == canonical["admissible_assignment_count"]
                )
                assert (
                    alias["admissible_feasible_assignment_count"]
                    == canonical["admissible_feasible_assignment_count"]
                )
    floor_ids = ["A(0)", "A(2000)", "A(4000)", "A(6000)", "A(8000)", "A(10000)"]
    tolerance_ids = ["R(0)", "R(2000)", "R(4000)", "R(6000)", "R(8000)", "R(10000)"]
    for scenario in report["scenarios"]:
        name = scenario["scenario_name"]
        floor_adm = [_result(report, name, pid)["admissible_assignment_count"] for pid in floor_ids]
        floor_feas = [
            _result(report, name, pid)["admissible_feasible_assignment_count"] for pid in floor_ids
        ]
        assert all(a >= b for a, b in zip(floor_adm, floor_adm[1:], strict=False))
        assert all(a >= b for a, b in zip(floor_feas, floor_feas[1:], strict=False))
        tol_adm = [
            _result(report, name, pid)["admissible_assignment_count"] for pid in tolerance_ids
        ]
        tol_feas = [
            _result(report, name, pid)["admissible_feasible_assignment_count"]
            for pid in tolerance_ids
        ]
        assert all(a <= b for a, b in zip(tol_adm, tol_adm[1:], strict=False))
        assert all(a <= b for a, b in zip(tol_feas, tol_feas[1:], strict=False))


def test_guardrail_excluding_current_winner_preserves_or_changes_correctly() -> None:
    rows = _four_condition_fixture()
    analysis = crew_tradeoff.analyze_scenario(
        rows,
        scenario_name="winner-change",
        profiles=(
            crew_tradeoff.KNOWN_ONLY_PROFILE,
            _custom_profile("A4000", parameter=4000),
            _custom_profile("A6000", parameter=6000),
            _custom_profile("R6000", kind="relative", parameter=6000),
            _custom_profile("R4000", kind="relative", parameter=4000),
        ),
    )
    baseline = analysis.result_for("K")
    assert baseline.selected is not None
    assert baseline.selected.worker_fit_centi == 4000
    same_floor = analysis.result_for("A4000")
    assert same_floor.selected is not None
    assert same_floor.selected.primary_signature == baseline.selected.primary_signature
    changed_floor = analysis.result_for("A6000")
    assert changed_floor.selected is not None
    assert changed_floor.selected.worker_fit_centi == 6000
    assert changed_floor.selected.primary_signature != baseline.selected.primary_signature
    same_tolerance = analysis.result_for("R6000")
    assert same_tolerance.selected is not None
    assert same_tolerance.selected.primary_signature == baseline.selected.primary_signature
    changed_tolerance = analysis.result_for("R4000")
    assert changed_tolerance.selected is not None
    assert changed_tolerance.selected.worker_fit_centi == 6000


def test_permutation_determinism_and_digests() -> None:
    rows = _four_condition_fixture()
    forward = crew_tradeoff.analyze_scenario(rows, scenario_name="perm")
    request_forward = crew_tradeoff.TradeoffRequest(
        listed=rows, profile=crew_tradeoff.KNOWN_ONLY_PROFILE
    )
    digest = crew_tradeoff.input_digest(request_forward)
    for order in (list(reversed(rows)), rows[3:] + rows[:3], rows[1:] + rows[:1]):
        other = crew_tradeoff.analyze_scenario(order, scenario_name="perm")
        assert other.input_digest == forward.input_digest
        for result_a, result_b in zip(forward.results, other.results, strict=True):
            assert result_a.result_digest == result_b.result_digest
            assert result_a.selection_status == result_b.selection_status
            assert result_a.selected_worker_fit_centi == result_b.selected_worker_fit_centi
            assert result_a.selected_outcome == result_b.selected_outcome
            assert result_a.admissible_assignment_count == result_b.admissible_assignment_count
        other_request = crew_tradeoff.TradeoffRequest(
            listed=order, profile=crew_tradeoff.KNOWN_ONLY_PROFILE
        )
        assert crew_tradeoff.input_digest(other_request) == digest
    first = crew_tradeoff.evaluate_tradeoff(request_forward)
    second = crew_tradeoff.evaluate_tradeoff(
        crew_tradeoff.TradeoffRequest(
            listed=list(reversed(rows)), profile=crew_tradeoff.KNOWN_ONLY_PROFILE
        )
    )
    assert first.result_digest == second.result_digest
    assert first.selected is not None and second.selected is not None
    assert first.selected.primary_signature == second.selected.primary_signature


def test_worker_first_picks_max_known_admissible(report: dict[str, Any]) -> None:
    for scenario in report["scenarios"]:
        boundary = scenario["reference_boundary"]
        result = _result(report, scenario["scenario_name"], "W")
        best = boundary["best_known_admissible_worker_fit_centi"]
        if scenario["coverage"]["base_admissible_assignment_count"] == 0:
            assert result["selection_status"] == "BASE_INFEASIBLE"
        elif best is None:
            assert result["selection_status"] == "INSUFFICIENT_EVIDENCE"
        else:
            assert result["selection_status"] == "SELECTED"
            assert result["selected_worker_fit_centi"] == best
    synthetic = crew_tradeoff.analyze_scenario(
        _four_condition_fixture(), scenario_name="worker-first"
    )
    winner = synthetic.result_for("W")
    assert winner.selected is not None
    assert winner.selected.worker_fit_centi == 9000
    assert winner.selected.outcome == "DEGRADED"


def test_strict_guardrail_excludes_unknown(report: dict[str, Any]) -> None:
    for scenario in report["scenarios"]:
        for result in scenario["results"]:
            profile = result["profile"]
            if profile["guardrail"]["kind"] == "none":
                continue
            if scenario["coverage"]["unknown_worker_fit_assignment_count"] == 0:
                continue
            if result["selected"] is not None:
                assert result["selected"]["worker_fit_centi"] is not None
            assert (
                result["guardrail_unknown_count"]
                == scenario["coverage"]["unknown_worker_fit_assignment_count"]
            )
            assert result["guardrail_pass_count"] is not None
            assert result["guardrail_fail_count"] is not None
            if result["selection_status"] == "SELECTED":
                assert result["guardrail_pass_count"] > 0


# --------------------------------------------------------------------------- exactness/oracle


def _assert_oracle_matches(rows: Sequence[Listed], *, scenario_name: str = "oracle") -> None:
    analysis = crew_tradeoff.analyze_scenario(rows, scenario_name=scenario_name)
    oracle = _oracle_assignments(rows)
    analysis_keys = {
        (
            a.outcome,
            a.worker_fit_centi,
            a.total_role_fit_centi,
            a.cost_rank_sum,
            a.unknown_cost_roles,
            a.cost_comparable,
            a.objective.sort_key(),
        )
        for a in analysis.assignments
    }
    oracle_keys = {
        (
            item["outcome"],
            item["worker_fit_centi"],
            item["total_role_fit_centi"],
            item["cost_rank_sum"],
            item["unknown_cost_roles"],
            item["cost_comparable"],
            item["sort_key"],
        )
        for item in oracle
    }
    assert analysis_keys == oracle_keys
    known = [item for item in oracle if item["worker_fit_centi"] is not None]
    known_feasible = [item for item in known if item["outcome"] == "FEASIBLE"]
    oracle_best = max((int(item["worker_fit_centi"]) for item in known), default=None)
    oracle_feasible = max((int(item["worker_fit_centi"]) for item in known_feasible), default=None)
    assert analysis.boundary.best_known_admissible_worker_fit_centi == oracle_best
    assert analysis.boundary.best_known_feasible_worker_fit_centi == oracle_feasible
    oracle_regret = (
        None if oracle_best is None or oracle_feasible is None else oracle_best - oracle_feasible
    )
    assert analysis.boundary.minimum_worker_regret_for_feasible_centi == oracle_regret
    assert analysis.boundary.max_absolute_floor_preserving_feasible_centi == oracle_feasible
    assert analysis.boundary.minimum_relative_tolerance_for_feasible_centi == oracle_regret
    for profile in crew_tradeoff.UNIQUE_PROFILES:
        result = analysis.result_for(profile.profile_id)
        admissible: list[dict[str, Any]] = []
        for item in oracle:
            if profile.known_required and item["worker_fit_centi"] is None:
                continue
            if profile.guardrail.enabled:
                state = profile.guardrail.evaluate(item["worker_fit_centi"], oracle_best)
                if state != crew_tradeoff.GUARDRAIL_PASS:
                    continue
            admissible.append(item)
        if not oracle:
            assert result.selection_status == "BASE_INFEASIBLE"
            continue
        if not admissible:
            continue
        if profile.objective_version == crew_tradeoff.WORKER_FIRST_OBJECTIVE_VERSION:
            winner = min(
                admissible,
                key=lambda item: (-int(item["worker_fit_centi"]), item["sort_key"]),
            )
        else:
            winner = min(admissible, key=lambda item: item["sort_key"])
        assert result.selected is not None
        assert result.selected.worker_fit_centi == winner["worker_fit_centi"]
        assert result.selected.outcome == winner["outcome"]
        assert result.selected.objective.sort_key() == winner["sort_key"]
    exact_primary = _oracle_frontier(
        [
            (
                (
                    0 if item["outcome"] == "FEASIBLE" else 1,
                    int(item["worker_fit_centi"]),
                ),
                (False, True),
            )
            for item in known
        ]
    )
    assert sorted(point["criteria"] for point in analysis.exact_assignment_pareto_frontier) == [
        list(item) for item in exact_primary
    ]
    exact_secondary = _oracle_frontier(
        [
            (
                (
                    0 if item["outcome"] == "FEASIBLE" else 1,
                    int(item["worker_fit_centi"]),
                    int(item["cost_rank_sum"]),
                ),
                (False, True, False),
            )
            for item in known
            if item["cost_comparable"]
        ]
    )
    assert sorted(
        point["criteria"] for point in analysis.exact_assignment_pareto_frontier_secondary
    ) == [list(item) for item in exact_secondary]
    assert len(
        {tuple(point["criteria"]) for point in analysis.exact_assignment_pareto_frontier}
    ) == len(analysis.exact_assignment_pareto_frontier)


def test_exactness_oracle_four_condition_fixture() -> None:
    rows = _four_condition_fixture()
    _assert_oracle_matches(rows, scenario_name="four-condition-oracle")
    analysis = crew_tradeoff.analyze_scenario(rows, scenario_name="four-condition")
    # 1. highest worker-fit assignment is DEGRADED
    highest = max(analysis.assignments, key=lambda a: a.worker_fit_centi or -1)
    assert highest.worker_fit_centi == 9000
    assert highest.outcome == "DEGRADED"
    # 2. multiple FEASIBLE assignments exist
    feasible = [a for a in analysis.assignments if a.outcome == "FEASIBLE"]
    assert len(feasible) == 3
    # 3. legacy objective selects lower worker-fit FEASIBLE
    legacy = analysis.result_for("L")
    assert legacy.selected is not None
    assert legacy.selected.outcome == "FEASIBLE"
    assert legacy.selected.worker_fit_centi == 4000
    # 4. another FEASIBLE assignment has higher worker-fit
    assert any(a.outcome == "FEASIBLE" and a.worker_fit_centi == 6000 for a in analysis.assignments)
    assert analysis.boundary.minimum_worker_regret_for_feasible_centi == 3000
    assert analysis.boundary.best_known_admissible_worker_fit_centi == 9000
    assert analysis.boundary.best_known_feasible_worker_fit_centi == 6000


def test_exactness_oracle_dominated_equal_and_unknown_cost_cases() -> None:
    rows = _four_condition_fixture()
    _assert_oracle_matches(rows, scenario_name="dominated-equal")
    analysis = crew_tradeoff.analyze_scenario(rows, scenario_name="equal-cost")
    # Two FEASIBLE assignments share (FEASIBLE, 4000, cost 4); one deterministic point.
    secondary = [
        point
        for point in analysis.exact_assignment_pareto_frontier_secondary
        if point["criteria"][:2] == [0, 4000]
    ]
    assert len(secondary) == 1
    repeated = crew_tradeoff.analyze_scenario(rows, scenario_name="equal-cost")
    repeated_secondary = [
        point
        for point in repeated.exact_assignment_pareto_frontier_secondary
        if point["criteria"][:2] == [0, 4000]
    ]
    assert (
        repeated_secondary[0]["assignment"]["primary_signature"]
        == secondary[0]["assignment"]["primary_signature"]
    )

    unknown_rows = _four_condition_fixture(unknown_cost_for_degraded=True)
    _assert_oracle_matches(unknown_rows, scenario_name="unknown-cost")
    unknown_analysis = crew_tradeoff.analyze_scenario(
        unknown_rows, scenario_name="unknown-cost-check"
    )
    assert unknown_analysis.incomparable_cost_assignment_count == 2
    assert unknown_analysis.comparable_cost_assignment_count == 3
    assert all(
        point["assignment"]["cost_comparable"] is True
        for point in unknown_analysis.exact_assignment_pareto_frontier_secondary
    )
    assert all(
        point["assignment"]["worker_fit_centi"] != 9000
        for point in unknown_analysis.exact_assignment_pareto_frontier_secondary
    )
    assert any(
        point["assignment"]["worker_fit_centi"] == 9000
        for point in unknown_analysis.exact_assignment_pareto_frontier
    )
    assert unknown_analysis.pareto_coverage["incomparable_cost_assignments"] == 2


def test_minimum_regret_null_without_known_feasible() -> None:
    analysis = crew_tradeoff.analyze_scenario(_degraded_only_fixture(), scenario_name="no-feasible")
    assert analysis.base_admissible_assignment_count == 1
    assert analysis.boundary.best_known_admissible_worker_fit_centi == 7000
    assert analysis.boundary.best_known_feasible_worker_fit_centi is None
    assert analysis.boundary.minimum_worker_regret_for_feasible_centi is None
    assert analysis.boundary.max_absolute_floor_preserving_feasible_centi is None
    assert analysis.boundary.minimum_relative_tolerance_for_feasible_centi is None
    result = analysis.result_for("L")
    assert result.selected is not None
    assert result.selected.outcome == "DEGRADED"
    assert analysis.exact_assignment_pareto_frontier[0]["criteria"] == [1, 7000]


# --------------------------------------------------------------------------- coverage/counts/report


def test_profile_matrix_scenarios_and_alias_counts(report: dict[str, Any]) -> None:
    assert report["unique_profile_count"] == 12
    assert report["alias_profile_count"] == 3
    assert report["scenario_count"] == 17
    assert report["unique_scenario_profile_evaluations"] == 204
    assert len(report["profiles"]) == 15
    assert len(report["profile_matrix"]) == 16  # legacy reference + 12 unique + 3 aliases
    assert len(report["scenarios"]) == 17
    for scenario in report["scenarios"]:
        assert len(scenario["results"]) == 15
        unique_results = [
            result for result in scenario["results"] if result["profile"]["alias_of"] is None
        ]
        assert len(unique_results) == 12
    assert (
        sum(
            len([r for r in scenario["results"] if r["profile"]["alias_of"] is None])
            for scenario in report["scenarios"]
        )
        == 204
    )
    for row in report["profile_matrix"]:
        if row["profile_id"] == "legacy_reference":
            assert (
                row["selected_feasible"] + row["selected_degraded"] + row["base_infeasible"] == 17
            )
            continue
        total = (
            row["selected_feasible"]
            + row["selected_degraded"]
            + row["base_infeasible"]
            + row["evidence_blocked"]
            + row["guardrail_blocked"]
            + row["unresolved_incomplete"]
        )
        assert total == 17, row["profile_id"]
        assert row["search_complete_count"] == 17
        assert row["optimality_proven_count"] == 17


def test_sensitivity_invariants_and_denominators(report: dict[str, Any]) -> None:
    curves = report["sensitivity_curves"]
    floor = curves["absolute_floor"]
    tolerance = curves["relative_tolerance"]
    assert [row["threshold_centi"] for row in floor] == [0, 2000, 4000, 6000, 8000, 10000]
    assert [row["threshold_centi"] for row in tolerance] == [
        0,
        2000,
        4000,
        6000,
        8000,
        10000,
    ]
    for row in floor:
        assert row["total_scenario_denominator"] == 17
        assert row["selected_denominator"] == row["selected_total"]
        assert row["feasible_total_denominator"] == 17
        assert row["selected_feasible"] + row["selected_degraded"] == row["selected_total"]
        assert row["not_selected_total"] == 17 - row["selected_total"]
        assert row["blocked_total"] == row["evidence_blocked"] + row["guardrail_blocked"]
        assert row["selected_feasible_over_total"] == f"{row['selected_feasible']}/17"
        if row["selected_total"]:
            assert (
                row["selected_feasible_over_selected"]
                == f"{row['selected_feasible']}/{row['selected_total']}"
            )
        else:
            assert row["selected_feasible_over_selected"] is None
    for a, b in zip(floor, floor[1:], strict=False):
        assert b["total_admissible_assignments"] <= a["total_admissible_assignments"]
        assert (
            b["scenarios_with_admissible_feasible_assignment"]
            <= a["scenarios_with_admissible_feasible_assignment"]
        )
        assert (
            b["total_admissible_feasible_assignments"] <= a["total_admissible_feasible_assignments"]
        )
    for a, b in zip(tolerance, tolerance[1:], strict=False):
        assert b["total_admissible_assignments"] >= a["total_admissible_assignments"]
        assert (
            b["scenarios_with_admissible_feasible_assignment"]
            >= a["scenarios_with_admissible_feasible_assignment"]
        )
        assert (
            b["total_admissible_feasible_assignments"] >= a["total_admissible_feasible_assignments"]
        )
    # Floor 0 and tolerance 10000 aliases equal K; tolerance 0 alias equals W.
    assert floor[0]["profile_id"] == "A(0)"
    assert tolerance[-1]["profile_id"] == "R(10000)"
    assert tolerance[0]["profile_id"] == "R(0)"
    assert floor[0]["selected_feasible"] == _matrix_row(report, "K")["selected_feasible"]
    assert tolerance[-1]["selected_feasible"] == _matrix_row(report, "K")["selected_feasible"]
    assert tolerance[0]["selected_feasible"] == _matrix_row(report, "W")["selected_feasible"]


def test_transition_table_has_all_table_b_fields_and_boolean_fields(
    report: dict[str, Any],
) -> None:
    required_fields = {
        "legacy_worker_fit_centi",
        "optimizer_worker_fit_centi",
        "best_known_admissible_worker_fit_centi",
        "best_known_feasible_worker_fit_centi",
        "observed_worker_delta_centi",
        "minimum_worker_regret_for_feasible_centi",
        "worker_first_outcome",
        "worker_first_worker_fit_centi",
        "max_absolute_floor_preserving_feasible_centi",
        "minimum_relative_tolerance_for_feasible_centi",
        "assurance_gaps_removed",
        "main_fit_delta_centi",
        "total_role_fit_delta_centi",
        "cost_rank_delta",
        "legacy_degradation_avoidable",
        "feasible_under_guardrail",
        "feasible_with_no_known_worker_regret",
        "feasible_without_worker_regression_vs_legacy",
        "worker_regression_avoidable_at_same_outcome",
    }
    transitions = report["transitions"]
    assert len(transitions) == 5
    for row in transitions:
        assert required_fields <= set(row)
        assert row["minimum_worker_regret_for_feasible_centi"] > 0
        assert row["feasible_with_no_known_worker_regret"] is False
        assert row["feasible_under_guardrail"] is True
        assert row["feasible_without_worker_regression_vs_legacy"] is False
        assert row["worker_regression_avoidable_at_same_outcome"] is False
        assert row["worker_first_outcome"] == "DEGRADED"
        assert row["total_role_fit_delta_centi"] < 0


def test_pareto_observed_scope_is_profile_winners_not_exact(report: dict[str, Any]) -> None:
    unique_ids = {"L", "K", "W"}
    unique_ids.update(f"A({v})" for v in (2000, 4000, 6000, 8000, 10000))
    unique_ids.update(f"R({v})" for v in (2000, 4000, 6000, 8000))
    for scenario in report["pareto"]["per_scenario"]:
        coverage = scenario["pareto_coverage"]
        assert "exact_assignment_pareto_frontier" in scenario
        assert "exact_assignment_pareto_frontier_secondary" in scenario
        assert "observed_profile_pareto_frontier" in scenario
        assert "observed_profile_pareto_frontier_secondary" in scenario
        for point in scenario["observed_profile_pareto_frontier"]:
            assert set(point["profile_ids"]) <= unique_ids
        for point in scenario["observed_profile_pareto_frontier_secondary"]:
            assert set(point["profile_ids"]) <= unique_ids
        assert coverage["observed_selected_winners"] <= 12
        assert (
            coverage["excluded_from_primary_due_unknown_worker_fit"]
            == coverage["unknown_worker_fit_assignments"]
        )
        assert coverage["incomparable_cost_assignments"] == (
            coverage["total_assignments"] - coverage["comparable_cost_assignments"]
        )


def test_evidence_coverage_and_boundary_tables(report: dict[str, Any]) -> None:
    coverage = report["evidence_coverage"]
    totals = coverage["totals"]
    assert totals["scenarios"] == 17
    assert totals["total_base_admissible_assignments"] == 2056
    assert (
        totals["total_known_worker_fit_assignments"]
        + totals["total_unknown_worker_fit_assignments"]
        == totals["total_base_admissible_assignments"]
    )
    assert totals["total_feasible_assignments"] + totals["total_degraded_assignments"] == 2056
    assert totals["scenarios_with_complete_search"] == 17
    assert len(coverage["per_scenario"]) == 17
    for row in coverage["per_scenario"]:
        assert (
            row["known_worker_fit_assignment_count"] + row["unknown_worker_fit_assignment_count"]
            == row["base_admissible_assignment_count"]
        )
        assert row["search_complete"] is True
        assert row["optimality_proven"] is True
        assert len(row["input_digest"]) == 64
        if row["unknown_worker_fit_assignment_count"]:
            assert row["guardrail_counts"]
            for counts in row["guardrail_counts"].values():
                assert (
                    counts["pass"] + counts["fail"] + counts["unknown"]
                    == (row["base_admissible_assignment_count"])
                )
    boundary_by_name = {row["scenario"]: row for row in report["tradeoff_boundary"]}
    assert boundary_by_name["both-held-no-fallback"]["legacy_reference_outcome"] == "INFEASIBLE"
    assert (
        boundary_by_name["both-held-no-fallback"]["best_known_admissible_worker_fit_centi"] is None
    )
    assert (
        boundary_by_name["claude-api-opencode-go"]["minimum_worker_regret_for_feasible_centi"]
        == 2500
    )
    assert (
        boundary_by_name["plus-opencode-go-cold"]["minimum_worker_regret_for_feasible_centi"]
        == 4141
    )
    for row in report["tradeoff_boundary"]:
        regret = row["minimum_worker_regret_for_feasible_centi"]
        if regret is not None:
            assert regret >= 0
            assert regret == (
                row["best_known_admissible_worker_fit_centi"]
                - row["best_known_feasible_worker_fit_centi"]
            )
            assert (
                row["max_absolute_floor_preserving_feasible_centi"]
                == row["best_known_feasible_worker_fit_centi"]
            )
            assert row["minimum_relative_tolerance_for_feasible_centi"] == regret


def test_report_wording_limitations_and_decision_inputs(report: dict[str, Any]) -> None:
    markdown = format_tradeoff_markdown(report)
    payload = json.dumps(report, ensure_ascii=False)
    required = (
        "worker role-fit regression",
        "assurance gap reduction",
        "legacy outcome improvement",
        "minimum worker-fit sacrifice",
        "unknown evidence",
        "policy-induced selection change",
    )
    for phrase in required:
        assert phrase in markdown.lower()
        assert phrase in payload.lower()
    forbidden = (
        "better model",
        "higher task quality",
        "safer crew",
        "more capable worker",
        "production-ready",
        "optimal product objective",
    )
    for phrase in forbidden:
        assert phrase not in markdown.lower()
        assert phrase not in payload.lower()
    assert report["limitations"] in markdown
    assert "Role-fit, mevcut değerlendirme sisteminin ürettiği bir seçim sinyalidir." in markdown
    assert "production policy önerisi değildir." in markdown
    assert "Decision inputs for policy-v2" in markdown
    assert report["threshold_statement"] in markdown
    assert "recommend a production floor" in report["threshold_statement"]
    assert len(report["decision_inputs"]) == 10
    for index, item in enumerate(report["decision_inputs"], start=1):
        assert item["question"].startswith(f"{index}.")
        assert item["answer"]
    assert report["decision_inputs"][-1]["data"]["threshold_acceptability"] == "undecided"
    assert report["frozen_baseline_commit"] == "ebeaf6c"
    assert report["protocol"].endswith("protokol.md")
    assert "aliases" in report["frozen_profile_grid"]
    assert "A(0)" in report["frozen_profile_grid"]["aliases"]
