"""Isolated scenario world over the real provider/plan/pricing globals.

`world(scenario)` snapshots every global the scenario overlay touches, applies synthetic
providers, plan rows, live plan facts and role profiles, and restores everything in `finally`.
No file, network or home-directory write happens. The world is not thread-safe: use one at a
time per process.
"""

from __future__ import annotations

import copy
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from openhood.core import crew_proposal, roles
from openhood.llm import live_plans, plan_table, plans, pricing, providers
from openhood.llm.base import LLMClient
from openhood.llm.limits import LimitWindow
from openhood.messages import TokenUsage
from openhood.scenario import build as builder
from openhood.scenario.schema import (
    ModelSpec,
    ProviderProfile,
    Scenario,
    load_models,
    load_providers,
)


class _Snapshot:
    def __init__(self) -> None:
        self.providers: dict[str, Any] = dict(providers.PROVIDERS)
        self.table: plan_table.Loaded = plan_table.active()
        self.allowance: dict[str, dict[str, float]] = copy.deepcopy(plans.ALLOWANCE_USD)
        self.fraction: dict[str, float] = dict(plans.WINDOW_FRACTION)
        self.profiles: dict[str, dict[str, str]] = copy.deepcopy(roles.PROFILES)
        self.derived_from: int = roles._derived_from  # pyright: ignore[reportPrivateUsage]
        self.facts: dict[str, dict[str, live_plans.PlanFacts]] = {
            p: dict(facts)
            for p, facts in live_plans._facts.items()  # pyright: ignore[reportPrivateUsage]
        }
        self.entries: dict[str, list[dict[str, Any]]] = copy.deepcopy(
            live_plans._entries  # pyright: ignore[reportPrivateUsage]
        )
        self.fetched: dict[str, float] = dict(
            live_plans._fetched  # pyright: ignore[reportPrivateUsage]
        )
        self.tier: str = live_plans.tier()
        self.path = live_plans._path  # pyright: ignore[reportPrivateUsage]
        self.generation: int = live_plans.generation()
        self.meta: dict[tuple[str, str], tuple[str, str | None]] = dict(pricing.META)

    def restore(self) -> None:
        providers.PROVIDERS.clear()
        providers.PROVIDERS.update(self.providers)
        plan_table.activate(self.table)
        plans.ALLOWANCE_USD.clear()
        plans.ALLOWANCE_USD.update(copy.deepcopy(self.allowance))
        plans.WINDOW_FRACTION.clear()
        plans.WINDOW_FRACTION.update(self.fraction)
        roles.PROFILES.clear()
        roles.PROFILES.update(copy.deepcopy(self.profiles))
        roles._derived_from = self.derived_from  # pyright: ignore[reportPrivateUsage]
        live_plans._facts.clear()  # pyright: ignore[reportPrivateUsage]
        live_plans._facts.update(self.facts)  # pyright: ignore[reportPrivateUsage]
        live_plans._entries.clear()  # pyright: ignore[reportPrivateUsage]
        live_plans._entries.update(self.entries)  # pyright: ignore[reportPrivateUsage]
        live_plans._fetched.clear()  # pyright: ignore[reportPrivateUsage]
        live_plans._fetched.update(self.fetched)  # pyright: ignore[reportPrivateUsage]
        live_plans.set_tier(self.tier)
        live_plans._path = self.path  # pyright: ignore[reportPrivateUsage]
        live_plans._generation = self.generation  # pyright: ignore[reportPrivateUsage]
        pricing.META.clear()
        pricing.META.update(self.meta)


