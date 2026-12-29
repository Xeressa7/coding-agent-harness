"""A crew proposed by a model. Code prepares the list of connected models and checks the answer;
it never picks a model itself. A proposal lives in memory until the user accepts it."""

import asyncio
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

from openhood.core import capacity as gate
from openhood.core import effort_policy
from openhood.core.advisor import Candidate
from openhood.core.capability import CapabilityFacts
from openhood.core.instructions import prompt_text
from openhood.core.roles import CREW_ROLES, Target
from openhood.llm import plan_table, plans, pricing
from openhood.llm.base import LLMClient, ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.messages import AssistantMessage, Message, TokenUsage, UserMessage

PROPOSAL_ROLES = ("main", *CREW_ROLES)
MAX_MODELS = 40  # per provider; a gateway serves hundreds
MIN_TASKS_LEFT = 5  # fewer before a window resets: the model cannot be picked
TIME_LIMIT_SECONDS = 180
_REASON_CHARS = 360
_DESCRIPTION_CHARS = 110

_WINDOW_WORDS = {"5 saat": "5-hour window", "hafta": "week", "ay": "month"}
_UNFIT_WORDS = {
    "not_included": "not part of the user's plan",
    "exhausted": f"under {MIN_TASKS_LEFT} tasks left before the quota resets",
    "training": "trains on prompts",
    "needs_image": "no image input",
    "image_unknown": "image input unknown",
    "no_web": "no web search/fetch tools configured",
}
_QUOTA_PROMISE = re.compile(
    r"\b(?:rahat\s+yeter|bol\s+bol\s+yeter|yeterli\s+(?:olacak|olur)|yeterlidir|"
    r"yetecek(?:tir)?|yetece(?:k|ğini)|yeter(?!\s+ki)|yetiyor|"
    r"dayan[ıi]r|dayanacak(?:t[ıi]r)?|bitmez|"
    r"uzun\s+süre\s+gider|sorun\s+ol(?:maz|mayacak))\b"
)
_QUOTA_CONTEXT_PROMISE = re.compile(r"\b(?:idare\s+eder|kald[ıi]r[ıi]r)\b")
_QUOTA_CONTEXT = re.compile(
    r"(?:kota|s[ıi]n[ıi]r|limit|kalan|pencere|plan|\bhak(?:k[ıi]n?[ıi]?)?\b)"
)
_SUPERLATIVE = re.compile(
    r"\b(?:en\s+(?:yetenekli(?:si)?|zeki(?:si)?|iyisi|üstünü?)|üstün)\b"
    r"(?!\s+(?:de[ğg]il|olmayan|sayılmaz))"
)


def _fold_turkish(text: str) -> str:
    """Case-fold for Turkish patterns, mapping dotted/dotless uppercase I to `i`."""
    return text.replace("İ", "i").replace("I", "i").casefold()


def _is_superlative(text: str) -> bool:
    return bool(_SUPERLATIVE.search(_fold_turkish(text)))


def _is_quota_promise(text: str) -> bool:
    folded = _fold_turkish(text)
    if _QUOTA_PROMISE.search(folded):
        return True
    return bool(_QUOTA_CONTEXT.search(folded) and _QUOTA_CONTEXT_PROMISE.search(folded))


def tasks_left(capacity: gate.Capacity | None, windows: Sequence[LimitWindow]) -> dict[str, int]:
    """Whole tasks still left in each plan window that was read, if the model did them alone."""
    if capacity is None:
        return {}
    return {
        w.label: math.floor(max(0.0, 100 - w.percent) / share)
        for w in windows
        if w.percent is not None and (share := capacity.window_pct.get(w.label))
    }


def fact_against(role: str, row: Candidate, left: Mapping[str, int]) -> str:
    """Why the model cannot take the role, as a code; empty when it can. Facts only: how well
    it fits is for the model that proposes, or the user, to judge."""
    if row.training:
        return "training"
    if plans.not_included(row.provider, row.model):
        return "not_included"
    if left and min(left.values()) < MIN_TASKS_LEFT:
        return "exhausted"
    if role == "designer" and row.inputs is None:
        return "image_unknown"
    if role == "designer" and "image" not in (row.inputs or ()):
        return "needs_image"
    return ""


