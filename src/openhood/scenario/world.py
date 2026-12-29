"""Isolated scenario world over the real provider/plan/pricing globals.

`world(scenario)` snapshots every global the scenario overlay touches, applies synthetic
providers, plan rows, live plan facts and role profiles, and restores everything in `finally`.
No file, network or home-directory write happens. The world is not thread-safe: use one at a
time per process.
"""

from __future__ import annotations

import copy
from collections.abc import Generator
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
def world(scenario: Scenario) -> Generator[World, None, None]:
    """Apply `scenario`, yield the built world, restore every touched global on exit."""
    models = load_models()
    profiles = load_providers(models=models)
    snapshot = _Snapshot()
    try:
        builder.apply(scenario, profiles, models)
        built = builder.build_listed(scenario, profiles, models)
        yield World(scenario, profiles, models, built)
    finally:
        snapshot.restore()


def simulate_fallbacks(world_: World) -> dict[str, Any]:
    """Run the real RoleRouter/fallback_for over the scenario's held state and stored spares."""
    scenario = world_.scenario
    held = {provider_id: "held" for provider_id in scenario.held}
    config = roles.parse_config(fallbacks=dict(scenario.fallbacks))
    main = builder.parse_main(scenario, world_.profiles)

    def limits_of(provider: str) -> tuple[LimitWindow, ...]:
        return world_.windows.get(provider, ())

    def ready(provider: str) -> tuple[bool, str]:
        if provider in held:
            return False, "held (quota exhausted / provider failure)"
        return True, ""

    router = roles.RoleRouter(
        config,
        main=lambda: main,
        client=lambda target: None,  # type: ignore[arg-type,return-value]
        ready=ready,
        limits=lambda: limits_of(main.provider),
        limits_of=limits_of,
        clock=lambda: scenario.now.timestamp(),
        held=lambda: held,
        plan_of=lambda provider: (
            world_.profiles[provider].plan if provider in world_.profiles else ""
        ),
    )
    report: dict[str, Any] = {
        "held": list(scenario.held),
        "stored_fallbacks": dict(scenario.fallbacks),
        "fallback_targets": {},
        "routes": {},
        "unavailable_roles": [],
        "parse_problems": list(config.problems),
    }
    main_choice = router.handover_target(main)
    report["handover"] = {
        "target": main_choice.target.label if main_choice.target is not None else None,
        "reason": main_choice.reason,
        "price_known": main_choice.price_known,
    }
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
