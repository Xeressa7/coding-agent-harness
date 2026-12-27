"""Model advisor: connected plans and their windows in, a role map with reasons out.

Advisory, never automatic: this module only computes a recommendation; the user accepts,
changes or delegates it. Pure function, no LLM and no I/O: every number comes from code
(`llm/plans.py`, `llm/pricing.py`, the plan windows the caller read).

The leader is the first connected provider in the leader order (the user's `advisor.leader_order`
setting, else the plan table's) whose leader model passes the capacity gate (`core/capacity.py`)
and whose plan is not nearly full. Side roles go to the cheapest model that passes the
gate across ALL connected providers (the designer: one that takes images; the reviewer: another
model than the worker's): quota share on plans with per-model allowances first (that quota is
otherwise unused), then list price (DeepSeek's own API doubled at peak hours). Local providers
join only
when the user turns `advisor.local_side` on: they cost nothing and have no quota, but a small
local model may be too weak for a side job, so the default is off.

A connected provider the plan table cannot place is never dropped silently: tiers are derived
from its served models and the price table when possible, else it is listed in `Advice.unplanned`.
Plan data (tiers, allowances, subscriptions, leader order) comes from `llm/plan_table.py`; where
a provider's own model list carries plan fields (`llm/live_plans.py`), those come first and every
chat model it serves is judged. A model that trains on prompts is listed, never recommended.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any, Literal, cast

from openhood.core import capacity as gate
from openhood.core.provider_limits import ProviderLimit
from openhood.core.roles import PROFILES, ROLES, PlanConfig, Target
from openhood.llm import catalog, live_plans, plan_table, plans, pricing
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import PROVIDERS

SIDE_ROLES = ROLES


def __getattr__(name: str) -> Any:
    """Live views of the active plan table, for callers that read the old module constants."""
    table = plan_table.active().table
    values: dict[str, Any] = {
        "LEADER_ORDER": table.leader_order,
        "SUBSCRIPTIONS": table.subscriptions(),
        "DATA_DATE": table.updated,
    }
    if name in values:
        return values[name]
    raise AttributeError(name)


LeaderSource = Literal["settings", "plans_file", "default"]


@dataclass(frozen=True)
class AdvisorConfig:
    """The `advisor` setting: leader order and whether local providers may take side roles."""

    leader_order: tuple[str, ...] = ()  # empty: the plan table's order
    local_side: bool = False
    problems: tuple[str, ...] = ()


def parse_advisor_config(raw: Any) -> AdvisorConfig:
    """Validates the `advisor` setting; never raises. A bad entry is dropped and listed."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return AdvisorConfig(problems=(() if not raw else ("advisor: expected a table",)))
    order: tuple[str, ...] = ()
    local = False
    for key, value in cast(dict[str, Any], raw).items():
        if key == "leader_order":
            items = cast(list[Any], value) if isinstance(value, list) else None
            if items is not None and all(isinstance(v, str) and v for v in items):
                order = tuple(dict.fromkeys(cast(list[str], items)))
            else:
                problems.append("advisor.leader_order: expected a list of provider names")
        elif key == "local_side":
            if isinstance(value, bool):
                local = value
            else:
                problems.append("advisor.local_side: expected true or false")
        else:
            problems.append(f"advisor.{key}: unknown field")
    return AdvisorConfig(order, local, tuple(problems))


@dataclass(frozen=True)
class AdvisorInputs:
    connected: tuple[str, ...]  # providers with a key or login
    windows: Mapping[str, Sequence[LimitWindow]] = field(default_factory=lambda: {})
    # "provider/model" -> USD of past full tasks (main conversation) and of side pieces
    history: Mapping[str, Sequence[float]] = field(default_factory=lambda: {})
    side_history: Mapping[str, Sequence[float]] = field(default_factory=lambda: {})
    # provider -> window label -> USD per 100% learned from this session (ChatGPT)
    learned: Mapping[str, Mapping[str, float]] = field(default_factory=lambda: {})
    chatgpt_plan: tuple[str, str] | None = None  # (plan type, "settings" | "token")
    plan: PlanConfig = field(default_factory=PlanConfig)
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    served: Mapping[str, Sequence[str]] = field(default_factory=lambda: {})  # provider -> ids
    local: tuple[str, ...] = ()  # local providers that are ready (no key, no quota)
    config: AdvisorConfig = field(default_factory=AdvisorConfig)
    # provider -> refusal still in force (allowance or balance used up): never recommended
    limited: Mapping[str, ProviderLimit] = field(default_factory=lambda: {})


