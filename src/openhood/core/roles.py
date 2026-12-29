"""Model roles (anatomy layer `model_roles`): each well-separated job can run on its own model.

This is a role map, not a router. The harness never picks a model from the prompt: a side
role switch point is only where a fresh context starts anyway (a compaction summary, a prompt
refinement, a sub-agent launch). The main model is constant for a conversation, except for one
explicit in-place handover to the stored `main` fallback at a clean call boundary when its
provider reports a used-up allowance (`handover_target`). The routing is plain code, no
instruction text is involved.

A role maps to a tier (`strong`, `balanced`, `cheap`) or to an explicit `provider/model#effort`.
A tier is filled from the plan profile of the MAIN model's provider (`PROFILES`), so a role never
needs a key the user did not already give. Quota pacing steps tiers down as the plan's window
fills; an exhausted plan sends every role to the main model. Every decision is recorded as a
`HarnessIntervened(layer="model_roles")` event with role, tier, model, quota and reason.

The used share of the plan comes from the provider when it says so (ChatGPT rate-limit headers,
OpenCode Go usage endpoint: `LimitWindow.percent`), else from a local ledger of costs against a
budget the user declared (`plan`), else it is unknown and no pacing happens.
"""

import asyncio
import contextlib
import math
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple, cast

from openhood.core import capacity as gate
from openhood.core.budget_store import BudgetStore
from openhood.core.events import HarnessIntervened
from openhood.llm import live_plans, plan_table, plans, pricing
from openhood.llm.base import LLMClient
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import PROVIDERS
from openhood.messages import AssistantMessage, TokenUsage
from openhood.tools.subagent import Launch
from openhood.tools.subagent_harnesses import PROVIDER_ERROR, SubagentResult

LAYER = "model_roles"


@dataclass(frozen=True)
class RoleSpec:
    """One role, defined once: the internal id, whether it runs in the background (a side job
    the router may remap), the tier it uses without user config, whether it is a crew member (a
    delegated part) and the input type its model must take. The name shown to the user is in
    cli/copy.py. `main` is the conversation model: not routed by side-role policy; only an
    explicit limit handover may replace it."""

    id: str
    background: bool
    tier: str | None = None
    crew: bool = False
    needs: str | None = None


ROLE_SPECS = (
    RoleSpec("main", False),
    RoleSpec("compact", True, "cheap"),
    RoleSpec("refine", True, "cheap"),
    RoleSpec("worker", True, "balanced", crew=True),
    RoleSpec("researcher", True, "cheap", crew=True),
    RoleSpec("designer", True, "balanced", crew=True, needs="image"),
    RoleSpec("reviewer", True, "balanced", crew=True),
)
ROLES = tuple(r.id for r in ROLE_SPECS if r.background)
CREW_ROLES = tuple(r.id for r in ROLE_SPECS if r.crew)
# Setting that covers every crew role without its own entry (also its budget, shared by them).
SHARED_ROLE = "subagent"
CONFIG_ROLES = (*ROLES, SHARED_ROLE)
_NEEDS = {r.id: r.needs for r in ROLE_SPECS if r.needs}
TIERS = ("strong", "balanced", "cheap")
# Without user config the layer still follows this policy (the layer itself is off by default).
DEFAULT_TIERS: dict[str, str] = {r.id: r.tier for r in ROLE_SPECS if r.background and r.tier}

# Plan profiles: which model fills each tier on a provider, built from the plan table
# (llm/plan_table.py). A provider without tiers there, or derivable from its quota shares, has
# no profile: the role stays on the main model. Ids come from models.dev (see llm/pricing.py).
PROFILES: dict[str, dict[str, str]] = {}


def build_profiles(table: plan_table.PlanTable) -> dict[str, dict[str, str]]:
    """Tiers of the table (a missing model replaced by its family's newest), else, for a plan with
    allowances, from documented quota share. Other providers get tiers from their own model list
    at advice time (core/advisor.py), never from here."""
    out: dict[str, dict[str, str]] = {}
    for name in dict.fromkeys([*table.providers, *PROVIDERS]):
        plan = table.providers.get(name)
        if (plan and plan.kind == "local") or (not plan and PROVIDERS[name].local):
            continue
        if plan and plan.tiers:
            tiers = {t: plans.current_of(name, m) for t, m in plan.tiers.as_dict().items()}
        else:
            tiers = plans.derive_tiers(name)
        if tiers:
            out[name] = tiers
    return out


def activate_plan_table(loaded: plan_table.Loaded) -> None:
    """Makes `loaded` the table the harness runs on: allowances, windows and tier profiles.
    Never raises: a table that cannot be applied (data the validation let through) is replaced
    by the built-in one and the failure is listed in its `problems`."""
    try:
        _apply(loaded)
    except Exception as exc:  # noqa: BLE001 - bad data must never stop the chat
        builtin = plan_table.load_builtin()
        note = (
            f"plans.toml: could not be applied ({type(exc).__name__}: {exc}); built-in table used"
        )
        _apply(plan_table.Loaded(builtin, (*loaded.problems, note)))


def _apply(loaded: plan_table.Loaded) -> None:
    previous = plan_table.active()
    plan_table.activate(loaded)
    try:
        plans.sync()
        profiles = build_profiles(loaded.table)
    except Exception:
        plan_table.activate(previous)
        plans.sync()
        raise
    PROFILES.clear()
    PROFILES.update(profiles)
    global _derived_from
    _derived_from = live_plans.generation()


def refresh_profiles() -> None:
    """Derives the tiers again when a provider's model list arrived since."""
    if _derived_from != live_plans.generation():
        activate_plan_table(plan_table.active())


_derived_from = -1

activate_plan_table(plan_table.active())

CHATGPT_PLANS = ("plus", "pro", "team")
Source = Literal["provider", "ledger", "unknown"]
Action = Literal["route", "inherit", "fallback"]


class Target(NamedTuple):
    provider: str
    model: str
    effort: str | None = None

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


def parse_target(text: str) -> Target:
    """`provider/model#effort` (effort optional); the model may hold `/` (`openrouter/a/b`)."""
    body, _, effort = text.strip().partition("#")
    provider, separator, model = body.partition("/")
    if not separator or not model.strip():
        raise ValueError(f"'{text}': expected provider/model or provider/model#effort")
    if provider not in PROVIDERS:
        raise ValueError(f"'{provider}': no provider with this name")
    return Target(provider, model.strip(), effort.strip() or None)


# ------------------------------------------------------------------ settings


@dataclass(frozen=True)
class PlanConfig:
    """The user's plan as far as the harness cannot read it from the provider."""

    window_hours: float | None = None  # rolling window of the plan (5 for a 5-hour window)
    budget_usd: float | None = None  # what the plan allows in that window, at list price
    step_down: float = 60.0  # above this share (%), `strong` roles use `balanced`
    cheap_only: float = 85.0  # above this share, every side role uses `cheap`
    exhausted: float = 100.0  # at this share, every role uses the main model
    gate_window_pct: float = 20.0  # a task may take at most this share of a window's remainder
    min_tasks: float = 30.0  # a leader model must leave room for this many tasks this month
    chatgpt: str = ""  # ChatGPT plan type the user declares (plus, pro, team); a label only
    opencode_go: str = "go"  # OpenCode Go tier (`plan."opencode-go"`): sets the allowances


