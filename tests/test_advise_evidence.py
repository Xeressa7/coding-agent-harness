"""Production advise PR-1 contract: deterministic evidence, user-selected draft, shared check.

These tests exercise the pure core API. They do not call a model, network or clock.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from openhood.cli import copy
from openhood.core import advise_draft, advise_evidence


def model(
    provider: str,
    name: str,
    *,
    worker: float | None = 80.0,
    main: float | None = 80.0,
    reviewer: float | None = 80.0,
    researcher: float | None = 80.0,
    designer: float | None = 80.0,
    core: float | None = 80.0,
    family: str = "alpha",
    inputs: tuple[str, ...] | None = ("text",),
    training: bool = False,
    local: bool = False,
    availability: str = "available",
    availability_code: str = "",
    cost: advise_evidence.CostEvidence | None = None,
    quota: advise_evidence.QuotaEvidence | None = None,
    effort_role_scores: dict[str, dict[str, float | None]] | None = None,
    role_refusals: dict[str, str] | None = None,
) -> advise_evidence.ModelEvidence:
    scores = {
        "main": main,
        "worker": worker,
        "reviewer": reviewer,
        "researcher": researcher,
        "designer": designer,
    }
    return advise_evidence.ModelEvidence(
        provider=provider,
        model=name,
        name=name,
        family=family,
        efforts=("low", "high"),
        inputs=inputs,
        training=training,
        local=local,
        availability=availability,  # pyright: ignore[reportArgumentType]
        availability_code=availability_code,
        role_scores=scores,
        core_score=core,
        role_coverage={r: 1.0 for r in scores},
        benchmarks={"aa_intelligence": 60.0},
        effort_role_scores=effort_role_scores or {},
        role_refusals=role_refusals or {},
        cost=cost or advise_evidence.CostEvidence("known", 1.0, "mid", 1.0, "plan"),
        quota=quota
        or advise_evidence.QuotaEvidence(
            "readable",
            (advise_evidence.LimitWindowEvidence("ay", 30.0),),
            {"ay": 20},
            None,
            1.0,
            "plan",
        ),
    )


def snapshot(
    *models: advise_evidence.ModelEvidence,
    current: advise_evidence.CurrentCrew | None = None,
    web_tools: bool = False,
    served: dict[str, tuple[str, ...]] | None = None,
) -> advise_evidence.AdviceSnapshot:
    return advise_evidence.AdviceSnapshot(
        models=tuple(models),
        metadata=advise_evidence.SnapshotMetadata(
            capability_source="test", capability_version="1", capability_date="2026-12-30"
        ),
        current=current or advise_evidence.CurrentCrew(),
        web_tools=web_tools,
        providers={"p1": "plan", "p2": "plan", "local": "local", "unknown": "unknown"},
        served=served or {},
    )


def draft(
    *roles: tuple[str, str], fallbacks: dict[str, str] | None = None
) -> advise_draft.AdviceDraft:
    return advise_draft.AdviceDraft(dict(roles), fallbacks or {}, "user")


def complete_crew(main: str, worker: str, reviewer: str | None = None) -> advise_draft.AdviceDraft:
    reviewer = reviewer or main
    return draft(
        ("main", f"p1/{main}"),
        ("worker", f"p1/{worker}"),
        ("reviewer", f"p1/{reviewer}"),
    )


def test_same_snapshot_and_draft_are_deterministic() -> None:
    snap = snapshot(model("p1", "a"), model("p1", "b"))
    cur = advise_evidence.CurrentCrew({"main": "p1/a"}, {}, {"model_roles": False})
    d = complete_crew("a", "b", "a")
    first = advise_evidence.inspect(snap, cur)
    second = advise_evidence.inspect(snap, cur)
    assert first.as_dict() == second.as_dict()
    assert advise_draft.evaluate(snap, d).as_dict() == advise_draft.evaluate(snap, d).as_dict()
    payload = json.dumps(advise_draft.evaluate(snap, d).as_dict(), sort_keys=True)
    assert payload


def test_measured_order_is_not_model_name_order_and_order_permutation_keeps_decision() -> None:
    low = model("p1", "z-high-name", worker=70.0)
    high = model("p1", "a-low-name", worker=90.0)
    snap = snapshot(low, high)
    report = advise_evidence.inspect(snap)
    assert [a.model for a in report.roles["worker"].alternatives] == [
        "a-low-name",
        "z-high-name",
    ]
    permuted = advise_evidence.inspect(snapshot(high, low))
    assert [a.model for a in permuted.roles["worker"].alternatives] == [
        "a-low-name",
        "z-high-name",
    ]
    assert report.as_dict() == permuted.as_dict()
    # Equal metadata: the names are not a preference key; measured classes stay equal.
    renamed = advise_evidence.inspect(
        snapshot(model("p1", "other-one", worker=80.0), model("p1", "other-two", worker=80.0))
    )
    assert [a.role_fit for a in renamed.roles["worker"].alternatives] == [80.0, 80.0]
    assert {a.eligible for a in renamed.roles["worker"].alternatives} == {True}


def test_equal_fit_order_is_permutation_invariant_using_metadata_not_capture_order() -> None:
    first = model(
        "p1", "z", worker=80.0, cost=advise_evidence.CostEvidence("known", 2.0, "mid", 2.0)
    )
    second = model(
        "p1", "a", worker=80.0, cost=advise_evidence.CostEvidence("known", 1.0, "cheap", 1.0)
    )
    forward = advise_evidence.inspect(snapshot(first, second))
    backward = advise_evidence.inspect(snapshot(second, first))
    assert forward.as_dict() == backward.as_dict()
    # Cheaper measured metadata is only a neutral display tie-break, never a weighted score.
    assert [a.model for a in forward.roles["worker"].alternatives] == ["a", "z"]
    # Identical metadata still has a stable, input-order-independent canonical order.
    tied_a = model("p1", "z-tied", worker=80.0)
    tied_b = model("p1", "a-tied", worker=80.0)
    assert (
        advise_evidence.inspect(snapshot(tied_a, tied_b)).as_dict()
        == advise_evidence.inspect(snapshot(tied_b, tied_a)).as_dict()
    )


def test_missing_evidence_is_not_zero_unknown_cost_not_free_and_unreadable_quota_safe() -> None:
    missing = model(
        "p1",
        "m",
        worker=None,
        core=None,
        cost=advise_evidence.CostEvidence(),
        quota=advise_evidence.QuotaEvidence(
            "unreadable", (advise_evidence.LimitWindowEvidence("ay", None, readable=False),)
        ),
    )
    report = advise_evidence.inspect(snapshot(missing))
    alt = report.roles["worker"].alternatives[0]
    assert alt.role_fit is None and alt.evidence_status == "missing"
    assert alt.cost.status == "unknown" and alt.cost.reference_task_usd is None
    assert alt.quota.status == "unreadable" and alt.quota.unlimited is None
    text = advise_evidence.json_ready(report)
    assert text["roles"]["worker"]["alternatives"][0]["role_fit"] is None


def test_effort_evidence_is_explicit_and_never_inherited_from_another_effort() -> None:
    explicit = model(
        "p1",
        "m",
        worker=None,
        main=None,
        effort_role_scores={"high": {"worker": 91.0, "main": 91.0}},
    )
    snap = snapshot(explicit)
    alt = advise_evidence.inspect(snap).roles["worker"].alternatives[0]
    assert alt.role_fit is None and alt.effort_scope == "missing"
    high = advise_draft.evaluate(snap, draft(("worker", "p1/m#high")))
    low = advise_draft.evaluate(snap, draft(("worker", "p1/m#low")))
    assert high.roles["worker"].role_fit == 91.0
    assert high.roles["worker"].effort_scope == "effort" and high.roles["worker"].effort_measured
    assert low.roles["worker"].role_fit is None
    assert low.roles["worker"].effort_scope == "missing"
    # Model-level capability is shown with model-level scope, not claimed as effort-measured.
    model_level = advise_evidence.ModelEvidence(
        provider="p1", model="m", efforts=("high",), role_scores={"worker": 70.0}
    )
    ev = advise_draft.evaluate(snapshot(model_level), draft(("worker", "p1/m#high")))
    assert ev.roles["worker"].role_fit == 70.0
    assert ev.roles["worker"].effort_scope == "model-level"
    assert not ev.roles["worker"].effort_measured


def test_single_multi_provider_same_family_local_and_unknown_provider() -> None:
    single = snapshot(
        model("p1", "a", family="alpha"),
        model("p1", "b", family="alpha", worker=60.0),
    )
    assert len(advise_evidence.inspect(single).roles["worker"].alternatives) == 2
    multi = snapshot(
        model("p1", "a", family="alpha"),
        model("p2", "b", family="beta", worker=65.0),
        model(
            "local",
            "c",
            family="gamma",
            worker=55.0,
            local=True,
            cost=advise_evidence.CostEvidence("known", 0.0, "free", 0.0, "local"),
            quota=advise_evidence.QuotaEvidence("readable", (), {}, True),
        ),
        model(
            "unknown",
            "d",
            family="delta",
            worker=None,
            cost=advise_evidence.CostEvidence(),
            quota=advise_evidence.QuotaEvidence(),
        ),
    )
    report = advise_evidence.inspect(multi)
    assert {a.provider for a in report.roles["worker"].alternatives} == {
        "p1",
        "p2",
        "local",
        "unknown",
    }
    # Local costs are explicitly known zero; unknown provider stays unknown.
    by = {a.provider: a for a in report.roles["worker"].alternatives}
    assert by["local"].local and by["local"].cost.band == "free"
    assert by["unknown"].cost.status == "unknown"
    ev = advise_draft.evaluate(multi, draft(("worker", "unknown/missing#high")))
    assert ev.check.problems


def test_rename_metadata_does_not_change_preference_decisions() -> None:
    def evaluated(provider: str, left: str, right: str) -> tuple[list[float | None], list[str]]:
        snap = snapshot(
            model(provider, left, worker=81.0, main=90.0),
            model(provider, right, worker=79.0, main=85.0),
        )
        report = advise_evidence.inspect(snap)
        return (
            [a.role_fit for a in report.roles["worker"].alternatives],
            [a.label for a in report.roles["worker"].alternatives],
        )

    values_a, labels_a = evaluated("p1", "zeta", "beta")
    values_b, labels_b = evaluated("p9", "renamed-one", "renamed-two")
    assert values_a == values_b == [81.0, 79.0]
    assert labels_a[0] == "p1/zeta" and labels_b[0] == "p9/renamed-one"

    # Renaming equal-metadata ties must not change measured preference/classes.
    tied_a = advise_evidence.inspect(
        snapshot(model("p1", "z-tie", worker=80.0), model("p1", "a-tie", worker=80.0))
    )
    tied_b = advise_evidence.inspect(
        snapshot(model("p1", "renamed-z", worker=80.0), model("p1", "renamed-a", worker=80.0))
    )
    classes_a = [
        (a.role_fit, a.evidence_status, a.cost.band, a.quota.status, a.eligible)
        for a in tied_a.roles["worker"].alternatives
    ]
    classes_b = [
        (a.role_fit, a.evidence_status, a.cost.band, a.quota.status, a.eligible)
        for a in tied_b.roles["worker"].alternatives
    ]
    assert classes_a == classes_b == [(80.0, "measured", "mid", "readable", True)] * 2


def test_alt_sort_uses_family_and_availability_metadata_before_provider_model() -> None:
    alpha = model("p1", "z-model", family="alpha")
    zeta = model("p1", "a-model", family="zeta")
    forward = advise_evidence.inspect(snapshot(alpha, zeta))
    backward = advise_evidence.inspect(snapshot(zeta, alpha))
    assert forward.as_dict() == backward.as_dict()
    assert [a.model for a in forward.roles["worker"].alternatives] == ["z-model", "a-model"]

    code_b = model("p1", "a-code", family="same", availability_code="b")
    code_a = model("p1", "z-code", family="same", availability_code="a")
    order = advise_evidence.inspect(snapshot(code_b, code_a))
    reversed_order = advise_evidence.inspect(snapshot(code_a, code_b))
    assert order.as_dict() == reversed_order.as_dict()
    assert [a.model for a in order.roles["worker"].alternatives] == ["z-code", "a-code"]


def test_served_list_is_known_available_fallback_when_evidence_is_missing() -> None:
    snap = snapshot(served={"p1": ("alpha", "beta", "gamma")})
    assert snap.model("p1", "alpha") is not None
    assert snap.model("p1", "alpha").availability == "available"
    crew = {
        "main": "p1/alpha",
        "worker": "p1/beta",
        "reviewer": "p1/gamma",
    }
    check = advise_evidence.check_roles(snap, crew)
    assert check.status == "check_passed", check.problems
    ev = advise_draft.evaluate(snap, draft(*crew.items()))
    assert ev.roles["main"].availability == "available"
    assert ev.preview.can_apply is True

    missing = advise_evidence.check_roles(
        snapshot(served={"p1": ("alpha",)}),
        {"main": "p1/absent", "worker": "p1/alpha", "reviewer": "p1/alpha"},
    )
    assert missing.status == "policy_problems"
    assert any("kullanılamıyor" in p and "not_listed" in p for p in missing.problems)
    assert not any("is not an id" in p for p in missing.problems)

    unknown = advise_evidence.check_roles(snapshot(), {"main": "p1/absent"})
    assert unknown.status == "unverified"
    assert any("kullanılabilirlik bilinmiyor" in p for p in unknown.problems)


def test_served_list_upgrades_unknown_evidence_and_blocks_missing_from_loaded_list() -> None:
    unknown_evidence = model(
        "p1", "unk", availability="unknown", availability_code="list_not_loaded"
    )
    snap = snapshot(unknown_evidence, served={"p1": ("unk",)})
    alt = next(
        a for a in advise_evidence.inspect(snap).roles["worker"].alternatives if a.model == "unk"
    )
    assert alt.availability == "available" and alt.refusal_code == ""
    assert advise_evidence.effective_availability(snap, "p1", "unk") == ("available", "")

    absent = snapshot(unknown_evidence, served={"p1": ("other",)})
    assert advise_evidence.effective_availability(absent, "p1", "unk") == (
        "unavailable",
        "not_listed",
    )
    loaded_unknown = snapshot(unknown_evidence)
    assert advise_evidence.effective_availability(loaded_unknown, "p1", "unk") == (
        "unknown",
        "list_not_loaded",
    )


def test_availability_blocks_unavailable_and_unknown_models() -> None:
    snap = snapshot(
        model("p1", "ok"),
        model("p1", "off", availability="unavailable", availability_code="balance"),
        model("p1", "unk", availability="unknown", availability_code="list_not_loaded"),
    )
    report = advise_evidence.inspect(snap)
    by = {a.model: a for a in report.roles["worker"].alternatives}
    assert by["ok"].eligible is True and by["ok"].refusal_code == ""
    assert by["off"].eligible is False and by["off"].refusal_code == "unavailable"
    assert by["unk"].eligible is False and by["unk"].refusal_code == "availability_unknown"

    for bad, word, status in (
        ("off", "kullanılamıyor", "policy_problems"),
        ("unk", "kullanılabilirlik bilinmiyor", "unverified"),
    ):
        ev = advise_draft.evaluate(
            snap,
            draft(("main", "p1/ok"), ("worker", f"p1/{bad}"), ("reviewer", "p1/ok")),
        )
        assert ev.check.status == status
        assert not ev.check.ok
        assert any(word in problem for problem in ev.check.problems)
        assert not any("is not an id" in problem for problem in ev.check.problems)
        assert ev.roles["worker"].availability in ("unavailable", "unknown")
        assert ev.roles["worker"].role_facts
        preview = advise_draft.preview_apply(ev)
        assert preview.can_apply is False and preview.blockers
        # Unknown/unavailable availability is a different fact from unknown cost/quota/benchmark.
        assert ev.roles["worker"].cost.status == "known"
        assert ev.roles["worker"].quota.status == "readable"

    # A current crew naming an unknown model is also not verified.
    current = advise_evidence.CurrentCrew({"main": "p1/ok", "worker": "p1/unk"}, {}, {})
    current_report = advise_evidence.inspect(snap, current)
    assert current_report.current_check.status != "check_passed"
    assert any("kullanılabilirlik bilinmiyor" in p for p in current_report.current_check.problems)


def test_capability_reviewer_family_and_fallback_violations_are_visible() -> None:
    two = snapshot(
        model("p1", "lead", main=60.0, worker=60.0, core=60.0, family="alpha"),
        model("p1", "weak", main=60.0, worker=60.0, core=60.0, family="alpha"),
        model("p2", "worker", main=50.0, worker=90.0, core=90.0, family="beta"),
    )
    weak = advise_draft.evaluate(
        two,
        draft(
            ("main", "p1/lead"),
            ("worker", "p2/worker"),
            ("reviewer", "p2/worker"),
            fallbacks={"main": "p2/worker"},
        ),
    )
    assert weak.check.status == "policy_problems"
    assert any("leader is weaker" in p for p in weak.check.policy)
    assert any("reviewer" in p and "family" in p for p in weak.check.policy)
    assert any(d.code == "reviewer_family_same_as_worker" for d in weak.dependencies)

    fallback_bad = advise_draft.evaluate(
        two,
        draft(
            ("main", "p1/lead"),
            ("worker", "p1/weak"),
            ("reviewer", "p2/worker"),
            fallbacks={"main": "p1/weak"},
        ),
    )
    assert any("another provider" in p for p in fallback_bad.check.problems)
    assert any(d.code == "fallback_same_provider" for d in fallback_bad.dependencies)


def test_role_edit_reevaluates_cross_role_dependencies() -> None:
    snap = snapshot(
        model("p1", "lead", family="alpha"),
        model("p1", "worker", family="beta"),
        model("p2", "reviewer", family="gamma"),
    )
    base = draft(
        ("main", "p1/lead"),
        ("worker", "p1/worker"),
        ("reviewer", "p2/reviewer"),
    )
    ok = advise_draft.evaluate(snap, base)
    assert not any("family" in p for p in ok.check.problems)
    changed = advise_draft.evaluate(snap, base.set_role("worker", "p2/reviewer"))
    assert any("reviewer" in p and "family" in p for p in changed.check.problems)
    assert changed.dependencies


def test_preview_is_exact_and_layers_are_deterministic() -> None:
    snap = snapshot(
        model("p1", "lead"),
        model("p1", "worker"),
        current=advise_evidence.CurrentCrew(
            {"main": "p1/lead"},
            {},
            {"model_roles": False, "subagents": False, "memory": True},
        ),
    )
    crew = draft(
        ("main", "p1/lead#high"),
        ("worker", "p1/worker#low"),
        ("reviewer", "p1/lead"),
        fallbacks={"main": "p2/lead"},
    )
    plain = advise_draft.evaluate(snap, crew)
    assert plain.preview.main is None and plain.preview.draft_main == "p1/lead#high"
    assert plain.preview.roles == {"worker": "p1/worker#low", "reviewer": "p1/lead"}
    with_main = advise_draft.evaluate(snap, crew, include_main=True)
    ev = with_main
    preview = advise_draft.preview_apply(ev)
    assert preview.selected_roles["main"] == "p1/lead#high"
    assert preview.roles == {"worker": "p1/worker#low", "reviewer": "p1/lead"}
    assert preview.main == "p1/lead#high"
    assert preview.fallbacks == {"main": "p2/lead"}
    assert preview.layers_to_open == ("model_roles", "subagents")
    assert preview.fingerprint == ev.fingerprint == plain.fingerprint


def test_preview_and_check_ignore_untracked_fallbacks() -> None:
    snap = snapshot(model("p1", "a"), model("p1", "b"), model("p2", "spare"))
    crew = draft(
        ("main", "p1/a"),
        ("worker", "p1/b"),
        ("reviewer", "p2/spare"),
        fallbacks={"worker": "p2/spare", "main": "p2/missing"},
    )
    # main fallback is tracked (main is in roles); an unknown role fallback is dropped.
    crew = advise_draft.AdviceDraft(
        {**crew.roles},
        {"worker": "p2/spare", "designer": "p2/spare"},
        "user",
    )
    ev = advise_draft.evaluate(snap, crew)
    assert "designer" not in ev.draft.fallbacks
    assert ev.preview.fallbacks == {"worker": "p2/spare"}
    assert not any("designer fallback" in problem for problem in ev.check.problems)
    assert not any("fallback_unknown" in d.code and d.role == "designer" for d in ev.dependencies)


def test_fingerprint_changes_when_snapshot_or_draft_changes() -> None:
    snap = snapshot(model("p1", "a"), model("p1", "b"))
    crew = complete_crew("a", "b", "a")
    first = advise_draft.evaluate(snap, crew).fingerprint
    assert first == advise_draft.evaluate(snap, crew).fingerprint
    changed = advise_draft.evaluate(snap, crew.set_role("worker", "p1/a")).fingerprint
    assert changed != first
    changed_snap = snapshot(model("p1", "a", worker=85.0), model("p1", "b"))
    assert advise_draft.evaluate(changed_snap, crew).fingerprint != first


def test_permuting_equal_cost_models_keeps_checks_and_fingerprints() -> None:
    cost = advise_evidence.CostEvidence("known", 1.0, "cheap", 1.0, "plan")
    lead = model("p1", "lead", main=95.0, worker=70.0, core=95.0, family="alpha")
    chosen = model("p1", "chosen", worker=80.0, main=70.0, core=85.0, family="beta", cost=cost)
    higher = model("p1", "zeta", worker=90.0, main=70.0, core=85.0, family="gamma", cost=cost)
    other = model("p1", "alpha", worker=88.0, main=70.0, core=85.0, family="delta", cost=cost)
    current = advise_evidence.CurrentCrew({"main": "p1/lead", "worker": "p1/chosen"}, {}, {})
    forward = snapshot(lead, chosen, higher, other, current=current)
    backward = snapshot(lead, chosen, other, higher, current=current)
    crew = complete_crew("lead", "chosen", "lead")

    forward_report = advise_evidence.inspect(forward)
    backward_report = advise_evidence.inspect(backward)
    assert forward_report.as_dict() == backward_report.as_dict()
    assert forward_report.current_check.problems == backward_report.current_check.problems
    assert any("p1/zeta" in p for p in forward_report.current_check.problems)

    forward_eval = advise_draft.evaluate(forward, crew)
    backward_eval = advise_draft.evaluate(backward, crew)
    assert forward_eval.check.problems == backward_eval.check.problems
    assert any("p1/zeta" in p for p in forward_eval.check.problems)
    assert forward_eval.fingerprint == backward_eval.fingerprint
    assert forward_eval.as_dict() == backward_eval.as_dict()
    assert advise_draft.snapshot_fingerprint(forward) == advise_draft.snapshot_fingerprint(backward)
    assert forward.as_dict() == backward.as_dict()


def test_unselected_preview_cannot_apply_and_empty_draft_is_blocked() -> None:
    snap = snapshot(model("p1", "lead"), model("p1", "worker"))
    crew = complete_crew("lead", "worker", "lead")
    selected = advise_draft.evaluate(snap, crew)
    assert selected.preview.can_apply is True
    unselected = advise_draft.evaluate(snap, crew, selected=False)
    assert unselected.preview.can_apply is False
    assert "draft_not_selected" in unselected.preview.blockers
    assert unselected.fingerprint == selected.fingerprint
    empty = advise_draft.evaluate(snap, advise_draft.AdviceDraft.empty())
    assert empty.preview.can_apply is False
    assert "empty_draft" in empty.preview.blockers


def test_compare_has_raw_differences_and_no_weighted_score() -> None:
    snap = snapshot(
        model(
            "p1",
            "a",
            worker=80.0,
            cost=advise_evidence.CostEvidence("known", 2.0, "expensive", 2.0),
        ),
        model(
            "p1", "b", worker=76.0, cost=advise_evidence.CostEvidence("known", 1.0, "cheap", 1.0)
        ),
        current=advise_evidence.CurrentCrew({"worker": "p1/a"}, {}, {}),
    )
    diff = advise_draft.compare(snap.current, complete_crew("a", "b", "a"), snap)
    kinds = {t.kind for t in diff.tradeoffs}
    assert "role_fit" in kinds and "cost" in kinds
    fit = next(t for t in diff.tradeoffs if t.kind == "role_fit" and t.role == "worker")
    assert fit.delta == -4.0 and fit.unit == "points_0_100" and fit.direction == "lower"
    assert "not a task-success guarantee" in fit.note
    assert not any("score" in t.kind for t in diff.tradeoffs)


def test_draft_builder_keeps_other_roles_when_editing_one() -> None:
    base = draft(("main", "p1/a"), ("worker", "p1/b"), ("reviewer", "p1/c"))
    changed = base.set_role("worker", "p2/d")
    assert changed.roles["main"] == "p1/a" and changed.roles["reviewer"] == "p1/c"
    assert changed.roles["worker"] == "p2/d"


def _resolved_imports(source: str, path: Path) -> list[str]:
    """Every Import / ImportFrom target, including package-form `from pkg import module`."""
    tree = ast.parse(source, filename=str(path))
    resolved: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if base:
                resolved.append(base)
            for alias in node.names:
                if alias.name == "*":
                    continue
                resolved.append(f"{base}.{alias.name}" if base else alias.name)
    return resolved


_FORBIDDEN_MODULE_PREFIXES = (
    "openhood.core.crew_optimizer",
    "openhood.core.crew_tradeoff",
    "openhood.scenario",
)
_FORBIDDEN_LEAVES = {
    "crew_optimizer",
    "crew_tradeoff",
    "tradeoff_report",
    "synthetic",
    "opportunity_cost",
    "gap_registry",
    "objective",
    "objective_profiles",
    "worker_fit",
    "worker_fit_floor",
    "scenario",
}


def _forbidden_imports(source: str, path: Path) -> list[str]:
    bad: list[str] = []
    for module in _resolved_imports(source, path):
        leaves = set(module.split("."))
        if any(
            module == prefix or module.startswith(prefix + ".")
            for prefix in _FORBIDDEN_MODULE_PREFIXES
        ) or (leaves & _FORBIDDEN_LEAVES):
            bad.append(module)
    return sorted(set(bad))


def test_architecture_boundary_helper_rejects_forbidden_package_import_fixture() -> None:
    fixture = "from openhood.core import crew_optimizer\n"
    assert _forbidden_imports(fixture, Path("fixture.py")) == ["openhood.core.crew_optimizer"]
    package = "from openhood.scenario import synthetic\n"
    assert _forbidden_imports(package, Path("fixture.py")) == [
        "openhood.scenario",
        "openhood.scenario.synthetic",
    ]
    nested = "from openhood.scenario.synthetic import gap_registry\n"
    assert _forbidden_imports(nested, Path("fixture.py")) == [
        "openhood.scenario.synthetic",
        "openhood.scenario.synthetic.gap_registry",
    ]
    aliased = "import openhood.core.crew_tradeoff as lab\n"
    assert _forbidden_imports(aliased, Path("fixture.py")) == ["openhood.core.crew_tradeoff"]


def test_production_advise_modules_do_not_import_lab_or_objective_code() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "openhood"
    production = {
        root / "core" / "advise_evidence.py",
        root / "core" / "advise_draft.py",
        root / "cli" / "commands.py",
        root / "cli" / "desktop" / "crew.py",
        root / "cli" / "desktop" / "service.py",
        root / "cli" / "desktop" / "api.py",
    }
    production |= set((root / "core").glob("advise_*.py"))
    production |= set((root / "cli" / "desktop").glob("*advise*.py"))
    assert all(path.is_file() for path in production), production
    for path in sorted(production):
        bad = _forbidden_imports(path.read_text(encoding="utf-8"), path)
        assert not bad, (path.relative_to(root), bad)


def reviewer_draft(reviewer: str, **scores: Any) -> advise_draft.DraftEvaluation:
    """Leader gpt, worker deepseek and one of three reviewers; every role is filled."""
    snap = snapshot(
        model("p1", "gpt-lead", core=90.0),
        model("p1", "gpt-other", core=88.0),
        model("p2", "deepseek-worker", core=80.0),
        model("p2", "glm-weak", core=50.0, **scores),
    )
    return advise_draft.evaluate(
        snap,
        draft(
            ("main", "p1/gpt-lead"),
            ("worker", "p2/deepseek-worker"),
            ("reviewer", reviewer),
            fallbacks={"main": "p2/deepseek-worker"},
        ),
    )


@pytest.mark.parametrize(
    ("reviewer", "said"),
    [
        ("p2/glm-weak", "reviewer: reviewer is much weaker than worker"),
        ("p1/gpt-other", "reviewer: must be another model family than"),
    ],
)
def test_a_judgement_about_the_reviewer_warns_and_does_not_block(reviewer: str, said: str) -> None:
    ev = reviewer_draft(reviewer)
    assert ev.preview.can_apply is True and ev.preview.blockers == ()
    assert any(p.startswith(said) for p in ev.preview.warnings)
    # The verifier itself is as strict as before: a model's own proposal is held to it.
    assert not ev.check.ok and set(ev.preview.warnings) == set(ev.check.problems)
    for problem in ev.preview.warnings:
        role, _slot, text = copy.advise_warning(problem)
        assert role == "reviewer" and text.startswith("Denetçi") and " is " not in text


def test_a_reviewer_that_cannot_run_still_blocks() -> None:
    for code in ("exhausted", "training", "not_included"):
        ev = reviewer_draft("p2/glm-weak", role_refusals={"reviewer": code})
        assert ev.preview.can_apply is False and ev.preview.warnings == ()
        assert any("is not allowed" in p for p in ev.preview.blockers)
    level = reviewer_draft("p2/glm-weak#ultra")
    assert level.preview.can_apply is False
    assert any("effort of" in p for p in level.preview.blockers)
    unknown = reviewer_draft("p2/nobody")
    assert unknown.preview.can_apply is False


def test_rules_about_other_roles_still_block_next_to_a_reviewer_warning() -> None:
    problems = (
        "main: leader is weaker than worker on shared coding/agentic evidence",
        "main: leader has no verified benchmark score while scored candidates exist",
        "reviewer: a fallback is required, the quota of p2 cannot be read",
        "reviewer: for your chosen leader and worker no candidate is both capable and independent",
    )
    assert advise_draft.split_reviewer_warnings(problems) == (problems, ())
    weak = "reviewer fallback: reviewer is much weaker than worker on shared evidence"
    blocking, warnings = advise_draft.split_reviewer_warnings((*problems, weak))
    assert blocking == problems[:3] and warnings == (problems[3], weak)