@dataclass(frozen=True)
class Listed:
    """One model as the proposing model sees it, and the roles code would not let it take."""

    provider: str
    model: str
    line: str
    efforts: tuple[str, ...]
    refused: Mapping[str, str]  # role -> code of `fact_against`
    quota_unreadable: bool = False  # a subscription whose window could not be read
    capability: CapabilityFacts | None = None
    role_scores: Mapping[str, float | None] = field(default_factory=dict)
    core_score: float | None = None
    cost_band: str = ""
    cost_text: str = ""
    effort_hints: Mapping[str, str | None] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.provider}/{self.model}"


def _one_line(text: str, limit: int) -> str:
    return " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())[:limit]


def _newest(rows: Sequence[Candidate], keep: str) -> Sequence[Candidate]:
    """At most MAX_MODELS rows of one provider: current models, newest first, and `keep`."""
    if len(rows) <= MAX_MODELS:
        return rows
    current = [r for r in rows if not pricing.is_deprecated(r.provider, r.model)]
    current.sort(key=lambda r: (r.model != keep, _negated(r.release_date), r.model))
    return current[:MAX_MODELS]


def _negated(date: str) -> int:
    digits = date.replace("-", "")
    return -int(digits) if digits.isdigit() else 0


def _price_words(provider: str, model: str) -> str:
    price = pricing.price_of(pricing.price_provider(provider), model)
    if price is None:
        return "price unknown"
    return f"in ${price.input:g} cached ${price.cached:g} out ${price.output:g} per 1M"


def _subscription(provider: str) -> bool:
    """A flat-fee plan: its quota may be unreadable rather than billed per token."""
    return plan_table.active().table.kind_of(provider) == "subscription"


def _relative_costs(rows: Sequence[Candidate]) -> dict[str, float]:
    """What a task costs on each model of an allowance-less subscription, as a multiple of the
    cheapest one (list price): the plan gives no quota, so this is what tells how fast a model
    reaches its limit."""
    costs = {
        r.model: cost
        for r in rows
        if _subscription(r.provider)
        and not plans.has_allowances(r.provider)
        and (cost := plans.reference_cost(r.provider, r.model))
    }
    cheapest = min(costs.values(), default=0.0)
    return {model: cost / cheapest for model, cost in costs.items()}


def _quota_words(row: Candidate, relative: float | None = None) -> str:
    if row.unlimited:
        return "no quota limit"
    if _subscription(row.provider) and not plans.has_allowances(row.provider):
        cost = f", uses {relative:.0f}x of the plan" if relative else ""
        return f"subscription, quota not readable{cost}"
    allowance = plans.allowance(row.provider, row.model)
    if allowance is not None:
        share = row.month_pct
        tasks = f" | ~{math.floor(100 / share)} tasks a month" if share else ""
        return f"${allowance:g} a month{tasks}"
    if plans.has_allowances(row.provider):
        return "share of the plan unknown"
    return "billed per token"


def _inputs(row: Candidate, info: ModelInfo | None) -> tuple[str, ...] | None:
    if row.inputs is not None or info is None or info.images is None:
        return row.inputs
    return ("text", "image") if info.images else ("text",)


def _retirement(reasons: Sequence[gate.Reason]) -> str:
    for reason in reasons:
        if reason.kind == "deprecated":
            return "marked as retiring by its provider"
        if reason.kind == "superseded":
            return f"a newer model exists: {reason.by}"
    return ""


def _capability_for(
    capabilities: Mapping[str, CapabilityFacts] | Any | None, provider: str, model: str
) -> CapabilityFacts | None:
    if capabilities is None:
        return None
    lookup = getattr(capabilities, "lookup", None)
    if callable(lookup):
        return cast(CapabilityFacts | None, lookup(provider, model))
    getter = getattr(capabilities, "get", None)
    if callable(getter):
        for key in (f"{provider}/{model}", model, model.lower()):
            found = getter(key)
            if found is not None:
                return cast(CapabilityFacts, found)
    return None


