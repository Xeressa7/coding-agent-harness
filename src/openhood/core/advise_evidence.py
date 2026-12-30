"""Deterministic evidence for model advice: snapshot -> role facts and alternatives.

Pure module: no network, no clock, no LLM, no lab optimizer. Every missing measurement stays
missing; it is never turned into a zero score, a free price or an unlimited quota.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Any, Literal, cast

from openhood.core import crew_proposal
from openhood.core.roles import CREW_ROLES

ROLE_ORDER = ("main", *CREW_ROLES)
EvidenceStatus = Literal["measured", "missing", "unverified"]
EffortScope = Literal["model-level", "effort", "missing"]
QuotaStatus = Literal["readable", "unreadable", "unknown"]
CostStatus = Literal["known", "unknown"]
Availability = Literal["available", "unavailable", "unknown"]
CHECK_STATUS = ("no_crew", "check_passed", "incomplete", "unverified", "policy_problems")
CheckStatus = Literal["no_crew", "check_passed", "incomplete", "unverified", "policy_problems"]


def json_ready(value: Any) -> Any:
    """JSON-ready copy of nested dataclasses, mappings and tuples."""
    if is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: json_ready(getattr(value, f.name))
            for f in fields(value)
            if f.metadata.get("json", True)
        }
    if hasattr(value, "as_dict"):
        return json_ready(cast(Any, value).as_dict())
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, Any], value)
        return {
            str(k): json_ready(v) for k, v in sorted(mapping.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(value, (list, tuple)):
        return [json_ready(v) for v in cast(Sequence[Any], value)]
    return value


@dataclass(frozen=True)
class SnapshotMetadata:
    """Where the snapshot's facts came from, so the panel can name their age and source."""

    capability_source: str = "unknown"
    capability_version: str = ""
    capability_date: str = ""
    price_source: str = ""
    price_date: str = ""
    plan_source: str = ""
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class LimitWindowEvidence:
    label: str
    percent: float | None = None
    resets_at: str | None = None
    readable: bool = True

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class QuotaEvidence:
    """Quota facts of one model. Unknown is never 'unlimited' or 'exhausted'."""

    status: QuotaStatus = "unknown"
    windows: tuple[LimitWindowEvidence, ...] = ()
    tasks_left: Mapping[str, int] = field(default_factory=dict[str, int])
    unlimited: bool | None = None  # None: unknown; True only when explicitly reported
    month_share_pct: float | None = None
    plan_band: str = ""

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class CostEvidence:
    """Price facts of one model; unknown is never free."""

    status: CostStatus = "unknown"
    reference_task_usd: float | None = None
    band: str = "unknown"  # free | cheap | mid | expensive | unknown
    list_usd: float | None = None
    plan: str = ""

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class ModelEvidence:
    """One connected model and everything the snapshot knows about it.

    `role_scores` and `core_score` are model-level capability facts (0-100). Effort-specific
    facts, when a source really has them, live in `effort_role_scores` / `effort_core_scores`;
    they are never filled in from another effort.
    """

    provider: str
    model: str
    name: str = ""
    family: str = ""
    efforts: tuple[str, ...] = ()
    inputs: tuple[str, ...] | None = None
    context: int | None = None
    training: bool | None = None
    limited_regions: bool = False
    release_date: str = ""
    availability: Availability = "available"
    availability_code: str = ""
    local: bool = False
    plan: str = ""
    plan_included: bool | None = None
    role_scores: Mapping[str, float | None] = field(default_factory=dict[str, float | None])
    core_score: float | None = None
    role_coverage: Mapping[str, float | None] = field(default_factory=dict[str, float | None])
    benchmarks: Mapping[str, float | None] = field(default_factory=dict[str, float | None])
    effort_role_scores: Mapping[str, Mapping[str, float | None]] = field(
        default_factory=dict[str, Mapping[str, float | None]]
    )
    effort_core_scores: Mapping[str, float | None] = field(default_factory=dict[str, float | None])
    role_refusals: Mapping[str, str] = field(default_factory=dict[str, str])
    quota_unreadable: bool = False
    cost: CostEvidence = field(default_factory=CostEvidence)
    quota: QuotaEvidence = field(default_factory=QuotaEvidence)

    @property
    def id(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def display_family(self) -> str:
        return self.family or crew_proposal.family(self.model)

    def refusal_for(
        self, role: str, *, web_tools: bool = True, availability: Availability | None = None
    ) -> str:
        """The role fact against this model, as `crew_proposal.fact_against` names it."""
        state = self.availability if availability is None else availability
        if state == "unavailable":
            return "unavailable"
        if state != "available":
            return "availability_unknown"
        if role in self.role_refusals:
            return self.role_refusals[role]
        if self.training:
            return "training"
        if self.plan_included is False:
            return "not_included"
        left = [n for n in self.quota.tasks_left.values()]
        if left and min(left) < crew_proposal.MIN_TASKS_LEFT:
            return "exhausted"
        if role == "designer":
            if self.inputs is None:
                return "image_unknown"
            if "image" not in self.inputs:
                return "needs_image"
        if role == "researcher" and not web_tools:
            return "no_web"
        return ""

    def score_for(self, role: str, effort: str | None) -> tuple[float | None, EffortScope, bool]:
        """(score, scope, effort_measured) for one role and selected effort.

        Model-level scores are shown with scope `model-level`. If a real effort-specific table
        exists, a missing effort stays missing instead of falling back to the model score.
        """
        if self.effort_role_scores:
            levels = self.effort_role_scores.get(effort or "", {})
            score = levels.get(role)
            if score is not None:
                return float(score), "effort", True
            return None, "missing", False
        score = self.role_scores.get(role)
        if score is None:
            return None, "missing", False
        return float(score), "model-level", False

    def core_for(self, effort: str | None) -> tuple[float | None, EffortScope, bool]:
        if self.effort_core_scores:
            score = self.effort_core_scores.get(effort or "")
            if score is not None:
                return float(score), "effort", True
            return None, "missing", False
        if self.core_score is None:
            return None, "missing", False
        return float(self.core_score), "model-level", False

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


def _desc(value: float | None) -> tuple[int, float]:
    return (0, -value) if value is not None else (1, 0.0)


def _model_sort_key(model: ModelEvidence) -> tuple[Any, ...]:
    """Neutral metadata-only key so input order never decides model order or tie-breaks.

    Provider/model is the final stable display tie-break only when every metadata field matches.
    """
    availability = {"available": 0, "unknown": 1, "unavailable": 2}.get(model.availability, 1)
    cost_known = 0 if model.cost.status == "known" else 1
    cost_usd = (
        model.cost.reference_task_usd
        if model.cost.status == "known" and model.cost.reference_task_usd is not None
        else float("inf")
    )
    band = {"free": 0, "cheap": 1, "mid": 2, "expensive": 3}.get(model.cost.band, 4)
    quota_status = {"readable": 0, "unknown": 1, "unreadable": 2}.get(model.quota.status, 1)
    windows = tuple(
        (w.label, _desc(w.percent), w.resets_at or "", 0 if w.readable else 1)
        for w in model.quota.windows
    )
    tasks = tuple(sorted((str(k), int(v)) for k, v in model.quota.tasks_left.items()))
    unlimited = (1, 0) if model.quota.unlimited is None else (0, 0 if model.quota.unlimited else 1)
    inputs = (0, tuple(model.inputs)) if model.inputs is not None else (1, ())
    release = (0, model.release_date) if model.release_date else (1, "")
    plan_included = 0 if model.plan_included is True else 1 if model.plan_included is None else 2
    benchmarks = tuple(sorted((str(k), _desc(v)) for k, v in model.benchmarks.items()))
    effort_core = tuple((str(k), _desc(v)) for k, v in sorted(model.effort_core_scores.items()))
    effort_roles = tuple(
        sorted(
            (
                str(level),
                tuple(sorted((str(role), _desc(score)) for role, score in scores.items())),
            )
            for level, scores in model.effort_role_scores.items()
        )
    )
    return (
        tuple(_desc(model.role_scores.get(role)) for role in ROLE_ORDER),
        availability,
        cost_known,
        cost_usd,
        band,
        model.cost.list_usd if model.cost.list_usd is not None else float("inf"),
        model.cost.plan,
        quota_status,
        windows,
        tasks,
        unlimited,
        _desc(model.quota.month_share_pct),
        model.quota.plan_band,
        _desc(None if model.context is None else float(model.context)),
        release,
        _desc(model.core_score),
        tuple(_desc(model.role_coverage.get(role)) for role in ROLE_ORDER),
        benchmarks,
        inputs,
        tuple(model.efforts),
        0 if model.training is False else 1 if model.training is None else 2,
        0 if not model.limited_regions else 1,
        0 if model.local else 1,
        tuple((role, model.role_refusals.get(role, "")) for role in ROLE_ORDER),
        model.plan,
        plan_included,
        0 if not model.quota_unreadable else 1,
        model.availability_code,
        model.name,
        model.display_family,
        effort_core,
        effort_roles,
        model.provider,
        model.model,
    )


def canonical_models(models: Sequence[ModelEvidence]) -> tuple[ModelEvidence, ...]:
    return tuple(sorted(models, key=_model_sort_key))


@dataclass(frozen=True)
class CurrentCrew:
    """Roles, fallbacks and layers of the crew as the session has them now."""

    roles: Mapping[str, str] = field(default_factory=dict[str, str])
    fallbacks: Mapping[str, str] = field(default_factory=dict[str, str])
    layers: Mapping[str, bool] = field(default_factory=dict[str, bool])
    has_crew: bool | None = None

    def crew_exists(self) -> bool:
        if self.has_crew is not None:
            return self.has_crew
        return any(role in self.roles for role in CREW_ROLES)

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class AdviceSnapshot:
    """All immutable inputs of one advice run."""

    models: tuple[ModelEvidence, ...] = ()
    metadata: SnapshotMetadata = field(default_factory=SnapshotMetadata)
    current: CurrentCrew = field(default_factory=CurrentCrew)
    web_tools: bool = True
    providers: Mapping[str, str] = field(
        default_factory=dict[str, str]
    )  # provider -> plan kind/label
    served: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict[str, tuple[str, ...]]
    )  # provider -> served model ids/list

    def __post_init__(self) -> None:
        models = list(self.models)
        known = {(m.provider, m.model) for m in models}
        for provider in sorted(self.served):
            for name in sorted(self.served[provider]):
                if (provider, name) not in known:
                    models.append(ModelEvidence(provider, name, name=name))
                    known.add((provider, name))
        object.__setattr__(self, "models", canonical_models(models))

    def model(self, provider: str, model: str) -> ModelEvidence | None:
        return next((m for m in self.models if m.provider == provider and m.model == model), None)

    def role_scores(self) -> Mapping[str, float | None]:
        return {}

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


