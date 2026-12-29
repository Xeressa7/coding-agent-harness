"""Deterministic lab reference selection and reports for scenarios.

This is NOT a second product selector: the reference picker only orders the already inspected
candidate list so a bulk scenario run has something to display, and every answer goes through
the real `crew_proposal.check`. Production advice still asks the proposing model.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, cast

from openhood.core import crew_optimizer, crew_proposal
from openhood.core.crew_proposal import Listed, Pick
from openhood.scenario.schema import (
    ProviderProfile,
    Scenario,
    list_scenarios,
    load_scenario,
)
from openhood.scenario.snapshot import load_snapshot
from openhood.scenario.world import World, world

LAB_NOTE = (
    "Lab reference selection only: deterministic ordering for bulk inspection, not the "
    "product selector and not live LLM model advice."
)
QUALITY_NOTE = (
    "not_assessed: deterministic lab reference selection is not an independent quality judgment"
)
OPTIMIZER_LABEL = (
    "Lab-only deterministic exact CrewOptimizer reference within the declared legacy search "
    "domain; validates with the unchanged crew_proposal.check and is not product advice"
)
LEGACY_DEGRADATION_AVOIDABLE_SEMANTICS = (
    "true = optimizer found a validator-accepted FEASIBLE assignment against valid legacy "
    "DEGRADED (positive witness allowed even if search is truncated); false = complete "
    "declared-domain search found no FEASIBLE assignment; null = legacy outcome is not "
    "DEGRADED or truncated search found no witness. Measures avoidability of legacy "
    "degradation under the frozen policy, not operational crew quality."
)
CORE_ROLES = ("main", "worker")
_ROLES = crew_proposal.PROPOSAL_ROLES
LEGACY_LLM_PROBE_LABEL = "Historical documented LLM probe; not rerun for PR-1"
LEGACY_LLM_PROBE_ARTIFACT_DATE = "2026-12-29"
LEGACY_LLM_PROBE_SOURCE = "reports/senaryo-lab-2026-12-29/README.md"
LEGACY_LLM_PROBE_PROPOSER = "opencode-go/deepseek-v4.1-flash#high"
LEGACY_LLM_PROBE_TOTALS = {
    "FEASIBLE": 4,
    "DEGRADED": 12,
    "INFEASIBLE": 1,
    "INVALID": 0,
}
LEGACY_LLM_PROBE_OUTCOMES = {
    "plus-claude-api": "FEASIBLE",
    "pro200-claude-api": "FEASIBLE",
    "plus-google-ultra-claude-api": "FEASIBLE",
    "pro200-mid-task-handover": "FEASIBLE",
    "plus-opencode-go-cold": "DEGRADED",
    "google-ultra-opencode-go": "DEGRADED",
    "goat-plus": "DEGRADED",
    "pro200-opencode-go": "DEGRADED",
    "goat-opencode-go-claude-api": "DEGRADED",
    "claude-api-opencode-go": "DEGRADED",
    "claude-api-local-ollama": "DEGRADED",
    "single-opencode-go": "DEGRADED",
    "single-chatgpt-plus": "DEGRADED",
    "plus-opencode-go-tight-quota": "DEGRADED",
    "pro200-leader-exhausted-fallback": "DEGRADED",
    "goat-opencode-go-vision-gap": "DEGRADED",
    "both-held-no-fallback": "INFEASIBLE",
}
_COMPARISON_CACHE: dict[str, dict[str, Any]] = {}


def assess_outcome(
    listed: Sequence[Listed],
    picks: Mapping[str, Any],
    problems: Sequence[str],
) -> dict[str, Any]:
    """Honest outcome taxonomy for one proposal: valid, feasible, degraded, outcome, quality.

    `picks` maps role -> Pick (or any object with `.target.label`). `valid` means the real
    `crew_proposal.check` returned no problems. `feasible` means the core roles main+worker
    exist. Degraded reasons name missing guarantees; researcher is informational when web=false.
    """
    by_id = {row.id: row for row in listed}
    picked: dict[str, Listed] = {}
    for role, pick in picks.items():
        target = getattr(pick, "target", pick)
        label = getattr(target, "label", None)
        row = by_id.get(label) if isinstance(label, str) else None
        if row is not None:
            picked[role] = row
    reasons: list[str] = []
    informational: list[str] = []
    if "main" not in picked:
        reasons.append("missing_main")
    if "worker" not in picked:
        reasons.append("missing_worker")
    if "reviewer" not in picked:
        reasons.append("missing_reviewer")
    if "designer" not in picked:
        reasons.append("missing_designer")
        designer_refusals = {
            row.refused.get("designer") for row in listed if "designer" in row.refused
        }
        if listed and designer_refusals and designer_refusals <= {"needs_image", "image_unknown"}:
            reasons.append("vision_missing")
    for role, code in (
        ("main", "missing_verified_benchmark_leader"),
        ("worker", "missing_verified_benchmark_worker"),
        ("reviewer", "missing_verified_benchmark_reviewer"),
    ):
        row = picked.get(role)
        if row is not None and row.core_score is None:
            reasons.append(code)
    if any((row := picked.get(role)) is not None and row.core_score is None for role in CORE_ROLES):
        reasons.append("leader_worker_unverified")
    critical = [picked[role] for role in ("main", "worker", "reviewer") if role in picked]
    if len(critical) >= 2 and len({row.model for row in critical}) < len(critical):
        reasons.append("same_model_critical_roles")
    reviewer = picked.get("reviewer")
    if reviewer is not None:
        reviewer_family = crew_proposal.family(reviewer.model)
        avoid = {
            crew_proposal.family(row.model)
            for row in (picked.get("main"), picked.get("worker"))
            if row is not None
        }
        if reviewer_family in avoid:
            reviewer_fits = [row for row in listed if "reviewer" not in row.refused]
            independent = any(crew_proposal.family(row.model) not in avoid for row in reviewer_fits)
            reasons.append(
                "reviewer_family_conflict" if independent else "reviewer_not_independent"
            )
    if listed and any(row.refused.get("researcher") == "no_web" for row in listed):
        informational.append("researcher_unavailable_no_web")
    valid = not problems
    feasible = all(role in picked for role in CORE_ROLES)
    if not valid:
        outcome = "INVALID"
    elif not feasible:
        outcome = "INFEASIBLE"
    elif reasons:
        outcome = "DEGRADED"
    else:
        outcome = "FEASIBLE"
    return {
        "valid": valid,
        "feasible": feasible,
        "degraded_reasons": list(dict.fromkeys(reasons)),
        "outcome": outcome,
        "quality": "not_assessed",
        "quality_note": QUALITY_NOTE,
        "informational_reasons": informational,
        "validation_problems": list(problems),
    }


def _fit(row: Listed, role: str) -> float | None:
    return row.role_scores.get(role)


def _effort_for(row: Listed, role: str) -> str | None:
    hint = row.effort_hints.get(role)
    if hint in row.efforts:
        return hint
    return None


def _entry(row: Listed, role: str, reason: str) -> dict[str, Any]:
    return {"model": row.id, "effort": _effort_for(row, role), "reason": reason}


def _fits(listed: Sequence[Listed]) -> dict[str, list[Listed]]:
    return {role: [m for m in listed if role not in m.refused] for role in _ROLES}


def _ordered_mains(fits: Mapping[str, Sequence[Listed]]) -> list[Listed]:
    pool = list(fits["main"])
    scored = sorted(
        (m for m in pool if m.core_score is not None),
        key=lambda m: (-(m.core_score or 0.0), -(_fit(m, "main") or 0.0), m.id),
    )
    unscored = sorted(
        (m for m in pool if m.core_score is None),
        key=lambda m: (-(_fit(m, "main") or 0.0), m.id),
    )
    return scored + unscored


def _ordered_workers(fits: Mapping[str, Sequence[Listed]], main: Listed | None) -> list[Listed]:
    pool = list(fits["worker"])
    if not pool:
        return []
    allowed = [m for m in pool if _worker_allowed(m, pool)] or pool
    if main is not None:
        if main.core_score is None:
            allowed = [m for m in allowed if m.core_score is None] or allowed
        else:
            allowed = [
                m for m in allowed if m.core_score is None or m.core_score <= main.core_score
            ] or allowed
    return sorted(
        allowed,
        key=lambda m: (-(_fit(m, "worker") or 0.0), m.id),
    )


def _worker_allowed(row: Listed, pool: Sequence[Listed]) -> bool:
    fit = _fit(row, "worker")
    band = row.cost_band
    if (
        fit is not None
        and band not in ("", "unknown")
        and any(
            other is not row
            and other.provider == row.provider
            and other.cost_band == band
            and _fit(other, "worker") is not None
            and (_fit(other, "worker") or 0.0) > fit + 3
            for other in pool
        )
    ):
        return False
    expensive = band in ("mid", "expensive") or row.quota_unreadable
    return not (
        fit is not None
        and band not in ("free", "cheap")
        and expensive
        and any(
            other is not row
            and other.cost_band in ("free", "cheap")
            and not other.quota_unreadable
            and _fit(other, "worker") is not None
            and (_fit(other, "worker") or 0.0) >= fit - 10
            for other in pool
        )
    )


def _family_ok(
    row: Listed,
    main: Listed | None,
    worker: Listed | None,
    reviewer_fits: Sequence[Listed],
) -> bool:
    avoid = {crew_proposal.family(m.model) for m in (main, worker) if m is not None}
    family = crew_proposal.family(row.model)
    if avoid and any(crew_proposal.family(m.model) not in avoid for m in reviewer_fits):
        return family not in avoid
    if worker is not None:
        kind = crew_proposal.family(worker.model)
        if any(crew_proposal.family(m.model) != kind for m in reviewer_fits):
            return family != kind
    return True


def _reviewer_candidates(
    fits: Mapping[str, Sequence[Listed]], main: Listed | None, worker: Listed | None
) -> list[Listed]:
    pool = list(fits["reviewer"])
    if not pool:
        return []
    avoid = {crew_proposal.family(m.model) for m in (main, worker) if m is not None}
    independent = [m for m in pool if crew_proposal.family(m.model) not in avoid] if avoid else []
    usable = independent or pool
    scored = [m for m in usable if m.core_score is not None]
    worker_core = worker.core_score if worker is not None else None
    candidates: list[Listed] = []
    for row in pool:
        if not _family_ok(row, main, worker, pool):
            continue
        if scored and row.core_score is None:
            continue
        if (
            worker_core is not None
            and row.core_score is not None
            and row.core_score < worker_core - 12
        ):
            continue
        candidates.append(row)
    if candidates:
        return candidates
    family_only = [m for m in pool if _family_ok(m, main, worker, pool)]
    return family_only or pool


def _pick_reviewer(
    fits: Mapping[str, Sequence[Listed]], main: Listed | None, worker: Listed | None
) -> Listed | None:
    candidates = _reviewer_candidates(fits, main, worker)
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda m: (_fit(m, "reviewer") is not None, _fit(m, "reviewer") or -1.0),
    )


def _pick_best(fits: Mapping[str, Sequence[Listed]], role: str) -> Listed | None:
    pool = list(fits[role])
    if not pool:
        return None
    return max(pool, key=lambda m: (_fit(m, role) is not None, _fit(m, role) or -1.0))


def _fallback_for(
    role: str,
    chosen: Listed,
    fits: Mapping[str, Sequence[Listed]],
    main: Listed | None,
    worker: Listed | None,
) -> Listed | None:
    pool = [m for m in fits[role] if m.provider != chosen.provider]
    if role == "reviewer":
        pool = _reviewer_candidates(fits, main, worker)
        pool = [m for m in pool if m.provider != chosen.provider]
    if not pool:
        return None
    return max(pool, key=lambda m: (_fit(m, role) is not None, _fit(m, role) or -1.0))


def _compose_answer(
    listed: Sequence[Listed],
    main: Listed | None,
    worker: Listed | None,
) -> dict[str, Any]:
    fits = _fits(listed)
    chosen: dict[str, Listed] = {}
    if main is not None:
        chosen["main"] = main
    if worker is not None:
        chosen["worker"] = worker
    for role in ("designer", "researcher", "reviewer"):
        if role == "reviewer":
            picked = _pick_reviewer(fits, main, worker)
        else:
            picked = _pick_best(fits, role)
        if picked is not None:
            chosen[role] = picked
    answer: dict[str, Any] = {}
    for role in _ROLES:
        row = chosen.get(role)
        if row is None:
            continue
        entry = _entry(row, role, f"lab reference: listed role fit facts ({role})")
        others = [m for m in fits[role] if m.provider != row.provider]
        if others and (role == "main" or row.quota_unreadable):
            spare = _fallback_for(role, row, fits, main, worker)
            if spare is not None:
                entry["fallback"] = _entry(
                    spare, role, f"lab reference fallback for {role} from another provider"
                )
        answer[role] = entry
    return answer


def reference_answer(listed: Sequence[Listed]) -> dict[str, Any]:
    """Build a deterministic answer in the proposal's JSON shape (lab reference only).

    Tries main/worker combinations in score order and returns the first that the real
    `crew_proposal.check` accepts, so the lab reference never hides a rule conflict.
    """
    fits = _fits(listed)
    mains = _ordered_mains(fits) or [None]
    first: dict[str, Any] | None = None
    for main in mains:
        workers = _ordered_workers(fits, main) or [None]
        for worker in workers:
            answer = _compose_answer(listed, main, worker)
            if first is None:
                first = answer
            if not crew_proposal.check(answer, listed)[1]:
                return answer
    return first or {}


def _row_json(row: Listed) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider": row.provider,
        "model": row.model,
        "cost_band": row.cost_band,
        "cost_text": row.cost_text,
        "quota_unreadable": row.quota_unreadable,
        "core_score": round(row.core_score, 2) if row.core_score is not None else None,
        "role_scores": {
            role: round(value, 2) if value is not None else None
            for role, value in row.role_scores.items()
        },
        "refused": dict(row.refused),
        "efforts": list(row.efforts),
        "effort_hints": dict(row.effort_hints),
        "line": row.line,
    }


def _row_json_with_provenance(row: Listed, model: Any) -> dict[str, Any]:
    data = _row_json(row)
    data["bench_source"] = getattr(model, "bench_source", "")
    data["snapshot_model"] = getattr(model, "snapshot_model", "")
    data["evidence"] = list(getattr(model, "evidence", ()))
    data["synthetic"] = bool(getattr(model, "synthetic", False))
    return data


def _fee_text(profile: ProviderProfile) -> str:
    if profile.kind == "metered":
        return "metered per token"
    if profile.kind == "local":
        return "free (local)"
    parts: list[str] = []
    if profile.monthly_usd is not None:
        parts.append(f"${profile.monthly_usd:g}/month")
    if profile.pool_usd is not None:
        parts.append(f"${profile.pool_usd:g} pool")
    if profile.uncertain:
        parts.append("uncertain")
    return ", ".join(parts) or "subscription"


def _provider_json(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile], listed: Sequence[Listed]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    providers: list[dict[str, Any]] = []
    readability: dict[str, dict[str, Any]] = {}
    for provider_id, configured in scenario.providers.items():
        profile = profiles[provider_id]
        window_rows: list[dict[str, Any]] = []
        for w in configured.windows:
            reset = w.resets_at(scenario.now)
            window_rows.append(
                {
                    "label": w.label,
                    "used_pct": w.used_pct,
                    "resets_at": reset.isoformat() if reset is not None else None,
                }
            )
        windows = window_rows
        readable = any(w.used_pct is not None for w in configured.windows)
        if readable:
            state = "readable"
        elif profile.kind == "subscription":
            state = "unreadable"
        else:
            state = "none"
        listed_rows = [m for m in listed if m.provider == provider_id]
        row_unreadable = any(m.quota_unreadable for m in listed_rows)
        providers.append(
            {
                "id": provider_id,
                "label": profile.label,
                "plan": profile.plan,
                "kind": profile.kind,
                "monthly_usd": profile.monthly_usd,
                "pool_usd": profile.pool_usd,
                "fee_text": _fee_text(profile),
                "usage": profile.usage,
                "uncertain": profile.uncertain,
                "entitlement": profile.entitlement,
                "held": provider_id in scenario.held,
                "notes": profile.notes,
                "windows_configured": [w.label for w in profile.windows],
            }
        )
        readability[provider_id] = {
            "state": state,
            "readable": readable,
            "quota_unreadable": row_unreadable,
            "listed_rows": len(listed_rows),
            "windows": windows,
        }
    return providers, readability


def build_report(name: str) -> dict[str, Any]:
    scenario = load_scenario(name)
    with world(scenario) as w:
        return report_for_world(w)


def _evidence_label(row: Mapping[str, Any]) -> str:
    if row.get("bench_source") == "snapshot":
        evidence = cast(list[Mapping[str, Any]], row.get("evidence") or [])
        sources = sorted({str(item.get("source", "")) for item in evidence if item.get("source")})
        dates = sorted(
            {
                str(item.get("as_of") or item.get("captured_at") or "")[:10]
                for item in evidence
                if item.get("as_of") or item.get("captured_at")
            }
        )
        suffix = f" ({', '.join(dates)})" if dates else ""
        return "snapshot:" + "+".join(sources or ["unknown"]) + suffix
    if row.get("bench_source") == "synthetic-scenario":
        return "synthetic-scenario (illustrative)"
    return "none (not in snapshot)"


def _picks_to_json(picks: Mapping[str, Any], listed: Sequence[Listed]) -> dict[str, Any]:
    picks_json: dict[str, Any] = {}
    for role, pick in picks.items():
        row = next((m for m in listed if m.id == pick.target.label), None)
        picks_json[role] = {
            "model": pick.target.label,
            "effort": pick.target.effort,
            "reason": pick.reason,
            "fallback": pick.fallback.label if pick.fallback else None,
            "fallback_effort": pick.fallback.effort if pick.fallback else None,
            "fallback_reason": pick.fallback_reason,
            "cost_band": row.cost_band if row is not None else None,
            "role_fit": round(_fit(row, role) or 0.0, 2)
            if row is not None and _fit(row, role) is not None
            else None,
            "quota_unreadable": row.quota_unreadable if row is not None else None,
        }
    return picks_json


def _objective_json(score: crew_optimizer.ObjectiveScore | None) -> dict[str, Any] | None:
    return None if score is None else score.as_dict()


def _candidate_json(
    candidate: crew_optimizer.CrewCandidate, listed: Sequence[Listed]
) -> dict[str, Any]:
    return {
        "outcome": candidate.outcome,
        "degraded_reasons": list(candidate.assessment.degraded_reasons),
        "picks": _picks_to_json(candidate.picks, listed),
        "objective": _objective_json(candidate.objective),
    }


def legacy_degradation_avoidable(
    outcome: str, result: crew_optimizer.OptimizationResult
) -> bool | None:
    """Whether a valid legacy DEGRADED outcome has a FEASIBLE witness in declared domain.

    A positive witness is reported even if the search was truncated; a negative answer requires
    a complete search (`false` only when search_complete is true).
    """
    if outcome != "DEGRADED":
        return None
    if (
        result.status == "FEASIBLE"
        and result.best is not None
        and result.best.outcome == "FEASIBLE"
    ):
        return True
    if not result.search_complete:
        return None
    return False


def _role_row(listed: Sequence[Listed], picks: Mapping[str, Pick], role: str) -> Listed | None:
    pick = picks.get(role)
    if pick is None:
        return None
    return next((row for row in listed if row.id == pick.target.label), None)


def _assurance_gap_codes(score: crew_optimizer.ObjectiveScore) -> list[str]:
    return [
        code
        for code, flag in zip(
            crew_optimizer.ASSURANCE_GAP_ORDER, score.assurance_gaps, strict=False
        )
        if flag
    ]


def _outcome_transition(
    listed: Sequence[Listed],
    legacy_outcome: str,
    legacy_eval: crew_optimizer.CrewEvaluation,
    result: crew_optimizer.OptimizationResult,
) -> dict[str, Any] | None:
    if legacy_outcome != "DEGRADED" or result.status != "FEASIBLE" or result.best is None:
        return None
    legacy_worker = _role_row(listed, legacy_eval.picks, "worker")
    optimizer_worker = _role_row(listed, result.best.picks, "worker")
    legacy_fit = None if legacy_worker is None else legacy_worker.role_scores.get("worker")
    optimizer_fit = None if optimizer_worker is None else optimizer_worker.role_scores.get("worker")
    regression = None if legacy_fit is None or optimizer_fit is None else optimizer_fit < legacy_fit
    legacy_objective = legacy_eval.objective
    optimizer_objective = result.best.objective
    role_fit_change: dict[str, Any] | None = None
    assurance_change: dict[str, Any] | None = None
    if legacy_objective is not None:
        delta = optimizer_objective.role_fit_sum_centi - legacy_objective.role_fit_sum_centi
        role_fit_change = {
            "legacy_role_fit_sum_centi": legacy_objective.role_fit_sum_centi,
            "optimizer_role_fit_sum_centi": optimizer_objective.role_fit_sum_centi,
            "delta": delta,
            "direction": ("improved" if delta > 0 else ("regressed" if delta < 0 else "equal")),
        }
        legacy_codes = _assurance_gap_codes(legacy_objective)
        optimizer_codes = _assurance_gap_codes(optimizer_objective)
        assurance_change = {
            "legacy_codes": legacy_codes,
            "optimizer_codes": optimizer_codes,
            "resolved_codes": [
                code
                for code in crew_optimizer.ASSURANCE_GAP_ORDER
                if code in legacy_codes and code not in optimizer_codes
            ],
            "added_codes": [
                code
                for code in crew_optimizer.ASSURANCE_GAP_ORDER
                if code in optimizer_codes and code not in legacy_codes
            ],
        }
    return {
        "legacy": legacy_outcome,
        "optimizer": result.status,
        "legacy_worker": None if legacy_worker is None else legacy_worker.id,
        "optimizer_worker": (None if optimizer_worker is None else optimizer_worker.id),
        "legacy_worker_role_fit": (None if legacy_fit is None else round(legacy_fit, 2)),
        "optimizer_worker_role_fit": (None if optimizer_fit is None else round(optimizer_fit, 2)),
        "worker_fit_regression": regression,
        "role_fit_sum_centi": role_fit_change,
        "assurance_gap_change": assurance_change,
    }


def _legacy_llm_selector(scenario_name: str) -> dict[str, Any]:
    return {
        "selector": "legacy_llm",
        "label": LEGACY_LLM_PROBE_LABEL,
        "available": scenario_name in LEGACY_LLM_PROBE_OUTCOMES,
        "status": LEGACY_LLM_PROBE_OUTCOMES.get(scenario_name),
        "best_known_status": LEGACY_LLM_PROBE_OUTCOMES.get(scenario_name),
        # The historical artifact documents outcomes only in a form we import as verified
        # facts. Picks/partial notes exist in the artifact, but were not revalidated here, so
        # fields that would imply PR-1 validation or degraded reasons stay null.
        "valid": None,
        "validator_result": (
            "HISTORICAL_OUTCOME_ONLY" if scenario_name in LEGACY_LLM_PROBE_OUTCOMES else "UNKNOWN"
        ),
        "validation_problems": None,
        "feasible": None,
        "degraded_reasons": None,
        "picks": None,
        "objective": None,
        "legacy_degradation_avoidable": None,
        "search_complete": None,
        "optimality_proven": False,
        "optimality": None,
        "elapsed_ms": None,
        "nodes": None,
        "search_stats": None,
        "input_digest": None,
        "policy_version": None,
        "objective_version": None,
        "documented_probe": {
            "label": LEGACY_LLM_PROBE_LABEL,
            "artifact": LEGACY_LLM_PROBE_SOURCE,
            "source": LEGACY_LLM_PROBE_SOURCE,
            "artifact_date": LEGACY_LLM_PROBE_ARTIFACT_DATE,
            "proposer": LEGACY_LLM_PROBE_PROPOSER,
            "totals": dict(LEGACY_LLM_PROBE_TOTALS),
            "historical": True,
            "live_call": False,
            "rerun_for_pr1": False,
            "picks": None,
            "objective": None,
            "input_digest": None,
            "input_digest_note": (
                "Historical artifact does not record a PR-1 optimizer input digest; no shared "
                "input_digest is claimed."
            ),
            "policy_validation": None,
            "policy_validation_note": (
                "Documented probe outcome was not revalidated with the PR-1 check(), policy "
                "version, or objective version."
            ),
            "note": (
                "Historical documented LLM probe; not rerun for PR-1. Aggregated from the "
                "scenario-lab README; not a live call and not a quality judgment. The artifact "
                "also shows per-scenario picks and partial degraded-reason notes; those were "
                "not imported or revalidated here, so PR-1 reports only the documented outcome "
                "and leaves picks/objective/validation fields null."
            ),
        },
    }


def _comparison_report(
    scenario_name: str,
    listed: Sequence[Listed],
    legacy_answer: Mapping[str, Any],
    legacy_picks: Mapping[str, Any],
    legacy_outcome: Mapping[str, Any],
    legacy_elapsed_ms: float,
) -> dict[str, Any]:
    request = crew_optimizer.OptimizationRequest(listed=tuple(listed))
    request_digest = crew_optimizer.input_digest(request)
    legacy_answer_digest = hashlib.sha256(
        json.dumps(legacy_answer, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()
    cache_key = f"{scenario_name}:{request_digest}:{legacy_answer_digest}"
    cached = _COMPARISON_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)
    started = time.perf_counter()
    result = crew_optimizer.optimize(request)
    optimizer_elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    legacy_eval = crew_optimizer.evaluate_answer(legacy_answer, listed)
    degradation_avoidable = legacy_degradation_avoidable(legacy_outcome["outcome"], result)
    legacy_selector = {
        "selector": "legacy_reference",
        "label": LAB_NOTE,
        "status": legacy_outcome["outcome"],
        "best_known_status": legacy_outcome["outcome"],
        "valid": legacy_outcome["valid"],
        "validator_result": "VALID" if legacy_outcome["valid"] else "INVALID",
        "validation_problems": list(legacy_outcome["validation_problems"]),
        "feasible": legacy_outcome["feasible"],
        "degraded_reasons": list(legacy_outcome["degraded_reasons"]),
        "picks": _picks_to_json(legacy_picks, listed),
        "objective": _objective_json(legacy_eval.objective),
        "legacy_degradation_avoidable": degradation_avoidable,
        "search_complete": None,
        "optimality_proven": False,
        "optimality": None,
        "elapsed_ms": round(legacy_elapsed_ms, 3),
        "nodes": None,
        "search_stats": None,
    }
    optimizer_selector = {
        "selector": "optimizer_reference",
        "label": OPTIMIZER_LABEL,
        "status": result.status,
        "best_known_status": result.status,
        "valid": (not result.validation_problems) if result.best is not None else None,
        "validator_result": (
            "VALID"
            if result.best is not None and not result.validation_problems
            else ("NO_CREW" if result.best is None else "INVALID")
        ),
        "validation_problems": list(result.validation_problems),
        "feasible": (
            result.best.assessment.feasible
            if result.best is not None
            else (False if result.status == "INFEASIBLE" else None)
        ),
        "degraded_reasons": (
            list(result.best.assessment.degraded_reasons) if result.best is not None else []
        ),
        "picks": _picks_to_json(result.best.picks, listed) if result.best is not None else {},
        "objective": _objective_json(result.best.objective) if result.best is not None else None,
        "legacy_degradation_avoidable": degradation_avoidable,
        "search_complete": result.search_complete,
        "optimality_proven": result.optimality_proven,
        "optimality": {
            "proven": result.optimality_proven,
            "search_complete": result.search_complete,
            "scope": dict(result.declared_domain),
        },
        "elapsed_ms": optimizer_elapsed_ms,
        "nodes": result.search_stats.nodes,
        "search_stats": result.search_stats.as_dict(),
        "policy_version": result.policy_version,
        "objective_version": result.objective_version,
        "input_digest": result.input_digest,
        "alternatives": [_candidate_json(candidate, listed) for candidate in result.alternatives],
    }
    optimizer_objective = result.best.objective if result.best is not None else None
    comparison = {
        "objective_version": crew_optimizer.OBJECTIVE_VERSION,
        "policy_version": crew_optimizer.POLICY_VERSION,
        "input_digest": result.input_digest,
        "selectors": {
            "legacy_reference": legacy_selector,
            "optimizer_reference": optimizer_selector,
            "legacy_llm": _legacy_llm_selector(scenario_name),
        },
        "objective_delta": crew_optimizer.objective_delta(
            legacy_eval.objective, optimizer_objective
        ),
        "legacy_degradation_avoidable": degradation_avoidable,
        "legacy_degradation_avoidable_semantics": LEGACY_DEGRADATION_AVOIDABLE_SEMANTICS,
        "outcome_transition": _outcome_transition(
            listed, legacy_outcome["outcome"], legacy_eval, result
        ),
        "search_complete": result.search_complete,
        "optimality_proven": result.optimality_proven,
        "nodes": result.search_stats.nodes,
        "elapsed_ms": optimizer_elapsed_ms,
    }
    _COMPARISON_CACHE[cache_key] = copy.deepcopy(comparison)
    return comparison


def report_for_world(w: World) -> dict[str, Any]:
    scenario = w.scenario
    listed = list(w.listed)
    fits = _fits(listed)
    legacy_started = time.perf_counter()
    answer = reference_answer(listed)
    legacy_elapsed_ms = (time.perf_counter() - legacy_started) * 1000.0
    picks, problems = w.check(answer)
    outcome = assess_outcome(listed, picks, problems)
    providers, readability = _provider_json(scenario, w.profiles, listed)
    fallback_sim = w.simulate_fallbacks()
    unavailable = [role for role in _ROLES if not fits[role]]
    refusals = Counter(code for row in listed for code in row.refused.values() if code)
    picks_json = _picks_to_json(picks, listed)
    comparison = _comparison_report(
        scenario.name,
        listed,
        answer,
        picks,
        outcome,
        legacy_elapsed_ms,
    )
    role_availability = {
        role: {
            "available": bool(fits[role]),
            "eligible": len(fits[role]),
            "picked": picks_json.get(role, {}).get("model"),
        }
        for role in _ROLES
    }
    all_unavailable = sorted({*unavailable, *fallback_sim.get("unavailable_roles", [])})
    metrics = {
        "provider_count": len(scenario.providers),
        "connected_providers": len({m.provider for m in listed}),
        "listed_rows": len(listed),
        "roles_picked": len(picks_json),
        "roles_unavailable": all_unavailable,
        "role_availability": role_availability,
        "refusals": dict(sorted(refusals.items())),
        "refused_rows": sum(1 for row in listed if row.refused),
        "training_models": [row.id for row in listed if "training" in row.refused.values()],
        "unreadable_quota_rows": [row.id for row in listed if row.quota_unreadable],
        "providers_with_unreadable_quota": [
            p for p, info in readability.items() if info["state"] == "unreadable"
        ],
        "fallback_targets": fallback_sim["fallback_targets"],
        "outcome": outcome["outcome"],
        "optimizer_outcome": comparison["selectors"]["optimizer_reference"]["status"],
        "optimizer_search_complete": comparison["search_complete"],
        "optimizer_nodes": comparison["nodes"],
        "optimizer_pruned_primary": comparison["selectors"]["optimizer_reference"]["search_stats"][
            "pruned_primary"
        ],
        "optimizer_validator_calls": comparison["selectors"]["optimizer_reference"]["search_stats"][
            "validator_calls"
        ],
        "optimizer_full_validator_calls": comparison["selectors"]["optimizer_reference"][
            "search_stats"
        ]["full_validator_calls"],
        "optimizer_fallback_completion_attempts": comparison["selectors"]["optimizer_reference"][
            "search_stats"
        ]["fallback_completion_attempts"],
        "optimizer_budget_exhausted_reason": comparison["selectors"]["optimizer_reference"][
            "search_stats"
        ]["budget_exhausted_reason"],
        "optimizer_legacy_degradation_avoidable": comparison["legacy_degradation_avoidable"],
    }
    snapshot_meta = load_snapshot().metadata()
    listed_rows = [_row_json_with_provenance(row, w.models.get(row.model)) for row in listed]
    return {
        "disclaimer": LAB_NOTE,
        "prompt": w.prompt(),
        "snapshot": snapshot_meta,
        "handover_stage": scenario.handover_stage,
        "router_handover_target": fallback_sim.get("router_handover_target"),
        "valid": outcome["valid"],
        "feasible": outcome["feasible"],
        "degraded_reasons": outcome["degraded_reasons"],
        "outcome": outcome["outcome"],
        "quality": outcome["quality"],
        "quality_note": outcome["quality_note"],
        "informational_reasons": outcome["informational_reasons"],
        "validation_problems": outcome["validation_problems"],
        "scenario": {
            "name": scenario.name,
            "description": scenario.description,
            "now": scenario.now.isoformat(),
            "web": scenario.web,
            "tier": scenario.tier,
            "held": list(scenario.held),
            "main": scenario.main,
            "handover_stage": scenario.handover_stage,
            "mid_task_failure": list(scenario.mid_task_failure),
            "capability_mode": scenario.capability_mode,
            "tags": list(scenario.tags),
            "notes": scenario.notes,
        },
        "providers": providers,
        "quota_readability": readability,
        "listed": listed_rows,
        "reference": {
            "label": LAB_NOTE,
            "answer": answer,
            "picks": picks_json,
            "unavailable_roles": unavailable,
            "role_availability": role_availability,
            "outcome": outcome["outcome"],
            "quality": outcome["quality"],
        },
        "comparison": comparison,
        "fallbacks": fallback_sim,
        "metrics": metrics,
    }


def run_all_reports() -> list[dict[str, Any]]:
    return [build_report(name) for name in list_scenarios()]


def tradeoff_report() -> dict[str, Any]:
    """Explicit-opt-in PR-2 lab trade-off report; default reports are unchanged."""
    from openhood.scenario.tradeoff_report import tradeoff_report as _impl

    return _impl()


def format_tradeoff_markdown(report: Mapping[str, Any]) -> str:
    """Render the explicit PR-2 lab trade-off report as Markdown."""
    from openhood.scenario.tradeoff_report import format_tradeoff_markdown as _impl

    return _impl(report)


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def format_markdown(report: Mapping[str, Any]) -> str:
    """Compact Markdown/table view of one scenario report."""
    sc = cast(Mapping[str, Any], report["scenario"])
    snap = cast(Mapping[str, Any], report.get("snapshot") or {})
    lines = [
        f"# Scenario `{sc['name']}` (lab reference, not live LLM advice)",
        "",
        f"{sc['description']} (now `{sc['now']}`, providers {report['metrics']['provider_count']}, "
        f"web={sc['web']}, handover_stage `{report.get('handover_stage', 'none')}`)",
        "",
        "## Capability snapshot",
        f"captured_at `{snap.get('captured_at', '-')}`; {snap.get('model_count', '-')} models; "
        "real-named rows read facts only from this snapshot, missing models have no verified "
        "benchmark score and no role fit.",
        "",
        "## Providers",
        "| Provider | Plan | Kind | Fee | Usage | Quota | Uncertain | Held |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for provider in report["providers"]:
        q = report["quota_readability"][provider["id"]]["state"]
        lines.append(
            f"| `{provider['id']}` | `{provider['plan']}` | {provider['kind']} | "
            f"{provider.get('fee_text', '-')} | {provider['usage']} | {q} | "
            f"{provider['uncertain']} | {provider['held']} |"
        )
    lines += [
        "",
        "## Lab reference selection",
        "| Role | Model | Effort | Cost band | Role fit | Fallback | Quota unreadable |",
        "|---|---|---|---|---|---|---|",
    ]
    for role in _ROLES:
        pick = report["reference"]["picks"].get(role)
        if pick is None:
            lines.append(f"| {role} | unavailable | - | - | - | - | - |")
        else:
            lines.append(
                f"| {role} | `{pick['model']}` | {_fmt(pick['effort'])} | "
                f"{_fmt(pick['cost_band'])} | {_fmt(pick['role_fit'])} | "
                f"{_fmt(pick['fallback'])} | {pick['quota_unreadable']} |"
            )
    fb = cast(Mapping[str, Any], report["fallbacks"])
    handover = cast(Mapping[str, Any], fb.get("handover") or {})
    lines += [
        "",
        f"Outcome: **{report['outcome']}** (valid={report['valid']}, "
        f"feasible={report['feasible']}, quality={report['quality']})",
        f"Degraded reasons: {', '.join(report['degraded_reasons']) or '-'}",
        f"Informational: {', '.join(report.get('informational_reasons', [])) or '-'}",
        f"Validation problems: {len(report['validation_problems'])}"
        + (
            " — " + "; ".join(report["validation_problems"])
            if report["validation_problems"]
            else ""
        ),
        "",
    ]
    comparison = report.get("comparison")
    if comparison:
        selectors = cast(Mapping[str, Any], comparison.get("selectors", {}))
        lines += [
            "## Selector comparison (lab)",
            "| Selector | Status | Valid | Legacy degradation avoidable | Search complete "
            "| Optimality proven | Nodes | Pruned | Full validator calls | Fallback attempts "
            "| Budget reason | Elapsed ms |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for key in ("legacy_reference", "optimizer_reference", "legacy_llm"):
            selector = selectors.get(key)
            if selector is None:
                continue
            selector_map = cast(Mapping[str, Any], selector)
            stats = cast(Mapping[str, Any], selector_map.get("search_stats") or {})
            lines.append(
                f"| `{key}` | {selector_map.get('status') or '-'} | "
                f"{_fmt(selector_map.get('valid'))} | "
                f"{_fmt(selector_map.get('legacy_degradation_avoidable'))} | "
                f"{_fmt(selector_map.get('search_complete'))} | "
                f"{_fmt(selector_map.get('optimality_proven'))} | "
                f"{_fmt(selector_map.get('nodes'))} | "
                f"{_fmt(stats.get('pruned_primary'))} | "
                f"{_fmt(stats.get('full_validator_calls'))} | "
                f"{_fmt(stats.get('fallback_completion_attempts'))} | "
                f"{stats.get('budget_exhausted_reason') or '-'} | "
                f"{_fmt(selector_map.get('elapsed_ms'))} |"
            )
        delta = cast(Mapping[str, Any] | None, comparison.get("objective_delta"))
        if delta:
            lines.append(
                f"First objective difference: `{delta.get('dimension')}`"
                + (f" ({delta.get('field')})" if delta.get("field") else "")
                + f" legacy={delta.get('legacy')} optimizer={delta.get('optimizer')} "
                f"delta={delta.get('delta')} direction={delta.get('direction')} "
                f"improved={delta.get('improved')} meaningful={delta.get('meaningful')}"
            )
        else:
            lines.append("First objective difference: none (equal objective or not comparable)")
        transition = cast(Mapping[str, Any] | None, comparison.get("outcome_transition"))
        if transition:
            role_fit = cast(Mapping[str, Any], transition.get("role_fit_sum_centi") or {})
            assurance = cast(Mapping[str, Any], transition.get("assurance_gap_change") or {})
            lines.append(
                f"Outcome transition: {transition.get('legacy')} -> "
                f"{transition.get('optimizer')}; worker {transition.get('legacy_worker')} "
                f"({_fmt(transition.get('legacy_worker_role_fit'))}) -> "
                f"{transition.get('optimizer_worker')} "
                f"({_fmt(transition.get('optimizer_worker_role_fit'))}); "
                f"worker_fit_regression={_fmt(transition.get('worker_fit_regression'))}; "
                f"role_fit delta={role_fit.get('delta')} ({role_fit.get('direction')}); "
                f"assurance resolved={assurance.get('resolved_codes')} "
                f"added={assurance.get('added_codes')}"
            )
        lines.append("")
    lines += [
        f"Stored fallback targets: {fb['fallback_targets']}",
        f"Handover stage: `{report.get('handover_stage', 'none')}`; router handover target: "
        f"{handover.get('target') or '-'} ({handover.get('reason') or '-'}; "
        f"code={handover.get('code') or '-'}; "
        f"agent_executed={handover.get('agent_executed', False)}; "
        f"{handover.get('label') or '-'})",
        f"Held providers: {fb['held'] or '-'}; "
        f"mid-task failure: {fb.get('mid_task_failure') or '-'}",
        f"Unavailable roles: {', '.join(report['metrics']['roles_unavailable']) or '-'}",
        "",
        "## Listed candidates",
        "| Model | Cost | Core | Evidence | Refused | Effort hints |",
        "|---|---|---|---|---|---|",
    ]
    for row in report["listed"]:
        refused = ", ".join(f"{role}={code}" for role, code in row["refused"].items()) or "-"
        hints = ", ".join(f"{role}:{_fmt(level)}" for role, level in row["effort_hints"].items())
        lines.append(
            f"| `{row['id']}` | {row['cost_band']} | {_fmt(row['core_score'])} | "
            f"{_evidence_label(row)} | {refused} | {hints} |"
        )
    return "\n".join(lines) + "\n"


def format_list_markdown(reports: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| Scenario | Providers | Plans | Held | Stage | Outcome | Valid | Feasible | Degraded |"
        " Main | Worker | Reviewer | Unavailable |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for report in reports:
        sc = report["scenario"]
        plans = ", ".join(f"{p['id']}:{p['plan']}" for p in report["providers"])
        picks = report["reference"]["picks"]
        main = picks.get("main", {}).get("model", "-")
        worker = picks.get("worker", {}).get("model", "-")
        reviewer = picks.get("reviewer", {}).get("model", "-")
        unavailable = ", ".join(report["metrics"]["roles_unavailable"]) or "-"
        degraded = ", ".join(report["degraded_reasons"]) or "-"
        lines.append(
            f"| `{sc['name']}` | {report['metrics']['provider_count']} | {plans} | "
            f"{', '.join(sc['held']) or '-'} | {report.get('handover_stage', 'none')} | "
            f"{report['outcome']} | {report['valid']} | {report['feasible']} | {degraded} | "
            f"`{main}` | `{worker}` | `{reviewer}` | {unavailable} |"
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "CORE_ROLES",
    "LAB_NOTE",
    "LEGACY_DEGRADATION_AVOIDABLE_SEMANTICS",
    "LEGACY_LLM_PROBE_LABEL",
    "OPTIMIZER_LABEL",
    "QUALITY_NOTE",
    "assess_outcome",
    "build_report",
    "format_list_markdown",
    "format_markdown",
    "format_tradeoff_markdown",
    "legacy_degradation_avoidable",
    "reference_answer",
    "report_for_world",
    "run_all_reports",
    "tradeoff_report",
]
