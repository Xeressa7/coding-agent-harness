"""User-selectable crew draft: evaluation, diff, check adapter and apply preview.

Pure module (no clock, network or LLM). The verifier is the unchanged production
`crew_proposal.check`; this module only prepares its input, keeps missing evidence visible and
turns the checked draft into an exact preview. It never picks a winner.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

from openhood.core import crew_proposal
from openhood.core.advise_evidence import (
    ROLE_ORDER,
    AdviceSnapshot,
    CheckReport,
    CostEvidence,
    CurrentCrew,
    DependencyFact,
    ModelEvidence,
    QuotaEvidence,
    canonical_models,
    check_roles,
    dependency_facts,
    effective_availability,
    json_ready,
    split_check_problems,
)

REQUIRED_LAYERS = ("model_roles", "subagents")

# What the verifier says about how good a reviewer is, not about whether it can run. The person
# picking the crew has the last word on these; a model's own proposal stays under the full check.
_REVIEWER_JUDGEMENTS = (
    "must be another model family than ",
    "reviewer is much weaker than worker ",
    "has no verified benchmark score ",
)
_REVIEWER_HINT = "reviewer: for your chosen leader and worker no candidate "


def split_reviewer_warnings(problems: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(what blocks an apply, what is only a warning). The verifier's closing hint follows the
    judgements it sums up; next to a real blocker alone it stays one."""
    judged = {
        p
        for p in problems
        if p.startswith(("reviewer: ", "reviewer fallback: "))
        and p.partition(": ")[2].startswith(_REVIEWER_JUDGEMENTS)
    }
    if judged:
        judged |= {p for p in problems if p.startswith(_REVIEWER_HINT)}
    return tuple(p for p in problems if p not in judged), tuple(p for p in problems if p in judged)


@dataclass(frozen=True)
class TargetSpec:
    provider: str
    model: str
    effort: str | None = None

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}" + (f"#{self.effort}" if self.effort else "")

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


def parse_target_label(label: str) -> TargetSpec | None:
    """`provider/model[#effort]` -> TargetSpec; None for a malformed label."""
    text = label.strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    body, _, effort = text.partition("#")
    if "#" in effort:
        return None
    provider, sep, model = body.partition("/")
    if not sep or not provider.strip() or not model.strip():
        return None
    return TargetSpec(provider.strip(), model.strip(), effort.strip() or None)