def effective_availability(
    snapshot: AdviceSnapshot, provider: str, model: str
) -> tuple[Availability, str]:
    """Availability of one model, with `snapshot.served` as the known-list fallback."""
    evidence = snapshot.model(provider, model)
    if evidence is not None and evidence.availability == "unavailable":
        return "unavailable", evidence.availability_code
    if evidence is not None and evidence.availability == "available":
        return "available", evidence.availability_code
    served = snapshot.served.get(provider)
    if served is not None:
        return ("available", "") if model in served else ("unavailable", "not_listed")
    if evidence is not None:
        return evidence.availability, evidence.availability_code
    return "unknown", "list_not_loaded"


@dataclass(frozen=True)
class CheckReport:
    """Verifier output split into data gaps and policy problems."""

    status: CheckStatus
    problems: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    policy: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class DependencyFact:
    """A cross-role dependency, kept separate from a single candidate's own facts."""

    code: str
    role: str
    related: tuple[str, ...] = ()
    status: str = "fact"  # fact | warning
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class RoleAlternative:
    """One model as a candidate for one role."""

    role: str
    provider: str
    model: str
    family: str
    efforts: tuple[str, ...]
    role_fit: float | None
    evidence_status: EvidenceStatus
    effort_scope: EffortScope
    effort_measured: bool
    core_score: float | None
    role_coverage: float | None
    benchmarks: Mapping[str, float | None]
    cost: CostEvidence
    quota: QuotaEvidence
    inputs: tuple[str, ...] | None
    context: int | None
    training: bool | None
    limited_regions: bool
    release_date: str
    availability: Availability
    availability_code: str
    role_facts: tuple[str, ...]
    refusal_code: str
    dependencies: tuple[DependencyFact, ...]
    local: bool = False
    name: str = ""

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def eligible(self) -> bool:
        return not self.refusal_code

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class RoleEvidence:
    role: str
    alternatives: tuple[RoleAlternative, ...]
    current: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


