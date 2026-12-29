"""Deterministic lab reference selection and reports for scenarios.

This is NOT a second product selector: the reference picker only orders the already inspected
candidate list so a bulk scenario run has something to display, and every answer goes through
the real `crew_proposal.check`. Production advice still asks the proposing model.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from openhood.core import crew_proposal
from openhood.core.crew_proposal import Listed
from openhood.scenario.schema import (
    ProviderProfile,
    Scenario,
    list_scenarios,
    load_scenario,
)
from openhood.scenario.world import World, world

LAB_NOTE = (
    "Lab reference selection only: deterministic ordering for bulk inspection, not the "
    "product selector and not live LLM model advice."
)
_ROLES = crew_proposal.PROPOSAL_ROLES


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


def report_for_world(w: World) -> dict[str, Any]:
    scenario = w.scenario
    listed = list(w.listed)
    fits = _fits(listed)
    answer = reference_answer(listed)
    picks, problems = w.check(answer)
    providers, readability = _provider_json(scenario, w.profiles, listed)
    fallback_sim = w.simulate_fallbacks()
    unavailable = [role for role in _ROLES if not fits[role]]
    refusals = Counter(code for row in listed for code in row.refused.values() if code)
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
        "validation_problems": list(problems),
        "validation_passed": not problems,
        "fallback_targets": fallback_sim["fallback_targets"],
    }
    return {
        "disclaimer": LAB_NOTE,
        "prompt": w.prompt(),
        "scenario": {
            "name": scenario.name,
            "description": scenario.description,
            "now": scenario.now.isoformat(),
            "web": scenario.web,
            "tier": scenario.tier,
            "held": list(scenario.held),
            "main": scenario.main,
            "tags": list(scenario.tags),
            "notes": scenario.notes,
        },
        "providers": providers,
        "quota_readability": readability,
        "listed": [_row_json(row) for row in listed],
        "reference": {
            "label": LAB_NOTE,
            "answer": answer,
            "picks": picks_json,
            "unavailable_roles": unavailable,
            "validation_problems": list(problems),
            "validation_passed": not problems,
            "role_availability": role_availability,
        },
        "fallbacks": fallback_sim,
        "metrics": metrics,
    }


def run_all_reports() -> list[dict[str, Any]]:
    return [build_report(name) for name in list_scenarios()]


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def format_markdown(report: Mapping[str, Any]) -> str:
    """Compact Markdown/table view of one scenario report."""
    sc = report["scenario"]
    lines = [
        f"# Scenario `{sc['name']}` (lab reference, not live LLM advice)",
        "",
        f"{sc['description']} (now `{sc['now']}`, providers {report['metrics']['provider_count']}, "
        f"web={sc['web']})",
        "",
        "## Providers",
        "| Provider | Plan | Kind | Usage | Quota | Uncertain | Held |",
        "|---|---|---|---|---|---|---|",
    ]
    for provider in report["providers"]:
        q = report["quota_readability"][provider["id"]]["state"]
        lines.append(
            f"| `{provider['id']}` | `{provider['plan']}` | {provider['kind']} | "
            f"{provider['usage']} | {q} | {provider['uncertain']} | {provider['held']} |"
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
    fb = report["fallbacks"]
    lines += [
        "",
        f"Validation: {'PASS' if report['metrics']['validation_passed'] else 'FAIL'} "
        f"({len(report['metrics']['validation_problems'])} problem(s))",
        "",
        f"Stored fallback targets: {fb['fallback_targets']}",
        f"Main handover target: {(fb.get('handover') or {}).get('target') or '-'}"
        f" ({(fb.get('handover') or {}).get('reason') or '-'})",
        f"Held providers: {fb['held'] or '-'}",
        f"Unavailable roles: {', '.join(report['metrics']['roles_unavailable']) or '-'}",
        "",
        "## Listed candidates",
        "| Model | Cost | Core | Refused | Effort hints |",
        "|---|---|---|---|---|",
    ]
    for row in report["listed"]:
        refused = ", ".join(f"{role}={code}" for role, code in row["refused"].items()) or "-"
        hints = ", ".join(f"{role}:{_fmt(level)}" for role, level in row["effort_hints"].items())
        lines.append(
            f"| `{row['id']}` | {row['cost_band']} | {_fmt(row['core_score'])} | "
            f"{refused} | {hints} |"
        )
    return "\n".join(lines) + "\n"


def format_list_markdown(reports: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| Scenario | Providers | Plans | Held | Validation | Main | Worker | Reviewer |"
        " Unavailable |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for report in reports:
        sc = report["scenario"]
        plans = ", ".join(f"{p['id']}:{p['plan']}" for p in report["providers"])
        picks = report["reference"]["picks"]
        main = picks.get("main", {}).get("model", "-")
        worker = picks.get("worker", {}).get("model", "-")
        reviewer = picks.get("reviewer", {}).get("model", "-")
        unavailable = ", ".join(report["metrics"]["roles_unavailable"]) or "-"
        lines.append(
            f"| `{sc['name']}` | {report['metrics']['provider_count']} | {plans} | "
            f"{', '.join(sc['held']) or '-'} | "
            f"{'PASS' if report['metrics']['validation_passed'] else 'FAIL'} | "
            f"`{main}` | `{worker}` | `{reviewer}` | {unavailable} |"
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "LAB_NOTE",
    "build_report",
    "format_list_markdown",
    "format_markdown",
    "reference_answer",
    "report_for_world",
    "run_all_reports",
]