@dataclass(frozen=True)
class RoleBudget:
    """Session cap of one role; reaching it sends the role to the main model."""

    max_cost_usd: float | None = None
    max_tokens: int | None = None
    max_plan_percent: float | None = None  # the plan's used share at which the role stops


@dataclass(frozen=True)
class FallbackPolicy:
    """Explicit consent for automatic running-leader handover; off unless configured."""

    enabled: bool = False
    allow_metered: bool = False
    allow_cross_provider_data: bool = False
    max_cost_usd: float | None = None


@dataclass(frozen=True)
class RoleConfig:
    roles: Mapping[str, str | Target] = field(default_factory=lambda: {})
    budgets: Mapping[str, RoleBudget] = field(default_factory=lambda: {})
    plan: PlanConfig = field(default_factory=PlanConfig)
    # who stands in when a role's provider runs out (`main`: the leader)
    fallbacks: Mapping[str, Target] = field(default_factory=lambda: {})
    problems: tuple[str, ...] = ()  # rejected entries; they are ignored, never half-applied
    fallback_policy: FallbackPolicy = field(default_factory=FallbackPolicy)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int too large for a float
        return None
    return number if math.isfinite(number) else None


def _mapping(value: Any, name: str, problems: list[str]) -> dict[str, Any]:
    if value is None or value == {}:
        return {}
    if not isinstance(value, dict):
        problems.append(f"{name}: expected an object")
        return {}
    return {str(k): v for k, v in cast(dict[Any, Any], value).items()}


def _check_effort(target: Target) -> str | None:
    levels = PROVIDERS[target.provider].efforts
    if target.effort and levels and target.effort not in levels:
        return f"effort '{target.effort}' is not one of {', '.join(levels)}"
    return None


def _parse_fallback_policy(raw: Any, problems: list[str]) -> FallbackPolicy:
    if raw is None:
        return FallbackPolicy()
    start = len(problems)
    fields = _mapping(raw, "fallback_policy", problems)
    if len(problems) > start:
        return FallbackPolicy()
    kept: dict[str, Any] = {}
    for key, value in fields.items():
        if key in ("enabled", "allow_metered", "allow_cross_provider_data"):
            if not isinstance(value, bool):
                problems.append(f"fallback_policy.{key}: expected true or false")
            else:
                kept[key] = value
        elif key == "max_cost_usd":
            if value is None:
                kept[key] = None
            else:
                number = _number(value)
                if number is None or number <= 0:
                    problems.append("fallback_policy.max_cost_usd: expected a positive number")
                else:
                    kept[key] = number
        else:
            problems.append(f"fallback_policy.{key}: unknown field")
    if len(problems) > start:
        return FallbackPolicy()
    return FallbackPolicy(**kept)


def parse_config(
    roles: Any = None,
    budgets: Any = None,
    plan: Any = None,
    fallbacks: Any = None,
    fallback_policy: Any = None,
) -> RoleConfig:
    """Validates the settings; never raises. A bad entry is dropped and listed in
    `problems`, the rest of the settings stay in force."""
    problems: list[str] = []
    parsed_roles: dict[str, str | Target] = {}
    for role, value in _mapping(roles, "roles", problems).items():
        if role not in CONFIG_ROLES:
            problems.append(f"roles.{role}: unknown role (known: {', '.join(CONFIG_ROLES)})")
        elif isinstance(value, str) and value in TIERS:
            parsed_roles[role] = value
        else:
            try:
                target = parse_target(value) if isinstance(value, str) else None
                if target is None:
                    raise ValueError("expected a tier name or provider/model#effort")
                if (bad := _check_effort(target)) is not None:
                    raise ValueError(bad)
                parsed_roles[role] = target
            except ValueError as exc:
                problems.append(f"roles.{role}: {exc}")
    parsed_budgets: dict[str, RoleBudget] = {}
    for role, raw in _mapping(budgets, "role_budgets", problems).items():
        if role not in CONFIG_ROLES:
            problems.append(f"role_budgets.{role}: unknown role")
            continue
        fields = _mapping(raw, f"role_budgets.{role}", problems)
        kept: dict[str, float] = {}
        for key, value in fields.items():
            number = _number(value)
            integral = key != "max_tokens" or (number is not None and number == int(number))
            if key not in ("max_cost_usd", "max_tokens", "max_plan_percent"):
                problems.append(f"role_budgets.{role}.{key}: unknown field")
            elif number is None or number <= 0 or not integral:
                kind = "positive whole number" if key == "max_tokens" else "positive number"
                problems.append(f"role_budgets.{role}.{key}: expected a {kind}")
            else:
                kept[key] = number
        if kept:
            tokens = kept.get("max_tokens")
            parsed_budgets[role] = RoleBudget(
                max_cost_usd=kept.get("max_cost_usd"),
                max_tokens=int(tokens) if tokens else None,
                max_plan_percent=kept.get("max_plan_percent"),
            )
    spares: dict[str, Target] = {}
    for role, value in _mapping(fallbacks, "role_fallbacks", problems).items():
        try:
            target = parse_target(str(value))
        except ValueError as exc:
            problems.append(f"role_fallbacks.{role}: {exc}")
            continue
        if role not in ("main", *CREW_ROLES) or _check_effort(target):
            problems.append(f"role_fallbacks.{role}: not a role or not a level of the provider")
        else:
            spares[role] = target
    policy = _parse_fallback_policy(fallback_policy, problems)
    return RoleConfig(
        roles=parsed_roles,
        budgets=parsed_budgets,
        plan=_parse_plan(_mapping(plan, "plan", problems), problems),
        fallbacks=spares,
        problems=tuple(problems),
        fallback_policy=policy,
    )


def _parse_plan(raw: dict[str, Any], problems: list[str]) -> PlanConfig:
    kept: dict[str, Any] = {}
    for key, value in raw.items():
        number = _number(value)
        if key == "chatgpt":
            if isinstance(value, str) and value.strip().lower() in CHATGPT_PLANS:
                kept[key] = value.strip().lower()
            else:
                problems.append(f"plan.chatgpt: expected one of {', '.join(CHATGPT_PLANS)}")
        elif key == "opencode-go":
            if isinstance(value, str) and value.strip().lower() in live_plans.TIERS:
                kept["opencode_go"] = value.strip().lower()
            else:
                problems.append(f"plan.opencode-go: expected one of {', '.join(live_plans.TIERS)}")
        elif key not in PlanConfig.__dataclass_fields__ or key == "opencode_go":
            problems.append(f"plan.{key}: unknown field")
        elif number is None or number <= 0:
            problems.append(f"plan.{key}: expected a positive number")
        else:
            kept[key] = number
    base = PlanConfig()
    low = kept.get("step_down", base.step_down)
    mid = kept.get("cheap_only", base.cheap_only)
    high = kept.get("exhausted", base.exhausted)
    if not low < mid <= high:
        problems.append("plan: thresholds must satisfy step_down < cheap_only <= exhausted")
        for key in ("step_down", "cheap_only", "exhausted"):
            kept.pop(key, None)
    return PlanConfig(**kept)


