"""PR-3 production/lab isolation and default CLI compatibility tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from openhood.cli.app import app as cli_app
from openhood.core import crew_optimizer, crew_proposal, crew_tradeoff
from openhood.scenario import cli as scenario_cli
from openhood.scenario.evaluate import build_report, reference_answer
from openhood.scenario.schema import list_scenarios, load_scenario
from openhood.scenario.synthetic.manifest import load_suite, manifest_hash
from openhood.scenario.world import world


def test_default_scenario_cli_outputs_unchanged_after_synthetic_commands() -> None:
    runner = CliRunner()
    before_list = runner.invoke(cli_app, ["scenario", "list", "--json"])
    assert before_list.exit_code == 0, before_list.output
    before_names = [row["name"] for row in json.loads(before_list.output)]
    assert before_names == list_scenarios()
    assert not any(name.startswith("syn-") for name in before_names)

    before_run = runner.invoke(cli_app, ["scenario", "run", "plus-claude-api", "--json"])
    assert before_run.exit_code == 0, before_run.output
    before_payload = json.loads(before_run.output)
    assert before_payload["outcome"] == "FEASIBLE"
    assert "analysis_version" not in before_payload

    manifest = runner.invoke(cli_app, ["scenario", "synthetic", "manifest", "--json"])
    assert manifest.exit_code == 0, manifest.output
    manifest_payload = json.loads(manifest.output)
    suite = load_suite()
    assert manifest_payload["manifest_sha256"] == manifest_hash(suite)
    assert len(manifest_payload["scenarios"]) == 32

    run = runner.invoke(cli_app, ["scenario", "synthetic", "run", "--json"])
    assert run.exit_code == 0, run.output
    payload = json.loads(run.output)
    assert payload["scenario_count"] == 32
    assert payload["profile_count"] == 12
    assert payload["evaluation_count"] == 384
    assert payload["missing_evaluation_count"] == 0
    assert payload["error_count"] == 0
    assert len(payload["evaluations"]) == 384
    assert len(payload["result_fingerprint"]) == 64
    assert payload["manifest_sha256"] == manifest_hash(suite)

    after_list = runner.invoke(cli_app, ["scenario", "list", "--json"])
    assert after_list.exit_code == 0, after_list.output
    assert json.loads(after_list.output) == json.loads(before_list.output)
    after_run = runner.invoke(cli_app, ["scenario", "run", "plus-claude-api", "--json"])
    assert after_run.exit_code == 0, after_run.output
    assert json.loads(after_run.output) == before_payload
    assert list_scenarios() == before_names

    group_names = {getattr(group, "name", None) for group in cli_app.registered_groups}
    assert "scenario" in group_names
    scenario_commands = {command.name for command in scenario_cli.app.registered_commands}
    assert {"list", "run", "tradeoff", "probe"} <= scenario_commands
    synthetic_commands = {
        command.name for command in scenario_cli.synthetic_app.registered_commands
    }
    assert synthetic_commands == {"run", "report", "manifest"}


def test_production_paths_do_not_select_or_import_lab_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("production/default path must not call synthetic or tradeoff lab code")

    monkeypatch.setattr(crew_tradeoff, "analyze_scenario", boom)
    monkeypatch.setattr(crew_tradeoff, "analyze_tradeoffs", boom)
    scenario = load_scenario("plus-claude-api")
    with world(scenario) as built:
        listed = tuple(built.listed)
        answer = reference_answer(listed)
    assert answer
    report = build_report("plus-claude-api")
    assert report["outcome"] == "FEASIBLE"
    result = crew_optimizer.optimize(crew_optimizer.OptimizationRequest(listed=listed))
    assert result.status == "FEASIBLE"
    with pytest.raises(crew_optimizer.OptimizerError):
        crew_optimizer.optimize(
            crew_optimizer.OptimizationRequest(
                listed=listed,
                objective_version=crew_tradeoff.WORKER_FIRST_OBJECTIVE_VERSION,
            )
        )
    picks, problems = crew_proposal.check(answer, listed)
    assert picks and problems == []


def test_production_source_tree_does_not_import_synthetic_package() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "openhood"
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root).as_posix()
        if relative.startswith("scenario/"):
            continue
        text = path.read_text(encoding="utf-8")
        if "scenario.synthetic" in text or "scenario import synthetic" in text:
            offenders.append(relative)
    assert offenders == []


def test_no_synthetic_records_in_production_tables() -> None:
    from openhood.llm import providers
    from openhood.scenario.schema import load_models, load_providers
    from openhood.scenario.snapshot import load_snapshot

    suite = load_suite()
    synthetic_models = {mid for record in suite.records for mid in record.models}
    synthetic_providers = {
        provider_id for record in suite.records for provider_id in record.providers
    }
    assert not synthetic_models.intersection(set(load_models()))
    assert not synthetic_models.intersection(set(load_snapshot().models))
    assert not synthetic_providers.intersection(set(load_providers()))
    assert not synthetic_providers.intersection(set(providers.PROVIDERS))