def _hint_words(hints: Mapping[str, str | None]) -> str:
    if not hints:
        return ""
    if all(level is None for level in hints.values()):
        return "effort hints: null (no levels listed)"
    return "effort hints: " + ", ".join(
        f"{role} {level or 'null'}" for role, level in hints.items()
    )


def listing(
    rows: Mapping[str, Sequence[Candidate]],
    models: Mapping[str, Sequence[ModelInfo]],
    verdict: Callable[[Target, bool], gate.Verdict],
    windows: Mapping[str, Sequence[LimitWindow]],
    keep: Target,
    capabilities: Mapping[str, CapabilityFacts] | Any | None = None,
    web: bool | None = None,
) -> list[Listed]:
    """The list for the prompt. rows: candidate rows per connected provider; models: the served
    model lists; verdict: the capacity numbers of a model (its gate is not applied here);
    windows: each provider's plan windows as last read. `web=False` closes the researcher role:
    that role is external research and needs web tools."""
    out: list[Listed] = []
    for provider, found in rows.items():
        served = {m.slug: m for m in models.get(provider, ())}
        kept = keep.model if keep.provider == provider else ""
        relative = _relative_costs(found)
        bands = effort_policy.cost_band(provider, found)
        for row in _newest(found, kept):
            info = served.get(row.model)
            inputs = _inputs(row, info)
            row = _with_inputs(row, inputs)
            target = Target(row.provider, row.model)
            read = windows.get(provider, ())
            judged = verdict(target, False)
            left = tasks_left(judged.capacity, read)
            refused: dict[str, str] = {}
            for role in PROPOSAL_ROLES:
                code = fact_against(role, row, left)
                if not code and role == "researcher" and web is False:
                    code = "no_web"
                if code:
                    refused[role] = code
            info_efforts = [e.name for e in info.efforts] if info else None
            efforts = effort_policy.supported_efforts(provider, row.efforts, info_efforts)
            cap = _capability_for(capabilities, provider, row.model)
            role_scores = {
                role: (cap.role_score(role) if cap is not None else None)
                for role in PROPOSAL_ROLES
            }
            core = cap.core_score() if cap is not None else None
            cost = bands.get(row.model)
            band = cost.band if cost is not None else "unknown"
            hints = {role: effort_policy.hint(role, efforts, band) for role in PROPOSAL_ROLES}
            fit = ", ".join(
                f"{role} {score:.0f} ({cap.role_coverage(role) * 100:.0f}%)"
                for role in PROPOSAL_ROLES
                if (score := role_scores.get(role)) is not None
            )
            description = row.description or (info.description if info else "")
            parts = [
                f"- {target.label}",
                _one_line(row.name, 60),
                f"family: {family(row.model)}",
                _price_words(provider, row.model),
                _quota_words(row, relative.get(row.model)),
                cost.text if cost is not None else "cost: unknown (price unknown)",
                cap.bench_text() if cap is not None else "bench: no verified benchmark score",
                "role fit (0-100 incl. coverage): " + fit if fit else "",
                f"shared core score: {core:.0f}" if core is not None else "",
                f"context {row.context // 1000}k" if row.context else "",
                "inputs: " + (", ".join(inputs) if inputs else "unknown"),
                "efforts: " + (", ".join(efforts) or "-"),
                _hint_words(hints),
                f"released {row.release_date or 'unknown'}",
                "tasks left before reset: "
                + ", ".join(f"{_WINDOW_WORDS.get(k, k)} {n}" for k, n in left.items())
                if left
                else "",
                _retirement(judged.reasons),
                "TRAINS ON PROMPTS" if row.training else "",
                _one_line(description, _DESCRIPTION_CHARS),
                _not_for(refused),
            ]
            line = " | ".join(p for p in parts if p)
            unreadable = _subscription(provider) and not any(w.percent is not None for w in read)
            out.append(
                Listed(
                    provider,
                    row.model,
                    line,
                    efforts,
                    refused,
                    unreadable,
                    capability=cap,
                    role_scores=role_scores,
                    core_score=core,
                    cost_band=band,
                    cost_text=cost.text if cost is not None else "",
                    effort_hints=hints,
                )
            )
    return out