# ------------------------------------------------------------------ quota


@dataclass(frozen=True)
class Quota:
    used: float | None  # share of the plan window used, in percent; None: unknown
    source: Source
    window: str = ""  # which window the share belongs to

    @property
    def known(self) -> bool:
        return self.used is not None


def _rank(target: Target) -> float | None:
    """One number to compare list prices; None when the price is not in the table."""
    price = pricing.price_of(pricing.price_provider(target.provider), target.model)
    return None if price is None else price.input + price.output


def pace(tier: str, quota: Quota, plan: PlanConfig) -> tuple[str | None, str]:
    """Tier after quota pacing (None: use the main model) and the reason in words."""
    used = quota.used
    if used is None:
        return tier, "kota bilinmiyor"
    if used >= plan.exhausted:
        return None, f"kota doldu: %{used:.0f}"
    if used > plan.cheap_only and tier != "cheap":
        return "cheap", f"kademe düştü: kota %{used:.0f} > %{plan.cheap_only:.0f}"
    if used > plan.step_down and tier == "strong":
        return "balanced", f"kademe düştü: kota %{used:.0f} > %{plan.step_down:.0f}"
    return tier, f"kota %{used:.0f}"


# ------------------------------------------------------------------ routing

# Share of a compaction request's input the main model reads from its prompt cache (one real run
# read 98.6%); a role model starts cold, so it pays its full input price.
CACHED_SHARE = 0.9
MIN_OBSERVATIONS = 3  # observations of a window before its rate counts
MIN_RISE = 3.0  # percentage points the window must have risen over them
REFRESH_TIMEOUT = 2.0  # seconds a turn may wait for a quota refresh
REFRESH_EVERY = 60.0  # seconds between refresh attempts, also after a failure
CHILD_FAILURES = 2  # sub-agent failures on a model before it is dropped for the session
OVERSIZE = 0.9  # a context above this share of the role model's window is not sent to it
HANDOVER_OUTPUT_RESERVE = 8192  # tokens kept free for the reply when the target max is unknown


@dataclass(frozen=True)
class Route:
    role: str
    main: Target
    target: Target | None  # None: the call stays on the main model
    action: Action
    rule: Literal["default", "configured", "override"]
    tier: str | None  # tier the policy asked for
    effective_tier: str | None  # tier after pacing
    reason: str
    quota: Quota
    fallback: str | None = None
    upgrade: bool = False  # the chosen model lists above the main model's price
    price_known: bool = True  # False: the chosen model is not in the price table
    verdict: gate.Verdict | None = None  # plan-capacity gate of the chosen model
    marks: str = ""  # numbers shown next to an explicit choice that the gate would have refused

    @property
    def model(self) -> Target:
        return self.target or self.main


@dataclass(frozen=True)
class Handover:
    """Decision for one running-leader handover: a usable target, or the reason it is skipped."""

    target: Target | None
    reason: str
    price_known: bool = True
    context_tokens: int | None = None
    code: str = ""
    crew_integrity: str = ""
    max_cost_usd: float | None = None


@dataclass(frozen=True)
class Unrouted:
    """A child that does not run on its role's model, and why. Recorded: never silent."""

    role: str
    harness: str
    code: str  # outside_harness | model_pinned | no_provider
    provider: str | None = None  # the actually pinned model, when known
    model: str | None = None


@dataclass(frozen=True)
class Acquired:
    """A resolved route plus the client to call; `llm` is None when the main model is used."""

    route: Route
    llm: LLMClient | None


@dataclass
class Spend:
    cost_usd: float = 0.0
    tokens: int = 0
    calls: int = 0


@dataclass(frozen=True)
class RoleStatus:
    role: str
    route: Route
    spent: Spend
    budget: RoleBudget | None