@dataclass(frozen=True)
class AdviceDraft:
    """A complete draft the user has chosen, or an empty draft before any choice."""

    roles: Mapping[str, str] = field(default_factory=dict[str, str])
    fallbacks: Mapping[str, str] = field(default_factory=dict[str, str])
    source: str = "user"  # user | current | llm | empty

    @classmethod
    def empty(cls) -> AdviceDraft:
        return cls({}, {}, "empty")

    @classmethod
    def from_current(cls, current: CurrentCrew) -> AdviceDraft:
        if not current.crew_exists():
            return cls.empty()
        roles: dict[str, str] = {r: current.roles[r] for r in ROLE_ORDER if r in current.roles}
        fallbacks: dict[str, str] = {
            r: current.fallbacks[r] for r in ROLE_ORDER if r in current.fallbacks
        }
        return cls(roles, fallbacks, "current")

    def set_role(self, role: str, label: str) -> AdviceDraft:
        if role not in ROLE_ORDER:
            raise ValueError(role)
        if parse_target_label(label) is None:
            raise ValueError(label)
        roles = {**self.roles, role: label}
        fallbacks = dict(self.fallbacks)
        spare = fallbacks.get(role)
        target = parse_target_label(label)
        spare_spec = parse_target_label(spare) if spare else None
        if spare_spec is not None and target is not None and spare_spec.provider == target.provider:
            fallbacks.pop(role, None)
        return replace(self, roles=dict(sorted(roles.items())), fallbacks=fallbacks, source="user")

    def clear_role(self, role: str) -> AdviceDraft:
        roles = {k: v for k, v in self.roles.items() if k != role}
        fallbacks = {k: v for k, v in self.fallbacks.items() if k != role}
        return replace(self, roles=roles, fallbacks=fallbacks, source="user")

    def set_fallback(self, role: str, label: str) -> AdviceDraft:
        if role not in ROLE_ORDER or parse_target_label(label) is None:
            raise ValueError(role)
        fallbacks = {**self.fallbacks, role: label}
        return replace(self, fallbacks=dict(sorted(fallbacks.items())), source="user")

    def clear_fallback(self, role: str) -> AdviceDraft:
        fallbacks = {k: v for k, v in self.fallbacks.items() if k != role}
        return replace(self, fallbacks=fallbacks, source="user")

    def as_dict(self) -> dict[str, Any]:
        return json_ready(
            {
                "roles": self.roles,
                "fallbacks": self.fallbacks,
                "source": self.source,
            }
        )

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "roles": dict(sorted(self.roles.items())),
                "fallbacks": dict(sorted(self.fallbacks.items())),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RoleChange:
    role: str
    before: str | None
    after: str | None
    kind: Literal["added", "removed", "changed", "unchanged"]

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class TradeOff:
    role: str
    kind: Literal["role_fit", "cost", "quota", "effort", "availability", "family"]
    direction: Literal["higher", "lower", "same", "different", "unknown"]
    unit: str
    delta: float | None = None
    before: Any = None
    after: Any = None
    comparable: bool = False
    scope: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class AdviceDiff:
    changes: tuple[RoleChange, ...]
    fallback_changes: tuple[RoleChange, ...]
    tradeoffs: tuple[TradeOff, ...]
    dependencies: tuple[DependencyFact, ...] = ()

    @property
    def changed(self) -> tuple[RoleChange, ...]:
        return tuple(c for c in self.changes if c.kind != "unchanged")

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class ApplyPreview:
    """Exactly what an apply would write; a preview is not a write."""

    fingerprint: str
    roles: Mapping[str, str]  # side roles to write (main is kept separately)
    main: str | None  # main written only when include_main / `apply main`
    draft_main: str | None  # main present in the draft, even when not written
    fallbacks: Mapping[str, str]
    layers_to_open: tuple[str, ...]
    role_changes: tuple[RoleChange, ...]
    fallback_changes: tuple[RoleChange, ...]
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]  # said to the user, never a reason to refuse
    can_apply: bool

    @property
    def selected_roles(self) -> Mapping[str, str]:
        return {**self.roles, **({"main": self.main} if self.main else {})}

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class EvaluatedRole:
    role: str
    target: TargetSpec
    role_fit: float | None
    evidence_status: str
    effort_scope: str
    effort_measured: bool
    core_score: float | None
    role_coverage: float | None
    benchmarks: Mapping[str, float | None]
    cost: CostEvidence
    quota: QuotaEvidence
    inputs: tuple[str, ...] | None
    context: int | None
    training: bool | None
    availability: str
    availability_code: str
    role_facts: tuple[str, ...]
    dependencies: tuple[DependencyFact, ...]
    family: str
    efforts: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class DraftEvaluation:
    current: CurrentCrew
    draft: AdviceDraft
    fingerprint: str
    check: CheckReport
    roles: Mapping[str, EvaluatedRole]
    missing_roles: tuple[str, ...]
    diff: AdviceDiff
    dependencies: tuple[DependencyFact, ...]
    preview: ApplyPreview

    @property
    def verified(self) -> bool:
        return bool(self.draft.roles) and self.check.ok

    @property
    def tradeoffs(self) -> tuple[TradeOff, ...]:
        return self.diff.tradeoffs

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