@dataclass(frozen=True)
class RoleAdvice:
    role: str  # "main" or a side role
    target: Target
    verdict: gate.Verdict
    used: float | None  # share of the provider's fullest plan window used (%)
    used_label: str = ""
    list_usd: float | None = None  # reference task at list price (peak included)
    peak: bool = False
    free: bool = False  # a local model: no cost, no quota
    factor: float = 1.0  # peak multiplier in force
    limited_regions: bool = False  # not offered everywhere
    unlimited: bool = False  # the plan puts no quota on it

    @property
    def label(self) -> str:
        return self.target.label


@dataclass(frozen=True)
class PeakNote:
    provider: str
    multiplier: float
    ends: datetime | None  # UTC


@dataclass(frozen=True)
class Unplanned:
    """A connected provider the advisor could not place, and how the user can define it."""

    provider: str
    # no_list: no tiers in the table and the model list could not be read; no_prices: models
    # are served but none is a priced candidate; local_off: a local provider, setting off
    reason: Literal["no_list", "no_prices", "local_off"]
    key: str  # where to define it: a plans.toml key, or the `advisor` setting for local_off


@dataclass(frozen=True)
class Unverified:
    """A current model of a plan with allowances whose quota share is not documented: the user
    may pick it by hand, the advisor never recommends it."""

    provider: str
    model: str
    reason: Literal["unknown", "not_included"] = "unknown"  # not_included: not in this tier


@dataclass(frozen=True)
class Candidate:
    """One model of a plan with everything known about it, for choosing a role."""

    provider: str
    model: str
    name: str
    family: str
    release_date: str
    description: str
    context: int | None
    efforts: tuple[str, ...]
    task_usd: float | None  # the reference task at the base price
    month_pct: float | None  # its share of the monthly allowance; None: not known
    unlimited: bool
    training: bool
    zdr: bool | None
    limited_regions: bool
    featured: bool
    inputs: tuple[str, ...] | None = None  # text, image, video, audio; None: unknown


def _chat_models(provider: str) -> list[str]:
    """Every chat model with tool support in the provider's own list; empty without one."""
    return [
        m
        for m, facts in live_plans.models(provider).items()
        if facts.kind == "chat" and pricing.tool_call(provider, m) is not False
    ]


def _served(models: Sequence[str], listed: Sequence[str]) -> list[str]:
    return [m for m in models if not listed or plans.served_id(m, listed) in listed]


def candidate_rows(provider: str, served: Sequence[str] = ()) -> tuple[Candidate, ...]:
    """The models of a plan, smallest quota share first, unknown shares last. Without the
    provider's own list these are the models of the plan table, else the served ones."""
    names = _chat_models(provider) or list(plans.ALLOWANCE_USD.get(provider, {}))
    names = names or [
        m
        for m in served
        if not plans.is_specialized(m) and pricing.tool_call(provider, m) is not False
    ]
    rows: list[Candidate] = []
    for model in _served(names, served):
        model = plans.served_id(model, served)
        facts = pricing.live_facts(provider, model) or live_plans.PlanFacts(model)
        cost = plans.reference_cost(provider, model)
        unlimited = plans.unlimited(provider, model)
        share = None if cost is None else plans.month_share_pct(provider, model, cost)
        rows.append(
            Candidate(
                provider,
                model,
                facts.name or model,
                facts.family,
                pricing.release_date(provider, model) or "",
                facts.description,
                pricing.context_window(provider, model),
                facts.efforts,
                cost,
                0.0 if unlimited else share,
                unlimited,
                facts.training,
                facts.zdr,
                facts.limited_regions,
                facts.featured,
                pricing.input_types(provider, model),
            )
        )
    rows.sort(key=lambda r: (r.month_pct is None, r.month_pct or 0.0, r.model))
    return tuple(rows)