class World:
    """The scenario applied to the real code tables, with read helpers."""

    def __init__(
        self,
        scenario: Scenario,
        profiles: dict[str, ProviderProfile],
        models: dict[str, ModelSpec],
        built: builder.Built,
    ) -> None:
        self.scenario = scenario
        self.profiles = profiles
        self.models = models
        self.built = built

    @property
    def listed(self) -> tuple[crew_proposal.Listed, ...]:
        return self.built.listed

    @property
    def rows(self) -> dict[str, tuple[Any, ...]]:
        return dict(self.built.rows)

    @property
    def windows(self) -> dict[str, tuple[LimitWindow, ...]]:
        return dict(self.built.windows)

    @property
    def capabilities(self) -> Any:
        return self.built.capabilities

    def prompt(self) -> str:
        return crew_proposal.prompt(
            self.built.listed,
            self.built.user_plans,
            self.built.windows,
            self.scenario.now,
        )

    def check(self, answer: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
        return crew_proposal.check(answer, self.built.listed)

    async def ask(
        self, llm: LLMClient
    ) -> tuple[dict[str, crew_proposal.Pick], tuple[TokenUsage | None, ...]]:
        return await crew_proposal.ask(
            llm,
            self.built.listed,
            self.built.user_plans,
            self.built.windows,
            self.scenario.now,
        )

    def simulate_fallbacks(self) -> dict[str, Any]:
        return simulate_fallbacks(self)


@contextmanager
def world(
    scenario: Scenario,
    *,
    models: Mapping[str, ModelSpec] | None = None,
    profiles: Mapping[str, ProviderProfile] | None = None,
) -> Generator[World, None, None]:
    """Apply `scenario`, yield the built world, restore every touched global on exit.

    Optional lab-only model/profile overrides let synthetic suites materialize their own
    records without touching production tables; when omitted the default path is unchanged.
    """
    chosen_models: Mapping[str, ModelSpec] = load_models() if models is None else models
    chosen_profiles: Mapping[str, ProviderProfile] = (
        load_providers(models=dict(chosen_models)) if profiles is None else profiles
    )
    snapshot = _Snapshot()
    try:
        builder.apply(scenario, chosen_profiles, dict(chosen_models))
        built = builder.build_listed(scenario, chosen_profiles, dict(chosen_models))
        yield World(scenario, dict(chosen_profiles), dict(chosen_models), built)
    finally:
        snapshot.restore()


def simulate_fallbacks(world_: World) -> dict[str, Any]:
    """Run the real RoleRouter/fallback_for over the scenario's held state and stored spares."""
    scenario = world_.scenario
    stage = scenario.handover_stage
    failed = [*scenario.held, *scenario.mid_task_failure]
    held = {provider_id: "held" for provider_id in failed}
    config = roles.parse_config(
        roles=dict(scenario.roles),
        fallbacks=dict(scenario.fallbacks),
        fallback_policy=dict(scenario.fallback_policy),
    )
    main = builder.parse_main(scenario, world_.profiles)

    def limits_of(provider: str) -> tuple[LimitWindow, ...]:
        return world_.windows.get(provider, ())

    def ready(provider: str) -> tuple[bool, str]:
        if provider in held:
            return False, "held (quota exhausted / provider failure)"
        return True, ""

    def model_info(target: roles.Target) -> Any:
        return next(
            (m for m in world_.built.model_info.get(target.provider, ()) if m.slug == target.model),
            None,
        )

    def window_of(target: roles.Target) -> int | None:
        info = model_info(target)
        if info is not None and info.context_window:
            return info.context_window
        return pricing.context_window(target.provider, target.model)

    def efforts_of(target: roles.Target) -> tuple[str, ...] | None:
        info = model_info(target)
        if info is None or not info.efforts:
            return None
        return tuple(e.name for e in info.efforts)

    router = roles.RoleRouter(
        config,
        main=lambda: main,
        client=lambda target: None,  # type: ignore[arg-type,return-value]
        ready=ready,
        limits=lambda: limits_of(main.provider),
        limits_of=limits_of,
        window_of=window_of,
        efforts_of=efforts_of,
        capability_of=lambda target: world_.capabilities.lookup(target.provider, target.model),
        clock=lambda: scenario.now.timestamp(),
        held=lambda: held,
        plan_of=lambda provider: (
            world_.profiles[provider].plan if provider in world_.profiles else ""
        ),
    )
    report: dict[str, Any] = {
        "held": list(scenario.held),
        "mid_task_failure": list(scenario.mid_task_failure),
        "handover_stage": stage,
        "stored_fallbacks": dict(scenario.fallbacks),
        "roles": dict(scenario.roles),
        "fallback_targets": {},
        "routes": {},
        "unavailable_roles": [],
        "parse_problems": list(config.problems),
        "policy": {
            "enabled": config.fallback_policy.enabled,
            "allow_metered": config.fallback_policy.allow_metered,
            "allow_cross_provider_data": config.fallback_policy.allow_cross_provider_data,
            "max_cost_usd": config.fallback_policy.max_cost_usd,
        },
    }
    main_choice = router.handover_target(main, context_tokens=1)
    simulated = stage == "mid_task_simulated"
    report["handover"] = {
        "target": main_choice.target.label if main_choice.target is not None else None,
        "reason": main_choice.reason,
        "code": main_choice.code,
        "price_known": main_choice.price_known,
        "crew_integrity": main_choice.crew_integrity,
        "stage": stage,
        "simulated": simulated,
        "agent_executed": False,
        "label": (
            "router_handover_target simulation; Agent was not executed"
            if simulated
            else (
                "start-held stored-fallback simulation" if stage == "start_held" else "router check"
            )
        ),
    }
    report["router_handover_target"] = report["handover"] if simulated else None
    for role in ("main", *roles.CREW_ROLES):
        spare = router.fallback_for(role)
        report["fallback_targets"][role] = spare.label if spare is not None else None
        if role == "main":
            continue
        route = router.resolve(role)
        chosen = route.target if route.target is not None else None
        target = route.model
        unavailable = target.provider in held
        via_fallback = route.reason.startswith("quota_fallback")
        report["routes"][role] = {
            "target": target.label,
            "effort": target.effort,
            "action": route.action,
            "via_fallback": via_fallback,
            "available": not unavailable,
            "reason": route.reason,
            "stored_fallback": report["fallback_targets"].get(role),
            "resolved_target": chosen.label if chosen is not None else None,
        }
        if unavailable:
            report["unavailable_roles"].append(role)
    return report