@dataclass(frozen=True)
class AdviceReport:
    """Current crew + per-role alternatives. No automatic winner is chosen."""

    metadata: SnapshotMetadata
    current: CurrentCrew
    current_check: CheckReport
    roles: Mapping[str, RoleEvidence]
    dependencies: tuple[DependencyFact, ...]
    snapshot: AdviceSnapshot | None = field(
        default=None, compare=False, repr=False, metadata={"json": False}
    )

    def role(self, role: str) -> RoleEvidence | None:
        return self.roles.get(role)

    def as_dict(self) -> dict[str, Any]:
        return json_ready(self)


def split_check_problems(problems: Sequence[str], *, has_draft: bool) -> CheckReport:
    """Classify verifier messages without changing what the verifier said."""
    raw = tuple(problems)
    missing: list[str] = []
    policy: list[str] = []
    unverified: list[str] = []
    for problem in raw:
        low = problem.casefold()
        if "kullanılabilirlik bilinmiyor" in low:
            unverified.append(problem)
        elif "kullanılamıyor" in problem:
            policy.append(problem)
        elif "missing" in low and "reason is missing" not in low:
            missing.append(problem)
        elif "no verified benchmark score" in low:
            unverified.append(problem)
        elif "effort of " in low or "is not an id" in low or "not a json" in low:
            missing.append(problem)
        else:
            policy.append(problem)
    if not has_draft:
        status: CheckStatus = "no_crew"
    elif missing:
        status = "incomplete"
    elif policy:
        status = "policy_problems"
    elif unverified:
        status = "unverified"
    else:
        status = "check_passed"
    return CheckReport(status, raw, tuple(missing), tuple(policy), tuple(unverified))


