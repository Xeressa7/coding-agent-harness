"""PR-1 lab-only CrewOptimizer reference: contract, determinism, oracle and legacy safety."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from openhood.core import crew_optimizer, crew_proposal
from openhood.core.crew_proposal import Listed, Pick, Target
from openhood.scenario.evaluate import (
    LEGACY_LLM_PROBE_LABEL,
    LEGACY_LLM_PROBE_OUTCOMES,
    build_report,
    format_markdown,
    legacy_degradation_avoidable,
)
from openhood.scenario.schema import list_scenarios, load_scenario
from openhood.scenario.world import world

ROLES = crew_proposal.PROPOSAL_ROLES

LEGACY_REFERENCE_BASELINE = {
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


@pytest.fixture(scope="module")
def all_reports() -> dict[str, dict[str, Any]]:
    return {name: build_report(name) for name in list_scenarios()}


@pytest.fixture(scope="module")
def all_optimized() -> dict[str, tuple[list[Listed], crew_optimizer.OptimizationResult]]:
    out: dict[str, tuple[list[Listed], crew_optimizer.OptimizationResult]] = {}
    for name in list_scenarios():
        with world(load_scenario(name)) as w:
            listed = list(w.listed)
        out[name] = (
            listed,
            crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=listed)),
        )
    return out


def _objective_json_key(objective: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        objective["outcome_rank"],
        tuple(objective["assurance_gaps"]),
        objective["unscored_required_roles"],
        -objective["role_fit_sum_centi"],
        objective["unknown_cost_roles"],
        objective["cost_rank_sum"],
    )


def _row(
    provider: str,
    model: str,
    *,
    refused: Mapping[str, str] | None = None,
    quota_unreadable: bool = False,
    role_scores: Mapping[str, float | None] | None = None,
    core_score: float | None = 60.0,
    cost_band: str = "cheap",
    capability: Any = None,
    efforts: tuple[str, ...] = ("medium",),
    effort_hints: Mapping[str, str | None] | None = None,
) -> Listed:
    scores = {role: 70.0 for role in ROLES} if role_scores is None else dict(role_scores)
    hints = {role: "medium" for role in ROLES} if effort_hints is None else dict(effort_hints)
    return Listed(
        provider=provider,
        model=model,
        line=f"{provider}/{model}",
        efforts=efforts,
        refused=dict(refused or {}),
        quota_unreadable=quota_unreadable,
        capability=capability,
        role_scores=scores,
        core_score=core_score,
        cost_band=cost_band,
        cost_text=f"cost: {cost_band}",
        effort_hints=hints,
    )


def _targets(result: crew_optimizer.OptimizationResult) -> dict[str, tuple[str, str, str | None]]:
    assert result.best is not None
    return {
        role: (pick.target.provider, pick.target.model, pick.target.effort)
        for role, pick in result.best.picks.items()
    }


def _fallback_targets(
    result: crew_optimizer.OptimizationResult,
) -> dict[str, tuple[str, str, str | None] | None]:
    assert result.best is not None
    return {
        role: (
            None
            if pick.fallback is None
            else (pick.fallback.provider, pick.fallback.model, pick.fallback.effort)
        )
        for role, pick in result.best.picks.items()
    }


_TargetTuple = tuple[str, str, str | None]
_FullTargetMap = dict[str, tuple[_TargetTuple | None, _TargetTuple | None]]


def _target_tuple(target: Target | None) -> _TargetTuple | None:
    if target is None:
        return None
    return (target.provider, target.model, target.effort)


def _full_targets(picks: Mapping[str, Pick]) -> _FullTargetMap:
    return {
        role: (_target_tuple(pick.target), _target_tuple(pick.fallback))
        for role, pick in sorted(picks.items())
    }


def _result_full_targets(result: crew_optimizer.OptimizationResult) -> _FullTargetMap:
    assert result.best is not None
    return _full_targets(result.best.picks)


def _brute_force(
    listed: Sequence[Listed],
) -> tuple[crew_optimizer.ObjectiveScore, _FullTargetMap] | None:
    """Independent declared-domain oracle: primary × mandatory fallback Cartesian product.

    Builds answers itself and calls `crew_proposal.check` directly; it does not call the
    optimizer's completion helper or pruning.
    """
    fits = {role: [row for row in listed if role not in row.refused] for role in ROLES}
    options: dict[str, list[Listed | None]] = {}
    for role in ROLES:
        if not fits[role]:
            options[role] = [None]
        elif role == "reviewer":
            options[role] = [*fits[role], None]
        else:
            options[role] = list(fits[role])
    primary_lists = [options[role] for role in ROLES]
    best: tuple[crew_optimizer.ObjectiveScore, _FullTargetMap] | None = None
    import itertools

    for combo in itertools.product(*primary_lists):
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
                # Readable-quota optional fallbacks are outside the declared domain.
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
                    "reason": "oracle selection",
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
            objective = crew_optimizer.objective_for(listed, picks, assessment)
            if best is None or objective.sort_key() < best[0].sort_key():
                best = (objective, _full_targets(picks))
    return best


def _oracle_fixture(refused: Mapping[str, str] | None = None) -> list[Listed]:
    refuse = {"designer": "image_unknown", "researcher": "no_web"}
    if refused is not None:
        refuse = dict(refused)
    return [
        _row(
            "p1",
            "alpha",
            refused=refuse,
            role_scores={"main": 90.0, "worker": 70.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "beta",
            refused=refuse,
            role_scores={"main": 70.0, "worker": 85.0, "reviewer": 60.0},
        ),
        _row(
            "p2",
            "m-one",
            refused=refuse,
            quota_unreadable=True,
            role_scores={"main": 80.0, "worker": 80.0, "reviewer": 80.0},
        ),
        _row(
            "p2",
            "m-two",
            refused=refuse,
            quota_unreadable=True,
            role_scores={"main": 75.0, "worker": 75.0, "reviewer": 85.0},
        ),
    ]


def _assert_result_matches_oracle(
    result: crew_optimizer.OptimizationResult, rows: Sequence[Listed]
) -> None:
    oracle = _brute_force(rows)
    assert oracle is not None
    assert result.search_complete is True
    assert result.optimality_proven is True
    assert result.best is not None
    assert result.best.objective == oracle[0]
    assert result.best.objective.sort_key() == oracle[0].sort_key()
    assert _result_full_targets(result) == oracle[1]
    assert result.search_stats.budget_exhausted_reason is None


def _assert_matches_oracle(
    rows: Sequence[Listed], *, max_nodes: int | None = None
) -> crew_optimizer.OptimizationResult:
    request = (
        crew_optimizer.OptimizationRequest(listed=rows)
        if max_nodes is None
        else crew_optimizer.OptimizationRequest(listed=rows, max_nodes=max_nodes)
    )
    result = crew_optimizer.optimize(request)
    _assert_result_matches_oracle(result, rows)
    return result


def test_input_order_independence_and_replay_digest() -> None:
    with world(load_scenario("plus-claude-api")) as w:
        listed = list(w.listed)
    forward = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=listed))
    reverse = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=list(reversed(listed)))
    )
    assert forward.input_digest == reverse.input_digest
    assert forward.status == reverse.status
    assert forward.search_stats == reverse.search_stats
    assert forward.best is not None and reverse.best is not None
    assert forward.best.answer == reverse.best.answer
    assert forward.best.objective.sort_key() == reverse.best.objective.sort_key()
    assert _targets(forward) == _targets(reverse)
    assert _fallback_targets(forward) == _fallback_targets(reverse)
    # Rotating the input order changes nothing either.
    rotated = listed[2:] + listed[:2]
    again = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rotated))
    assert again.input_digest == forward.input_digest
    assert again.best is not None
    assert again.best.answer == forward.best.answer


def test_deterministic_tie_break_prefers_canonical_deployment_tuple() -> None:
    rows = [
        _row("lab", "alpha", refused={"researcher": "no_web"}),
        _row("lab", "beta", refused={"researcher": "no_web"}),
    ]
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is not None
    assert result.best.picks["main"].target == Target("lab", "alpha", "medium")
    reversed_result = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=list(reversed(rows)))
    )
    assert reversed_result.best is not None
    assert reversed_result.best.answer == result.best.answer
    assert reversed_result.best.picks["main"].target == result.best.picks["main"].target


def test_all_scenario_outputs_pass_real_check_and_preserve_legacy_baseline(
    all_reports: dict[str, dict[str, Any]],
    all_optimized: dict[str, tuple[list[Listed], crew_optimizer.OptimizationResult]],
) -> None:
    reports = all_reports
    legacy_outcomes = {name: report["reference"]["outcome"] for name, report in reports.items()}
    assert legacy_outcomes == LEGACY_REFERENCE_BASELINE
    legacy_counts = {
        outcome: list(legacy_outcomes.values()).count(outcome)
        for outcome in ("FEASIBLE", "DEGRADED", "INFEASIBLE", "INVALID")
    }
    assert legacy_counts == {"FEASIBLE": 6, "DEGRADED": 10, "INFEASIBLE": 1, "INVALID": 0}
    optimizer_outcomes = {
        name: report["comparison"]["selectors"]["optimizer_reference"]["status"]
        for name, report in reports.items()
    }
    assert list(optimizer_outcomes.values()).count("INVALID") == 0
    assert list(optimizer_outcomes.values()).count("FEASIBLE") == 11
    assert list(optimizer_outcomes.values()).count("DEGRADED") == 5
    assert list(optimizer_outcomes.values()).count("INFEASIBLE") == 1
    assert list(optimizer_outcomes.values()).count("INVALID") == 0
    for report in reports.values():
        selector = report["comparison"]["selectors"]["optimizer_reference"]
        assert selector["search_complete"] is True
        assert selector["optimality_proven"] is True
        assert selector["valid"] in (True, None)
        assert selector["validation_problems"] == []
        assert report["comparison"]["policy_version"] == crew_optimizer.POLICY_VERSION
        assert report["comparison"]["objective_version"] == crew_optimizer.OBJECTIVE_VERSION
        assert selector["label"] == (
            "Lab-only deterministic exact CrewOptimizer reference within the declared legacy "
            "search domain; validates with the unchanged crew_proposal.check and is not "
            "product advice"
        )
        assert "exhaustive" not in selector["label"].lower()
        for alt in selector["alternatives"]:
            assert alt["outcome"] in ("FEASIBLE", "DEGRADED")
    # Direct optimizer outputs on all 17 scenarios also pass check.
    for name, (listed, result) in all_optimized.items():
        assert result.status == optimizer_outcomes[name]
        if result.best is not None:
            _, problems = crew_proposal.check(result.best.answer, listed)
            assert problems == [], (name, problems)
            assert result.validation_problems == ()
            for alternative in result.alternatives:
                _, alt_problems = crew_proposal.check(alternative.answer, listed)
                assert alt_problems == [], (name, alt_problems)
        assert result.search_complete is True
        assert result.optimality_proven is True
        assert result.search_stats.budget_exhausted_reason is None
        assert result.declared_domain["policy_version"] == crew_optimizer.POLICY_VERSION
        assert result.declared_domain["objective_version"] == crew_optimizer.OBJECTIVE_VERSION
        assert "declared legacy lab search domain" in result.declared_domain["optimality_scope"]
        assert "not a global best" in result.declared_domain["optimality_scope"]
        assert "outside the declared domain" in result.declared_domain["fallback"]
        assert "max_nodes bounds primary assignments only" in result.declared_domain["node_limit"]
        assert "not global next-best complete crews" in result.declared_domain["alternatives"]
        assert "not a universal theorem" in result.declared_domain["legacy_no_worse"]
    # Legacy probe baseline is documented and represented per scenario.
    for name, report in reports.items():
        llm = report["comparison"]["selectors"]["legacy_llm"]
        assert llm["status"] == LEGACY_LLM_PROBE_OUTCOMES[name]
        assert llm["documented_probe"]["totals"] == {
            "FEASIBLE": 4,
            "DEGRADED": 12,
            "INFEASIBLE": 1,
            "INVALID": 0,
        }


def test_declared_domain_small_oracle_equals_bruteforce() -> None:
    refused = {"designer": "image_unknown", "researcher": "no_web"}
    rows = [
        _row(
            "p1",
            "alpha",
            refused=refused,
            role_scores={"main": 80.0, "worker": 70.0, "reviewer": 60.0},
        ),
        _row(
            "p1",
            "beta",
            refused=refused,
            role_scores={"main": 70.0, "worker": 72.0, "reviewer": 70.0},
        ),
        _row(
            "p2",
            "gamma",
            refused=refused,
            role_scores={"main": 70.0, "worker": 70.0, "reviewer": 80.0},
            cost_band="expensive",
        ),
    ]
    _assert_matches_oracle(rows)


def test_optimizer_is_never_worse_than_valid_legacy_baseline(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    for name, report in all_reports.items():
        selector = report["comparison"]["selectors"]
        legacy = selector["legacy_reference"]
        optimizer = selector["optimizer_reference"]
        assert legacy["valid"] is True, name
        assert optimizer["search_complete"] is True, name
        if legacy["objective"] is not None and optimizer["objective"] is not None:
            assert _objective_json_key(optimizer["objective"]) <= _objective_json_key(
                legacy["objective"]
            ), name
        if legacy["status"] == "FEASIBLE":
            assert optimizer["status"] == "FEASIBLE", name
        if legacy["status"] == "DEGRADED" and optimizer["status"] == "DEGRADED":
            assert optimizer["legacy_degradation_avoidable"] is False, name
            assert legacy["legacy_degradation_avoidable"] is False, name
        if legacy["status"] == "INFEASIBLE":
            assert optimizer["status"] == "INFEASIBLE", name
        elif legacy["status"] == "DEGRADED":
            assert legacy["legacy_degradation_avoidable"] in (True, False), name
            if optimizer["status"] == "FEASIBLE":
                assert legacy["legacy_degradation_avoidable"] is True, name
            else:
                assert legacy["legacy_degradation_avoidable"] is False, name
        else:
            assert legacy["legacy_degradation_avoidable"] is None, name


def test_objective_delta_and_legacy_degradation_avoidable_metrics(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    report = all_reports["plus-opencode-go-cold"]
    comparison = report["comparison"]
    selectors = comparison["selectors"]
    assert selectors["legacy_reference"]["status"] == "DEGRADED"
    assert selectors["optimizer_reference"]["status"] == "FEASIBLE"
    assert selectors["legacy_reference"]["legacy_degradation_avoidable"] is True
    assert selectors["optimizer_reference"]["legacy_degradation_avoidable"] is True
    assert comparison["legacy_degradation_avoidable"] is True
    assert report["metrics"]["optimizer_legacy_degradation_avoidable"] is True
    assert (
        "avoidability of legacy degradation" in comparison["legacy_degradation_avoidable_semantics"]
    )
    delta = comparison["objective_delta"]
    assert delta is not None
    assert delta["dimension"] == "outcome"
    assert delta["legacy"] == "DEGRADED" and delta["optimizer"] == "FEASIBLE"
    assert delta["delta"] < 0
    assert delta["direction"] == "improved"
    assert delta["improved"] is True
    assert delta["meaningful"] is True
    markdown = format_markdown(report)
    assert "Selector comparison (lab)" in markdown
    assert "`optimizer_reference`" in markdown
    assert "Legacy degradation avoidable" in markdown
    assert "Outcome transition" in markdown

    feasible = all_reports["plus-claude-api"]["comparison"]
    assert feasible["selectors"]["legacy_reference"]["legacy_degradation_avoidable"] is None
    assert feasible["legacy_degradation_avoidable"] is None


def test_objective_delta_counts_and_direction_semantics(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    from collections import Counter

    counts: Counter[str] = Counter()
    for report in all_reports.values():
        delta = report["comparison"]["objective_delta"]
        counts[delta["dimension"] if delta is not None else "equal"] += 1
        if delta is None:
            continue
        assert "direction" in delta and "improved" in delta and "meaningful" in delta
        if delta["dimension"] == "tie_break":
            assert delta["direction"] == "tie_break_only"
            assert delta["improved"] is None
            assert delta["meaningful"] is False
        else:
            assert delta["meaningful"] is True
            assert delta["direction"] in ("improved", "regressed")
        if delta["dimension"] == "assurance_gaps":
            assert delta["field"] == "same_model_critical_roles"
            assert delta["direction"] == "improved"
            assert delta["improved"] is True
            assert delta["better_when"] == "lower"
        if delta["dimension"] == "role_fit_sum_centi":
            assert delta["direction"] == "improved"
            assert delta["improved"] is True
            assert delta["better_when"] == "higher"
    assert counts == {
        "outcome": 5,
        "assurance_gaps": 3,
        "role_fit_sum_centi": 1,
        "tie_break": 6,
        "equal": 2,
    }
    assert sum(counts.values()) == 17


def _feasible_truncated_fixture() -> list[Listed]:
    """Four rows with unique critical roles and a designer alternative (two primaries)."""
    return [
        _row(
            "lab",
            "alpha",
            refused={
                "worker": "training",
                "researcher": "no_web",
                "reviewer": "training",
            },
            role_scores={"main": 80.0, "worker": 70.0, "reviewer": 50.0},
        ),
        _row(
            "lab",
            "beta",
            refused={
                "main": "training",
                "researcher": "no_web",
                "designer": "needs_image",
                "reviewer": "training",
            },
            role_scores={"main": 70.0, "worker": 75.0, "reviewer": 50.0},
        ),
        _row(
            "lab",
            "gamma",
            refused={
                "main": "training",
                "worker": "training",
                "researcher": "no_web",
                "designer": "needs_image",
            },
            role_scores={"main": 70.0, "worker": 60.0, "reviewer": 80.0},
        ),
        _row(
            "lab",
            "delta",
            refused={
                "main": "training",
                "worker": "training",
                "researcher": "no_web",
                "reviewer": "training",
            },
            role_scores={"main": 70.0, "worker": 60.0, "reviewer": 50.0, "designer": 75.0},
        ),
    ]


def test_legacy_degradation_avoidable_semantics_and_truncated_witness() -> None:
    feasible_rows = _feasible_truncated_fixture()
    total = 1 * 1 * 1 * 2 * 2
    truncated = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=feasible_rows, max_nodes=1)
    )
    assert truncated.search_complete is False
    assert truncated.optimality_proven is False
    assert truncated.search_stats.nodes == 1
    assert truncated.search_stats.primary_total == total
    assert truncated.search_stats.budget_exhausted_reason == "primary_node_limit"
    assert truncated.best is not None
    assert truncated.status == "FEASIBLE"
    assert legacy_degradation_avoidable("DEGRADED", truncated) is True
    assert legacy_degradation_avoidable("FEASIBLE", truncated) is None
    assert legacy_degradation_avoidable("INFEASIBLE", truncated) is None

    # First primary is rejected by check (same-family reviewer); no witness before truncation.
    invalid_first = [
        _row(
            "lab",
            "alpha",
            refused={"designer": "image_unknown", "researcher": "no_web"},
            role_scores={"main": 80.0, "worker": 70.0, "reviewer": 50.0},
        ),
        _row(
            "lab",
            "beta",
            refused={"designer": "image_unknown", "researcher": "no_web"},
            role_scores={"main": 75.0, "worker": 70.0, "reviewer": 80.0},
        ),
    ]
    no_witness = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=invalid_first, max_nodes=1)
    )
    assert no_witness.search_complete is False
    assert no_witness.best is None
    assert no_witness.status == "UNKNOWN"
    assert no_witness.search_stats.budget_exhausted_reason == "primary_node_limit"
    assert legacy_degradation_avoidable("DEGRADED", no_witness) is None

    complete = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=feasible_rows))
    assert complete.search_complete is True
    assert complete.search_stats.budget_exhausted_reason is None
    assert complete.status == "FEASIBLE"
    assert legacy_degradation_avoidable("DEGRADED", complete) is True

    # A complete search without a FEASIBLE assignment must return false, never true/null.
    no_feasible_rows = [
        _row(
            "lab",
            "alpha",
            refused={
                "designer": "image_unknown",
                "researcher": "no_web",
                "reviewer": "training",
            },
            role_scores={"main": 80.0, "worker": 70.0},
        )
    ]
    complete_no_witness = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=no_feasible_rows)
    )
    assert complete_no_witness.search_complete is True
    assert complete_no_witness.status == "DEGRADED"
    assert legacy_degradation_avoidable("DEGRADED", complete_no_witness) is False


def test_legacy_degradation_avoidable_absent_when_legacy_not_degraded(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    for name in ("plus-claude-api", "both-held-no-fallback"):
        comparison = all_reports[name]["comparison"]
        assert comparison["selectors"]["legacy_reference"]["status"] != "DEGRADED"
        assert comparison["legacy_degradation_avoidable"] is None
        for key in ("legacy_reference", "optimizer_reference", "legacy_llm"):
            assert comparison["selectors"][key]["legacy_degradation_avoidable"] is None


def test_incomplete_search_is_reported_honestly() -> None:
    rows = [
        _row(
            "p1",
            "alpha",
            refused={"designer": "image_unknown", "researcher": "no_web"},
        ),
        _row(
            "p1",
            "beta",
            refused={"designer": "image_unknown", "researcher": "no_web"},
        ),
        _row(
            "p2",
            "gamma",
            refused={"designer": "image_unknown", "researcher": "no_web"},
        ),
    ]
    total = len(rows) * len(rows) * (len(rows) + 1)
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows, max_nodes=1))
    assert result.search_complete is False
    assert result.optimality_proven is False
    assert result.search_stats.truncated is True
    assert result.search_stats.budget_exhausted_reason == "primary_node_limit"
    assert result.search_stats.nodes == 1
    assert result.search_stats.primary_total == total
    assert result.search_stats.validator_calls == (
        result.search_stats.primary_prefilter_calls + result.search_stats.full_validator_calls
    )
    if result.best is None:
        assert result.status == "UNKNOWN"
    complete = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=rows, max_nodes=total)
    )
    assert complete.search_complete is True
    assert complete.optimality_proven is True
    assert complete.search_stats.truncated is False
    assert complete.search_stats.budget_exhausted_reason is None
    assert complete.status != "UNKNOWN"


def test_contract_versions_objective_and_digest() -> None:
    rows = [
        _row("lab", "alpha", refused={"researcher": "no_web"}),
        _row("lab", "beta", refused={"researcher": "no_web"}),
    ]
    request = crew_optimizer.OptimizationRequest(listed=rows)
    result = crew_optimizer.optimize(request)
    assert result.policy_version == crew_optimizer.POLICY_VERSION == "legacy-v1"
    assert result.objective_version == crew_optimizer.OBJECTIVE_VERSION
    assert result.best is not None
    assert result.best.objective.version == crew_optimizer.OBJECTIVE_VERSION
    digest = result.input_digest
    assert len(digest) == 64 and set(digest) <= set("0123456789abcdef")
    assert (
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=list(reversed(rows)))
        ).input_digest
        == digest
    )
    changed = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(
            listed=[*rows[:-1], _row("lab", "gamma", refused={"researcher": "no_web"})]
        )
    )
    assert changed.input_digest != digest
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=rows, policy_version="legacy-v2")
        )
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=rows, objective_version="v2")
        )
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows, max_nodes=0))


def test_required_fallback_search_checks_all_candidates_not_first_only() -> None:
    refused = {"designer": "image_unknown", "researcher": "no_web"}
    rows = [
        _row(
            "p1",
            "alpha-main",
            refused=refused,
            quota_unreadable=True,
            role_scores={"main": 90.0, "worker": 70.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "alpha-work",
            refused=refused,
            quota_unreadable=True,
            role_scores={"main": 70.0, "worker": 85.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "beta-review",
            refused=refused,
            quota_unreadable=True,
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 95.0},
        ),
        _row(
            "p2",
            "alpha-spare",
            refused=refused,
            role_scores={"main": 80.0, "worker": 80.0, "reviewer": 80.0},
        ),
        _row(
            "p2",
            "beta-spare",
            refused=refused,
            role_scores={"main": 80.0, "worker": 80.0, "reviewer": 80.0},
        ),
    ]
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is not None
    picks = result.best.picks
    assert picks["reviewer"].target == Target("p1", "beta-review", "medium")
    # The lexicographically first cross-provider reviewer fallback shares the leader/worker
    # family and must be rejected; the next cross-provider candidate is the valid one.
    assert picks["reviewer"].fallback == Target("p2", "beta-spare", "medium")
    assert picks["main"].fallback is not None
    assert picks["worker"].fallback is not None
    assert picks["main"].fallback.provider == "p2"
    assert sum(pick.fallback is not None for pick in picks.values()) == 3
    _assert_result_matches_oracle(result, rows)


def test_primary_without_valid_fallback_is_not_greedily_chosen() -> None:
    refused = {"designer": "image_unknown", "researcher": "no_web"}
    rows = [
        _row(
            "p1",
            "alpha-main",
            refused=refused,
            role_scores={"main": 90.0, "worker": 70.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "alpha-work",
            refused=refused,
            role_scores={"main": 70.0, "worker": 85.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "beta-review",
            refused=refused,
            quota_unreadable=True,
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 95.0},
        ),
        _row(
            "p1",
            "gamma-review",
            refused=refused,
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 80.0},
        ),
        _row(
            "p2",
            "alpha-spare",
            refused=refused,
            role_scores={"main": 80.0, "worker": 80.0, "reviewer": 80.0},
        ),
    ]
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is not None
    # p1/beta-review has the best reviewer fit, but its unreadable quota forces a cross-provider
    # reviewer fallback and the only cross-provider family is the leader/worker family; the
    # optimizer must reject that primary and pick the next valid reviewer.
    assert result.best.picks["reviewer"].target == Target("p1", "gamma-review", "medium")


def test_unknown_evidence_is_not_fabricated_or_mutated() -> None:
    refused = {"researcher": "no_web"}
    rows = [
        _row(
            "lab",
            "alpha",
            refused=refused,
            core_score=None,
            role_scores={role: None for role in ROLES},
            cost_band="unknown",
            capability=None,
        ),
        _row(
            "lab",
            "beta",
            refused=refused,
            core_score=None,
            role_scores={role: None for role in ROLES},
            cost_band="unknown",
            capability=None,
        ),
    ]
    before = copy.deepcopy(rows)
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert rows == before
    assert result.best is not None
    assert result.best.objective.scored_required_roles == 0
    assert result.best.objective.unscored_required_roles == len(
        result.best.objective.required_roles
    )
    assert result.best.objective.unknown_cost_roles == len(result.best.objective.required_roles)
    for row in rows:
        assert row.capability is None
        assert row.core_score is None
        assert all(value is None for value in row.role_scores.values())


def test_optimizer_makes_no_llm_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("optimizer must not call the LLM proposer")

    monkeypatch.setattr(crew_proposal, "ask", boom)
    rows = [
        _row("lab", "alpha", refused={"researcher": "no_web"}),
        _row("lab", "beta", refused={"researcher": "no_web"}),
    ]
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is not None
    assert result.search_complete is True


def test_alternatives_are_distinct_and_bounded() -> None:
    rows = [
        _row("lab", "alpha", refused={"researcher": "no_web"}),
        _row("lab", "beta", refused={"researcher": "no_web"}),
        _row("lab", "gamma", refused={"researcher": "no_web"}),
    ]
    result = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=rows, max_alternatives=2)
    )
    assert result.best is not None
    assert 0 < len(result.alternatives) <= 2
    signatures = {result.best.primary_signature}
    alternative_keys = [alternative.objective.sort_key() for alternative in result.alternatives]
    assert alternative_keys == sorted(alternative_keys)
    assert all(key >= result.best.objective.sort_key() for key in alternative_keys)
    for alternative in result.alternatives:
        assert alternative.primary_signature not in signatures
        signatures.add(alternative.primary_signature)
        assert alternative.answer != result.best.answer
        _, problems = crew_proposal.check(alternative.answer, rows)
        assert problems == []
    none = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=rows, max_alternatives=0)
    )
    assert none.alternatives == ()
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=rows, max_alternatives=-1)
        )


def test_evaluation_objective_matches_external_assessment_on_scenarios(
    all_optimized: dict[str, tuple[list[Listed], crew_optimizer.OptimizationResult]],
) -> None:
    from openhood.scenario.evaluate import assess_outcome

    for listed, result in all_optimized.values():
        if result.best is None:
            continue
        evaluation = crew_optimizer.evaluate_answer(result.best.answer, listed)
        assert evaluation.valid is True
        assert evaluation.problems == ()
        assert evaluation.assessment.outcome == result.best.outcome
        assert evaluation.objective == result.best.objective
        # The lab outcome taxonomy stays aligned with the scenario evaluator.
        picks, problems = crew_proposal.check(result.best.answer, listed)
        lab = assess_outcome(listed, picks, problems)
        assert lab["outcome"] == evaluation.assessment.outcome
        assert lab["valid"] == evaluation.assessment.valid
        assert tuple(lab["degraded_reasons"]) == evaluation.assessment.degraded_reasons


def _single_valid_primary_fallback_fixture() -> list[Listed]:
    """One valid primary with three valid canonical main fallbacks and no other valid primary."""
    refused_main_only = {
        "worker": "training",
        "designer": "needs_image",
        "researcher": "no_web",
        "reviewer": "training",
    }
    return [
        _row(
            "p1",
            "alpha",
            refused={"designer": "image_unknown", "researcher": "no_web", "reviewer": "no_web"},
            role_scores={"main": 90.0, "worker": 80.0, "reviewer": 50.0},
        ),
        _row(
            "p2",
            "m1",
            refused=refused_main_only,
            core_score=10.0,
            role_scores={"main": 10.0, "worker": 10.0, "reviewer": 10.0},
        ),
        _row(
            "p2",
            "m2",
            refused=refused_main_only,
            core_score=10.0,
            role_scores={"main": 10.0, "worker": 10.0, "reviewer": 10.0},
        ),
        _row(
            "p3",
            "m3",
            refused=refused_main_only,
            core_score=10.0,
            role_scores={"main": 10.0, "worker": 10.0, "reviewer": 10.0},
        ),
    ]


def test_single_mandatory_fallback_picks_smallest_valid_tie_break() -> None:
    rows = _single_valid_primary_fallback_fixture()
    result = _assert_matches_oracle(rows)
    assert result.best is not None
    picks = result.best.picks
    assert picks["main"].target == Target("p1", "alpha", "medium")
    assert picks["main"].fallback == Target("p2", "m1", "medium")
    assert picks["worker"].target == Target("p1", "alpha", "medium")
    assert picks["worker"].fallback is None
    assert result.alternatives == ()


def test_multiple_valid_completions_preserve_non_tie_break_objective() -> None:
    rows = _single_valid_primary_fallback_fixture()
    objectives: list[crew_optimizer.ObjectiveScore] = []
    for fallback_model in ("m1", "m2", "m3"):
        provider = "p2" if fallback_model != "m3" else "p3"
        answer = {
            "main": {
                "model": "p1/alpha",
                "effort": "medium",
                "reason": "test main",
                "fallback": {
                    "model": f"{provider}/{fallback_model}",
                    "effort": "medium",
                    "reason": "test fallback",
                },
            },
            "worker": {
                "model": "p1/alpha",
                "effort": "medium",
                "reason": "test worker",
            },
        }
        evaluation = crew_optimizer.evaluate_answer(answer, rows)
        assert evaluation.valid is True
        assert evaluation.objective is not None
        objectives.append(evaluation.objective)
    for objective in objectives[1:]:
        for field in (
            "version",
            "outcome",
            "outcome_rank",
            "assurance_gaps",
            "required_roles",
            "scored_required_roles",
            "unscored_required_roles",
            "role_fit_sum_centi",
            "unknown_cost_roles",
            "cost_rank_sum",
        ):
            assert getattr(objective, field) == getattr(objectives[0], field)
    assert len({objective.tie_break for objective in objectives}) == 3
    assert objectives[0].sort_key() < objectives[1].sort_key() < objectives[2].sort_key()
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is not None
    assert result.best.objective == objectives[0]
    assert result.best.picks["main"].fallback == Target("p2", "m1", "medium")


def test_multiple_mandatory_fallbacks_match_independent_cartesian_oracle() -> None:
    rows = _oracle_fixture()
    result = _assert_matches_oracle(rows)
    assert result.best is not None
    # The winning primary carries mandatory main and unreadable-quota worker fallbacks.
    assert sum(pick.fallback is not None for pick in result.best.picks.values()) >= 2


def test_cross_provider_domain_completeness() -> None:
    rows = [
        _row(
            "p1",
            "alpha-main",
            refused={"designer": "image_unknown", "researcher": "no_web"},
            quota_unreadable=True,
            role_scores={"main": 90.0, "worker": 80.0, "reviewer": 50.0},
        ),
        _row(
            "p1",
            "beta-review",
            refused={
                "main": "training",
                "worker": "training",
                "designer": "image_unknown",
                "researcher": "no_web",
            },
            quota_unreadable=True,
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 95.0},
        ),
        _row(
            "p2",
            "alpha-spare",
            refused={
                "main": "training",
                "worker": "training",
                "designer": "image_unknown",
                "researcher": "no_web",
            },
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 80.0},
        ),
        _row(
            "p3",
            "gamma-spare",
            refused={
                "main": "training",
                "worker": "training",
                "designer": "image_unknown",
                "researcher": "no_web",
            },
            role_scores={"main": 60.0, "worker": 60.0, "reviewer": 85.0},
        ),
    ]
    result = _assert_matches_oracle(rows)
    assert result.best is not None
    picks = result.best.picks
    assert picks["reviewer"].target == Target("p1", "beta-review", "medium")
    # p2 alpha-spare shares the leader/worker family; the valid cross-provider fallback is on p3.
    assert picks["reviewer"].fallback == Target("p3", "gamma-spare", "medium")


def test_readable_optional_vs_unreadable_mandatory_fallback_domain() -> None:
    def rows(quota_unreadable: bool) -> list[Listed]:
        refused = {
            "designer": "image_unknown",
            "researcher": "no_web",
            "reviewer": "no_web",
        }
        return [
            _row(
                "p1",
                "alpha-main",
                refused={**refused, "worker": "training"},
                role_scores={"main": 90.0, "worker": 50.0, "reviewer": 50.0},
            ),
            _row(
                "p1",
                "beta-worker",
                refused={**refused, "main": "training"},
                quota_unreadable=quota_unreadable,
                role_scores={"main": 50.0, "worker": 90.0, "reviewer": 50.0},
            ),
            _row(
                "p2",
                "spare",
                refused=refused,
                role_scores={"main": 10.0, "worker": 10.0, "reviewer": 10.0},
            ),
        ]

    readable = _assert_matches_oracle(rows(False))
    assert readable.best is not None
    assert readable.best.picks["main"].target == Target("p1", "alpha-main", "medium")
    assert readable.best.picks["worker"].target == Target("p1", "beta-worker", "medium")
    assert readable.best.picks["main"].fallback == Target("p2", "spare", "medium")
    assert readable.best.picks["worker"].fallback is None

    unreadable = _assert_matches_oracle(rows(True))
    assert unreadable.best is not None
    assert unreadable.best.picks["main"].target == Target("p1", "alpha-main", "medium")
    assert unreadable.best.picks["worker"].target == Target("p1", "beta-worker", "medium")
    assert unreadable.best.picks["main"].fallback == Target("p2", "spare", "medium")
    assert unreadable.best.picks["worker"].fallback == Target("p2", "spare", "medium")


def test_pruning_allowlist_is_sound_against_independent_oracle() -> None:
    refused = {"designer": "image_unknown", "researcher": "no_web"}
    rows = [
        _row(
            "p1",
            "strong",
            refused=refused,
            core_score=90.0,
            role_scores={"main": 70.0, "worker": 95.0, "reviewer": 80.0},
        ),
        _row(
            "p1",
            "weak",
            refused=refused,
            core_score=40.0,
            role_scores={"main": 95.0, "worker": 40.0, "reviewer": 60.0},
        ),
        _row(
            "p2",
            "backup",
            refused=refused,
            core_score=60.0,
            role_scores={"main": 70.0, "worker": 70.0, "reviewer": 85.0},
        ),
    ]
    result = _assert_matches_oracle(rows)
    assert result.search_stats.pruned_primary > 0
    assert result.search_stats.pruned_primary <= result.search_stats.nodes
    # Missing reviewer and missing fallback problems in the partial check were not pruned away.
    assert result.search_stats.primary_valid > 0


def test_no_valid_completion_returns_no_fake_solution() -> None:
    rows = [
        _row(
            "lab",
            "weak-main",
            refused={
                "worker": "training",
                "designer": "image_unknown",
                "researcher": "no_web",
                "reviewer": "training",
            },
            core_score=30.0,
            role_scores={"main": 80.0, "worker": 70.0},
        ),
        _row(
            "lab",
            "strong-worker",
            refused={
                "main": "training",
                "designer": "image_unknown",
                "researcher": "no_web",
                "reviewer": "training",
            },
            core_score=90.0,
            role_scores={"main": 60.0, "worker": 90.0},
        ),
    ]
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert result.best is None
    assert result.alternatives == ()
    assert result.status == "INFEASIBLE"
    assert result.validation_problems == ()
    assert result.search_complete is True
    assert result.optimality_proven is True
    assert result.search_stats.primary_valid == 0
    assert result.search_stats.pruned_primary == result.search_stats.nodes


def test_input_permutation_preserves_digest_and_optimum() -> None:
    import itertools

    rows = _oracle_fixture()
    baseline = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert baseline.best is not None
    assert baseline.search_complete is True
    base_key = baseline.best.objective.sort_key()
    base_targets = _result_full_targets(baseline)
    base_digest = baseline.input_digest
    for permutation in itertools.permutations(rows):
        result = crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(listed=list(permutation))
        )
        assert result.input_digest == base_digest
        assert result.best is not None
        assert result.best.objective.sort_key() == base_key
        assert _result_full_targets(result) == base_targets


def test_optimality_flags_for_truncated_incumbent_and_incomplete_search() -> None:
    rows = _feasible_truncated_fixture()
    truncated = crew_optimizer.optimize(
        crew_optimizer.OptimizationRequest(listed=rows, max_nodes=1)
    )
    assert truncated.search_complete is False
    assert truncated.optimality_proven is False
    assert truncated.best is not None
    assert truncated.best.outcome == "FEASIBLE"
    assert truncated.status == "FEASIBLE"
    assert truncated.search_stats.truncated is True
    assert truncated.search_stats.budget_exhausted_reason == "primary_node_limit"
    assert truncated.search_stats.nodes == 1
    assert truncated.search_stats.full_validator_calls >= 1
    assert truncated.search_stats.validator_calls == (
        truncated.search_stats.primary_prefilter_calls + truncated.search_stats.full_validator_calls
    )
    complete = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=rows))
    assert complete.search_complete is True
    assert complete.optimality_proven is True
    assert complete.search_stats.truncated is False
    assert complete.search_stats.budget_exhausted_reason is None


def test_search_stats_reporting_invariants(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    for name, report in all_reports.items():
        selector = report["comparison"]["selectors"]["optimizer_reference"]
        stats = selector["search_stats"]
        for key in (
            "nodes",
            "primary_total",
            "primary_valid",
            "pruned_primary",
            "primary_prefilter_calls",
            "validator_calls",
            "full_validator_calls",
            "fallback_completion_attempts",
            "node_limit",
            "truncated",
            "budget_exhausted_reason",
        ):
            assert key in stats, (name, key)
        assert stats["validator_calls"] == (
            stats["primary_prefilter_calls"] + stats["full_validator_calls"]
        )
        assert stats["fallback_completion_attempts"] <= stats["full_validator_calls"]
        assert stats["pruned_primary"] <= stats["nodes"]
        assert stats["truncated"] is False
        assert stats["budget_exhausted_reason"] is None
        assert stats["nodes"] == stats["primary_total"]
        assert stats["node_limit"] == crew_optimizer.DEFAULT_MAX_NODES
        metrics = report["metrics"]
        assert metrics["optimizer_pruned_primary"] == stats["pruned_primary"]
        assert metrics["optimizer_validator_calls"] == stats["validator_calls"]
        assert metrics["optimizer_full_validator_calls"] == stats["full_validator_calls"]
        assert (
            metrics["optimizer_fallback_completion_attempts"]
            == stats["fallback_completion_attempts"]
        )
        assert metrics["optimizer_budget_exhausted_reason"] is None


EXPECTED_OUTCOME_TRANSITIONS = {
    "claude-api-opencode-go": (
        "lab-opencode-go/deepseek-v4.1-flash",
        "lab-anthropic-api/claude-haiku-5-5",
    ),
    "goat-opencode-go-claude-api": (
        "lab-commandcode-goat/deepseek-v4.1-flash",
        "lab-anthropic-api/claude-haiku-5-5",
    ),
    "plus-opencode-go-cold": (
        "lab-chatgpt-plus/gpt-6.3-astra",
        "lab-chatgpt-plus/gpt-6-luna",
    ),
    "plus-opencode-go-tight-quota": (
        "lab-chatgpt-plus/gpt-6.3-astra",
        "lab-chatgpt-plus/gpt-6-luna",
    ),
    "pro200-opencode-go": (
        "lab-chatgpt-pro-200/gpt-6.3-astra",
        "lab-chatgpt-pro-200/gpt-6-luna",
    ),
}


def test_all_five_outcome_transitions_include_worker_and_fit_details(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    transitions = {
        name: report["comparison"]["outcome_transition"]
        for name, report in all_reports.items()
        if report["comparison"]["outcome_transition"] is not None
    }
    assert set(transitions) == set(EXPECTED_OUTCOME_TRANSITIONS)
    for name, (legacy_worker, optimizer_worker) in EXPECTED_OUTCOME_TRANSITIONS.items():
        transition = transitions[name]
        assert transition["legacy"] == "DEGRADED"
        assert transition["optimizer"] == "FEASIBLE"
        assert transition["legacy_worker"] == legacy_worker
        assert transition["optimizer_worker"] == optimizer_worker
        assert transition["legacy_worker_role_fit"] is not None
        assert transition["optimizer_worker_role_fit"] is not None
        assert transition["worker_fit_regression"] is True
        assert transition["legacy_worker_role_fit"] > transition["optimizer_worker_role_fit"]
        role_fit = transition["role_fit_sum_centi"]
        assert role_fit["delta"] < 0
        assert role_fit["direction"] == "regressed"
        assurance = transition["assurance_gap_change"]
        assert assurance["legacy_codes"] == ["same_model_critical_roles"]
        assert assurance["optimizer_codes"] == []
        assert assurance["resolved_codes"] == ["same_model_critical_roles"]
        assert assurance["added_codes"] == []


def test_weak_worker_tradeoff_is_characterized_not_a_bug(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    """legacy-v1 + legacy-lab-objective-v1 allows this trade-off; keep as characterization."""
    report = all_reports["plus-opencode-go-cold"]
    comparison = report["comparison"]
    transition = comparison["outcome_transition"]
    assert transition is not None
    assert transition["legacy"] == "DEGRADED"
    assert transition["optimizer"] == "FEASIBLE"
    assert transition["legacy_worker"] == "lab-chatgpt-plus/gpt-6.3-astra"
    assert transition["optimizer_worker"] == "lab-chatgpt-plus/gpt-6-luna"
    assert transition["legacy_worker_role_fit"] > transition["optimizer_worker_role_fit"]
    assert transition["worker_fit_regression"] is True
    assert transition["role_fit_sum_centi"]["direction"] == "regressed"
    assert report["outcome"] == "DEGRADED"
    assert report["quality"] == "not_assessed"
    assert comparison["selectors"]["optimizer_reference"]["status"] == "FEASIBLE"
    assert comparison["legacy_degradation_avoidable"] is True


def test_historical_legacy_llm_baseline_provenance(
    all_reports: dict[str, dict[str, Any]],
) -> None:
    for name, report in all_reports.items():
        llm = report["comparison"]["selectors"]["legacy_llm"]
        assert llm["label"] == LEGACY_LLM_PROBE_LABEL
        assert llm["label"] == "Historical documented LLM probe; not rerun for PR-1"
        assert llm["status"] == LEGACY_LLM_PROBE_OUTCOMES[name]
        assert llm["picks"] is None
        assert llm["objective"] is None
        assert llm["input_digest"] is None
        assert llm["policy_version"] is None
        assert llm["objective_version"] is None
        assert llm["legacy_degradation_avoidable"] is None
        assert llm["valid"] is None
        assert llm["validation_problems"] is None
        assert llm["degraded_reasons"] is None
        assert llm["validator_result"] == "HISTORICAL_OUTCOME_ONLY"
        probe = llm["documented_probe"]
        assert probe["label"] == LEGACY_LLM_PROBE_LABEL
        assert probe["artifact"] == "reports/senaryo-lab-2026-12-29/README.md"
        assert probe["artifact_date"] == "2026-12-29"
        assert probe["proposer"] == "opencode-go/deepseek-v4.1-flash#high"
        assert probe["totals"] == {
            "FEASIBLE": 4,
            "DEGRADED": 12,
            "INFEASIBLE": 1,
            "INVALID": 0,
        }
        assert probe["historical"] is True
        assert probe["live_call"] is False
        assert probe["rerun_for_pr1"] is False
        assert probe["picks"] is None
        assert probe["objective"] is None
        assert probe["input_digest"] is None
        assert probe["policy_validation"] is None
        assert "not rerun for PR-1" in probe["note"]


def test_report_comparison_does_not_leak_legacy_llm_between_scenarios(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two scenarios can share optimizer/legacy answer digests; provenance must stay local."""
    from openhood.scenario import evaluate

    monkeypatch.setattr(evaluate, "_COMPARISON_CACHE", {})
    first = build_report("pro200-claude-api")
    monkeypatch.setitem(
        evaluate.LEGACY_LLM_PROBE_OUTCOMES, "pro200-mid-task-handover", "INFEASIBLE"
    )
    second = build_report("pro200-mid-task-handover")
    assert first["comparison"]["selectors"]["legacy_llm"]["status"] == "FEASIBLE"
    assert second["comparison"]["selectors"]["legacy_llm"]["status"] == "INFEASIBLE"