class RoleRouter:
    """Resolves roles to models for one chat session; it outlives agent rebuilds.

    `main` gives the current main model, `client` builds a client for another model (it may raise
    when the provider cannot be used), `ready` says whether a provider can be used, `limits` gives
    the plan windows the provider last reported, `window_of` a model's context window if known,
    `refresh` loads fresher plan windows (async, may be slow or fail)."""

    def __init__(
        self,
        config: RoleConfig,
        *,
        main: Callable[[], Target],
        client: Callable[[Target], LLMClient],
        ready: Callable[[str], tuple[bool, str]],
        limits: Callable[[], Sequence[LimitWindow]] = lambda: (),
        window_of: Callable[[Target], int | None] = lambda target: None,
        limits_of: Callable[[str], Sequence[LimitWindow]] = lambda provider: (),
        refresh: Callable[[], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.time,
        render: gate.Renderer | None = None,
        budget_store: BudgetStore | None = None,
        plan_of: Callable[[str], str] = lambda provider: "",
        held: Callable[[], Mapping[str, object]] = lambda: {},
        efforts_of: Callable[[Target], Sequence[str] | None] = lambda target: None,
        capability_of: Callable[[Target], Any | None] = lambda target: None,
    ) -> None:
        self.config = config
        self._held = held  # providers that refused for a used-up allowance
        self._store = budget_store
        self._plan_of = plan_of  # plan type of a provider ("plus", "pro"...), "" if unknown
        self._render: gate.Renderer = render or gate.PlainRenderer()
        self._main = main
        self._client = client
        self._ready = ready
        self._limits = limits
        self._limits_of = limits_of
        self._window_of = window_of
        self._efforts_of = efforts_of  # served model-level effort lists, if known
        self._capability_of = capability_of  # verified capability facts, if known
        self._refresh = refresh
        self._refresh_after = 0.0
        self._clock = clock
        self._clients: dict[Target, LLMClient] = {}
        self._broken: dict[Target, str] = {}  # a model whose call failed: not tried again
        self._child_failures: dict[Target, int] = {}  # failures that did not name the model
        self._ledger: list[tuple[float, float]] = []  # (time, USD) of every call, main included
        # Cost per model of the open task and of finished ones, kept apart by who spent it: the
        # main conversation (full tasks) or side calls and sub-agent runs (small pieces).
        self._running: dict[tuple[str, str], float] = {}  # (kind, key) -> USD
        self._tasks: dict[tuple[str, str], list[float]] = {}
        self._provider_usd: dict[str, float] = {}  # session spend per provider
        self._seen: dict[tuple[str, str], list[tuple[float, float]]] = {}  # (USD, % used)
        self._reset_of: dict[tuple[str, str], datetime | None] = {}  # last `resets_at` seen
        self.spent: dict[str, Spend] = {}
        self.session_cost = 0.0
        # An automatic leader fallback outlives one Agent (layer/style/effort rebuilds) and one
        # task; its cumulative spend lives on the session router, not on the disposable Agent.
        self._fallback_active: Target | None = None
        self._fallback_limit: float | None = None
        self._fallback_spent: float = 0.0
        self._fallback_unpriced: bool = False
        self.pending: list[HarnessIntervened] = []  # decisions the agent has yet to publish
        self.step = 0
        self._refreshing: asyncio.Task[None] | None = None

    # -- quota

    def kick_refresh(self) -> None:
        """Starts loading fresher plan windows in the background and returns at once; decisions
        read what has arrived. At most one load at a time, not again for `REFRESH_EVERY` seconds
        (a failure included): the quota then stays unknown."""
        if self._refresh is None or self._clock() < self._refresh_after:
            return
        if self._refreshing is not None and not self._refreshing.done():
            return
        self._refresh_after = self._clock() + REFRESH_EVERY
        load = self._refresh

        async def bounded() -> None:
            with contextlib.suppress(Exception):  # TimeoutError included; cancellation passes
                await asyncio.wait_for(load(), REFRESH_TIMEOUT)

        with contextlib.suppress(RuntimeError):  # no running loop: nothing to refresh on
            self._refreshing = asyncio.get_running_loop().create_task(bounded())

    async def refresh_quota(self) -> None:
        """Right before a role decision: waits for the load to finish, at most `REFRESH_TIMEOUT`."""
        self.kick_refresh()
        if self._refreshing is not None and not self._refreshing.done():
            await asyncio.wait({self._refreshing})

    def windows(self, provider: str | None = None) -> list[LimitWindow]:
        """Live plan windows of a provider (default: the main one). A window whose reset time
        has passed describes a plan period that is over."""
        now = datetime.fromtimestamp(self._clock(), UTC)
        own = provider is None or provider == self._main().provider
        seen = self._limits() if own else self._limits_of(provider or "")
        return gate.live_windows(seen, now)

    def quota(self, provider: str | None = None) -> Quota:
        """Plan state of one provider's own windows; the declared ledger only describes the
        main provider's plan."""
        windows = self.windows(provider)
        if windows:
            top = max(windows, key=lambda w: w.percent or 0.0)
            return Quota(top.percent, "provider", top.label)
        if provider is not None and provider != self._main().provider:
            return Quota(None, "unknown")
        plan = self.config.plan
        if plan.budget_usd and plan.window_hours:
            cutoff = self._clock() - plan.window_hours * 3600
            used = sum(usd for at, usd in self._ledger if at >= cutoff)
            return Quota(100 * used / plan.budget_usd, "ledger", f"{plan.window_hours:g} saat")
        return Quota(None, "unknown")

    def begin_fallback(self, target: Target, limit: float | None) -> None:
        """A leader handover switched the session to this model; start its cumulative cap."""
        self._fallback_active = target
        self._fallback_limit = limit
        self._fallback_spent = 0.0
        self._fallback_unpriced = False

    def clear_fallback(self) -> None:
        """An explicit model choice ended the automatic fallback (and its cap)."""
        self._fallback_active = None
        self._fallback_limit = None
        self._fallback_spent = 0.0
        self._fallback_unpriced = False

    def fallback_snapshot(self) -> tuple[Target | None, float | None, float, bool]:
        """State to restore after a rolled-back model switch (failed advise apply)."""
        return (
            self._fallback_active,
            self._fallback_limit,
            self._fallback_spent,
            self._fallback_unpriced,
        )

    def restore_fallback(
        self, snapshot: tuple[Target | None, float | None, float, bool]
    ) -> None:
        (
            self._fallback_active,
            self._fallback_limit,
            self._fallback_spent,
            self._fallback_unpriced,
        ) = snapshot

    def is_active_fallback(self, target: Target) -> bool:
        return (
            self._fallback_active is not None
            and target[:2] == self._fallback_active[:2]
        )

    def fallback_budget_message(self, current: Target) -> str | None:
        """Why the active cost-capped fallback cannot spend more, or None if it can."""
        if (
            not self.is_active_fallback(current)
            or self._fallback_limit is None
        ):
            return None
        limit = self._fallback_limit
        if self._fallback_unpriced:
            return (
                f"yedek lider {current.label} maliyeti ölçülemedi; "
                f"${limit:g} maliyet tavanı denetlenemiyor, görev durduruldu"
            )
        if self._fallback_spent >= limit:
            return (
                f"yedek lider {current.label} maliyet tavanı aşıldı: "
                f"${self._fallback_spent:.4f} >= ${limit:g}"
            )
        return None

    def _track_fallback(self, target: Target, cost: float | None) -> None:
        if not self.is_active_fallback(target) or self._fallback_limit is None:
            return
        if cost is None:
            self._fallback_unpriced = True
        else:
            self._fallback_spent += cost

    def _book(self, cost: float | None, target: Target | None = None, kind: str = "side") -> None:
        if target is not None:
            self._track_fallback(target, cost)
        if cost:
            self._ledger.append((self._clock(), cost))
            self.session_cost += cost
            if target is not None:
                key = (kind, gate.history_key(target.provider, target.model))
                self._running[key] = self._running.get(key, 0.0) + cost
                self._provider_usd[target.provider] = (
                    self._provider_usd.get(target.provider, 0.0) + cost
                )
                if kind == "main":
                    self._observe(target.provider)

    def record_call(
        self, cost: float | None, target: Target | None = None
    ) -> None:
        """A side call outside the roles: it counts in the session cost, not as a task sample."""
        self._book(cost, target)

    def now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), UTC)

    def close_task(self, keep: bool = True) -> None:
        """A task ended: what each model cost in it becomes history for the capacity gate.
        A cancelled or failed task (`keep` False) is not a sample of what a task costs."""
        if keep:
            for key, cost in self._running.items():
                self._tasks.setdefault(key, []).append(cost)
        self._running.clear()

    def ready(self, provider: str) -> tuple[bool, str]:
        return self._ready(provider)

    def all_history(self, kind: str = "main") -> dict[str, tuple[float, ...]]:
        return {k[1]: tuple(v) for k, v in self._tasks.items() if k[0] == kind}

    def task_history(self, target: Target, kind: str = "main") -> list[float]:
        key = (kind, gate.history_key(target.provider, target.model))
        return list(self._tasks.get(key, ()))

    # -- learned plan rates (any provider whose windows report a percentage)

    def _observe(self, provider: str) -> None:
        """Pairs this session's spend on a provider with the percent its windows report."""
        spent = self._provider_usd.get(provider, 0.0)
        for w in self.windows(provider):
            if w.percent is None:
                continue
            series = self._seen.setdefault((provider, w.label), [])
            resets = w.resets_at
            if series and (
                w.percent < series[-1][1] or resets != self._reset_of.get((provider, w.label))
            ):
                series.clear()  # the window reset: older pairs describe another period
            self._reset_of[(provider, w.label)] = resets
            if not series or w.percent != series[-1][1]:
                series.append((spent, w.percent))
                rate = self._session_rate(series)
                if rate is not None and self._store is not None:
                    period = resets.isoformat() if resets else ""
                    self._store.record(
                        provider, w.label, period, rate, self.now(), self._plan_of(provider)
                    )

    @staticmethod
    def _session_rate(series: Sequence[tuple[float, float]]) -> float | None:
        """USD per 100% from at least `MIN_OBSERVATIONS` observations that together rose by
        `MIN_RISE` percentage points."""
        if len(series) < MIN_OBSERVATIONS:
            return None
        dollars, percent = series[-1][0] - series[0][0], series[-1][1] - series[0][1]
        return 100 * dollars / percent if dollars > 0 and percent >= MIN_RISE else None

    def learned_rates(self, provider: str) -> dict[str, float]:
        """USD per 100% of each window: what this session measured, else what earlier periods
        taught (the stored median once there are enough samples)."""
        rates = (
            self._store.rates(provider, self._plan_of(provider)) if self._store is not None else {}
        )
        for (name, label), series in self._seen.items():
            rate = self._session_rate(series) if name == provider else None
            if rate is not None:
                rates[label] = rate
        return rates

    def verdict(self, target: Target, *, leader: bool = False) -> gate.Verdict:
        """The plan-capacity gate for a model against its own provider's windows. The leader
        is judged on full main-conversation tasks, a side job on its own side calls."""
        plan = self.config.plan
        return gate.judge(
            target.provider,
            target.model,
            gate.used_by_label(self.windows(target.provider)),
            gate_pct=plan.gate_window_pct,
            min_tasks=plan.min_tasks,
            history=self.task_history(target, "main" if leader else "side"),
            leader=leader,
            learned=self.learned_rates(target.provider),
        )

    def task_spend(self, target: Target, kind: str = "main") -> float:
        """Spend booked on a model in the open task; cleared by `close_task`."""
        return self._running.get((kind, gate.history_key(target.provider, target.model)), 0.0)

    def record_main(self, target: Target, usage: TokenUsage | None) -> None:
        """A main-model call; it counts against the plan like any other (the ChatGPT plan at
        the OpenAI list price, an estimate)."""
        self._book(
            pricing.cost_usd(
                pricing.price_provider(target.provider), target.model, usage, self.now()
            ),
            target,
            "main",
        )

    def record(self, acquired: Acquired, usage: TokenUsage | None) -> None:
        """What a side call used. The call that really ran is booked at its own price; only a
        call on the role's model counts in the role's tally."""
        route = acquired.route
        target = route.model  # main after a fallback or an inherit
        cost = pricing.cost_usd(
            pricing.price_provider(target.provider), target.model, usage, self.now()
        )
        self._book(cost, target)
        if acquired.llm is None:
            return
        spend = self.spent.setdefault(route.role, Spend())
        spend.calls += 1
        spend.cost_usd += cost or 0.0
        if usage is not None:
            spend.tokens += (usage.input_tokens or 0) + (usage.output_tokens or 0)

    def setting(self, role: str) -> str | Target | None:
        """The user's entry for a role; crew roles fall back to the shared `subagent` entry."""
        found = self.config.roles.get(role)
        if found is None and role in CREW_ROLES:
            return self.config.roles.get(SHARED_ROLE)
        return found

    def child_done(self, result: SubagentResult, token: Any = None) -> None:
        """A sub-agent child ended; `token` is its own launch's route (None: resumed or pinned,
        no decision was made for it). Only openhood children spend this plan. Their reported
        cost joins the ledger and, when they ran on a role model, the role's tally, with their
        tokens. A model is
        not tried again when the provider refused it, or after a second failure of any kind."""
        if result.harness != "openhood":
            return
        target: Target | None = None
        if isinstance(token, Route):
            target = token.target
        elif isinstance(token, Unrouted):
            if token.provider and token.model:
                target = Target(token.provider, token.model)
        elif token is not None:
            provider = getattr(token, "provider", None)
            model = getattr(token, "model", None)
            if provider and model:
                target = Target(provider, model)
        if target is not None:
            # A child on the active main fallback (inherit/failed/pinned route) must hit the
            # same fallback ledger; None cost is unmeasurable, not silently skipped.
            self._book(result.total_cost_usd, target)
        else:
            if result.total_cost_usd:
                self._book(result.total_cost_usd, None)
            if self._fallback_active is not None and self._fallback_limit is not None:
                # Unknown child target while a capped fallback is active: do not let it bypass.
                self._fallback_unpriced = True
        if result.total_cost_usd and isinstance(token, Route) and target is not None:
            self.spent.setdefault(token.role, Spend()).cost_usd += result.total_cost_usd
        if target is None:
            return
        if isinstance(token, Route):
            self.spent.setdefault(token.role, Spend()).tokens += result.tokens_used
        if not (result.is_error and result.subtype == "error"):
            if result.subtype == "success":
                self._child_failures.pop(target, None)
            return
        failures = self._child_failures[target] = self._child_failures.get(target, 0) + 1
        if result.error_kind == PROVIDER_ERROR or failures >= CHILD_FAILURES:
            self._broken[target] = "sub-agent failed on it"

    # -- decisions

    def resolve(self, role: str, context_tokens: int | None = None) -> Route:
        """The decision for a role at this moment; pure (no event, no client).

        context_tokens: size of the context the call would carry, if known."""
        route = self._route(role, context_tokens)
        out = route.model.provider
        if role not in CREW_ROLES or out not in self._held():
            return route
        spare = self.fallback_for(role) or self.fallback_for("main", needs=_NEEDS.get(role))
        if spare is None:
            return route
        note = self._render.note("quota_fallback", out)
        return Route(
            role, route.main, spare, "route", route.rule, route.tier, None, note, route.quota,
            price_known=_rank(spare) is not None,
        )  # fmt: skip

    def fallback_for(self, role: str, *, needs: str | None = None) -> Target | None:
        """The stored stand-in of a role that can run now. A running leader handover uses
        `handover_target` below."""
        spare = self.config.fallbacks.get(role)
        needs = needs or _NEEDS.get(role)
        if (
            spare is None
            or spare.provider in self._held()
            or spare in self._broken
            or not self._ready(spare.provider)[0]
            or (needs is not None and _takes(spare, needs) is False)
        ):
            return None
        return spare

    def _supported_efforts(self, target: Target) -> tuple[str, ...]:
        """Effort levels one target really serves: provider ladder plus model-level lists."""
        from openhood.core import effort_policy

        facts = pricing.live_facts(target.provider, target.model)
        live = list(facts.efforts) if facts is not None and facts.efforts else None
        served = self._efforts_of(target)
        return effort_policy.supported_efforts(target.provider, live, served)

    def _crew_target(self, role: str) -> Target | None:
        """Only a role explicitly present in the crew config counts; an unset role must not
        inherit a default/shared route and masquerade as a configured reviewer/worker."""
        raw = self.config.roles.get(role)
        if raw is None:
            return None
        if isinstance(raw, Target):
            return raw
        try:
            return self.resolve(role).model
        except Exception:
            return None

    def _crew_integrity(self, leader: Target) -> tuple[str, str]:
        """(status, conflict reason) for the new leader against the current crew config."""
        try:
            from openhood.core.crew_proposal import family

            reviewer = self._crew_target("reviewer")
            if reviewer is not None and family(leader.model) == family(reviewer.model):
                kind = family(leader.model)
                return (
                    "conflict",
                    f"kadro bütünlüğü bozulur: yeni lider {leader.label} denetçiyle aynı "
                    f"model ailesinde ({kind})",
                )
            worker = self._crew_target("worker")
            if worker is None:
                return "unverified", ""
            leader_facts = self._capability_of(leader)
            worker_facts = self._capability_of(worker)
            if leader_facts is None or worker_facts is None:
                return "unverified", ""
            leader_core, worker_core = leader_facts.core_score(), worker_facts.core_score()
            if leader_core is None or worker_core is None:
                return "unverified", ""
            if leader_core < worker_core:
                return (
                    "conflict",
                    f"kadro bütünlüğü bozulur: yeni lider {leader.label} işçi "
                    f"{worker.label} kadar güçlü değil "
                    f"(çekirdek {leader_core:.0f} < {worker_core:.0f})",
                )
            return "verified", ""
        except Exception:
            return "unverified", ""

    def handover_target(
        self,
        current: Target,
        *,
        context_tokens: int | None = None,
        needs: str | Iterable[str] | None = None,
        supports_tools: bool | None = None,
    ) -> Handover:
        """The stored `main` spare when policy and safety gates allow it, else why not.

        The stored spare alone never authorizes a handover: the explicit policy must be
        enabled, cross-provider data and metered spend each need consent, metered targets
        need a positive bounded cost, and the target's effort, context window, input and
        tool support and crew integrity must be verified.
        """
        spare = self.config.fallbacks.get("main")
        if spare is None:
            return Handover(
                None, "yedek lider tanımlı değil", context_tokens=context_tokens, code="no_spare"
            )
        if spare[:2] == current[:2]:
            return Handover(
                None,
                f"yedek lider ana modelle aynı: {spare.label}",
                context_tokens=context_tokens,
                code="same_target",
            )
        if spare.provider == current.provider:
            return Handover(
                None,
                f"yedek lider ana modelle aynı sağlayıcıda: {spare.label}",
                context_tokens=context_tokens,
                code="same_provider",
            )
        if spare.provider not in PROVIDERS:
            return Handover(
                None,
                f"bilinmeyen sağlayıcı: {spare.provider}",
                context_tokens=context_tokens,
                code="unknown_provider",
            )
        if spare.provider in self._held():
            return Handover(
                None,
                f"{spare.provider} şu an kullanılamıyor: kotası doldu",
                context_tokens=context_tokens,
                code="held",
            )
        if spare in self._broken:
            return Handover(
                None,
                f"{spare.label} daha önce başarısız: {self._broken[spare]}",
                context_tokens=context_tokens,
                code="broken",
            )
        ok, missing = self._ready(spare.provider)
        if not ok:
            why = f"{spare.provider} hazır değil" + (f": {missing}" if missing else "")
            return Handover(None, why, context_tokens=context_tokens, code="unready")
        policy = self.config.fallback_policy
        if not policy.enabled:
            return Handover(
                None,
                "otomatik lider devri politikası kapalı",
                context_tokens=context_tokens,
                code="policy_disabled",
            )
        if spare.provider != current.provider and not policy.allow_cross_provider_data:
            return Handover(
                None,
                "sağlayıcılar arası veri aktarımına izin verilmemiş",
                context_tokens=context_tokens,
                code="data_transfer_not_allowed",
            )
        billing = plan_table.active().table.kind_of(spare.provider)
        metered = billing not in ("subscription", "local")
        if metered and not policy.allow_metered:
            return Handover(
                None,
                "ölçümlü yedek model için harcama izni verilmemiş",
                context_tokens=context_tokens,
                code="metered_not_allowed",
            )
        if metered and (policy.max_cost_usd is None or policy.max_cost_usd <= 0):
            return Handover(
                None,
                "ölçümlü yedek için pozitif görev maliyet tavanı gerekli",
                context_tokens=context_tokens,
                code="cost_limit_missing",
            )
        priced = _rank(spare) is not None
        if (metered or policy.max_cost_usd is not None) and not priced:
            return Handover(
                None,
                f"{spare.label} fiyatı bilinmiyor; maliyet tavanı uygulanamaz",
                price_known=False,
                context_tokens=context_tokens,
                code="price_unknown",
            )
        if (bad := _check_effort(spare)) is not None:
            return Handover(
                None,
                f"{spare.label}: {bad}",
                context_tokens=context_tokens,
                code="unsupported_effort",
            )
        if spare.effort:
            levels = self._supported_efforts(spare)
            if not levels:
                return Handover(
                    None,
                    f"{spare.label}: desteklenen effort seviyeleri bilinmiyor",
                    context_tokens=context_tokens,
                    code="unsupported_effort",
                )
            if spare.effort.strip().casefold() not in {e.casefold() for e in levels}:
                return Handover(
                    None,
                    f"{spare.label}: effort '{spare.effort}' desteklenmiyor "
                    f"(desteklenen: {', '.join(levels)})",
                    context_tokens=context_tokens,
                    code="unsupported_effort",
                )
        if supports_tools is False or pricing.tool_call(spare.provider, spare.model) is False:
            return Handover(
                None,
                f"{spare.label} araç çağıramıyor",
                context_tokens=context_tokens,
                code="no_tools",
            )
        required = {needs} if isinstance(needs, str) else set(needs or ())
        for kind in sorted(required):
            if _takes(spare, kind) is False:
                return Handover(
                    None,
                    f"{spare.label} {kind} girdisini almıyor",
                    context_tokens=context_tokens,
                    code="needs_input",
                )
        window = self._window_of(spare)
        if not window or window <= 0:
            return Handover(
                None,
                f"bağlam penceresi bilinmiyor: {spare.label}",
                context_tokens=context_tokens,
                code="unknown_context",
            )
        if context_tokens is None or context_tokens <= 0:
            return Handover(
                None,
                "bağlam boyutu tahmin edilemedi",
                context_tokens=context_tokens,
                code="unknown_context",
            )
        if context_tokens > window * OVERSIZE:
            return Handover(
                None,
                f"bağlam {spare.label} penceresine sığmaz",
                context_tokens=context_tokens,
                code="context_too_small",
            )
        crew_status, crew_reason = self._crew_integrity(spare)
        if crew_status == "conflict":
            return Handover(
                None,
                crew_reason,
                context_tokens=context_tokens,
                code="crew_conflict",
                crew_integrity=crew_status,
            )
        return Handover(
            spare,
            f"{spare.label} yedek lider",
            price_known=priced,
            context_tokens=context_tokens,
            code="handover",
            crew_integrity=crew_status,
            max_cost_usd=policy.max_cost_usd,
        )

    def mark_broken(self, target: Target, reason: str) -> None:
        """A model failed: the router does not route to it again this session."""
        text = " ".join(str(reason).split())[:160]
        self._broken[target] = text or "başarısız"

    def _route(self, role: str, context_tokens: int | None) -> Route:
        if role not in ROLES:
            raise ValueError(f"unknown role: {role}")
        refresh_profiles()
        main = self._main()
        plan = self.config.plan
        setting = self.setting(role)
        explicit = setting if isinstance(setting, Target) else None
        # An explicit role on another provider is paced against that provider's own quota.
        quota = self.quota(explicit.provider if explicit else None)
        rule: Literal["default", "configured", "override"] = (
            "override" if explicit else "configured" if setting else "default"
        )
        tier = None if explicit else (setting if isinstance(setting, str) else DEFAULT_TIERS[role])

        def stay(action: Action, reason: str, fallback: str | None = None) -> Route:
            return Route(role, main, None, action, rule, tier, None, reason, quota, fallback)

        def judge(candidate: Target, effective: str | None, reason: str) -> Route:
            return self._judge(role, main, candidate, rule, tier, effective, reason, quota,
                               explicit, context_tokens)  # fmt: skip

        if quota.used is not None and quota.used >= plan.exhausted:
            why = f"kota doldu: %{quota.used:.0f}"
            return stay("fallback", why, why)
        if explicit is not None:
            return self._marked(judge(explicit, tier, "kullanıcı ataması"))
        assert tier is not None
        effective, paced = pace(tier, quota, plan)
        profile = PROFILES.get(main.provider, {})
        model = profile.get(effective or "")
        if effective is None or model is None:
            found = stay("inherit", f"{main.provider} için {tier} profili yok")
        else:
            found = judge(
                Target(main.provider, model, None), effective, f"kademe {effective}, {paced}"
            )

        def others() -> list[Route]:
            """The provider's other tier models that pass every gate, strongest first."""
            top = quota.used is None or quota.used <= plan.step_down
            routes = [
                judge(Target(main.provider, profile[t], None), t, f"kademe {t}, {paced}")
                for t in TIERS
                if t in profile and profile[t] != model and (t != "strong" or top)
            ]
            return [r for r in routes if r.target is not None]

        if role in _NEEDS:
            return self._with_input(found, _NEEDS[role], others, stay)
        if role == "reviewer":
            return self._unlike_worker(found, others, stay)
        return found

    def _judge(
        self,
        role: str,
        main: Target,
        candidate: Target,
        rule: Literal["default", "configured", "override"],
        tier: str | None,
        effective: str | None,
        reason: str,
        quota: Quota,
        explicit: Target | None,
        context_tokens: int | None,
    ) -> Route:
        """Whether one candidate may take the role: the gates, in order."""
        plan = self.config.plan

        def stay(action: Action, reason: str, fallback: str | None = None) -> Route:
            return Route(role, main, None, action, rule, tier, None, reason, quota, fallback)

        other_effort = explicit is not None and explicit.effort not in (None, main.effort)
        if candidate[:2] == main[:2] and not other_effort:
            return stay("inherit", "ana modelle aynı")
        if explicit is None and plans.trains(candidate.provider, candidate.model):
            return stay("inherit", f"{candidate.label} istemleri eğitimde kullanır")
        if candidate in self._broken:
            why = f"{candidate.label} çağrısı daha önce başarısız: {self._broken[candidate]}"
            return stay("fallback", why, why)
        priced = _rank(candidate) is not None
        if not priced and explicit is None:
            why = f"{candidate.label} fiyatı bilinmiyor"
            return stay("fallback", why, why)
        if candidate.provider != main.provider:
            ok, missing = self._ready(candidate.provider)
            if not ok:
                why = f"{candidate.provider} hazır değil: {missing}"
                return stay("fallback", why, why)
        window = self._window_of(candidate)
        if context_tokens and window and context_tokens > window * OVERSIZE:
            return stay("inherit", f"bağlam {candidate.label} penceresine sığmaz")
        verdict = self.verdict(candidate)
        if not verdict.ok and explicit is None:
            return stay("inherit", self._render.refused(candidate.label, verdict))
        marks = self._render.marks(verdict) if explicit is not None else ""
        a, b = _rank(candidate), _rank(main)
        upgrade = a is not None and b is not None and a > b
        # A top tier on a main model of unknown price may well be an upgrade: gate it like one.
        gated = upgrade or (b is None and effective == "strong")
        if explicit is None:
            if gated and not (quota.used is not None and quota.used <= plan.step_down):
                state = "kota bilinmiyor" if quota.used is None else f"kota %{quota.used:.0f}"
                return stay(
                    "inherit", f"kademe {effective} ana modelden pahalı, {state} → ana model"
                )
            if role == "compact" and not _cheaper_cold(candidate, main, context_tokens):
                return stay("inherit", "özet girdisi ana modelde önbellekten daha ucuz okunur")
        over = self._over_budget(role, candidate, quota)
        if over:
            return stay("fallback", over, over)
        return Route(
            role, main, candidate, "route", rule, tier, effective, reason, quota,
            None, upgrade, priced, verdict, marks,
        )  # fmt: skip

    def _with_input(
        self,
        route: Route,
        kind: str,
        others: Callable[[], list[Route]],
        stay: Callable[[Action, str], Route],
    ) -> Route:
        """A role that needs an input type: never a model known not to take it, if one does."""
        if _takes(route.model, kind) is not False:
            return route
        note = self._render.note(f"needs_{kind}", route.model.label)
        for other in others():
            if _takes(other.model, kind):
                return replace(other, reason=f"{other.reason} · {note}")
        kept = stay("inherit", note)
        return kept if _takes(kept.model, kind) is not False else replace(route, reason=note)

    def _unlike_worker(
        self,
        route: Route,
        others: Callable[[], list[Route]],
        stay: Callable[[Action, str], Route],
    ) -> Route:
        """A review by the model that did the work sees less: another one, if there is one."""
        worker = pricing.base_id(self.resolve("worker").model.model)
        if pricing.base_id(route.model.model) != worker:
            return route
        note = self._render.note("reviewer_differs", "")
        if pricing.base_id(route.main.model) != worker:
            return stay("inherit", note)
        for other in others():
            if pricing.base_id(other.model.model) != worker:
                return replace(other, reason=f"{other.reason} · {note}")
        return route

    def _marked(self, route: Route) -> Route:
        """An explicit choice stands; what the role misses in it is said."""
        kind = _NEEDS.get(route.role)
        if kind is None or _takes(route.model, kind) is not False:
            return route
        note = self._render.note(f"needs_{kind}", route.model.label)
        return replace(route, reason=f"{route.reason} · {note}")

    def _over_budget(self, role: str, target: Target, quota: Quota) -> str | None:
        budget = self.config.budgets.get(role)
        spend = self.spent.get(role, Spend())
        if budget is None and role in CREW_ROLES:  # the shared cap counts them together
            budget = self.config.budgets.get(SHARED_ROLE)
            shared = [
                self.spent.get(r, Spend()) for r in CREW_ROLES if r not in self.config.budgets
            ]
            spend = Spend(sum(s.cost_usd for s in shared), sum(s.tokens for s in shared))
        if budget is None:
            return None
        if budget.max_cost_usd is not None:
            if _rank(target) is None:
                return f"{target.label} fiyatı bilinmiyor, maliyet tavanı uygulanamaz"
            if spend.cost_usd >= budget.max_cost_usd:
                return f"rol bütçesi doldu: ${spend.cost_usd:.4f} >= ${budget.max_cost_usd:g}"
        if budget.max_tokens is not None and spend.tokens >= budget.max_tokens:
            return f"rol bütçesi doldu: {spend.tokens} >= {budget.max_tokens} token"
        if budget.max_plan_percent is not None:
            if quota.used is None:
                return "kota bilinmiyor, kota tavanı uygulanamaz"
            if quota.used >= budget.max_plan_percent:
                return f"kota %{quota.used:.0f} >= rol tavanı %{budget.max_plan_percent:g}"
        return None

    def acquire(self, role: str, context_tokens: int | None = None) -> Acquired:
        """`decide` plus the client to call. A client that cannot be built (key missing, unknown
        model) is a fallback to main, recorded."""
        route = self.resolve(role, context_tokens)
        llm: LLMClient | None = None
        if route.target is not None:
            try:
                llm = self._clients.get(route.target) or self._client(route.target)
            except Exception as exc:  # any adapter error: the role must never stop the work
                why = f"{route.target.label} istemcisi kurulamadı: {exc}"
                self._broken[route.target] = str(exc)[:120]
                route = _to_main(route, why)
            else:
                self._clients[route.target] = llm
        self.pending.append(self.event(route))
        return Acquired(route, llm)

    def failed(self, acquired: Acquired, error: BaseException) -> Acquired:
        """The role's call failed: this model is not tried again. Returns what the retry on the
        main model must be booked as."""
        target = acquired.route.target
        text = " ".join((str(error) or type(error).__name__).split())[:160]
        if target is not None:
            self._broken[target] = text
        why = f"{acquired.route.model.label} çağrısı başarısız, ana modele dönüldü: {text}"
        route = _to_main(acquired.route, why)
        self.pending.append(self.event(route))
        return Acquired(route, None)

    def take_events(self) -> list[HarnessIntervened]:
        events, self.pending = self.pending, []
        return events

    def subagent_launch(self, harness: str, role: str = "worker") -> Launch:
        """The decision for a fresh openhood child: CLI flags for the role's model (the main
        model when the role stays on it) and the route as its token. No client is built here,
        and the event is queued by `subagent_started` only once the child really started. Another
        harness runs on its own model, which is recorded."""
        if harness != "openhood":
            return self.unrouted(harness, role, "outside_harness")
        self.kick_refresh()
        route = self.resolve(role)
        chosen = route.model
        if chosen.provider not in PROVIDERS:  # nothing the child could be told
            return self.unrouted(harness, role, "no_provider")
        flags = ["-m", chosen.label]
        if chosen.effort:
            flags += ["--effort", chosen.effort]
        return Launch(flags, route, chosen.provider, chosen.model, chosen.effort)

    @staticmethod
    def unrouted(harness: str, role: str, code: str) -> Launch:
        """A launch the role map does not decide; `subagent_started` records it."""
        return Launch([], Unrouted(role, harness, code))

    def subagent_started(self, token: Any) -> None:
        if isinstance(token, Route):
            self.pending.append(self.event(token))
        elif isinstance(token, Unrouted):
            self.pending.append(
                HarnessIntervened(
                    step=self.step,
                    layer=LAYER,
                    action="unrouted",
                    summary=self._render.note(token.code, token.harness),
                    data={"role": token.role, "harness": token.harness, "code": token.code},
                    timestamp=datetime.now(UTC),
                )
            )

    def event(self, route: Route) -> HarnessIntervened:
        target = route.model
        used = route.quota.used
        quota_text = (
            f"kota %{used:.0f} ({route.quota.source})" if used is not None else "kota bilinmiyor"
        )
        tier = f" [{route.effective_tier or route.tier}]" if route.tier else ""
        where = f"{target.label}{tier}" if route.action == "route" else "ana model"
        marks = (
            (" · ana modelden pahalı" if route.upgrade else "")
            + (" · fiyat bilinmiyor" if not route.price_known else "")
            + (f" · {route.marks}" if route.marks else "")
        )
        cap = route.verdict.capacity if route.verdict else None
        return HarnessIntervened(
            step=self.step,
            layer=LAYER,
            action=route.action,
            summary=f"{route.role} → {where} · {quota_text} · {route.reason}{marks}",
            data={
                "role": route.role,
                "tier": route.effective_tier,
                "requested_tier": route.tier,
                "rule": route.rule,
                "provider": target.provider,
                "model": target.model,
                "effort": target.effort,
                "main": route.main.label,
                "upgrade": route.upgrade,
                "price_known": route.price_known,
                "quota_used": used,
                "quota_source": route.quota.source,
                "quota_provider": target.provider,
                "marks": route.marks,
                "month_pct": cap.month_pct if cap else None,
                "task_estimated": cap.estimated if cap else None,
                "reason": route.reason,
                "fallback": route.fallback,
            },
            timestamp=datetime.now(UTC),
        )

    # -- status

    def describe(self) -> list[RoleStatus]:
        return [
            RoleStatus(
                role,
                self.resolve(role),
                self.spent.get(role, Spend()),
                self.config.budgets.get(role),
            )
            for role in ROLES
        ]

    async def aclose(self) -> None:
        task, self._refreshing = self._refreshing, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for client in self._clients.values():
            closer = getattr(client, "aclose", None)
            if closer is not None:
                with contextlib.suppress(Exception):  # a failed close never matters
                    await closer()
        self._clients.clear()


