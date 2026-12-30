# ruff: noqa: E501
"""Code-verified assurance gap semantics registry for the PR-3 synthetic suite.

Only the twelve `crew_optimizer.ASSURANCE_GAP_ORDER` codes are gap codes. Attributes such as
`unknown_cost_roles`, `unscored_required_roles`, `quota_unreadable`, fallback simulation
outputs, informational reasons and free-text `check()` problems are documented separately as
non-gap fields; this registry never invents new gap codes or normative severity.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from openhood.core import crew_optimizer
from openhood.core.crew_optimizer import ASSURANCE_GAP_ORDER
from openhood.core.crew_proposal import Listed, Pick
from openhood.scenario import evaluate as scenario_evaluate

GAP_REGISTRY: tuple[dict[str, Any], ...] = (
    {
        "code": "missing_main",
        "canonical_order": 1,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked set has no 'main' role.",
        "level": "assignment",
        "affected_roles": ("main",),
        "outcome_effect": "feasible=false -> usually INFEASIBLE; reasons populated.",
        "admissibility_check_relation": (
            "If fits['main'] is non-empty and main is absent, check() reports 'main: missing' "
            "(INVALID). If fits['main'] is empty, check() skips main; a valid INFEASIBLE crew is "
            "possible (e.g. both providers held)."
        ),
        "guardrail_behavior": (
            "Not a guardrail criterion; appears in legacy objective outcome_rank and "
            "assurance_gaps tuple only."
        ),
        "descriptive_category": "Role coverage (core)",
        "evidence_state": "Picked set from assessment.",
        "product_severity": None,
        "open_product_question": "Under what conditions, if any, is an empty main role acceptable?",
    },
    {
        "code": "missing_worker",
        "canonical_order": 2,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked set has no 'worker' role.",
        "level": "assignment",
        "affected_roles": ("worker",),
        "outcome_effect": "feasible=false -> INFEASIBLE; reasons populated.",
        "admissibility_check_relation": (
            "If fits['worker'] is non-empty and worker is absent, check() reports 'worker: missing' "
            "(INVALID). If fits['worker'] is empty, a valid INFEASIBLE crew is possible."
        ),
        "guardrail_behavior": "Not a guardrail criterion; legacy objective outcome/gap component.",
        "descriptive_category": "Role coverage (core)",
        "evidence_state": "Picked set from assessment.",
        "product_severity": None,
        "open_product_question": "Under what conditions, if any, is an empty worker role acceptable?",
    },
    {
        "code": "same_model_critical_roles",
        "canonical_order": 3,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": (
            "Among picked main/worker/reviewer roles, at least two rows share the same model id "
            "string ({row.model}); provider difference does not separate them and equal family "
            "does not create the gap by itself."
        ),
        "level": "assignment",
        "affected_roles": ("main", "worker", "reviewer"),
        "outcome_effect": "reasons populated -> valid crew DEGRADED unless a higher-priority status applies.",
        "admissibility_check_relation": (
            "check() does not make repeated model id a direct validation problem; same-family "
            "reviewer rules apply separately."
        ),
        "guardrail_behavior": (
            "Not a guardrail criterion; third entry in legacy objective assurance_gaps tuple."
        ),
        "descriptive_category": "Model independence / correlation",
        "evidence_state": "Chosen picks' model id equality.",
        "product_severity": None,
        "open_product_question": "When is the same model serving multiple critical roles acceptable?",
    },
    {
        "code": "reviewer_not_independent",
        "canonical_order": 4,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": (
            "Reviewer is picked, its family is in the picked main/worker family set (avoid), and "
            "no listed row without a 'reviewer' refusal has a family outside avoid."
        ),
        "level": "assignment",
        "affected_roles": ("reviewer",),
        "outcome_effect": "reasons populated -> DEGRADED.",
        "admissibility_check_relation": (
            "check() family rule: when avoid is non-empty and no independent-family candidate "
            "exists, a same-family reviewer is not forbidden; a valid DEGRADED crew can exist."
        ),
        "guardrail_behavior": "Not a guardrail criterion; fourth legacy objective assurance_gaps entry.",
        "descriptive_category": "Reviewer independence (no independent candidate available)",
        "evidence_state": "Assessment plus listed-pool refusal/family structure.",
        "product_severity": None,
        "open_product_question": (
            "When no independent reviewer candidate exists, should a reviewer be assigned or omitted?"
        ),
    },
    {
        "code": "reviewer_family_conflict",
        "canonical_order": 5,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": (
            "Reviewer is picked, its family is in avoid, and at least one listed row without a "
            "'reviewer' refusal has a family outside avoid (an independent candidate exists)."
        ),
        "level": "assignment",
        "affected_roles": ("reviewer",),
        "outcome_effect": "reasons populated; however check() usually rejects such a trespassing reviewer, so it rarely persists on valid crews.",
        "admissibility_check_relation": (
            "check() reports 'reviewer: must be another model family than the leader/worker's ...' "
            "(INVALID) when an independent candidate exists, so this code cannot persist on valid assignments."
        ),
        "guardrail_behavior": "Not a guardrail criterion; fifth legacy objective assurance_gaps entry.",
        "descriptive_category": "Reviewer independence (violation while independent candidate exists)",
        "evidence_state": "Assessment plus listed pool and picked rows.",
        "product_severity": None,
        "open_product_question": "Is forbidding same-family review sufficient when an independent candidate exists?",
    },
    {
        "code": "missing_verified_benchmark_leader",
        "canonical_order": 6,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked main row has core_score is None (no capability facts or core coverage < 0.5).",
        "level": "assignment",
        "affected_roles": ("main",),
        "outcome_effect": "reasons populated -> valid crew DEGRADED.",
        "admissibility_check_relation": (
            "check() _capability_problems: if main has no verified score while scored main candidates "
            "exist, INVALID. If no scored main candidate exists, a valid DEGRADED crew is possible."
        ),
        "guardrail_behavior": "Not a guardrail criterion; sixth legacy objective assurance_gaps entry.",
        "descriptive_category": "Benchmark evidence availability (leader)",
        "evidence_state": "Pick capability/core_score state.",
        "product_severity": None,
        "open_product_question": "Is an unverified leader acceptable?",
    },
    {
        "code": "missing_verified_benchmark_worker",
        "canonical_order": 7,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked worker row has core_score is None.",
        "level": "assignment",
        "affected_roles": ("worker",),
        "outcome_effect": "reasons populated -> valid crew DEGRADED.",
        "admissibility_check_relation": (
            "check() does not directly reject an unscored worker; worker role-fit None skips worker "
            "cost/role-fit comparisons while other capability checks still apply."
        ),
        "guardrail_behavior": (
            "Not a guardrail criterion; seventh legacy objective assurance_gaps entry; "
            "unscored_required_roles counter also counts worker role-fit None."
        ),
        "descriptive_category": "Benchmark evidence availability (worker)",
        "evidence_state": "Pick capability/core_score state.",
        "product_severity": None,
        "open_product_question": "Is an unverified worker acceptable?",
    },
    {
        "code": "leader_worker_unverified",
        "canonical_order": 8,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "At least one picked main or worker row has core_score is None (co-occurs with codes 6/7).",
        "level": "assignment",
        "affected_roles": ("main", "worker"),
        "outcome_effect": "reasons populated -> valid crew DEGRADED.",
        "admissibility_check_relation": (
            "check() applies the main unverified-candidate rule from code 6; there is no separate "
            "worker unverified problem, and main scored + worker None can be valid."
        ),
        "guardrail_behavior": "Not a guardrail criterion; eighth legacy objective assurance_gaps entry.",
        "descriptive_category": "Benchmark evidence availability (core pair)",
        "evidence_state": "Picked core_score states.",
        "product_severity": None,
        "open_product_question": "What shared evidence should a leader/worker pair carry?",
    },
    {
        "code": "missing_verified_benchmark_reviewer",
        "canonical_order": 9,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked reviewer row has core_score is None.",
        "level": "assignment",
        "affected_roles": ("reviewer",),
        "outcome_effect": "reasons populated -> DEGRADED.",
        "admissibility_check_relation": (
            "check() _capability_problems: if a usable scored reviewer candidate exists, an "
            "unscored reviewer is INVALID; if no scored reviewer exists, valid DEGRADED is possible."
        ),
        "guardrail_behavior": "Not a guardrail criterion; ninth legacy objective assurance_gaps entry.",
        "descriptive_category": "Benchmark evidence availability (reviewer)",
        "evidence_state": "Pick capability/core_score state.",
        "product_severity": None,
        "open_product_question": "Is an unverified reviewer acceptable?",
    },
    {
        "code": "missing_reviewer",
        "canonical_order": 10,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked set has no 'reviewer' role.",
        "level": "assignment",
        "affected_roles": ("reviewer",),
        "outcome_effect": "reasons populated -> valid crew DEGRADED (main+worker FEASIBLE becomes DEGRADED).",
        "admissibility_check_relation": (
            "check(): omitting reviewer is allowed when fits['reviewer'] is empty or "
            "_reviewer_possible(...) is false; otherwise 'reviewer: missing' is a validation problem."
        ),
        "guardrail_behavior": (
            "Not a guardrail criterion; tenth legacy objective assurance_gaps entry; unpicked "
            "required-role counters also reflect omission."
        ),
        "descriptive_category": "Role coverage (reviewer)",
        "evidence_state": "Assessment plus check admissibility and listed pool.",
        "product_severity": None,
        "open_product_question": "Is a reviewer a hard requirement or may it be omitted?",
    },
    {
        "code": "missing_designer",
        "canonical_order": 11,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": "Picked set has no 'designer' role.",
        "level": "assignment",
        "affected_roles": ("designer",),
        "outcome_effect": "reasons populated -> valid crew DEGRADED.",
        "admissibility_check_relation": (
            "check(): if fits['designer'] is non-empty and designer is absent, 'designer: missing' "
            "is a problem; if all rows are designer-refused, omission is allowed. designer role uses "
            "no image model in the lab."
        ),
        "guardrail_behavior": (
            "Not a guardrail criterion; eleventh legacy objective assurance_gaps entry; unpicked "
            "required-role counters also reflect omission."
        ),
        "descriptive_category": "Role coverage (designer)",
        "evidence_state": "Assessment plus listed refusal pool.",
        "product_severity": None,
        "open_product_question": "Is a designer a hard requirement?",
    },
    {
        "code": "vision_missing",
        "canonical_order": 12,
        "source_functions": ("assess_outcome", "assess_legacy"),
        "source_condition": (
            "Inside the missing_designer block: designer is absent, listed is non-empty, and the "
            "set of designer refusal codes across listed rows is non-empty and a subset of "
            "{'needs_image', 'image_unknown'}."
        ),
        "level": "assignment",
        "affected_roles": ("designer",),
        "outcome_effect": "reasons populated; co-occurs with missing_designer -> DEGRADED when designer absent.",
        "admissibility_check_relation": (
            "Not a direct check() validation problem; refusal codes come from fact_against; "
            "designer omission follows the missing_designer check rule above."
        ),
        "guardrail_behavior": "Not a guardrail criterion; twelfth (last) legacy objective assurance_gaps entry.",
        "descriptive_category": "Vision capability evidence",
        "evidence_state": "Listed rows' refusal/inputs state.",
        "product_severity": None,
        "open_product_question": "Is missing vision capability a separate product risk?",
    },
)

NON_GAP_FIELDS: dict[str, dict[str, Any]] = {
    "unknown_cost": {
        "is_gap_code": False,
        "actual_fields": [
            "ObjectiveScore.unknown_cost_roles (int counter)",
            "cost_comparable = unknown_cost_roles == 0 and unpicked_required == 0",
            "tradeoff coverage unknown_cost_assignment_count / incomparable_cost_assignment_count",
        ],
        "description": (
            "There is no 'unknown_cost' or 'cost_unknown' gap code. An unknown cost band is "
            "'unknown', never 'free'; cost comparability is reported separately."
        ),
    },
    "cost_unknown": {
        "is_gap_code": False,
        "alias_documented": "unknown_cost",
        "actual_fields": ["ObjectiveScore.unknown_cost_roles", "cost_comparable", "cost_rank_sum"],
        "description": "Same non-gap cost-evidence concept as unknown_cost; no code exists in the optimizer.",
    },
    "unscored_role": {
        "is_gap_code": False,
        "actual_fields": [
            "ObjectiveScore.unscored_required_roles",
            "known_worker_fit_assignment_count",
            "unknown_worker_fit_assignment_count",
        ],
        "description": (
            "There is no gap code for an unscored role. Missing benchmark evidence has the "
            "specific codes missing_verified_benchmark_* / leader_worker_unverified; role-fit "
            "None is tri-state evidence, not a gap code."
        ),
    },
    "quota_unreadable": {
        "is_gap_code": False,
        "actual_fields": ["Listed.quota_unreadable", "provider quota readability state"],
        "description": (
            "Listed row flag: a subscription provider with no readable window (used_pct missing) "
            "sets quota_unreadable. It affects check() fallback obligation, worker cost rules and "
            "quota wording; it is not an outcome gap code."
        ),
    },
    "leader_fallback_unused": {
        "is_gap_code": False,
        "actual_fields": [
            "world.simulate_fallbacks(): fallback_targets, routes, unavailable_roles, handover"
        ],
        "description": (
            "No gap code exists for fallback semantics; fallback simulation is reported separately "
            "and evaluation uses primary picks for outcome/gaps/role-fit/cost."
        ),
    },
    "orphan_designer": {
        "is_gap_code": False,
        "actual_fields": ["missing_designer", "vision_missing"],
        "description": "There is no orphan_designer code; only missing_designer and vision_missing exist.",
    },
    "researcher_unavailable_no_web": {
        "is_gap_code": False,
        "actual_fields": ["assess_outcome().informational_reasons"],
        "description": (
            "When web=false and a row has refused['researcher']=='no_web', this appears only in "
            "informational_reasons, never in degraded_reasons/gap codes."
        ),
    },
    "validation_problems": {
        "is_gap_code": False,
        "actual_fields": [
            "crew_proposal.check() free-text problems",
            "OutcomeAssessment.validation_problems",
        ],
        "description": (
            "check() validation problems are free-text strings and do not automatically enter the "
            "gap code list; outcome INVALID is separate from gap codes."
        ),
    },
}

_REQUIRED_FIELDS = (
    "code",
    "canonical_order",
    "source_functions",
    "source_condition",
    "level",
    "affected_roles",
    "outcome_effect",
    "admissibility_check_relation",
    "guardrail_behavior",
    "descriptive_category",
    "evidence_state",
    "product_severity",
    "open_product_question",
)


class GapRegistryError(ValueError):
    """Invalid gap registry or unregistered emitted gap code."""


def gap_registry() -> tuple[dict[str, Any], ...]:
    """Return a copy-safe tuple of the 12 code-verified gap records in canonical order."""
    return tuple(dict(record) for record in GAP_REGISTRY)


def validate_gap_registry() -> bool:
    if len(GAP_REGISTRY) != 12:
        raise GapRegistryError(f"expected 12 gap records, got {len(GAP_REGISTRY)}")
    codes = tuple(record.get("code") for record in GAP_REGISTRY)
    if codes != ASSURANCE_GAP_ORDER:
        raise GapRegistryError(
            "gap registry codes/order must equal crew_optimizer.ASSURANCE_GAP_ORDER"
        )
    if len(set(codes)) != 12:
        raise GapRegistryError("gap registry codes must be unique")
    for index, record in enumerate(GAP_REGISTRY, start=1):
        if record.get("canonical_order") != index:
            raise GapRegistryError(f"gap {record.get('code')}: canonical_order mismatch")
        for field in _REQUIRED_FIELDS:
            if field not in record:
                raise GapRegistryError(f"gap {record.get('code')}: missing field {field}")
        if record.get("product_severity") is not None:
            raise GapRegistryError(f"gap {record.get('code')}: product_severity must be null")
        if record.get("level") != "assignment":
            raise GapRegistryError(
                f"gap {record.get('code')}: all registry gaps are assignment-level"
            )
        if not str(record.get("descriptive_category", "")).strip():
            raise GapRegistryError(f"gap {record.get('code')}: descriptive category required")
        if any(record.get("code") == name for name in NON_GAP_FIELDS):
            raise GapRegistryError(f"non-gap field {record.get('code')} leaked into gap registry")
    for name, record in NON_GAP_FIELDS.items():
        if record.get("is_gap_code") is not False:
            raise GapRegistryError(f"non-gap field {name} must declare is_gap_code=false")
        if name in codes:
            raise GapRegistryError(f"non-gap field {name} must not be a canonical gap code")
    return True


def validate_no_unregistered_gap(codes: Sequence[str]) -> bool:
    registered = set(ASSURANCE_GAP_ORDER)
    unknown = sorted(set(codes) - registered)
    if unknown:
        raise GapRegistryError(f"unregistered emitted gap code(s): {', '.join(unknown)}")
    return True


def emitted_gap_codes(
    listed: Sequence[Listed],
    picks: Mapping[str, Pick],
    problems: Sequence[str],
) -> tuple[str, ...]:
    """Canonical gap codes via the existing assessment/check semantics (no new gap semantics)."""
    assessment = crew_optimizer.assess_legacy(listed, picks, problems)
    reasons = set(assessment.degraded_reasons)
    codes = tuple(code for code in ASSURANCE_GAP_ORDER if code in reasons)
    outcome = scenario_evaluate.assess_outcome(listed, picks, problems)
    outcome_reasons = set(outcome["degraded_reasons"])
    outcome_codes = tuple(code for code in ASSURANCE_GAP_ORDER if code in outcome_reasons)
    if codes != outcome_codes:
        raise GapRegistryError(
            f"assess_legacy and assess_outcome disagree: {codes} vs {outcome_codes}"
        )
    validate_no_unregistered_gap(assessment.degraded_reasons)
    validate_no_unregistered_gap(outcome["degraded_reasons"])
    return codes


validate_gap_registry()


__all__ = [
    "GAP_REGISTRY",
    "NON_GAP_FIELDS",
    "GapRegistryError",
    "emitted_gap_codes",
    "gap_registry",
    "validate_gap_registry",
    "validate_no_unregistered_gap",
]