@dataclass(frozen=True)
class ProviderInfo:
    provider: str
    kind: str | None  # subscription | metered | local; None: not in the plan table
    tiers: Mapping[str, str] | None
    tiers_source: Literal["table", "quota", "price"] | None
    notes: str = ""


@dataclass(frozen=True)
class StaleNote:
    """Prices and context windows are not fresh: `cache` is the last catalog fetched (the
    refresh failed), `fallback` the small built-in table (no catalog was ever fetched)."""

    source: Literal["cache", "fallback"]
    age_days: int | None  # None: unknown
    problem: str = ""  # why the catalog could not be fetched, when known


@dataclass(frozen=True)
class Advice:
    leader: RoleAdvice | None
    roles: Mapping[str, RoleAdvice]
    excluded: tuple[gate.Verdict, ...]
    hard: tuple[RoleAdvice, ...]  # models to pick by hand for a hard task
    peak: PeakNote | None
    inputs: Mapping[str, Any]
    chatgpt_plan: tuple[str, str] | None = None
    providers: tuple[ProviderInfo, ...] = ()  # every connected provider the advice covers
    unplanned: tuple[Unplanned, ...] = ()
    unverified: tuple[Unverified, ...] = ()
    leader_order: tuple[str, ...] = ()
    leader_order_source: LeaderSource = "default"
    stale: StaleNote | None = None
    table_problems: tuple[str, ...] = ()  # plans.toml and `advisor` setting problems
    measured: Mapping[str, Mapping[str, float]] = field(default_factory=lambda: {})
    limited: tuple[ProviderLimit, ...] = ()  # connected providers kept out: refused for a limit
    training: tuple[str, ...] = ()  # served models that train on prompts: hand picks only
    live_age: int | None = None  # days since a provider's list was read, when a day or more
    live_expired: bool = False  # so old that its prices are not used

    def role_map(self) -> dict[str, str]:
        """The `roles` setting this advice stands for."""
        return {role: item.label for role, item in self.roles.items()}

    def event_data(self, choice: str) -> dict[str, Any]:
        return {
            "recommendation": {
                "main": self.leader.label if self.leader else None,
                **self.role_map(),
            },
            "excluded": {v.label: [r._asdict() for r in v.reasons] for v in self.excluded},
            "inputs": dict(self.inputs),
            "choice": choice,
        }


def _used(windows: Sequence[LimitWindow]) -> tuple[float | None, str]:
    known = [w for w in windows if w.percent is not None]
    if not known:
        return None, ""
    top = max(known, key=lambda w: w.percent or 0.0)
    return top.percent, top.label


def _pool(provider: str, tiers: Mapping[str, str] | None, listed: Sequence[str]) -> list[str]:
    """Models worth judging on a provider: its tiers and its plan allowances, and, when the
    provider's own list is known, only what it serves. A provider whose list carries plan fields
    offers every chat model with tool support."""
    names = list(dict.fromkeys((tiers or {}).values()))
    names += [m for m in _chat_models(provider) if m not in names]
    names += [m for m in plans.ALLOWANCE_USD.get(provider, {}) if m not in names]
    names += [
        m
        for p, m in pricing.PRICES
        if p == provider and pricing.is_deprecated(p, m) and m not in names and m in listed
    ]
    return _served(names, listed)


def _leader_models(
    provider: str, tiers: Mapping[str, str] | None, listed: Sequence[str]
) -> list[str]:
    """Leader candidates of a provider, in the order to try them. A plan with allowances: from
    the dearest reference task down (list price stands in for strength; quota share would favour
    a model with a small allowance), without the model kept for cheap side jobs."""
    if not plans.has_allowances(provider):
        names = [tiers["balanced"]] if tiers and "balanced" in tiers else []
    else:

        def rank(model: str) -> tuple[float, float]:
            cost = plans.reference_cost(provider, model) or 0.0
            return cost, plans.allowance(provider, model) or 0.0

        found = tiers or {}
        side = found.get("cheap") if found.get("cheap") != found.get("strong") else None
        rest = [
            m
            for m in plans.ALLOWANCE_USD.get(provider, {})
            if plans.usable(provider, m) and m != side
        ]
        names = sorted(rest, key=rank, reverse=True)
    return [
        m
        for m in _served(names, listed)
        if not plans.trains(provider, plans.served_id(m, listed))
        and _has_quota(provider, plans.served_id(m, listed))
    ]