def _with_inputs(row: Candidate, inputs: tuple[str, ...] | None) -> Candidate:
    return row if inputs == row.inputs else replace(row, inputs=inputs)


def _not_for(refused: Mapping[str, str]) -> str:
    if not refused:
        return ""
    if len(refused) == len(PROPOSAL_ROLES):
        return f"NOT FOR any role ({_UNFIT_WORDS[next(iter(refused.values()))]})"
    words = (f"{role} ({_UNFIT_WORDS[code]})" for role, code in refused.items())
    return "NOT FOR " + ", ".join(words)


def family(model: str) -> str:
    """The maker's line of a model id (glm, gpt, deepseek...): models of one family tend to
    miss the same things."""
    name = pricing.base_id(model).rsplit("/", 1)[-1]
    found = re.match(r"[a-z]+", name)
    return found.group() if found else name


def _until(moment: datetime, now: datetime) -> str:
    hours = max(0.0, (moment - now).total_seconds() / 3600)
    return f"{hours / 24:.0f} days" if hours >= 48 else f"{max(1, round(hours))} hours"


def _window_words(window: LimitWindow, now: datetime) -> str:
    text = f"{_WINDOW_WORDS.get(window.label, window.label)} {window.percent:.0f}% used"
    if window.resets_at is None:
        return text
    reset = window.resets_at.replace(tzinfo=window.resets_at.tzinfo or UTC)
    return f"{text}, resets in {_until(reset, now)}"


def _provider_line(
    provider: str,
    user_plans: Mapping[str, str | None],
    windows: Sequence[LimitWindow],
    now: datetime,
) -> str:
    parts = [f"plan {user_plans[provider] or 'unknown'}"] if provider in user_plans else []
    read = [_window_words(w, now) for w in windows if w.percent is not None]
    if read:
        parts += read
    elif _subscription(provider):
        parts.append("quota cannot be read")
    return f"- {provider}: " + "; ".join(parts) if parts else f"- {provider}"


def prompt(
    listed: Sequence[Listed],
    user_plans: Mapping[str, str | None] | None = None,
    windows: Mapping[str, Sequence[LimitWindow]] | None = None,
    now: datetime | None = None,
) -> str:
    moment = now or datetime.now(UTC)
    lines = [
        _provider_line(p, user_plans or {}, (windows or {}).get(p, ()), moment)
        for p in dict.fromkeys(m.provider for m in listed)
    ]
    return prompt_text("crew_proposal.md").format(
        providers="\n".join(lines), models="\n".join(m.line for m in listed)
    )


@dataclass(frozen=True)
class Pick:
    target: Target
    reason: str = ""  # the model's sentences; empty when the user picked it
    fallback: Target | None = None  # who stands in when the target's provider runs out
    fallback_reason: str = ""


def _written(target: Target) -> str:
    return f"{target.label}#{target.effort}" if target.effort else target.label


@dataclass(frozen=True)
class Proposal:
    picks: Mapping[str, Pick]
    by: Target
    cost_usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    def label_of(self, role: str) -> str | None:
        """`provider/model#effort` of a role, as the settings write it."""
        pick = self.picks.get(role)
        return None if pick is None else _written(pick.target)

    def fallback_label_of(self, role: str) -> str | None:
        pick = self.picks.get(role)
        return None if pick is None or pick.fallback is None else _written(pick.fallback)


@dataclass
class CrewSetup:
    """The proposal state of one app session."""

    thinking: bool = False
    proposal: Proposal | None = None
    accepted: Proposal | None = None  # keeps the sentences of the crew in use
    error: str = ""
    ticket: int = 0  # a dismissed call's answer is thrown away

    def start(self) -> int:
        self.ticket += 1
        self.thinking, self.proposal, self.error = True, None, ""
        return self.ticket

    def drop(self) -> None:
        self.ticket += 1
        self.thinking, self.proposal, self.error = False, None, ""