def dependency_facts(
    snapshot: AdviceSnapshot, roles: Mapping[str, str]
) -> tuple[DependencyFact, ...]:
    """Cross-role facts of a role map (labels `provider/model[#effort]`)."""
    parsed: dict[str, tuple[str, str]] = {}
    for role, label in roles.items():
        if "/" not in label:
            continue
        body = label.split("#", 1)[0]
        provider, _, model = body.partition("/")
        if provider and model:
            parsed[role] = (provider, model)
    facts: list[DependencyFact] = []
    main = parsed.get("main")
    worker = parsed.get("worker")
    independent_available = False
    if main or worker:
        avoid: set[str] = set()
        for entry in (main, worker):
            if entry is not None:
                avoid.add(crew_proposal.family(entry[1]))
        for model_ev in snapshot.models:
            if model_ev.refusal_for("reviewer", web_tools=snapshot.web_tools):
                continue
            if crew_proposal.family(model_ev.model) not in avoid:
                independent_available = True
                break
    reviewer_label = roles.get("reviewer")
    if reviewer_label and "/" in reviewer_label:
        model = reviewer_label.split("#", 1)[0].partition("/")[2]
        fam = crew_proposal.family(model)
        avoid_main = main is not None and fam == crew_proposal.family(main[1])
        avoid_worker = worker is not None and fam == crew_proposal.family(worker[1])
        if avoid_main and avoid_worker:
            facts.append(
                DependencyFact(
                    "reviewer_family_same_as_leader_and_worker",
                    "reviewer",
                    ("main", "worker"),
                    "warning",
                    fam,
                )
            )
        elif avoid_main:
            facts.append(
                DependencyFact(
                    "reviewer_family_same_as_leader", "reviewer", ("main",), "warning", fam
                )
            )
        elif avoid_worker:
            facts.append(
                DependencyFact(
                    "reviewer_family_same_as_worker", "reviewer", ("worker",), "warning", fam
                )
            )
        else:
            facts.append(DependencyFact("reviewer_family_independent", "reviewer", (), "fact"))
    elif "reviewer" not in roles and (main or worker):
        facts.append(
            DependencyFact(
                "reviewer_missing",
                "reviewer",
                tuple(r for r in ("main", "worker") if r in roles),
                "warning",
                "independent_available" if independent_available else "no_independent_candidate",
            )
        )
    if "designer" not in roles:
        has_image = any(
            m.refusal_for("designer", web_tools=snapshot.web_tools) == ""
            and "image" in (m.inputs or ())
            for m in snapshot.models
        )
        if not has_image:
            facts.append(
                DependencyFact("designer_unavailable", "designer", ("main", "worker"), "warning")
            )
    return tuple(facts)


