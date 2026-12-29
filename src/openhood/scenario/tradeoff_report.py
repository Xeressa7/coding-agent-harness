"""Explicit-opt-in PR-2 lab trade-off report (does not change default scenario reports)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from openhood.core import crew_tradeoff
from openhood.scenario.evaluate import reference_answer
from openhood.scenario.schema import list_scenarios, load_scenario
from openhood.scenario.snapshot import load_snapshot
from openhood.scenario.world import world

REPORT_DATE = "2026-12-30"
PROTOCOL_PATH = "reports/crew-optimizer-pr2-2026-12-30/protokol.md"
DESIGN_GATE_PATH = "reports/crew-optimizer-pr2-2026-12-30/astra-tasarim-degerlendirmesi.md"
STATUS = (
    "lab-only exploratory characterization (crew-tradeoff-lab-v1); not a production policy "
    "or threshold selection"
)
LIMITATIONS_TEXT = (
    "Role-fit, mevcut değerlendirme sisteminin ürettiği bir seçim sinyalidir. Daha yüksek "
    "role-fit, gerçek görev başarısında ölçülmüş bir iyileşme anlamına gelmez. Bu çalışma "
    "politika tercihlerinin etkisini karakterize eder; görev performansı doğrulaması veya "
    "production policy önerisi değildir."
)
LIMITATIONS_TEXT_EN = (
    "Role-fit limitation: role-fit is a selection signal produced by the current evaluation "
    "system. Higher role-fit is not a measured improvement in real task success. This study "
    "characterizes policy trade-offs; it is not a task-performance validation and does not "
    "recommend a production policy."
)
TERMINOLOGY = (
    "Wording used: worker role-fit improvement, worker role-fit regression, assurance gap "
    "reduction, legacy outcome improvement, minimum worker-fit sacrifice, unknown evidence, "
    "policy-induced selection change. The report avoids claims stronger than the measured "
    "role-fit signal."
)
THRESHOLD_STATEMENT = (
    "Threshold acceptability is undecided: this report does not recommend a production floor "
    "or relative tolerance."
)
SCOPE_EXCLUSIONS = (
    "No production integration, no /model advise change, no check()/reference_answer()/"
    "snapshot/probe change, no 27 Dec product decision change, no provider/model-specific "
    "rule, no new benchmark, no task-quality claim, no balanced or weighted objective, no "
    "combined guardrail grid, and no post-result grid change."
)


def tradeoff_report() -> dict[str, Any]:
    """Run the explicit PR-2 lab analysis on the frozen 17 scenarios."""
    inputs: list[crew_tradeoff.LabScenarioInput] = []
    for name in list_scenarios():
        scenario = load_scenario(name)
        with world(scenario) as w:
            listed = tuple(w.listed)
        inputs.append(
            crew_tradeoff.LabScenarioInput(
                name=name,
                listed=listed,
                legacy_reference_answer=reference_answer(listed),
            )
        )
    lab = crew_tradeoff.analyze_tradeoffs(inputs)
    report = lab.as_dict()
    report.update(
        {
            "report_title": (
                "PR-2 lab-only worker-fit guardrail sensitivity & objective trade-off "
                "characterization"
            ),
            "report_date": REPORT_DATE,
            "status": STATUS,
            "frozen_baseline_commit": crew_tradeoff.FROZEN_BASELINE_COMMIT,
            "protocol": PROTOCOL_PATH,
            "design_gate": DESIGN_GATE_PATH,
            "snapshot": load_snapshot().metadata(),
            "scenario_names": [item.name for item in inputs],
            "frozen_profile_grid": {
                "unique_profiles": [profile.as_dict() for profile in crew_tradeoff.UNIQUE_PROFILES],
                "alias_profiles": [profile.as_dict() for profile in crew_tradeoff.ALIAS_PROFILES],
                "aliases": {
                    "A(0)": "K",
                    "R(10000)": "K",
                    "R(0)": "W",
                },
                "floor_grid_centi": list(crew_tradeoff.FLOOR_GRID_CENTI),
                "tolerance_grid_centi": list(crew_tradeoff.TOLERANCE_GRID_CENTI),
            },
            "legacy_baseline": {
                "legacy_reference": "6 FEASIBLE / 10 DEGRADED / 1 INFEASIBLE / 0 INVALID",
                "legacy_optimizer_pr1": "11 FEASIBLE / 5 DEGRADED / 1 INFEASIBLE / 0 INVALID",
                "complete_and_optimality": "17/17 complete + optimality_proven",
                "l_profile_equivalent_to_pr1_optimizer": True,
            },
            "limitations": LIMITATIONS_TEXT,
            "limitations_en": LIMITATIONS_TEXT_EN,
            "terminology": TERMINOLOGY,
            "threshold_statement": THRESHOLD_STATEMENT,
            "scope_exclusions": SCOPE_EXCLUSIONS,
        }
    )
    return report


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _fmt_ratio(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return "-" if value is None else str(value)


def format_tradeoff_markdown(report: Mapping[str, Any]) -> str:
    """Render the PR-2 lab trade-off report as auditable Markdown tables."""
    lines: list[str] = [
        f"# {report.get('report_title', 'PR-2 lab trade-off report')}",
        "",
        f"**Status:** {report.get('status', STATUS)}",
        f"**Frozen baseline commit:** `{report.get('frozen_baseline_commit', '')}`  ",
        f"**Analysis version:** `{report.get('analysis_version', '')}`  ",
        f"**Protocol:** `{report.get('protocol', '')}`  ",
        f"**Design gate:** `{report.get('design_gate', '')}`",
        "",
        "## Frozen baseline parity",
        "",
        f"- Legacy reference: {report.get('legacy_baseline', {}).get('legacy_reference', '-')}",
        "- Legacy optimizer (PR-1 / profile `L`): "
        f"{report.get('legacy_baseline', {}).get('legacy_optimizer_pr1', '-')}",
        f"- Search: {report.get('legacy_baseline', {}).get('complete_and_optimality', '-')}; "
        "profile `L` uses the same declared legacy domain and legacy objective.",
        "- 12 unique profiles x 17 scenarios = 204 unique scenario/profile evaluations; "
        "3 visible alias profiles are reported but not counted as unique semantics.",
        f"- Threshold position: {report.get('threshold_statement', THRESHOLD_STATEMENT)}",
        "",
        "## Terminology and scope",
        "",
        str(report.get("terminology", TERMINOLOGY)),
        "",
        f"Scope exclusions: {report.get('scope_exclusions', SCOPE_EXCLUSIONS)}",
        "",
        "## Table A - Profile matrix (all 17 scenarios; selection status separate from "
        "legacy outcome)",
        "",
        "Denominator is always 17 scenarios; blocked or unselected scenarios are not removed. "
        "`Worker regressions` compares selected worker role-fit to the unchanged legacy "
        "reference where both values are known; comparable n is shown.",
        "",
        "| Profile | Selected F | Selected D | Base I | Evidence blocked | Guardrail blocked "
        "| Worker regressions | Comparable n | Worst delta centi | Median delta centi "
        "| Complete |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in report.get("profile_matrix", []):
        profile = str(row["profile_id"])
        if row.get("alias_of"):
            profile = f"`{profile}` (alias of `{row['alias_of']}`)"
        else:
            profile = f"`{profile}`"
        complete = (
            f"{row['search_complete_count']}/17"
            if row.get("search_complete_count") is not None
            else "-"
        )
        lines.append(
            f"| {profile} | {_fmt(row.get('selected_feasible'))} | "
            f"{_fmt(row.get('selected_degraded'))} | {_fmt(row.get('base_infeasible'))} | "
            f"{_fmt(row.get('evidence_blocked'))} | {_fmt(row.get('guardrail_blocked'))} | "
            f"{_fmt(row.get('worker_regressions_vs_legacy_reference'))} | "
            f"{_fmt(row.get('comparable_worker_vs_legacy_reference'))} | "
            f"{_fmt(row.get('worst_worker_delta_vs_legacy_reference_centi'))} | "
            f"{_fmt(row.get('median_worker_delta_vs_legacy_reference_centi'))} | {complete} |"
        )

    sensitivity = cast(Mapping[str, Any], report.get("sensitivity_curves", {}))
    for key, title in (
        ("absolute_floor", "Table C1 - Absolute floor sensitivity"),
        ("relative_tolerance", "Table C2 - Relative tolerance sensitivity"),
    ):
        lines += [
            "",
            f"## {title}",
            "",
            "X is the explicit centi threshold (fit points = centi / 100). FEASIBLE counts are "
            "shown against both the total 17-scenario denominator and the selected subset. "
            "Monotonicity invariants: higher absolute floor cannot widen the admissible set; "
            "higher relative tolerance cannot narrow it.",
            "",
            "| Threshold centi (fit pts) | Profile | Selected F | Selected D | Selected total "
            "| F / 17 | F / selected | Admissible-FEASIBLE scenarios | Evidence blocked "
            "| Guardrail blocked | Worker regressions vs ref | Comparable n | Worst delta "
            "| Median delta |",
            "|---:|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in sensitivity.get(key, []):
            threshold = f"{row['threshold_centi']} ({_fmt(row.get('threshold_fit_points'))})"
            lines.append(
                f"| {threshold} | `{row['profile_id']}` | {_fmt(row.get('selected_feasible'))} | "
                f"{_fmt(row.get('selected_degraded'))} | {_fmt(row.get('selected_total'))} | "
                f"{_fmt_ratio(row, 'selected_feasible_over_total')} | "
                f"{_fmt_ratio(row, 'selected_feasible_over_selected')} | "
                f"{_fmt(row.get('scenarios_with_admissible_feasible_assignment'))} | "
                f"{_fmt(row.get('evidence_blocked'))} | {_fmt(row.get('guardrail_blocked'))} | "
                f"{_fmt(row.get('worker_regression_count'))} | "
                f"{_fmt(row.get('comparable_worker_count'))} | "
                f"{_fmt(row.get('worst_worker_delta_centi'))} | "
                f"{_fmt(row.get('median_worker_delta_centi'))} |"
            )

    lines += [
        "",
        "## Table B - Exact trade-off boundary (all 17 scenarios)",
        "",
        "`B_s` = best known admissible worker-fit (both FEASIBLE and DEGRADED); `F_s*` = best "
        "known FEASIBLE worker-fit; `R_s*` = exact minimum worker-fit sacrifice for FEASIBLE "
        "(`B_s - F_s*`, null when no known FEASIBLE). Null marks absent evidence, never zero.",
        "",
        "| Scenario | Legacy ref | L optimizer | B_s | F_s* | Min regret R_s* | Max floor "
        "| Min tolerance | Known assignments | Unknown assignments | Known FEASIBLE "
        "| Unknown FEASIBLE |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report.get("tradeoff_boundary", []):
        lines.append(
            f"| `{row['scenario']}` | {_fmt(row.get('legacy_reference_outcome'))} | "
            f"{_fmt(row.get('legacy_optimizer_outcome'))} | "
            f"{_fmt(row.get('best_known_admissible_worker_fit_centi'))} | "
            f"{_fmt(row.get('best_known_feasible_worker_fit_centi'))} | "
            f"{_fmt(row.get('minimum_worker_regret_for_feasible_centi'))} | "
            f"{_fmt(row.get('max_absolute_floor_preserving_feasible_centi'))} | "
            f"{_fmt(row.get('minimum_relative_tolerance_for_feasible_centi'))} | "
            f"{_fmt(row.get('known_assignment_count'))} | "
            f"{_fmt(row.get('unknown_assignment_count'))} | "
            f"{_fmt(row.get('known_feasible_assignment_count'))} | "
            f"{_fmt(row.get('unknown_feasible_assignment_count'))} |"
        )

    lines += [
        "",
        "## Five DEGRADED -> FEASIBLE transitions (Table B detail)",
        "",
        "Worker-fit values are centi integers (role-fit points = centi / 100). Observed delta "
        "is PR-1 optimizer minus legacy reference. `worker_regression_avoidable_at_same_outcome` "
        "is true only when a known FEASIBLE assignment has strictly higher worker role-fit than "
        "the PR-1 optimizer selection.",
        "",
        "| Scenario | Legacy worker-fit | PR-1 optimizer worker-fit | Best known admissible "
        "| Best known feasible | Observed delta | Min regret | Worker-first outcome "
        "| Max floor | Min tolerance | Assurance gaps removed | Main delta | Total delta "
        "| Cost delta |",
        "|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---|---:|---:|---:|",
    ]
    for row in report.get("transitions", []):
        delta = row.get("observed_worker_delta_centi")
        lines.append(
            f"| `{row['scenario']}` | {_fmt(row.get('legacy_worker_fit_centi'))} | "
            f"{_fmt(row.get('optimizer_worker_fit_centi'))} | "
            f"{_fmt(row.get('best_known_admissible_worker_fit_centi'))} | "
            f"{_fmt(row.get('best_known_feasible_worker_fit_centi'))} | {_fmt(delta)} | "
            f"{_fmt(row.get('minimum_worker_regret_for_feasible_centi'))} | "
            f"{_fmt(row.get('worker_first_outcome'))} / "
            f"{_fmt(row.get('worker_first_worker_fit_centi'))} | "
            f"{_fmt(row.get('max_absolute_floor_preserving_feasible_centi'))} | "
            f"{_fmt(row.get('minimum_relative_tolerance_for_feasible_centi'))} | "
            f"{', '.join(row.get('assurance_gaps_removed', [])) or '-'} | "
            f"{_fmt(row.get('main_fit_delta_centi'))} | "
            f"{_fmt(row.get('total_role_fit_delta_centi'))} | "
            f"{_fmt(row.get('cost_rank_delta'))} |"
        )
    lines += [
        "",
        "| Scenario | legacy_degradation_avoidable | feasible_under_guardrail "
        "| feasible_with_no_known_worker_regret | feasible_without_worker_regression_vs_legacy "
        "| worker_regression_avoidable_at_same_outcome |",
        "|---|---|---|---|---|---|",
    ]
    for row in report.get("transitions", []):
        lines.append(
            f"| `{row['scenario']}` | {_fmt(row.get('legacy_degradation_avoidable'))} | "
            f"{_fmt(row.get('feasible_under_guardrail'))} | "
            f"{_fmt(row.get('feasible_with_no_known_worker_regret'))} | "
            f"{_fmt(row.get('feasible_without_worker_regression_vs_legacy'))} | "
            f"{_fmt(row.get('worker_regression_avoidable_at_same_outcome'))} |"
        )

    pareto = cast(Mapping[str, Any], report.get("pareto", {}))
    lines += [
        "",
        "## Table D - Pareto frontiers (scope explicit)",
        "",
        f"- Primary axes: {pareto.get('primary_axes', '-')}. Scope: "
        "`exact_assignment_pareto_frontier` over all valid complete declared-domain "
        "assignments with known worker role-fit; `observed_profile_pareto_frontier` over "
        "profile winners only and not an exact frontier.",
        f"- Secondary axes: {pareto.get('secondary_axes', '-')}. Unknown worker role-fit and "
        "incomparable cost are excluded from dominance and counted in coverage.",
        f"- Assurance gaps: {pareto.get('assurance_utility', 'no arbitrary utility')}.",
        "",
        "| Scenario | Exact primary points (outcome/worker-fit) | Exact secondary points "
        "| Observed profile primary points | Observed profile secondary points "
        "| Excluded unknown worker | Excluded incomparable cost |",
        "|---|---|---|---|---|---:|---:|",
    ]
    for row in pareto.get("per_scenario", []):
        coverage = cast(Mapping[str, Any], row.get("pareto_coverage", {}))
        exact_primary = (
            ", ".join(
                f"{point['criteria'][0]}:{point['criteria'][1]}"
                for point in row.get("exact_assignment_pareto_frontier", [])
            )
            or "-"
        )
        exact_secondary = (
            ", ".join(
                f"{point['criteria'][0]}:{point['criteria'][1]}:{point['criteria'][2]}"
                for point in row.get("exact_assignment_pareto_frontier_secondary", [])
            )
            or "-"
        )
        observed_primary = (
            ", ".join(
                f"{point['criteria'][0]}:{point['criteria'][1]}"
                for point in row.get("observed_profile_pareto_frontier", [])
            )
            or "-"
        )
        observed_secondary = (
            ", ".join(
                f"{point['criteria'][0]}:{point['criteria'][1]}:{point['criteria'][2]}"
                for point in row.get("observed_profile_pareto_frontier_secondary", [])
            )
            or "-"
        )
        lines.append(
            f"| `{row['scenario']}` | {exact_primary} | {exact_secondary} | "
            f"{observed_primary} | {observed_secondary} | "
            f"{_fmt(coverage.get('excluded_from_primary_due_unknown_worker_fit'))} | "
            f"{_fmt(coverage.get('incomparable_cost_assignments'))} |"
        )

    coverage = cast(Mapping[str, Any], report.get("evidence_coverage", {}))
    totals = cast(Mapping[str, Any], coverage.get("totals", {}))
    lines += [
        "",
        "## Table E - Evidence coverage and provenance",
        "",
        str(coverage.get("note", "")),
        "",
        f"Totals: {_fmt(totals.get('total_base_admissible_assignments'))} base assignments, "
        f"{_fmt(totals.get('total_known_worker_fit_assignments'))} known worker-fit, "
        f"{_fmt(totals.get('total_unknown_worker_fit_assignments'))} unknown worker-fit, "
        f"{_fmt(totals.get('total_feasible_assignments'))} FEASIBLE, "
        f"{_fmt(totals.get('total_degraded_assignments'))} DEGRADED, "
        f"{_fmt(totals.get('total_comparable_cost_assignments'))} comparable-cost. "
        "Scenarios with unknown evidence: "
        f"{_fmt(totals.get('scenarios_with_unknown_worker_fit'))}; "
        f"complete searches: {_fmt(totals.get('scenarios_with_complete_search'))}/17.",
        "",
        "| Scenario | Input digest | Base assignments | Known worker-fit | Unknown worker-fit "
        "| Known FEASIBLE | Unknown FEASIBLE | Comparable cost | Incomparable cost | Search "
        "complete | Optimality |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in coverage.get("per_scenario", []):
        lines.append(
            f"| `{row['scenario']}` | `{str(row.get('input_digest', ''))[:12]}` | "
            f"{_fmt(row.get('base_admissible_assignment_count'))} | "
            f"{_fmt(row.get('known_worker_fit_assignment_count'))} | "
            f"{_fmt(row.get('unknown_worker_fit_assignment_count'))} | "
            f"{_fmt(row.get('known_feasible_assignment_count'))} | "
            f"{_fmt(row.get('unknown_feasible_assignment_count'))} | "
            f"{_fmt(row.get('comparable_cost_assignment_count'))} | "
            f"{_fmt(row.get('incomparable_cost_assignment_count'))} | "
            f"{_fmt(row.get('search_complete'))} | {_fmt(row.get('optimality_proven'))} |"
        )
    guardrail_ids = [
        profile["profile_id"]
        for profile in report.get("frozen_profile_grid", {}).get("unique_profiles", [])
        if profile.get("guardrail", {}).get("enabled", False)
        or profile.get("guardrail", {}).get("kind") != "none"
    ]
    if guardrail_ids:
        lines += [
            "",
            "Guardrail pass/fail/unknown counts per scenario (PASS/FAIL/UNKNOWN):",
            "",
            "| Scenario | " + " | ".join(f"`{pid}`" for pid in guardrail_ids) + " |",
            "|---|" + "|".join("---" for _ in guardrail_ids) + "|",
        ]
        for row in coverage.get("per_scenario", []):
            counts = cast(Mapping[str, Any], row.get("guardrail_counts", {}))
            cells: list[str] = []
            for pid in guardrail_ids:
                item = cast(Mapping[str, Any], counts.get(pid, {}))
                cells.append(
                    f"{_fmt(item.get('pass'))}/{_fmt(item.get('fail'))}/{_fmt(item.get('unknown'))}"
                )
            lines.append(f"| `{row['scenario']}` | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## Decision inputs for policy-v2",
        "",
        "All answers are derived from the frozen lab data above. They are decision inputs, "
        "not a production policy; threshold acceptability is undecided.",
        "",
    ]
    for item in report.get("decision_inputs", []):
        lines.append(f"{item.get('question', '')}")
        lines.append("")
        lines.append(str(item.get("answer", "")))
        lines.append("")
    lines += [
        "## Limitations",
        "",
        str(report.get("limitations", LIMITATIONS_TEXT)),
        "",
        str(report.get("limitations_en", LIMITATIONS_TEXT_EN)),
        "",
        f"**Threshold position:** {report.get('threshold_statement', THRESHOLD_STATEMENT)}",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "STATUS",
    "format_tradeoff_markdown",
    "tradeoff_report",
]