def parse_answer(text: str) -> dict[str, Any] | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        found: Any = json.loads(text[start : end + 1])
    except (ValueError, RecursionError):
        return None
    return cast(dict[str, Any], found) if isinstance(found, dict) else None


def _entry(
    raw: Any, where: str, role: str, listed: Sequence[Listed]
) -> tuple[Listed | None, Target | None, str, str]:
    """One model choice of the answer: (row, target, reason, problem)."""
    if not isinstance(raw, dict):
        return None, None, "", f"{where}: missing"
    entry = cast(dict[str, Any], raw)
    name = str(entry.get("model") or "").strip()
    found = next((m for m in listed if m.id == name), None)
    if found is None:  # a bare id that names one model only
        same = [m for m in listed if m.model == name]
        found = same[0] if len(same) == 1 else None
    if found is None:
        return None, None, "", f"{where}: '{_one_line(name, 80)}' is not an id from the list"
    if role in found.refused:
        why = _UNFIT_WORDS[found.refused[role]]
        return None, None, "", f"{where}: {found.id} is not allowed ({why})"
    level: Any = entry.get("effort")
    effort = None if level in (None, "", "null", "none") else str(level)
    if effort is not None and effort not in found.efforts:
        if not found.efforts:
            why = "must be null only (the model lists no levels)"
        else:
            why = f"must be one of: {', '.join(found.efforts)} or null"
        return None, None, "", f"{where}: effort of {found.id} {why}"
    reason = _one_line(str(entry.get("reason") or ""), _REASON_CHARS)
    if not reason:
        return None, None, "", f"{where}: reason is missing"
    if _is_superlative(reason):
        return (
            None,
            None,
            "",
            f"{where}: reason claims unsupported superiority; cite the listed benchmark facts",
        )
    if found.quota_unreadable and _is_quota_promise(reason):
        return (
            None,
            None,
            "",
            f"{where}: quota of {found.id} cannot be read, do not promise it will last",
        )
    return found, Target(found.provider, found.model, effort), reason, ""


def _capability_problems(
    chosen: Mapping[str, Listed],
    stands_in: Mapping[str, Listed],
    fits: Mapping[str, Sequence[Listed]],
) -> list[str]:
    problems: list[str] = []
    main, worker = chosen.get("main"), chosen.get("worker")
    if main is not None:
        main_core = main.core_score
        worker_core = worker.core_score if worker is not None else None
        scored = [m.core_score for m in fits["main"] if m.core_score is not None]
        best = max(scored) if scored else None
        if main_core is not None and worker_core is not None and main_core < worker_core:
            problems.append("main: leader is weaker than worker on shared coding/agentic evidence")
        elif main_core is not None and best is not None and main_core < 0.75 * best:
            problems.append(
                "main: leader is too far below the best scored candidate on shared "
                "coding/agentic evidence"
            )
        elif main_core is None and best is not None:
            problems.append(
                "main: leader has no verified benchmark score while scored candidates exist"
            )
    worker_core = worker.core_score if worker is not None else None
    if worker is not None:
        fit = worker.role_scores.get("worker")
        if fit is not None:
            same_band = [
                m for m in fits["worker"]
                if m is not worker and m.provider == worker.provider
                and worker.cost_band not in ("", "unknown")
                and m.cost_band == worker.cost_band
                and m.role_scores.get("worker") is not None
                and (m.role_scores["worker"] or 0) > fit + 3
            ]
            if same_band:
                problems.append(
                    "worker: a same-cost candidate has higher verified worker fit "
                    f"({same_band[0].id})"
                )
            if worker.cost_band in ("mid", "expensive") or worker.quota_unreadable:
                cheap = [
                    m for m in fits["worker"]
                    if m is not worker and m.cost_band in ("free", "cheap")
                    and not m.quota_unreadable
                    and m.role_scores.get("worker") is not None
                    and (m.role_scores["worker"] or 0) >= fit - 10
                ]
                if cheap and worker.cost_band not in ("free", "cheap"):
                    problems.append(
                        "worker: takes half the work; a cheaper candidate with close "
                        f"verified worker fit is available ({cheap[0].id})"
                    )
    rows = (
        ("reviewer", chosen.get("reviewer")),
        ("reviewer fallback", stands_in.get("reviewer")),
    )
    main_row, worker_row = chosen.get("main"), chosen.get("worker")
    avoid = {family(row.model) for row in (main_row, worker_row) if row is not None}
    independent = (
        [m for m in fits["reviewer"] if family(m.model) not in avoid] if avoid else []
    )
    # The family rule only applies when an independent reviewer fit exists.
    usable = independent or fits["reviewer"]
    scored_reviewers = [m for m in usable if m.core_score is not None]
    for where, row in rows:
        if row is None:
            continue
        if row.core_score is None:
            if scored_reviewers:
                problems.append(
                    f"{where}: has no verified benchmark score while scored candidates exist"
                )
        elif worker_core is not None and row.core_score < worker_core - 12:
            # 12-point tolerance: a CAI-only reviewer (55% coverage) keeps 0.82x its raw
            # score, so a strong single-benchmark reviewer is not rejected outright.
            problems.append(
                f"{where}: reviewer is much weaker than worker on shared coding/agentic evidence"
            )
    return problems


