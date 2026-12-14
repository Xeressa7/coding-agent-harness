"""Model roles (anatomy layer `model_roles`): each well-separated job can run on its own model.

This is a role map, not a router. The harness never picks a model from the prompt and never
switches the main model: a switch point is only where a fresh context starts anyway (a
compaction summary, a prompt refinement, a sub-agent launch). The routing is plain code, no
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

import contextlib
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, NamedTuple

from openhood.core.events import HarnessIntervened
from openhood.llm import pricing
from openhood.llm.base import LLMClient
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import PROVIDERS
from openhood.messages import AssistantMessage, TokenUsage

LAYER = "model_roles"
ROLES = ("compact", "refine", "subagent")  # `main` is the conversation model: never remapped
TIERS = ("strong", "balanced", "cheap")
# Without user config the layer still follows this policy (the layer itself is off by default).
DEFAULT_TIERS: dict[str, str] = {"compact": "cheap", "refine": "cheap", "subagent": "balanced"}

# Plan profiles: which model fills each tier on a provider. Data, easy to edit. A provider or
# tier that is missing here has no profile: the role stays on the main model. Ids come from
# models.dev (see llm/pricing.py); only models with a known price may be listed.
PROFILES: dict[str, dict[str, str]] = {
    "opencode-go": {
        "strong": "kimi-k3.1-pro",
        "balanced": "deepseek-v4-pro",
        "cheap": "deepseek-v4.1-flash",
    },
    "chatgpt": {"strong": "gpt-6.3-astra", "balanced": "gpt-6.2-sol", "cheap": "gpt-6-luna"},
    "openai": {"strong": "gpt-6.3-astra", "balanced": "gpt-6.2-sol", "cheap": "gpt-6-luna"},
    "anthropic": {
        "strong": "claude-opus-5-5",
        "balanced": "claude-sonnet-5-5",
        "cheap": "claude-haiku-5-5",
    },
    "deepseek": {
        "strong": "deepseek-v4-pro",
        "balanced": "deepseek-v4-pro",
        "cheap": "deepseek-v4-flash",
    },
}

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


@dataclass(frozen=True)
class RoleBudget:
    """Session cap of one role; reaching it sends the role to the main model."""

    max_cost_usd: float | None = None
    max_tokens: int | None = None
    max_plan_percent: float | None = None  # the plan's used share at which the role stops


@dataclass(frozen=True)
class RoleConfig:
    roles: Mapping[str, str | Target] = field(default_factory=lambda: {})
    budgets: Mapping[str, RoleBudget] = field(default_factory=lambda: {})
    plan: PlanConfig = field(default_factory=PlanConfig)
    problems: tuple[str, ...] = ()  # rejected entries; they are ignored, never half-applied


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def parse_config(
    roles: Mapping[str, str] | None = None,
    budgets: Mapping[str, Mapping[str, Any]] | None = None,
    plan: Mapping[str, Any] | None = None,
) -> RoleConfig:
    """Validates the three settings. A bad entry is dropped and listed in `problems`."""
    problems: list[str] = []
    parsed_roles: dict[str, str | Target] = {}
    for role, value in (roles or {}).items():
        if role not in ROLES:
            problems.append(f"roles.{role}: unknown role (known: {', '.join(ROLES)})")
        elif value in TIERS:
            parsed_roles[role] = value
        else:
            try:
                parsed_roles[role] = parse_target(value)
            except ValueError as exc:
                problems.append(f"roles.{role}: {exc}")
    parsed_budgets: dict[str, RoleBudget] = {}
    for role, raw in (budgets or {}).items():
        unknown = set(raw) - {"max_cost_usd", "max_tokens", "max_plan_percent"}
        numbers = {key: _number(raw.get(key)) for key in raw if key not in unknown}
        if role not in ROLES or unknown or any(n is None or n <= 0 for n in numbers.values()):
            problems.append(f"role_budgets.{role}: unknown role/field or a non-positive number")
            continue
        tokens = numbers.get("max_tokens")
        parsed_budgets[role] = RoleBudget(
            max_cost_usd=numbers.get("max_cost_usd"),
            max_tokens=int(tokens) if tokens else None,
            max_plan_percent=numbers.get("max_plan_percent"),
        )
    plan_config = PlanConfig()
    if plan:
        fields = {"window_hours", "budget_usd", "step_down", "cheap_only", "exhausted"}
        values = {key: _number(value) for key, value in plan.items() if key in fields}
        ordered = (
            values.get("step_down", plan_config.step_down)
            < values.get("cheap_only", plan_config.cheap_only)
            <= values.get("exhausted", plan_config.exhausted)
        )
        if set(plan) - fields or any(v is None or v <= 0 for v in values.values()) or not ordered:
            problems.append("plan: unknown field, non-positive number or thresholds out of order")
        else:
            plan_config = PlanConfig(**{k: v for k, v in values.items() if v is not None})
    return RoleConfig(parsed_roles, parsed_budgets, plan_config, tuple(problems))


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

    @property
    def model(self) -> Target:
        return self.target or self.main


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
    the plan windows the provider last reported."""

    def __init__(
        self,
        config: RoleConfig,
        *,
        main: Callable[[], Target],
        client: Callable[[Target], LLMClient],
        ready: Callable[[str], tuple[bool, str]],
        limits: Callable[[], Sequence[LimitWindow]] = lambda: (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._main = main
        self._client = client
        self._ready = ready
        self._limits = limits
        self._clock = clock
        self._clients: dict[Target, LLMClient] = {}
        self._broken: dict[Target, str] = {}  # a model whose call failed: not tried again
        self._ledger: list[tuple[float, float]] = []  # (time, USD) of every call, main included
        self.spent: dict[str, Spend] = {}
        self.session_cost = 0.0
        self.pending: list[HarnessIntervened] = []  # decisions the agent has yet to publish
        self.step = 0

    # -- quota

    def quota(self) -> Quota:
        windows = [w for w in self._limits() if w.percent is not None]
        if windows:
            top = max(windows, key=lambda w: w.percent or 0.0)
            return Quota(top.percent, "provider", top.label)
        plan = self.config.plan
        if plan.budget_usd and plan.window_hours:
            cutoff = self._clock() - plan.window_hours * 3600
            used = sum(usd for at, usd in self._ledger if at >= cutoff)
            return Quota(100 * used / plan.budget_usd, "ledger", f"{plan.window_hours:g} saat")
        return Quota(None, "unknown")

    def _book(self, cost: float | None) -> None:
        if cost:
            self._ledger.append((self._clock(), cost))
            self.session_cost += cost

    def record_main(self, cost_usd: float | None) -> None:
        """A main-model call; it counts against the plan like any other."""
        self._book(cost_usd)

    def record(self, acquired: Acquired, usage: TokenUsage | None) -> None:
        """What a role call used: the role's tally, the plan ledger, the session total."""
        route = acquired.route
        target = route.model
        cost = pricing.cost_usd(pricing.price_provider(target.provider), target.model, usage)
        self._book(cost)
        spend = self.spent.setdefault(route.role, Spend())
        spend.calls += 1
        if acquired.llm is not None:
            spend.cost_usd += cost or 0.0
            if usage is not None:
                spend.tokens += (usage.input_tokens or 0) + (usage.output_tokens or 0)

    # -- decisions

    def resolve(self, role: str) -> Route:
        """The decision for a role at this moment; pure (no event, no client)."""
        if role not in ROLES:
            raise ValueError(f"unknown role: {role}")
        main = self._main()
        quota = self.quota()
        plan = self.config.plan
        setting = self.config.roles.get(role)
        explicit = setting if isinstance(setting, Target) else None
        rule: Literal["default", "configured", "override"] = (
            "override" if explicit else "configured" if setting else "default"
        )
        tier = None if explicit else (setting if isinstance(setting, str) else DEFAULT_TIERS[role])

        def stay(action: Action, reason: str, fallback: str | None = None) -> Route:
            return Route(role, main, None, action, rule, tier, None, reason, quota, fallback)

        if quota.used is not None and quota.used >= plan.exhausted:
            why = f"kota doldu: %{quota.used:.0f}"
            return stay("fallback", why, why)
        effective = tier
        if explicit is not None:
            candidate, reason = explicit, "kullanıcı ataması"
        else:
            assert tier is not None
            effective, reason = pace(tier, quota, plan)
            model = PROFILES.get(main.provider, {}).get(effective or "")
            if effective is None or model is None:
                return stay("inherit", f"{main.provider} için {tier} profili yok")
            candidate = Target(main.provider, model, None)
            reason = f"kademe {effective}, {reason}"
        if candidate.provider == main.provider and candidate.model == main.model:
            return stay("inherit", "ana modelle aynı")
        if candidate in self._broken:
            why = f"{candidate.label} çağrısı daha önce başarısız: {self._broken[candidate]}"
            return stay("fallback", why, why)
        if _rank(candidate) is None and explicit is None:
            why = f"{candidate.label} fiyatı bilinmiyor"
            return stay("fallback", why, why)
        if candidate.provider != main.provider:
            ok, missing = self._ready(candidate.provider)
            if not ok:
                why = f"{candidate.provider} hazır değil: {missing}"
                return stay("fallback", why, why)
        over = self._over_budget(role, candidate, quota)
        if over:
            return stay("fallback", over, over)
        a, b = _rank(candidate), _rank(main)
        upgrade = a is not None and b is not None and a > b
        return Route(
            role, main, candidate, "route", rule, tier, effective, reason, quota, None, upgrade
        )

    def _over_budget(self, role: str, target: Target, quota: Quota) -> str | None:
        budget = self.config.budgets.get(role)
        if budget is None:
            return None
        spend = self.spent.get(role, Spend())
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

    def acquire(self, role: str) -> Acquired:
        """Resolves a role and builds its client; the decision is queued as an event.

        A client that cannot be built (key missing, unknown model) is a fallback to main."""
        route = self.resolve(role)
        llm: LLMClient | None = None
        if route.target is not None:
            try:
                llm = self._clients.get(route.target) or self._client(route.target)
            except Exception as exc:  # any adapter error: the role must never stop the work
                why = f"{route.target.label} istemcisi kurulamadı: {exc}"
                self._broken[route.target] = str(exc)[:120]
                route = Route(
                    role,
                    route.main,
                    None,
                    "fallback",
                    route.rule,
                    route.tier,
                    None,
                    why,
                    route.quota,
                    why,
                )
            else:
                self._clients[route.target] = llm
        acquired = Acquired(route, llm)
        self.pending.append(self.event(route))
        return acquired

    def failed(self, acquired: Acquired, error: BaseException) -> None:
        """The role's call failed: this model is not tried again; the caller retries on main."""
        target = acquired.route.target
        text = " ".join((str(error) or type(error).__name__).split())[:160]
        if target is not None:
            self._broken[target] = text
        why = f"{acquired.route.model.label} çağrısı başarısız, ana modele dönüldü: {text}"
        self.pending.append(
            self.event(
                Route(
                    acquired.route.role,
                    acquired.route.main,
                    None,
                    "fallback",
                    acquired.route.rule,
                    acquired.route.tier,
                    None,
                    why,
                    acquired.route.quota,
                    why,
                )
            )
        )

    def take_events(self) -> list[HarnessIntervened]:
        events, self.pending = self.pending, []
        return events

    def event(self, route: Route) -> HarnessIntervened:
        target = route.model
        used = route.quota.used
        quota_text = (
            f"kota %{used:.0f} ({route.quota.source})" if used is not None else "kota bilinmiyor"
        )
        arrow = "↑ " if route.upgrade else ""
        tier = f" [{route.effective_tier or route.tier}]" if route.tier else ""
        where = f"{arrow}{target.label}{tier}" if route.action == "route" else "ana model"
        return HarnessIntervened(
            step=self.step,
            layer=LAYER,
            action=route.action,
            summary=f"{route.role} → {where} · {quota_text} · {route.reason}",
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
                "quota_used": used,
                "quota_source": route.quota.source,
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
        for client in self._clients.values():
            closer = getattr(client, "aclose", None)
            if closer is not None:
                with contextlib.suppress(Exception):  # a failed close never matters
                    await closer()
        self._clients.clear()


def portable(history: Sequence[Any]) -> list[Any]:
    """History without what only the main model's provider can read back: signed reasoning
    blocks. Another model gets the plain messages."""
    return [
        m.model_copy(update={"provider_data": None, "reasoning": ""})
        if isinstance(m, AssistantMessage)
        else m
        for m in history
    ]