def _has_quota(provider: str, model: str) -> bool:
    """On a plan with allowances, only a model with a known allowance, or explicitly without a
    limit, may be chosen for the user."""
    if not plans.has_allowances(provider):
        return True
    return plans.allowance(provider, model) is not None or plans.unlimited(provider, model)


def _stale(table_date: str, now: datetime) -> StaleNote | None:
    state = catalog.state()
    if state.source == "live":
        return None
    if state.source == "cache":
        return StaleNote("cache", state.age_days(now.timestamp()), state.problem)
    age = (now.astimezone(UTC).date() - date.fromisoformat(table_date)).days
    return StaleNote("fallback", age, state.problem)


def _staff(
    ordered: Sequence[RoleAdvice], tiers_of: Mapping[str, Mapping[str, str]]
) -> dict[str, RoleAdvice]:
    """Who takes which job among the passing models (cheapest first): the cheapest by default,
    one that takes images for the designer, another model for the reviewer (a balanced or strong
    tier one if there is such). A role nothing fits is left out."""
    cheapest = ordered[0]
    staff = dict.fromkeys(SIDE_ROLES, cheapest)

    def sees(item: RoleAdvice) -> bool:
        return "image" in (pricing.input_types(item.target.provider, item.target.model) or ())

    def capable(item: RoleAdvice) -> bool:
        tiers = tiers_of.get(item.target.provider, {})
        return item.target.model in (tiers.get("balanced"), tiers.get("strong"))

    designer = next((item for item in ordered if sees(item)), None)
    if designer is None:
        del staff["designer"]
    else:
        staff["designer"] = designer
    worker = pricing.base_id(staff["worker"].target.model)
    others = [i for i in ordered if pricing.base_id(i.target.model) != worker]
    if others:
        staff["reviewer"] = next((i for i in others if capable(i)), others[0])
    return staff