def _dependencies_for_alternative(
    snapshot: AdviceSnapshot,
    role: str,
    model: ModelEvidence,
    current: CurrentCrew,
) -> tuple[DependencyFact, ...]:
    facts: list[DependencyFact] = []
    if role == "reviewer":
        main_label = current.roles.get("main") or ""
        worker_label = current.roles.get("worker") or ""
        fam = model.display_family
        main_model = main_label.split("#")[0].partition("/")[2]
        worker_model = worker_label.split("#")[0].partition("/")[2]
        avoid_main = bool(main_model and fam == crew_proposal.family(main_model))
        avoid_worker = bool(worker_model and fam == crew_proposal.family(worker_model))
        if avoid_main and avoid_worker:
            facts.append(
                DependencyFact(
                    "reviewer_family_same_as_leader_and_worker",
                    "reviewer",
                    ("main", "worker"),
                    "warning",
                    fam,
                )
            )
        elif avoid_main:
            facts.append(
                DependencyFact("reviewer_family_same_as_leader", "reviewer", ("main",), "warning")
            )
        elif avoid_worker:
            facts.append(
                DependencyFact("reviewer_family_same_as_worker", "reviewer", ("worker",), "warning")
            )
    return tuple(facts)


def _alt_sort_key(alt: RoleAlternative) -> tuple[Any, ...]:
    """Neutral, metadata-only ordering; input capture order and model names are not preferences.

    Provider/model is the final stable tie-break only when every measured field is identical.
    """
    fit_none = alt.role_fit is None
    fit = -(alt.role_fit if alt.role_fit is not None else 0.0)
    avail = {"available": 0, "unknown": 1, "unavailable": 2}.get(alt.availability, 1)
    eligible = 0 if alt.eligible else 1
    cost_known = 0 if alt.cost.status == "known" else 1
    cost_usd = (
        alt.cost.reference_task_usd
        if alt.cost.status == "known" and alt.cost.reference_task_usd is not None
        else float("inf")
    )
    band = {"free": 0, "cheap": 1, "mid": 2, "expensive": 3}.get(alt.cost.band, 4)
    quota_status = {"readable": 0, "unknown": 1, "unreadable": 2}.get(alt.quota.status, 1)
    percents = tuple(w.percent for w in alt.quota.windows if w.percent is not None)
    first_pct = percents[0] if percents else float("inf")
    tasks = tuple(sorted((str(k), int(v)) for k, v in alt.quota.tasks_left.items()))
    context = (0, -alt.context) if alt.context is not None else (1, 0)
    release = (0, alt.release_date) if alt.release_date else (1, "")
    core = (0, -alt.core_score) if alt.core_score is not None else (1, 0.0)
    coverage = (0, -alt.role_coverage) if alt.role_coverage is not None else (1, 0.0)
    benchmarks = tuple(
        sorted(
            (str(k), 0 if v is not None else 1, -(v if v is not None else 0.0))
            for k, v in alt.benchmarks.items()
        )
    )
    inputs = tuple(alt.inputs) if alt.inputs is not None else ("",)
    quotas = (1, 0) if alt.quota.unlimited is None else (0, 0 if alt.quota.unlimited else 1)
    dependencies = tuple(
        sorted((d.code, d.role, tuple(d.related), d.status, d.detail) for d in alt.dependencies)
    )
    return (
        0 if not fit_none else 1,
        fit,
        avail,
        eligible,
        cost_known,
        cost_usd,
        band,
        quota_status,
        first_pct,
        tasks,
        quotas,
        context,
        release,
        core,
        coverage,
        benchmarks,
        inputs,
        tuple(alt.efforts),
        0 if alt.training is False else 1 if alt.training is None else 2,
        0 if not alt.limited_regions else 1,
        0 if alt.local else 1,
        alt.evidence_status,
        alt.effort_scope,
        0 if alt.effort_measured else 1,
        alt.availability_code,
        alt.refusal_code,
        tuple(alt.role_facts),
        dependencies,
        alt.family,
        alt.name,
        alt.provider,
        alt.model,
    )