def snapshot_fingerprint(snapshot: AdviceSnapshot) -> str:
    payload = json.dumps(
        {
            **snapshot.as_dict(),
            "models": [model.as_dict() for model in canonical_models(snapshot.models)],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def advice_fingerprint(snapshot: AdviceSnapshot, draft: AdviceDraft) -> str:
    payload = json.dumps(
        {
            "snapshot": snapshot_fingerprint(snapshot),
            "draft": {
                "roles": dict(sorted(draft.roles.items())),
                "fallbacks": dict(sorted(draft.fallbacks.items())),
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normal_roles(roles: Mapping[str, str] | None) -> dict[str, str]:
    return {r: v for r, v in sorted((roles or {}).items()) if r in ROLE_ORDER}


def _current_of(value: Any) -> CurrentCrew:
    if isinstance(value, CurrentCrew):
        return value
    if isinstance(value, AdviceDraft):
        return CurrentCrew(dict(value.roles), dict(value.fallbacks), {})
    if isinstance(value, Mapping):
        return CurrentCrew(_normal_roles(cast(Mapping[str, str], value)))
    current = getattr(value, "current", None)
    if isinstance(current, CurrentCrew):
        return current
    raise TypeError("current must be CurrentCrew, AdviceDraft or AdviceReport")


def _find_model(snapshot: AdviceSnapshot | None, label: str) -> ModelEvidence | None:
    if snapshot is None:
        return None
    spec = parse_target_label(label)
    if spec is None:
        return None
    return snapshot.model(spec.provider, spec.model)


def _changes(before: Mapping[str, str], after: Mapping[str, str]) -> tuple[RoleChange, ...]:
    out: list[RoleChange] = []
    for role in ROLE_ORDER:
        old, new = before.get(role), after.get(role)
        if old is None and new is None:
            continue
        kind: Literal["added", "removed", "changed", "unchanged"]
        if old is None:
            kind = "added"
        elif new is None:
            kind = "removed"
        elif old != new:
            kind = "changed"
        else:
            kind = "unchanged"
        out.append(RoleChange(role, old, new, kind))
    return tuple(out)


def _fallback_changes(
    before: Mapping[str, str], after: Mapping[str, str]
) -> tuple[RoleChange, ...]:
    out: list[RoleChange] = []
    for role in ROLE_ORDER:
        old, new = before.get(role), after.get(role)
        if old is None and new is None:
            continue
        kind: Literal["added", "removed", "changed", "unchanged"]
        if old is None:
            kind = "added"
        elif new is None:
            kind = "removed"
        elif old != new:
            kind = "changed"
        else:
            kind = "unchanged"
        out.append(RoleChange(role, old, new, kind))
    return tuple(out)


def _effort(label: str | None) -> str | None:
    if label is None:
        return None
    spec = parse_target_label(label)
    return spec.effort if spec is not None else None


def _score(
    snapshot: AdviceSnapshot | None, role: str, label: str | None
) -> tuple[float | None, str]:
    if label is None or snapshot is None:
        return None, "missing"
    model = _find_model(snapshot, label)
    spec = parse_target_label(label)
    if model is None or spec is None:
        return None, "missing"
    score, scope, _ = model.score_for(role, spec.effort)
    return score, scope


def _tradeoffs(
    snapshot: AdviceSnapshot | None,
    changes: Sequence[RoleChange],
) -> tuple[TradeOff, ...]:
    out: list[TradeOff] = []
    for change in changes:
        if change.kind == "unchanged":
            continue
        before_model = _find_model(snapshot, change.before) if change.before else None
        after_model = _find_model(snapshot, change.after) if change.after else None
        old_effort, new_effort = _effort(change.before), _effort(change.after)
        if old_effort != new_effort:
            out.append(
                TradeOff(
                    change.role,
                    "effort",
                    "different",
                    "effort",
                    before=old_effort,
                    after=new_effort,
                    comparable=True,
                    scope="effort",
                    note="effort choices are explicit, capability evidence scope is separate",
                )
            )
        old_score, old_scope = _score(snapshot, change.role, change.before)
        new_score, new_scope = _score(snapshot, change.role, change.after)
        same_scope = old_scope == new_scope and old_scope in ("model-level", "effort")
        if old_score is not None and new_score is not None and same_scope:
            delta = new_score - old_score
            direction: Literal["higher", "lower", "same"] = (
                "higher" if delta > 0 else "lower" if delta < 0 else "same"
            )
            out.append(
                TradeOff(
                    change.role,
                    "role_fit",
                    direction,
                    "points_0_100",
                    delta=round(delta, 4),
                    before=old_score,
                    after=new_score,
                    comparable=True,
                    scope=old_scope,
                    note="measured role-fit difference; not a task-success guarantee",
                )
            )
        elif old_score is None or new_score is None:
            out.append(
                TradeOff(
                    change.role,
                    "role_fit",
                    "unknown",
                    "points_0_100",
                    comparable=False,
                    scope="missing",
                    note="role-fit evidence is missing for one side",
                )
            )
        else:
            out.append(
                TradeOff(
                    change.role,
                    "role_fit",
                    "different",
                    "points_0_100",
                    before=old_score,
                    after=new_score,
                    comparable=False,
                    scope=f"{old_scope}->{new_scope}",
                    note="evidence scopes differ; no direct comparison",
                )
            )

        old_cost = before_model.cost if before_model is not None else CostEvidence()
        new_cost = after_model.cost if after_model is not None else CostEvidence()
        old_usd = old_cost.reference_task_usd if old_cost.status == "known" else None
        new_usd = new_cost.reference_task_usd if new_cost.status == "known" else None
        if old_usd is not None and new_usd is not None:
            delta_usd = new_usd - old_usd
            direction = "higher" if delta_usd > 0 else "lower" if delta_usd < 0 else "same"
            out.append(
                TradeOff(
                    change.role,
                    "cost",
                    direction,
                    "usd_per_reference_task",
                    delta=round(delta_usd, 6),
                    before=old_usd,
                    after=new_usd,
                    comparable=True,
                    scope="reference_task",
                    note="list/reference task price; actual task cost is not guaranteed",
                )
            )
        else:
            out.append(
                TradeOff(
                    change.role,
                    "cost",
                    "unknown",
                    "usd_per_reference_task",
                    before=old_cost.reference_task_usd,
                    after=new_cost.reference_task_usd,
                    comparable=False,
                    scope="missing",
                    note="cost unknown is not free",
                )
            )
        old_q = before_model.quota if before_model is not None else QuotaEvidence()
        new_q = after_model.quota if after_model is not None else QuotaEvidence()
        old_pct = next((w.percent for w in old_q.windows if w.percent is not None), None)
        new_pct = next((w.percent for w in new_q.windows if w.percent is not None), None)
        if (
            old_q.status == "readable"
            and new_q.status == "readable"
            and old_pct is not None
            and new_pct is not None
        ):
            direction = "higher" if new_pct > old_pct else "lower" if new_pct < old_pct else "same"
            out.append(
                TradeOff(
                    change.role,
                    "quota",
                    direction,
                    "percent_used",
                    delta=round(new_pct - old_pct, 2),
                    before=old_pct,
                    after=new_pct,
                    comparable=True,
                    scope="first_readable_window",
                    note="read window usage; not a guarantee of remaining capacity",
                )
            )
        else:
            out.append(
                TradeOff(
                    change.role,
                    "quota",
                    "unknown",
                    "percent_used",
                    comparable=False,
                    scope="missing",
                    note="quota unreadable is neither unlimited nor exhausted",
                )
            )
        if before_model is not None and after_model is not None:
            if before_model.display_family != after_model.display_family:
                out.append(
                    TradeOff(
                        change.role,
                        "family",
                        "different",
                        "family",
                        before=before_model.display_family,
                        after=after_model.display_family,
                        comparable=True,
                        scope="model-family",
                    )
                )
        elif change.kind in ("added", "removed"):
            out.append(
                TradeOff(
                    change.role,
                    "availability",
                    "different",
                    "draft_membership",
                    before=bool(change.before),
                    after=bool(change.after),
                    comparable=True,
                )
            )
    return tuple(out)


def _fallback_dependencies(
    snapshot: AdviceSnapshot,
    roles: Mapping[str, str],
    fallbacks: Mapping[str, str],
) -> tuple[DependencyFact, ...]:
    facts: list[DependencyFact] = []
    for role, label in roles.items():
        spec = parse_target_label(label)
        if spec is None:
            continue
        model = snapshot.model(spec.provider, spec.model)
        spare = fallbacks.get(role)
        if spare:
            spare_spec = parse_target_label(spare)
            if spare_spec is None:
                facts.append(DependencyFact("fallback_invalid", role, (), "warning", spare))
            elif spare_spec.provider == spec.provider:
                facts.append(
                    DependencyFact(
                        "fallback_same_provider",
                        role,
                        ("fallback",),
                        "warning",
                        spare_spec.provider,
                    )
                )
            elif (
                snapshot.model(spare_spec.provider, spare_spec.model) is None
                and effective_availability(snapshot, spare_spec.provider, spare_spec.model)[0]
                == "unknown"
            ):
                facts.append(
                    DependencyFact("fallback_unknown", role, ("fallback",), "warning", spare)
                )
            else:
                facts.append(DependencyFact("fallback_from_other_provider", role, ("fallback",)))
            continue
        other_provider_fit = any(
            m.provider != spec.provider and not m.refusal_for(role, web_tools=snapshot.web_tools)
            for m in snapshot.models
        )
        unreadable = model is not None and (
            model.quota.status == "unreadable" or model.quota_unreadable
        )
        if role == "main" and other_provider_fit:
            facts.append(
                DependencyFact(
                    "main_fallback_missing", role, tuple(sorted({spec.provider})), "warning"
                )
            )
        elif unreadable and other_provider_fit:
            facts.append(
                DependencyFact("fallback_required", role, (), "warning", "quota_unreadable")
            )
    return tuple(facts)


def _dependencies(
    snapshot: AdviceSnapshot, roles: Mapping[str, str], fallbacks: Mapping[str, str]
) -> tuple[DependencyFact, ...]:
    return (*dependency_facts(snapshot, roles), *_fallback_dependencies(snapshot, roles, fallbacks))


def compare(
    current: Any,
    draft: AdviceDraft | CurrentCrew | Mapping[str, str],
    snapshot: AdviceSnapshot | None = None,
) -> AdviceDiff:
    """Structural and measured differences; no weighted score and no winner."""
    cur = _current_of(current)
    if snapshot is None:
        maybe = getattr(current, "snapshot", None)
        if isinstance(maybe, AdviceSnapshot):
            snapshot = maybe
    if isinstance(draft, (AdviceDraft, CurrentCrew)):
        draft_roles, draft_fallbacks = _normal_roles(draft.roles), _normal_roles(draft.fallbacks)
    else:
        draft_roles, draft_fallbacks = _normal_roles(draft), {}
    changes = _changes(cur.roles, draft_roles)
    fb_changes = _fallback_changes(cur.fallbacks, draft_fallbacks)
    deps = _dependencies(snapshot, draft_roles, draft_fallbacks) if snapshot is not None else ()
    return AdviceDiff(changes, fb_changes, _tradeoffs(snapshot, changes), deps)


def _preview(
    snapshot: AdviceSnapshot,
    draft: AdviceDraft,
    check: CheckReport,
    diff: AdviceDiff,
    fingerprint: str,
    *,
    include_main: bool,
    selected: bool,
) -> ApplyPreview:
    all_roles = _normal_roles(draft.roles)
    side = {r: v for r, v in all_roles.items() if r != "main"}
    draft_main = all_roles.get("main")
    main = draft_main if include_main else None
    fallbacks = {r: v for r, v in _normal_roles(draft.fallbacks).items() if r in all_roles}
    blocking, warnings = split_reviewer_warnings(check.problems)
    blockers = list(blocking)
    if not selected:
        blockers.append("draft_not_selected")
    if not draft.roles:
        blockers.append("empty_draft")
    elif not include_main and draft_main is not None and not side:
        blockers.append("main_not_in_plain_apply")
    layers = tuple(
        layer for layer in REQUIRED_LAYERS if not snapshot.current.layers.get(layer, False)
    )
    return ApplyPreview(
        fingerprint=fingerprint,
        roles=side,
        main=main,
        draft_main=draft_main,
        fallbacks=fallbacks,
        layers_to_open=layers,
        role_changes=tuple(c for c in diff.changes if c.kind != "unchanged"),
        fallback_changes=tuple(c for c in diff.fallback_changes if c.kind != "unchanged"),
        blockers=tuple(blockers),
        warnings=warnings,
        can_apply=not blockers,
    )


def preview_apply(evaluation: DraftEvaluation) -> ApplyPreview:
    """The exact preview of an evaluation; an apply must match this preview."""
    return evaluation.preview


def evaluate(
    snapshot: AdviceSnapshot,
    draft: AdviceDraft,
    *,
    include_main: bool = False,
    selected: bool = True,
) -> DraftEvaluation:
    """Evaluate one complete draft with the shared evidence and verifier."""
    current = snapshot.current
    roles = _normal_roles(draft.roles)
    requested_fallbacks = _normal_roles(draft.fallbacks)
    fallbacks = {role: label for role, label in requested_fallbacks.items() if role in roles}
    normalized = replace(draft, roles=roles, fallbacks=fallbacks)
    extra: list[str] = []
    for role, label in roles.items():
        if parse_target_label(label) is None:
            extra.append(f"{role}: is not a provider/model id")
    for role, label in fallbacks.items():
        if parse_target_label(label) is None:
            extra.append(f"{role} fallback: is not a provider/model id")
    check = check_roles(snapshot, roles, fallbacks)
    if extra:
        check = split_check_problems((*check.problems, *extra), has_draft=True)
    diff = compare(current, normalized, snapshot)
    deps = _dependencies(snapshot, roles, fallbacks)
    fingerprint = advice_fingerprint(snapshot, normalized)
    evaluated: dict[str, EvaluatedRole] = {}
    for role, label in roles.items():
        spec = parse_target_label(label)
        if spec is None:
            continue
        model = snapshot.model(spec.provider, spec.model)
        if model is None:
            score, scope, effort_measured = None, "missing", False
            core = None
            coverage = None
            benchmarks: Mapping[str, float | None] = {}
            availability, availability_code = effective_availability(
                snapshot, spec.provider, spec.model
            )
            neutral = ModelEvidence(spec.provider, spec.model)
            refusal = neutral.refusal_for(
                role, web_tools=snapshot.web_tools, availability=availability
            )
            cost, quota, inputs, context, training = (
                CostEvidence(),
                QuotaEvidence(),
                None,
                None,
                None,
            )
            family, efforts = crew_proposal.family(spec.model), ()
            dependencies = diff.dependencies
        else:
            score, scope, effort_measured = model.score_for(role, spec.effort)
            core, _, _ = model.core_for(spec.effort)
            coverage = model.role_coverage.get(role)
            benchmarks = model.benchmarks
            availability, availability_code = effective_availability(
                snapshot, spec.provider, spec.model
            )
            refusal = model.refusal_for(
                role, web_tools=snapshot.web_tools, availability=availability
            )
            cost, quota, inputs, context, training = (
                model.cost,
                model.quota,
                model.inputs,
                model.context,
                model.training,
            )
            family = model.display_family
            efforts = tuple(model.efforts)
            dependencies = tuple(
                d for d in diff.dependencies if d.role == role or role in d.related
            )
        evaluated[role] = EvaluatedRole(
            role=role,
            target=spec,
            role_fit=score,
            evidence_status="measured" if score is not None else "missing",
            effort_scope=scope,
            effort_measured=effort_measured,
            core_score=core,
            role_coverage=coverage,
            benchmarks=benchmarks,
            cost=cost,
            quota=quota,
            inputs=inputs,
            context=context,
            training=training,
            availability=availability,
            availability_code=availability_code,
            role_facts=(refusal,) if refusal else (),
            dependencies=dependencies,
            family=family,
            efforts=efforts,
        )
    missing_roles = tuple(role for role in ROLE_ORDER if role not in roles)
    preview = _preview(
        snapshot,
        normalized,
        check,
        diff,
        fingerprint,
        include_main=include_main,
        selected=selected,
    )
    return DraftEvaluation(
        current=current,
        draft=normalized,
        fingerprint=fingerprint,
        check=check,
        roles=evaluated,
        missing_roles=missing_roles,
        diff=diff,
        dependencies=deps,
        preview=preview,
    )