def advise(inputs: AdvisorInputs) -> Advice:
    plan, now = inputs.plan, inputs.now
    live_plans.set_tier(plan.opencode_go)  # allowances below are read for this tier
    loaded = plan_table.active()
    table = loaded.table
    subscriptions = table.subscriptions()
    if inputs.config.leader_order:
        order, order_source = inputs.config.leader_order, "settings"
    else:
        order = table.leader_order
        order_source = "plans_file" if loaded.leader_order_is_user else "default"

    # -- place every connected provider: table tiers, quota shares, derived from prices, or listed
    tiers_of: dict[str, Mapping[str, str]] = {}
    infos: list[ProviderInfo] = []
    unplanned: list[Unplanned] = []
    unverified: list[Unverified] = []
    connected: list[str] = []
    for provider in inputs.connected:
        entry = table.providers.get(provider)
        listed = inputs.served.get(provider, ())
        source: Literal["table", "quota", "price"] | None = None
        if entry and entry.tiers:  # the tier table (built-in or the user's correction)
            tiers = {
                t: plans.current_of(provider, m, listed) for t, m in entry.tiers.as_dict().items()
            }
            source = "table"
        elif plans.has_allowances(provider):  # documented quota share only
            tiers = plans.derive_tiers(provider, served=listed)
            source = "quota" if tiers else None
            unverified += [Unverified(provider, m) for m in plans.unverified(provider, listed)]
        else:  # from the provider's own list; no list, no tiers
            tiers = plans.derive_tiers_from_prices(provider, listed) if listed else None
            source = "price" if tiers else None
            if tiers is None:
                reason = "no_prices" if listed else "no_list"
                unplanned.append(Unplanned(provider, reason, f"providers.{provider}.tiers"))
                continue
        connected.append(provider)
        if tiers:
            tiers_of[provider] = tiers
        kind = entry.kind if entry else None
        infos.append(ProviderInfo(provider, kind, tiers, source, entry.notes if entry else ""))

    # Local providers: no cost, no quota; side roles only when the user allows it.
    free: dict[str, str] = {}
    for provider in inputs.local:
        if not inputs.config.local_side:
            unplanned.append(Unplanned(provider, "local_off", "advisor.local_side"))
            continue
        listed = inputs.served.get(provider, ())
        tiers = PROFILES.get(provider)
        model = (tiers or {}).get("cheap") or next(
            (m for m in listed if not plans.is_specialized(m)), None
        )
        model = model or (PROVIDERS[provider].default_model if provider in PROVIDERS else "")
        if model:
            free[provider] = model
            entry = table.providers.get(provider)
            infos.append(ProviderInfo(provider, "local", tiers, "table" if tiers else None,
                                      entry.notes if entry else ""))  # fmt: skip

    live = {p: gate.live_windows(ws, now) for p, ws in inputs.windows.items()}

    def used_of(provider: str) -> dict[str, float]:
        return gate.used_by_label(live.get(provider, ()))

    def verdict(provider: str, model: str, leader: bool = False) -> gate.Verdict:
        key = gate.history_key(provider, model)
        return gate.judge(
            provider,
            model,
            used_of(provider),
            gate_pct=plan.gate_window_pct,
            min_tasks=plan.min_tasks,
            history=tuple((inputs.history if leader else inputs.side_history).get(key, ())),
            leader=leader,
            learned=inputs.learned.get(provider, {}),
        )

    def advice(role: str, provider: str, model: str, v: gate.Verdict) -> RoleAdvice:
        used, label = _used(live.get(provider, ()))
        cost = plans.reference_cost(provider, model)
        factor = pricing.peak_factor(provider, now, model)
        served = plans.served_id(model, inputs.served.get(provider, ()))
        facts = pricing.live_facts(provider, model)
        return RoleAdvice(
            role,
            Target(provider, served),
            v,
            used,
            label,
            None if cost is None else cost * factor,
            factor > 1,
            factor=factor,
            limited_regions=facts is not None and facts.limited_regions,
            unlimited=plans.unlimited(provider, model),
        )

    def rank(provider: str) -> int:
        return order.index(provider) if provider in order else len(order)

    # -- leader: only providers the order names
    leader: RoleAdvice | None = None
    for provider in sorted(connected, key=rank):
        if provider not in order or provider in inputs.limited:
            continue
        used, _ = _used(live.get(provider, ()))
        if used is not None and used >= plan.cheap_only:
            continue
        for model in _leader_models(
            provider, tiers_of.get(provider), inputs.served.get(provider, ())
        ):
            found = verdict(provider, model, leader=True)
            if found.ok:
                leader = advice("main", provider, model, found)
                break
        if leader is not None:
            break

    # -- side roles: cheapest passing model across all connected providers
    options: list[tuple[tuple[int, int, float], RoleAdvice]] = []
    excluded: list[gate.Verdict] = []
    skipped: dict[tuple[str, str], Unverified] = {}
    for provider, model in free.items():
        local = RoleAdvice("side", Target(provider, model), gate.Verdict(provider, model, None),
                           None, "", 0.0, False, True)  # fmt: skip
        options.append(((-1, 0, 0.0), local))
    for provider in connected:
        if provider in inputs.limited:
            continue
        tiers = tiers_of.get(provider)
        listed = inputs.served.get(provider, ())
        judged: set[str] = set()
        for model in _pool(provider, tiers, listed):
            served = plans.served_id(model, listed)  # what would really be called
            if served in judged or plans.trains(provider, served):
                continue
            judged.add(served)
            if not _has_quota(provider, served):
                reason = "not_included" if plans.not_included(provider, served) else "unknown"
                skipped[(provider, served)] = Unverified(provider, served, reason)
                continue
            found = verdict(provider, model)
            if not found.ok:
                excluded.append(found)
                continue
            # Outside its tiers, only a model that would do as one is chosen for the user.
            if model not in (tiers or {}).values() and not plans.fits(provider, served):
                continue
            item = advice("side", provider, model, found)
            # Prepaid plans before metered APIs; inside a group, models with a known quota share
            # first (their quota is otherwise idle; a ChatGPT window also feeds the leader).
            tier = 0 if provider in subscriptions else 1
            if item.unlimited:
                key = (tier, 0, 0.0)
            elif found.capacity is not None and found.capacity.month_pct is not None:
                key = (tier, 0, found.capacity.month_pct)
            elif item.list_usd is not None:
                key = (tier, 1, item.list_usd)
            else:
                continue
            options.append((key, item))
    options.sort(key=lambda pair: pair[0])
    roles: dict[str, RoleAdvice] = {}
    if options:
        for role, item in _staff([item for _, item in options], tiers_of).items():
            roles[role] = replace(item, role=role)

    # -- hand picks for a hard task: strongest passing model of each connected provider
    hard: list[RoleAdvice] = []
    for provider in connected:
        tiers = tiers_of.get(provider)
        if not tiers or "strong" not in tiers or provider in inputs.limited:
            continue
        model = tiers["strong"]
        served = plans.served_id(model, inputs.served.get(provider, ()))
        if plans.trains(provider, served) or not _has_quota(provider, served):
            continue
        found = verdict(provider, model)
        if found.ok and (leader is None or (provider, model) != tuple(leader.target[:2])):
            hard.append(advice("hard", provider, model, found))

    peak: PeakNote | None = None
    if "deepseek" in connected and pricing.in_peak("deepseek", now):
        peak = PeakNote("deepseek", pricing.PEAK_MULTIPLIER, pricing.peak_ends("deepseek", now))

    training = tuple(
        f"{p}/{m}"
        for p in connected
        for m in dict.fromkeys(
            plans.served_id(n, inputs.served.get(p, ()))
            for n in _served(_chat_models(p), inputs.served.get(p, ()))
        )
        if plans.trains(p, m)
    )
    ages = [a for p in connected if (a := live_plans.age_days(p))]
    live_age = max(ages, default=None)

    held = {p: inputs.limited[p] for p in connected if p in inputs.limited}
    stale = _stale(table.updated, now)
    problems = (*loaded.problems, *inputs.config.problems)
    snapshot = {
        "connected": [*connected, *free],
        "windows": {
            p: [{"label": w.label, "percent": w.percent} for w in ws] for p, ws in live.items()
        },
        "history_tasks": {k: len(v) for k, v in inputs.history.items()},
        "side_history_tasks": {k: len(v) for k, v in inputs.side_history.items()},
        "learned_usd_per_100pct": {p: dict(v) for p, v in inputs.learned.items() if v},
        "chatgpt_plan": inputs.chatgpt_plan[0] if inputs.chatgpt_plan else None,
        "gate_window_pct": plan.gate_window_pct,
        "min_tasks": plan.min_tasks,
        "now": now.astimezone(UTC).isoformat(timespec="minutes"),
        "tables_dated": table.updated,
        "leader_order": list(order),
        "leader_order_source": order_source,
        "unplanned": [u.provider for u in unplanned],
        "limited": {p: r.expected_open.isoformat(timespec="minutes") for p, r in held.items()},
        "stale": stale is not None,
        "catalog_problem": stale.problem if stale else "",
    }
    return Advice(
        leader,
        roles,
        tuple(excluded),
        tuple(hard),
        peak,
        snapshot,
        inputs.chatgpt_plan,
        tuple(infos),
        tuple(unplanned),
        tuple({**{(u.provider, u.model): u for u in unverified}, **skipped}.values()),
        tuple(order),
        order_source,  # pyright: ignore[reportArgumentType]
        stale,
        problems,
        {p: dict(v) for p, v in inputs.learned.items() if v},
        tuple(held.values()),
        training,
        live_age,
        live_age is not None and live_age >= live_plans.PRICE_MAX_DAYS,
    )