def _alternatives(snapshot: AdviceSnapshot, current: CurrentCrew) -> dict[str, RoleEvidence]:
    out: dict[str, RoleEvidence] = {}
    for role in ROLE_ORDER:
        alternatives: list[RoleAlternative] = []
        for model in snapshot.models:
            availability, availability_code = effective_availability(
                snapshot, model.provider, model.model
            )
            refusal = model.refusal_for(
                role, web_tools=snapshot.web_tools, availability=availability
            )
            score, scope, effort_measured = model.score_for(role, None)
            if score is None:
                status: EvidenceStatus = "missing"
            else:
                status = "measured"
            core, _, _ = model.core_for(None)
            coverage = model.role_coverage.get(role)
            alternatives.append(
                RoleAlternative(
                    role=role,
                    provider=model.provider,
                    model=model.model,
                    family=model.display_family,
                    efforts=tuple(model.efforts),
                    role_fit=score,
                    evidence_status=status,
                    effort_scope=scope,
                    effort_measured=effort_measured,
                    core_score=core,
                    role_coverage=coverage,
                    benchmarks=dict(model.benchmarks),
                    cost=model.cost,
                    quota=model.quota,
                    inputs=model.inputs,
                    context=model.context,
                    training=model.training,
                    limited_regions=model.limited_regions,
                    release_date=model.release_date,
                    availability=availability,
                    availability_code=availability_code,
                    role_facts=(refusal,) if refusal else (),
                    refusal_code=refusal,
                    dependencies=_dependencies_for_alternative(snapshot, role, model, current),
                    local=model.local,
                    name=model.name,
                )
            )
        ordered = tuple(sorted(alternatives, key=_alt_sort_key))
        out[role] = RoleEvidence(role, ordered, current.roles.get(role))
    return out


def _listed_from_snapshot(snapshot: AdviceSnapshot) -> list[crew_proposal.Listed]:
    listed: list[crew_proposal.Listed] = []
    for model in canonical_models(snapshot.models):
        availability, _code = effective_availability(snapshot, model.provider, model.model)
        if availability != "available":
            continue
        evidence = model
        if model.availability != availability:
            # Served list confirms availability when the cached evidence was unknown.
            evidence = replace(model, availability=availability, availability_code="")
            model = evidence
        refused = {
            role: code
            for role in ROLE_ORDER
            if (
                code := evidence.refusal_for(
                    role, web_tools=snapshot.web_tools, availability=availability
                )
            )
        }
        listed.append(
            crew_proposal.Listed(
                model.provider,
                model.model,
                "",
                tuple(model.efforts),
                refused,
                model.quota.status == "unreadable" or model.quota_unreadable,
                capability=None,
                role_scores=dict(model.role_scores),
                core_score=model.core_score,
                cost_band=model.cost.band,
                cost_text="",
                effort_hints={},
            )
        )
    return listed