def _reviewer_row_ok(
    row: Listed,
    main_row: Listed | None,
    worker_row: Listed | None,
    reviewer_fits: Sequence[Listed],
) -> bool:
    avoid = {family(m.model) for m in (main_row, worker_row) if m is not None}
    if avoid and any(family(m.model) not in avoid for m in reviewer_fits):
        if family(row.model) in avoid:
            return False
    elif worker_row is not None:
        kind = family(worker_row.model)
        if any(family(m.model) != kind for m in reviewer_fits) and family(row.model) == kind:
            return False
    independent = [m for m in reviewer_fits if family(m.model) not in avoid] if avoid else []
    usable = independent or reviewer_fits
    scored = [m for m in usable if m.core_score is not None]
    if scored and row.core_score is None:
        return False
    worker_core = worker_row.core_score if worker_row is not None else None
    return not (
        worker_core is not None
        and row.core_score is not None
        and row.core_score < worker_core - 12
    )


def _reviewer_possible(
    fits: Mapping[str, Sequence[Listed]],
    main_row: Listed | None,
    worker_row: Listed | None,
) -> bool:
    """Whether at least one reviewer candidate (with a valid stand-in when its quota is
    unreadable) satisfies the family and capability rules; if none, the role may be omitted."""
    pool = fits["reviewer"]
    if not pool:
        return False
    ok = [m for m in pool if _reviewer_row_ok(m, main_row, worker_row, pool)]
    for row in ok:
        others = any(m.provider != row.provider for m in pool)
        if not others or not row.quota_unreadable:
            return True
        if any(
            m.provider != row.provider and _reviewer_row_ok(m, main_row, worker_row, pool)
            for m in pool
        ):
            return True
    return False


