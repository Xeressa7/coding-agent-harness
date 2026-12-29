"""Compile one scenario into the real tables the crew proposal code reads, then observe it.

No production module imports this package. Applying a scenario overlays synthetic providers,
plan table rows, live plan facts and capabilities; the world context restores every touched
global in `finally`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from openhood.core import capacity as gate
from openhood.core import crew_proposal
from openhood.core.advisor import Candidate, candidate_rows
from openhood.core.capability import Capabilities, CapabilityFacts, DesignArenaSummary
from openhood.core.crew_proposal import Listed
from openhood.core.roles import PlanConfig, Target, activate_plan_table
from openhood.llm import live_plans, plan_table, providers
from openhood.llm.base import Effort, ModelInfo
from openhood.llm.limits import LimitWindow
from openhood.llm.providers import Provider
from openhood.scenario.schema import (
    ModelSpec,
    ProviderProfile,
    Scenario,
)
from openhood.scenario.snapshot import load_snapshot


def model_entry(profile: ProviderProfile, model: ModelSpec) -> dict[str, Any]:
    """One provider model-list entry in the shape `live_plans.parse_entry` reads."""
    entry: dict[str, Any] = {
        "id": model.id,
        "name": model.name,
        "type": "chat",
        "family": model.family,
        "release_date": model.release_date,
        "description": model.description,
        "go": {
            "training": model.training,
            "zdr": True,
            "limited_regions": False,
            "featured": False,
        },
        "capabilities": {
            "tools": {"supported": True},
            "reasoning": {"supported": bool(model.efforts), "effort": list(model.efforts)},
        },
    }
    if model.id in profile.unlimited_models:
        entry["go"]["monthly_usage"] = None
    if model.price is not None:
        fresh, cached, out = model.price
        entry["cost"] = {
            "text": {
                "input": {"price": fresh, "cache": {"read": cached}},
                "output": {"price": out},
            }
        }
    if model.context is not None:
        entry["limit"] = {"context": model.context}
    if model.inputs is not None:
        entry["modalities"] = {"input": list(model.inputs)}
    return entry


def compile_entries(
    profile: ProviderProfile, models: Mapping[str, ModelSpec]
) -> list[dict[str, Any]]:
    return [model_entry(profile, models[model_id]) for model_id in profile.models]


def compile_table(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile], models: Mapping[str, ModelSpec]
) -> plan_table.PlanTable:
    raw_providers: dict[str, Any] = {}
    for provider_id in scenario.providers:
        profile = profiles[provider_id]
        notes = " | ".join(
            part
            for part in (
                profile.notes,
                f"usage={profile.usage}",
                "uncertain" if profile.uncertain else "",
                f"entitlement={profile.entitlement}" if profile.entitlement else "",
                f"pool_usd={profile.pool_usd:g}" if profile.pool_usd is not None else "",
            )
            if part
        )
        plan: dict[str, Any] = {"kind": profile.kind, "notes": notes}
        if profile.monthly_usd is not None:
            plan["monthly_usd"] = profile.monthly_usd
        if profile.windows:
            plan["windows"] = [
                {
                    "label": window.label,
                    "span": window.span,
                    **({"share": window.share} if window.share is not None else {}),
                }
                for window in profile.windows
            ]
        if profile.allowances:
            plan["models"] = {model: {"usd": usd} for model, usd in profile.allowances.items()}
        if profile.tiers:
            plan["tiers"] = dict(profile.tiers)
        raw_providers[provider_id] = plan
    raw = {
        "updated": scenario.now.date().isoformat(),
        "leader_order": list(scenario.providers),
        "providers": raw_providers,
    }
    return plan_table.PlanTable.model_validate(raw)


def compile_capabilities(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile], models: Mapping[str, ModelSpec]
) -> Capabilities:
    facts: dict[str, CapabilityFacts] = {}
    snapshot = load_snapshot()
    for provider_id in scenario.providers:
        profile = profiles[provider_id]
        for model_id in profile.models:
            model = models[model_id]
            if model_id in facts or not model.has_bench:
                continue
            if model.bench_source == "snapshot":
                snap = snapshot.lookup(model_id)
                if snap is not None:
                    facts[model_id] = snap.facts()
                continue
            if model.bench_source != "synthetic-scenario" or not model.synthetic:
                continue
            bench = model.bench
            design = (
                DesignArenaSummary(bench.design_arena_elo, bench.design_arena_categories)
                if bench.design_arena_elo is not None or bench.design_arena_categories
                else None
            )
            facts[model_id] = CapabilityFacts(
                model=model.id,
                aa_intelligence=bench.aa_intelligence,
                aa_coding_agent=bench.aa_coding_agent,
                terminal_bench=bench.terminal_bench,
                terminal_bench_agent=bench.terminal_bench_agent,
                terminal_bench_as_of=bench.terminal_bench_as_of,
                terminal_bench_benchmark=bench.terminal_bench_benchmark,
                design_arena=design,
                context=model.context,
                inputs=model.inputs or (),
                sources=("synthetic-scenario",),
                notes=("illustrative lab profile; not verified third-party data",),
            )
    return Capabilities(facts.values())


def compile_model_info(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile], models: Mapping[str, ModelSpec]
) -> dict[str, list[ModelInfo]]:
    out: dict[str, list[ModelInfo]] = {}
    for provider_id in scenario.providers:
        profile = profiles[provider_id]
        rows: list[ModelInfo] = []
        for model_id in profile.models:
            model = models[model_id]
            images = "image" in model.inputs if model.inputs is not None else None
            rows.append(
                ModelInfo(
                    slug=model_id,
                    display_name=model.name,
                    description=model.description,
                    efforts=[Effort(name=name) for name in model.efforts],
                    images=images,
                    context_window=model.context,
                )
            )
        out[provider_id] = rows
    return out


def build_windows(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile]
) -> dict[str, tuple[LimitWindow, ...]]:
    out: dict[str, tuple[LimitWindow, ...]] = {}
    for provider_id, configured in scenario.providers.items():
        if configured.profile not in profiles:
            raise ValueError(f"unknown provider profile: {configured.profile}")
        out[provider_id] = tuple(
            LimitWindow(window.label, window.used_pct, window.resets_at(scenario.now))
            for window in configured.windows
        )
    return out


def parse_main(scenario: Scenario, profiles: Mapping[str, ProviderProfile]) -> Target:
    if scenario.main:
        body, _, effort = scenario.main.strip().partition("#")
        provider_id, _, model_id = body.partition("/")
        return Target(provider_id, model_id, effort.strip() or None)
    provider_id = next(iter(scenario.providers))
    profile = profiles[provider_id]
    model_id = profile.tiers.get("strong") or profile.models[0]
    return Target(provider_id, model_id)


def connected_ids(scenario: Scenario) -> tuple[str, ...]:
    held = set(scenario.held)
    return tuple(provider_id for provider_id in scenario.providers if provider_id not in held)


def verdict_for(
    scenario: Scenario,
    windows: Mapping[str, Sequence[LimitWindow]],
    target: Target,
    leader: bool,
) -> gate.Verdict:
    config = PlanConfig()
    read = gate.live_windows(windows.get(target.provider, ()), scenario.now)
    return gate.judge(
        target.provider,
        target.model,
        gate.used_by_label(read),
        gate_pct=config.gate_window_pct,
        min_tasks=config.min_tasks,
        leader=leader,
    )


def apply(
    scenario: Scenario, profiles: Mapping[str, ProviderProfile], models: Mapping[str, ModelSpec]
) -> None:
    """Overlay PROVIDERS, live_plans facts and the active plan table. Caller snapshots first."""
    for provider_id in scenario.providers:
        profile = profiles[provider_id]
        providers.PROVIDERS[provider_id] = Provider(
            name=profile.id,
            label=profile.label,
            api="chat_completions",
            default_model=profile.default_model or profile.models[0],
            efforts=profile.efforts,
            local=profile.local,
        )
    live_plans.reset()
    live_plans.set_tier(scenario.tier)
    for provider_id in scenario.providers:
        profile = profiles[provider_id]
        live_plans.use(
            provider_id,
            compile_entries(profile, models),
            now=time.time(),  # freshness only; scenario.now drives all reported times
        )
    table = compile_table(scenario, profiles, models)
    activate_plan_table(plan_table.Loaded(table))


@dataclass(frozen=True)
class Built:
    scenario: Scenario
    profiles: Mapping[str, ProviderProfile]
    models: Mapping[str, ModelSpec]
    windows: Mapping[str, tuple[LimitWindow, ...]]
    rows: Mapping[str, tuple[Candidate, ...]]
    model_info: Mapping[str, list[ModelInfo]]
    capabilities: Capabilities
    listed: tuple[Listed, ...]
    main: Target
    user_plans: Mapping[str, str]


def build_listed(
    scenario: Scenario,
    profiles: Mapping[str, ProviderProfile],
    models: Mapping[str, ModelSpec],
) -> Built:
    windows = build_windows(scenario, profiles)
    connected = connected_ids(scenario)
    rows: dict[str, tuple[Candidate, ...]] = {
        provider_id: candidate_rows(provider_id, tuple(profiles[provider_id].models))
        for provider_id in connected
    }
    model_info = compile_model_info(scenario, profiles, models)
    capabilities = compile_capabilities(scenario, profiles, models)
    main = parse_main(scenario, profiles)
    listed = crew_proposal.listing(
        {provider_id: rows[provider_id] for provider_id in connected},
        {provider_id: model_info[provider_id] for provider_id in connected},
        lambda target, leader: verdict_for(scenario, windows, target, leader),
        {provider_id: windows[provider_id] for provider_id in connected},
        main,
        capabilities=capabilities,
        web=scenario.web,
    )
    user_plans = {provider_id: profiles[provider_id].plan for provider_id in scenario.providers}
    return Built(
        scenario=scenario,
        profiles=profiles,
        models=models,
        windows=windows,
        rows=rows,
        model_info=model_info,
        capabilities=capabilities,
        listed=tuple(listed),
        main=main,
        user_plans=user_plans,
    )