def _takes(target: Target, kind: str) -> bool | None:
    """Whether a model takes this input type; None: unknown."""
    found = pricing.input_types(target.provider, target.model)
    return None if found is None else kind in found


def _to_main(route: Route, why: str) -> Route:
    return Route(
        route.role, route.main, None, "fallback", route.rule, route.tier, None, why,
        route.quota, why,
    )  # fmt: skip


def _cheaper_cold(candidate: Target, main: Target, tokens: int | None = None) -> bool:
    """Whether a summary request costs less on the candidate (cold cache, full input price) than
    on main (mostly cache reads). Unknown main price: nothing to compare, allowed."""
    cand = pricing.price_at(pricing.price_provider(candidate.provider), candidate.model, tokens)
    base = pricing.price_at(pricing.price_provider(main.provider), main.model, tokens)
    if cand is None or base is None:
        return True
    return cand.input < CACHED_SHARE * base.cached + (1 - CACHED_SHARE) * base.input


def portable(history: Sequence[Any]) -> list[Any]:
    """History without what only the main model's provider can read back: signed reasoning
    blocks. Another model gets the plain messages."""
    return [
        m.model_copy(update={"provider_data": None, "reasoning": ""})
        if isinstance(m, AssistantMessage)
        else m
        for m in history
    ]