def check(
    answer: Mapping[str, Any] | None, listed: Sequence[Listed]
) -> tuple[dict[str, Pick], list[str]]:
    """The answer's picks and what is wrong with them (said to the model)."""
    if answer is None:
        return {}, ["the answer is not a JSON object"]
    fits = {role: [m for m in listed if role not in m.refused] for role in PROPOSAL_ROLES}
    picks: dict[str, Pick] = {}
    chosen: dict[str, Listed] = {}
    stands_in: dict[str, Listed] = {}
    problems: list[str] = []
    reviewer_needed: bool | None = None
    for role in PROPOSAL_ROLES:
        raw: Any = answer.get(role)
        if reviewer_needed is None and role == "reviewer":
            reviewer_needed = _reviewer_possible(
                fits, chosen.get("main"), chosen.get("worker")
            )
        if not isinstance(raw, dict):
            if not fits[role]:
                continue
            if role == "reviewer" and not reviewer_needed:
                continue  # no capable, independent reviewer exists; omitting is honest
            problems.append(_entry(raw, role, role, listed)[3])
            continue
        found, target, reason, problem = _entry(raw, role, role, listed)
        if found is None or target is None:
            problems.append(problem)
            continue
        chosen[role] = found
        picks[role] = Pick(target, reason)
        spare: Any = cast(dict[str, Any], raw).get("fallback")
        others = any(m.provider != found.provider for m in fits[role])
        if not others:
            continue  # nobody to stand in from elsewhere
        if not spare:
            if role == "main":
                problems.append("main: a fallback from another provider is required")
            elif found.quota_unreadable:
                problems.append(
                    f"{role}: a fallback is required, the quota of {found.provider} cannot be read"
                )
            continue
        where = f"{role} fallback"
        row, other, why, problem = _entry(spare, where, role, listed)
        if row is None or other is None:
            problems.append(problem)
        elif row.provider == found.provider:
            problems.append(f"{where}: must be from another provider than {found.provider}")
        else:
            stands_in[role] = row
            picks[role] = Pick(target, reason, other, why)
    main, worker = chosen.get("main"), chosen.get("worker")
    reviewer_fits = fits["reviewer"]
    rows = (("reviewer", chosen.get("reviewer")),
            ("reviewer fallback", stands_in.get("reviewer")))  # fmt: skip
    avoid = {family(row.model) for row in (main, worker) if row is not None}
    if avoid and any(family(m.model) not in avoid for m in reviewer_fits):
        who = " and ".join(
            name for name, row in (("leader", main), ("worker", worker)) if row is not None
        )
        for where, row in rows:
            if row is not None and family(row.model) in avoid:
                problems.append(
                    f"{where}: must be another model family than the {who}'s "
                    f"({', '.join(sorted(avoid))})"
                )
    elif worker is not None:
        kind = family(worker.model)
        others = any(family(m.model) != kind for m in reviewer_fits)
        for where, row in rows:
            if others and row is not None and family(row.model) == kind:
                problems.append(f"{where}: must be another model family than the worker's ({kind})")
    problems += _capability_problems(chosen, stands_in, fits)
    if (
        not _reviewer_possible(fits, chosen.get("main"), chosen.get("worker"))
        and any(p.startswith("reviewer") for p in problems)
    ):
        problems.append(
            "reviewer: for your chosen leader and worker no candidate is both capable and "
            "independent; omit the reviewer role or change the leader/worker so a valid "
            "independent reviewer exists"
        )
    return picks, problems


class ProposalFailed(Exception):
    """code: timeout, model (the call failed) or invalid (the answer broke a rule twice)."""

    def __init__(self, code: str, detail: str, usages: Sequence[TokenUsage | None] = ()) -> None:
        super().__init__(detail or code)
        self.code, self.detail, self.usages = code, detail, tuple(usages)


MAX_ATTEMPTS = 3  # one initial answer plus two corrections naming the broken rules


async def ask(
    llm: LLMClient,
    listed: Sequence[Listed],
    user_plans: Mapping[str, str | None] | None = None,
    windows: Mapping[str, Sequence[LimitWindow]] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Pick], tuple[TokenUsage | None, ...]]:
    """One call, and up to two corrections naming the problem when a rule is broken."""
    messages: list[Message] = [UserMessage(text=prompt(listed, user_plans, windows, now))]
    usages: list[TokenUsage | None] = []
    problems: list[str] = []
    for _ in range(MAX_ATTEMPTS):
        try:
            reply = await asyncio.wait_for(llm.complete(messages), TIME_LIMIT_SECONDS)
        except TimeoutError as exc:
            raise ProposalFailed("timeout", "", usages) from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # any adapter error: said plainly, never replaced by a rule
            detail = _one_line(str(exc) or type(exc).__name__, 200)
            raise ProposalFailed("model", detail, usages) from exc
        usages.append(reply.usage)
        picks, problems = check(parse_answer(reply.text), listed)
        if not problems:
            return picks, tuple(usages)
        fix = "Your answer breaks these rules:\n" + "\n".join(f"- {p}" for p in problems)
        messages += [
            AssistantMessage(text=reply.text or "-"),
            UserMessage(text=f"{fix}\nSend the whole JSON again, nothing else."),
        ]
    raise ProposalFailed("invalid", "; ".join(problems), usages)
