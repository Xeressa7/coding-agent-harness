"""Scenario laboratory: synthetic provider/plan archetypes for crew/model advice.

Data-driven TOML profiles compile into the real plan table, live plan facts and PROVIDERS
overlay inside an isolated `world()`; production code never imports this package.
"""

from openhood.scenario.evaluate import (
    LAB_NOTE,
    build_report,
    format_list_markdown,
    format_markdown,
    format_tradeoff_markdown,
    reference_answer,
    report_for_world,
    run_all_reports,
    tradeoff_report,
)
from openhood.scenario.schema import (
    ModelSpec,
    ProviderProfile,
    Scenario,
    ScenarioError,
    list_scenarios,
    load_all_scenarios,
    load_models,
    load_providers,
    load_scenario,
    load_scenario_file,
)
from openhood.scenario.world import World, world

__all__ = [
    "LAB_NOTE",
    "ModelSpec",
    "ProviderProfile",
    "Scenario",
    "ScenarioError",
    "World",
    "build_report",
    "format_list_markdown",
    "format_markdown",
    "format_tradeoff_markdown",
    "list_scenarios",
    "load_all_scenarios",
    "load_models",
    "load_providers",
    "load_scenario",
    "load_scenario_file",
    "reference_answer",
    "report_for_world",
    "run_all_reports",
    "tradeoff_report",
    "world",
]