def _label_parts(label: str) -> tuple[str, str] | None:
    body = label.split("#", 1)[0]
    provider, sep, model = body.partition("/")
    if not sep or not provider or not model:
        return None
    return provider, model


def _availability_problem(
    snapshot: AdviceSnapshot, role: str, label: str, *, fallback: bool = False
) -> str:
    parts = _label_parts(label)
    if parts is None:
        return ""
    provider, model_name = parts
    where = f"{role} yedeği" if fallback else role
    availability, code = effective_availability(snapshot, provider, model_name)
    if availability == "available":
        return ""
    if availability == "unavailable":
        suffix = f" ({code})" if code else ""
        return f"{where}: {provider}/{model_name} kullanılamıyor{suffix}"
    return f"{where}: {provider}/{model_name} kullanılabilirlik bilinmiyor, doğrulanamadı"


def check_roles(
    snapshot: AdviceSnapshot,
    roles: Mapping[str, str],
    fallbacks: Mapping[str, str] | None = None,
) -> CheckReport:
    """Run the unchanged production verifier over a role map and split its answer."""
    if not roles:
        return split_check_problems((), has_draft=False)
    answer: dict[str, Any] = {}
    availability: list[str] = []
    unlisted: set[str] = set()
    for role, label in roles.items():
        if role not in ROLE_ORDER:
            continue
        body, _, effort = label.partition("#")
        provider, sep, model = body.partition("/")
        if not sep:
            continue
        answer[role] = {
            "model": f"{provider}/{model}",
            "effort": effort or None,
            "reason": "selected",
        }
        problem = _availability_problem(snapshot, role, label)
        if problem:
            availability.append(problem)
            unlisted.add(f"{provider}/{model}")
    for role, label in (fallbacks or {}).items():
        if role not in ROLE_ORDER or role not in answer:
            continue
        body, _, effort = label.partition("#")
        provider, sep, model = body.partition("/")
        if not sep:
            continue
        answer[role] = {
            **answer[role],
            "fallback": {
                "model": f"{provider}/{model}",
                "effort": effort or None,
                "reason": "fallback",
            },
        }
        problem = _availability_problem(snapshot, role, label, fallback=True)
        if problem:
            availability.append(problem)
            unlisted.add(f"{provider}/{model}")
    listed = _listed_from_snapshot(snapshot)
    _, problems = crew_proposal.check(answer, listed)
    # Availability already reports these models explicitly; the verifier's generic
    # "not an id from the list" would otherwise make them look like missing data.
    if unlisted:
        markers = tuple(f"'{label}' is not an id from the list" for label in sorted(unlisted))
        problems = [p for p in problems if not any(marker in p for marker in markers)]
    return split_check_problems((*problems, *availability), has_draft=True)


def inspect(snapshot: AdviceSnapshot, current_crew: CurrentCrew | None = None) -> AdviceReport:
    """Build the deterministic current-crew and role-alternatives report."""
    current = current_crew if current_crew is not None else snapshot.current
    if current is not snapshot.current:
        snapshot = AdviceSnapshot(
            snapshot.models,
            snapshot.metadata,
            current,
            snapshot.web_tools,
            snapshot.providers,
            snapshot.served,
        )
    roles = _alternatives(snapshot, current)
    if current.crew_exists():
        report_check = check_roles(snapshot, current.roles, current.fallbacks)
    else:
        report_check = split_check_problems((), has_draft=False)
    return AdviceReport(
        snapshot.metadata,
        current,
        report_check,
        roles,
        dependency_facts(snapshot, current.roles),
        snapshot,
    )
