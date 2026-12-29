"""Scenario laboratory: schema, isolation, listing facts, reference check, fallback state, CLI."""

from __future__ import annotations

import asyncio
import copy
import json
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli.app import app as cli_app
from openhood.core import capability, crew_proposal, roles
from openhood.llm import live_plans, plan_table, plans, pricing, providers
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage
from openhood.scenario.evaluate import (
    LAB_NOTE,
    assess_outcome,
    build_report,
    format_list_markdown,
    format_markdown,
    reference_answer,
)
from openhood.scenario.schema import (
    ScenarioError,
    list_scenarios,
    load_all_scenarios,
    load_models,
    load_providers,
    load_scenario,
    load_scenario_file,
)
from openhood.scenario.snapshot import SNAPSHOT_FILE, load_snapshot
from openhood.scenario.world import world


def _scenario_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "probe.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _body(scenario_extra: str, providers: str, fallbacks: str = "") -> str:
    return (
        f"[scenario]\n"
        f'name = "probe"\ndescription = "probe"\nnow = "2026-12-29T12:00:00Z"\n'
        f"{scenario_extra}\n"
        f"{providers}\n"
        f"{fallbacks}\n"
    )


# ---------------------------------------------------------------- schema validation


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            _body("", "[scenario.providers.chatgpt]\nwindows = []\n"),
            "real provider id",
        ),
        (
            _body("", "[scenario.providers.lab-unknown]\nwindows = []\n"),
            "unknown provider profile",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-chatgpt-plus]\n"
                "[scenario.providers.lab-opencode-go]\n"
                "[scenario.providers.lab-anthropic-api]\n"
                "[scenario.providers.lab-ollama-local]\n",
            ),
            "expected 1..3 providers",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-opencode-go]\n"
                'windows = [{ label = "gun", used_pct = 10 }]\n',
            ),
            "not a plan window",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-opencode-go]\n"
                'windows = [{ label = "5 saat", used_pct = 250 }]\n',
            ),
            "0..200",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-opencode-go]\n"
                'windows = [{ label = "5 saat", used_pct = 10, resets_in = "soon" }]\n',
            ),
            "expected a duration",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-chatgpt-plus]\nwindows = []\n",
                '[scenario.fallbacks]\nmain = "lab-missing/gpt-6.3-astra"\n',
            ),
            "provider 'lab-missing' is not in this scenario",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-chatgpt-plus]\nwindows = []\n",
                '[scenario.fallbacks]\nmain = "lab-chatgpt-plus/gpt-6.3-astra#bogus"\n',
            ),
            "not a level",
        ),
        (
            _body(
                "",
                "[scenario.providers.lab-chatgpt-plus]\nwindows = []\n",
                '[scenario.fallbacks]\nworker = "lab-chatgpt-plus/not-a-model"\n',
            ),
            "is not offered",
        ),
        (
            '[scenario]\nname = "probe"\ndescription = "x"\n'
            "[scenario.providers.lab-chatgpt-plus]\nwindows = []\n",
            "now",
        ),
    ],
)
def test_scenario_schema_rejects_bad_data(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(ScenarioError, match=message):
        load_scenario_file(_scenario_file(tmp_path, body))


def test_scenario_name_rejects_path_traversal() -> None:
    with pytest.raises(ScenarioError, match="invalid scenario name"):
        load_scenario("../../etc/passwd")


def test_provider_profile_schema_rejects_real_ids(tmp_path: Path) -> None:
    path = tmp_path / "providers.toml"
    path.write_text(
        '[providers.chatgpt]\nlabel = "x"\nplan = "plus"\nkind = "subscription"\n'
        'models = ["gpt-6.3-astra"]\n',
        encoding="utf-8",
    )
    with pytest.raises(ScenarioError, match="real provider ids are forbidden"):
        load_providers(path, models=load_models())


# ---------------------------------------------------------------- isolation / fixed now


def test_world_isolation_and_no_file_writes(tmp_path: Path) -> None:
    before_providers = dict(providers.PROVIDERS)
    before_table = plan_table.active()
    before_allowance = copy.deepcopy(plans.ALLOWANCE_USD)
    before_fraction = dict(plans.WINDOW_FRACTION)
    before_profiles = copy.deepcopy(roles.PROFILES)
    before_generation = live_plans.generation()
    before_meta = dict(pricing.META)
    sentinel = tmp_path / "live-plans-sentinel.json"
    old_path = live_plans._path  # pyright: ignore[reportPrivateUsage]
    live_plans.persist_to(sentinel)
    try:
        scenario = load_scenario("plus-opencode-go-cold")
        with world(scenario) as w:
            assert set(scenario.providers) <= set(providers.PROVIDERS)
            assert all(pid.startswith("lab-") for pid in scenario.providers)
            assert plan_table.active() is not before_table
            assert "lab-chatgpt-plus" in roles.PROFILES
            assert "lab-opencode-go" in plans.ALLOWANCE_USD
            assert live_plans._path is None  # pyright: ignore[reportPrivateUsage]
            assert live_plans.tier() == scenario.tier
            assert w.listed
            assert not sentinel.exists()
        assert before_providers == providers.PROVIDERS
        assert plan_table.active() is before_table
        assert before_allowance == plans.ALLOWANCE_USD
        assert before_fraction == plans.WINDOW_FRACTION
        assert before_profiles == roles.PROFILES
        assert live_plans.generation() == before_generation
        assert before_meta == pricing.META
        assert live_plans._path == sentinel  # pyright: ignore[reportPrivateUsage]
        assert not sentinel.exists()

        with pytest.raises(RuntimeError), world(scenario):
            raise RuntimeError("boom")
        assert before_providers == providers.PROVIDERS
        assert plan_table.active() is before_table
        assert before_allowance == plans.ALLOWANCE_USD
        assert before_profiles == roles.PROFILES
        assert live_plans._path == sentinel  # pyright: ignore[reportPrivateUsage]
    finally:
        live_plans.persist_to(old_path)


def test_fixed_now_and_deterministic_report() -> None:
    first = build_report("plus-opencode-go-cold")
    second = build_report("plus-opencode-go-cold")
    assert first == second
    assert "5-hour window 25% used, resets in 4 hours" in first["prompt"]
    assert "week 40% used, resets in 2 days" in first["prompt"]
    assert "month 55% used, resets in 12 days" in first["prompt"]
    assert first["scenario"]["now"] == "2026-12-29T12:00:00+00:00"


# ---------------------------------------------------------------- listing, prompt, plan labels


def test_listing_has_bench_cost_effort_hints_and_plan_labels() -> None:
    scenario = load_scenario("plus-opencode-go-cold")
    with world(scenario) as w:
        astra = next(row for row in w.listed if row.model == "gpt-6.3-astra")
        assert astra.quota_unreadable
        line = astra.line
        for marker in (
            "bench:",
            "role fit (0-100 incl. coverage):",
            "cost:",
            "effort hints:",
            "released ",
            "inputs: ",
            "subscription, quota not readable",
            "uses ",
        ):
            assert marker in line, marker
        glm = next(row for row in w.listed if row.model == "glm-5.3")
        assert "a month" in glm.line and "tasks a month" in glm.line
        assert not glm.quota_unreadable
        prompt = w.prompt()
        assert "- lab-chatgpt-plus: plan plus; quota cannot be read" in prompt
        assert "- lab-opencode-go: plan go;" in prompt
        assert "5-hour window 25% used, resets in 4 hours" in prompt
        assert "month 55% used" in prompt
        assert "lab-chatgpt-plus/gpt-6.3-astra" in prompt
        assert "lab-opencode-go/glm-5.3" in prompt
        assert "bench:" in prompt

    pro200 = load_scenario("pro200-opencode-go")
    with world(pro200) as w:
        prompt = w.prompt()
        assert "- lab-chatgpt-pro-200: plan pro_200; quota cannot be read" in prompt
        assert "5-hour window" not in prompt.split("- lab-opencode-go:")[0]
        assert "plan ultra_20x" not in prompt

    google = load_scenario("google-ultra-opencode-go")
    with world(google) as w:
        assert "- lab-google-ultra: plan ultra_20x; quota cannot be read" in w.prompt()


def test_provider_metadata_and_quota_readability() -> None:
    report = build_report("plus-opencode-go-cold")
    readability = report["quota_readability"]
    assert readability["lab-chatgpt-plus"]["state"] == "unreadable"
    assert readability["lab-chatgpt-plus"]["quota_unreadable"] is True
    assert readability["lab-opencode-go"]["state"] == "readable"
    assert readability["lab-opencode-go"]["quota_unreadable"] is False
    assert report["metrics"]["providers_with_unreadable_quota"] == ["lab-chatgpt-plus"]
    assert all(
        row["provider"] == "lab-chatgpt-plus" for row in report["listed"] if row["quota_unreadable"]
    )

    goat = build_report("goat-plus")
    provider = next(row for row in goat["providers"] if row["id"] == "lab-commandcode-goat")
    assert provider["usage"] == "learned" and provider["uncertain"] is True
    assert provider["pool_usd"] == 100.0
    assert goat["quota_readability"]["lab-commandcode-goat"]["state"] == "unreadable"

    google = build_report("google-ultra-opencode-go")
    provider = next(row for row in google["providers"] if row["id"] == "lab-google-ultra")
    assert provider["uncertain"] is True
    assert "pilot" in provider["entitlement"]
    assert google["quota_readability"]["lab-google-ultra"]["state"] == "unreadable"


# ---------------------------------------------------------------- safety invariants


def test_unreadable_quota_requires_a_cross_provider_fallback() -> None:
    scenario = load_scenario("plus-claude-api")
    with world(scenario) as w:
        answer = reference_answer(w.listed)
        assert "fallback" in answer["main"]
        picks, problems = crew_proposal.check(answer, w.listed)
        assert problems == [] and picks["main"].fallback is not None
        assert picks["main"].fallback is not None
        assert picks["main"].fallback.provider != picks["main"].target.provider
        broken = copy.deepcopy(answer)
        broken["main"].pop("fallback")
        (problem,) = crew_proposal.check(broken, w.listed)[1]
        assert problem == "main: a fallback from another provider is required"


def test_reference_fallbacks_cover_every_unreadable_pick_from_another_provider() -> None:
    for name in list_scenarios():
        report = build_report(name)
        by_id = {row["id"]: row for row in report["listed"]}
        for role, pick in report["reference"]["picks"].items():
            row = by_id[pick["model"]]
            other = any(
                other_row["provider"] != row["provider"] and role not in other_row["refused"]
                for other_row in report["listed"]
            )
            if (role == "main" or row["quota_unreadable"]) and other:
                assert pick["fallback"], (name, role)


def test_training_model_is_refused_and_cannot_be_picked() -> None:
    scenario = load_scenario("plus-opencode-go-cold")
    with world(scenario) as w:
        found = [row for row in w.listed if "training" in row.refused.values()]
        assert [row.id for row in found] == ["lab-opencode-go/beam-contributor"]
        training = found[0]
        assert set(training.refused) == set(crew_proposal.PROPOSAL_ROLES)
        assert "TRAINS ON PROMPTS" in training.line
        assert "NOT FOR any role" in training.line
        answer = {"main": {"model": training.id, "effort": None, "reason": "free"}}
        picks, problems = crew_proposal.check(answer, w.listed)
        assert picks == {}
        assert any("trains on prompts" in problem for problem in problems)
        assert build_report("plus-opencode-go-cold")["metrics"]["training_models"] == [
            "lab-opencode-go/beam-contributor"
        ]


def test_researcher_is_absent_when_web_is_false() -> None:
    with world(load_scenario("plus-claude-api")) as w:
        assert all(row.refused.get("researcher") == "no_web" for row in w.listed)
        answer = reference_answer(w.listed)
        assert "researcher" not in answer
        bad = copy.deepcopy(answer)
        bad["researcher"] = {"model": w.listed[0].id, "reason": "kaynak tarar"}
        (problem,) = crew_proposal.check(bad, w.listed)[1]
        assert (
            problem.startswith("researcher:") and "no web search/fetch tools configured" in problem
        )
        assert "researcher (no web search/fetch tools configured)" in w.prompt()
    for name in list_scenarios():
        report = build_report(name)
        assert "researcher" not in report["reference"]["picks"]


def test_vision_gap_omits_the_designer_role() -> None:
    report = build_report("goat-opencode-go-vision-gap")
    models = load_models()
    profiles = load_providers(models=models)
    scenario = load_scenario("goat-opencode-go-vision-gap")
    assert all(
        "image" not in (models[model_id].inputs or ())
        for provider_id in scenario.providers
        for model_id in profiles[provider_id].models
    )
    designer_refusals = {row["refused"].get("designer") for row in report["listed"]}
    assert "needs_image" in designer_refusals
    assert designer_refusals <= {"needs_image", "exhausted", "training"}
    assert "designer" not in report["reference"]["picks"]
    assert "designer" in report["metrics"]["roles_unavailable"]
    assert report["reference"]["role_availability"]["designer"]["available"] is False
    assert report["valid"] is True
    assert report["outcome"] == "DEGRADED"
    assert "missing_designer" in report["degraded_reasons"]
    assert "vision_missing" in report["degraded_reasons"]

    with world(load_scenario("goat-opencode-go-vision-gap")) as w:
        assert all(
            row.refused.get("designer") in ("needs_image", "exhausted", "training")
            for row in w.listed
        )
        assert "designer" in w.prompt() and "no image input" in w.prompt()

    available = build_report("plus-opencode-go-cold")
    assert available["reference"]["role_availability"]["designer"]["available"] is True


# ---------------------------------------------------------------- reference selection / report


@pytest.mark.parametrize("name", list_scenarios())
def test_reference_selection_passes_real_check_for_each_scenario(name: str) -> None:
    report = build_report(name)
    assert report["disclaimer"] == LAB_NOTE
    assert report["reference"]["label"] == LAB_NOTE
    assert report["valid"] is True, report["validation_problems"]
    assert report["validation_problems"] == []
    assert report["quality"] == "not_assessed"
    assert report["outcome"] in {"FEASIBLE", "DEGRADED", "INFEASIBLE"}
    assert report["feasible"] == (
        "main" in report["reference"]["picks"] and "worker" in report["reference"]["picks"]
    )
    if report["outcome"] == "INFEASIBLE":
        assert report["feasible"] is False
    if report["outcome"] == "DEGRADED":
        assert report["degraded_reasons"]
    if report["outcome"] == "FEASIBLE":
        assert report["degraded_reasons"] == []
    listed = {row["id"]: row for row in report["listed"]}
    picks = report["reference"]["picks"]
    for role, pick in picks.items():
        assert pick["model"] in listed
        assert role not in listed[pick["model"]]["refused"]
        assert pick["effort"] is None or pick["effort"] in listed[pick["model"]]["efforts"]
        if pick["fallback"] is not None:
            assert pick["fallback"] in listed
            assert listed[pick["fallback"]]["provider"] != listed[pick["model"]]["provider"]
    if listed:
        assert any(row["id"] in report["prompt"] for row in report["listed"])
    else:
        assert report["reference"]["answer"] == {}
        assert set(report["metrics"]["roles_unavailable"]) == set(crew_proposal.PROPOSAL_ROLES)
    markdown = format_markdown(report)
    assert name in markdown and "lab reference" in markdown.lower()


def test_provider_count_is_fixed_per_scenario() -> None:
    scenarios = load_all_scenarios()
    assert len(scenarios) >= 12
    counts = Counter(len(scenario.providers) for scenario in scenarios.values())
    assert set(counts) == {1, 2, 3}
    assert counts[2] >= 8 and counts[3] >= 2 and counts[1] >= 2
    for name, scenario in scenarios.items():
        report = build_report(name)
        assert report["metrics"]["provider_count"] == len(scenario.providers)
        connected = set(scenario.providers) - set(scenario.held)
        assert {row["provider"] for row in report["listed"]} <= connected
        if scenario.held:
            assert not set(scenario.held) & {row["provider"] for row in report["listed"]}
        for provider_id in scenario.providers:
            assert provider_id.startswith("lab-")
            assert provider_id in load_providers()


def test_stored_fallback_and_held_state_with_real_role_router() -> None:
    scenario = load_scenario("pro200-leader-exhausted-fallback")
    report = build_report(scenario.name)
    fallbacks = report["fallbacks"]
    assert fallbacks["held"] == ["lab-chatgpt-pro-200"]
    assert fallbacks["fallback_targets"]["main"] == "lab-anthropic-api/claude-opus-5-5"
    assert fallbacks["fallback_targets"]["worker"] == "lab-anthropic-api/claude-sonnet-5-5"
    assert fallbacks["parse_problems"] == []
    assert scenario.main is not None
    main_provider = scenario.main.split("/")[0]
    assert fallbacks["fallback_targets"]["main"].split("/")[0] != main_provider
    for role in ("worker", "designer", "reviewer"):
        route = fallbacks["routes"][role]
        assert route["via_fallback"] is True and route["available"] is True
        assert route["target"].split("/")[0] != "lab-chatgpt-pro-200"
    assert "lab-chatgpt-pro-200" not in {row["provider"] for row in report["listed"]}
    assert "- lab-chatgpt-pro-200:" not in report["prompt"]
    assert report["handover_stage"] == "start_held"
    assert report["router_handover_target"] is None
    assert fallbacks["handover"]["stage"] == "start_held"
    assert fallbacks["handover"]["simulated"] is False

    held = build_report("both-held-no-fallback")
    assert held["listed"] == [] and held["fallbacks"]["fallback_targets"]["main"] is None
    assert set(held["metrics"]["roles_unavailable"]) == set(crew_proposal.PROPOSAL_ROLES)
    assert set(held["fallbacks"]["unavailable_roles"]) == set(roles.CREW_ROLES)


def test_capability_facts_come_from_snapshot_for_real_named_models() -> None:
    with world(load_scenario("plus-opencode-go-cold")) as w:
        astra = next(row for row in w.listed if row.model == "gpt-6.3-astra")
        assert astra.capability is not None
        assert astra.capability.sources == ("openrouter", "scorecard")
        assert astra.capability.aa_intelligence == 61.0
        assert astra.capability.aa_coding_agent == 55.0
        assert astra.capability.terminal_bench == 68.18
        assert astra.capability.terminal_bench_agent == "Codex"
        assert astra.capability.terminal_bench_as_of == "2026-12-11"
        assert "Terminal-Bench 4.1 68.2%" in astra.line
        assert "(Codex, 2026-12-11)" in astra.line
        assert "synthetic" not in astra.line.lower()
        assert "synthetic" not in astra.capability.sources

        beam = next(row for row in w.listed if row.model == "beam-contributor")
        assert beam.capability is None
        assert beam.core_score is None
        assert all(score is None for score in beam.role_scores.values())
        assert "bench: no verified benchmark score" in beam.line


def test_deterministic_ask_replay_through_real_ask() -> None:
    report = build_report("plus-opencode-go-cold")
    with world(load_scenario("plus-opencode-go-cold")) as w:
        llm = ScriptedLLM([AssistantMessage(text=json.dumps(report["reference"]["answer"]))])
        picks, usages = asyncio.run(w.ask(llm))
        assert set(picks) == set(report["reference"]["picks"])
        assert len(usages) == 1
        assert llm.received and llm.received[0][0].text == report["prompt"]  # type: ignore[union-attr]


# ---------------------------------------------------------------- coverage


def test_pairwise_ish_coverage_of_plan_kind_windows_quota_and_capability_mix() -> None:
    models = load_models()
    profiles = load_providers(models=models)
    scenarios = load_all_scenarios()
    pair_kind_quota: set[tuple[str, str]] = set()
    window_styles: set[tuple[str, str, str]] = set()
    plan_labels: set[str] = set()
    capability_pairs: set[tuple[str, str]] = set()
    for scenario in scenarios.values():
        for provider_id, configured in scenario.providers.items():
            profile = profiles[provider_id]
            specs = [models[model_id] for model_id in profile.models]
            readable = any(w.used_pct is not None for w in configured.windows)
            state = (
                "readable"
                if readable
                else ("unreadable" if profile.kind == "subscription" else "none")
            )
            pair_kind_quota.add((profile.kind, state))
            window_style = "none"
            if profile.windows:
                labels = {w.label for w in profile.windows}
                if labels == {"hafta"}:
                    window_style = "weekly-only"
                elif labels == {"5 saat", "hafta"}:
                    window_style = "5h+weekly"
                elif labels == {"5 saat", "hafta", "ay"}:
                    window_style = "5h+weekly+monthly"
            window_styles.add((profile.kind, window_style, state))
            plan_labels.add(profile.plan)
            if any(model.training for model in specs):
                capability_pairs.add(("training-model", state))
            if not any(model.inputs and "image" in model.inputs for model in specs):
                capability_pairs.add(("text-only-provider", state))
            if profile.kind == "local":
                capability_pairs.add(("local-partial", state))
            if profile.entitlement:
                capability_pairs.add(("pilot-entitlement", state))
            if profile.pool_usd is not None:
                capability_pairs.add(("pool-model-caps", state))

    assert {
        ("subscription", "readable"),
        ("subscription", "unreadable"),
        ("metered", "none"),
        ("local", "none"),
    } <= pair_kind_quota
    assert {
        ("subscription", "5h+weekly", "unreadable"),
        ("subscription", "weekly-only", "unreadable"),
        ("subscription", "5h+weekly+monthly", "readable"),
        ("subscription", "5h+weekly+monthly", "unreadable"),
        ("subscription", "none", "unreadable"),
        ("metered", "none", "none"),
        ("local", "none", "none"),
    } <= window_styles
    assert {
        "plus",
        "pro_200",
        "api",
        "goat",
        "ultra_20x",
        "go",
        "local",
    } <= plan_labels
    assert {
        ("training-model", "readable"),
        ("training-model", "unreadable"),
        ("text-only-provider", "readable"),
        ("text-only-provider", "unreadable"),
        ("local-partial", "none"),
        ("pilot-entitlement", "unreadable"),
        ("pool-model-caps", "readable"),
        ("pool-model-caps", "unreadable"),
    } <= capability_pairs


# ---------------------------------------------------------------- CLI smoke


def test_cli_lists_and_runs_scenarios() -> None:
    runner = CliRunner()
    listing = runner.invoke(cli_app, ["scenario", "list"])
    assert listing.exit_code == 0, listing.output
    assert "plus-opencode-go-cold" in listing.output
    assert "lab-chatgpt-plus" in listing.output and "plus" in listing.output

    listing_json = runner.invoke(cli_app, ["scenario", "list", "--json"])
    assert listing_json.exit_code == 0, listing_json.output
    payload = json.loads(listing_json.output)
    names = {item["name"] for item in payload}
    assert "plus-opencode-go-cold" in names and len(payload) >= 12
    item = next(row for row in payload if row["name"] == "pro200-opencode-go")
    assert item["provider_count"] == 2
    assert {provider["plan"] for provider in item["providers"]} == {"pro_200", "go"}

    single = runner.invoke(cli_app, ["scenario", "run", "plus-opencode-go-cold", "--json"])
    assert single.exit_code == 0, single.output
    report = json.loads(single.output)
    assert report["disclaimer"] == LAB_NOTE
    assert report["valid"] is True
    assert report["reference"]["picks"]["main"]["model"]

    text = runner.invoke(cli_app, ["scenario", "run", "plus-opencode-go-cold"])
    assert text.exit_code == 0, text.output
    assert "lab reference" in text.output.lower() and "Providers" in text.output

    all_text = runner.invoke(cli_app, ["scenario", "run"])
    assert all_text.exit_code == 0, all_text.output
    assert "plus-opencode-go-cold" in all_text.output

    missing = runner.invoke(cli_app, ["scenario", "run", "does-not-exist"])
    assert missing.exit_code != 0


# ---------------------------------------------------------------- snapshot + honest outcomes


def test_snapshot_reload_is_deterministic_and_metadata_is_present() -> None:
    raw = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))
    canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    assert SNAPSHOT_FILE.read_text(encoding="utf-8") == canonical
    first = load_snapshot()
    second = load_snapshot()
    assert first.metadata() == second.metadata()
    assert first.models == second.models
    assert first.captured_at
    assert {"openrouter", "scorecard"} <= set(first.sources)
    assert first.sources["openrouter"]["url"].startswith("https://")
    assert first.sources["scorecard"]["urls"]
    assert len(first.models) >= 13
    assert "gpt-6.3-astra" in first.models and "deepseek-v4.1-flash" in first.models
    assert "gemini-4-vega" not in first.models and "gemini-4-lumen" not in first.models


def test_real_named_models_never_carry_synthetic_bench_or_fabricated_facts() -> None:
    models = load_models()
    snapshot = load_snapshot()
    for model_id, model in models.items():
        if model_id.startswith("sim-"):
            assert model.synthetic is True
            assert model.bench_source in {"synthetic-scenario", ""}
            continue
        assert model.synthetic is False
        assert model.bench_source != "synthetic-scenario"
        if model.has_bench:
            assert model.bench_source == "snapshot"
            assert model_id in snapshot.models
            assert model.has_verified_bench
        if model_id not in snapshot.models:
            assert model.bench_source == ""
            assert model.has_bench is False
            assert model.price is None
            assert model.context is None
            assert model.inputs is None


def test_snapshot_values_match_real_caches_when_present() -> None:
    snapshot = load_snapshot()
    # Known values from the 2026-12-29 caches (guard the checked-in snapshot itself).
    astra = snapshot.lookup("gpt-6.3-astra")
    assert astra is not None
    assert (astra.aa_intelligence, astra.aa_coding_agent, astra.terminal_bench) == (
        61.0,
        55.0,
        68.18,
    )
    luna = snapshot.lookup("gpt-6-luna")
    assert luna is not None
    assert (luna.aa_intelligence, luna.aa_coding_agent, luna.terminal_bench) == (
        24.0,
        26.0,
        15.15,
    )
    flash = snapshot.lookup("deepseek-v4.1-flash")
    assert flash is not None
    assert (flash.aa_intelligence, flash.aa_coding_agent, flash.terminal_bench) == (
        40.0,
        49.0,
        56.97,
    )
    home = Path.home() / ".openhood"
    openrouter = home / "openrouter.json"
    scorecard = home / "scorecard.json"
    if not (openrouter.exists() and scorecard.exists()):
        pytest.skip("local OpenRouter/scorecard caches not present")
    live = capability.load_capabilities(path=openrouter, scorecard_path=scorecard)
    for model_id, snap in snapshot.models.items():
        facts = live.lookup("lab", model_id)
        assert facts is not None, model_id
        assert facts.aa_intelligence == snap.aa_intelligence, model_id
        assert facts.aa_coding_agent == snap.aa_coding_agent, model_id
        assert facts.terminal_bench == snap.terminal_bench, model_id
        assert facts.terminal_bench_agent == snap.terminal_bench_agent, model_id
        assert facts.terminal_bench_as_of == snap.terminal_bench_as_of, model_id
        assert facts.context == snap.context, model_id
        assert facts.inputs == snap.inputs, model_id
        assert facts.design_arena_elo == snap.design_arena_elo, model_id
        assert facts.design_arena_categories == snap.design_arena_categories, model_id


def test_missing_snapshot_model_has_no_role_fit_and_is_marked_unknown() -> None:
    snapshot = load_snapshot()
    assert snapshot.lookup("gemini-4-vega") is None
    report = build_report("google-ultra-opencode-go")
    rows = {row["id"]: row for row in report["listed"]}
    for model_id in ("lab-google-ultra/gemini-4-vega", "lab-google-ultra/gemini-4-lumen"):
        row = rows[model_id]
        assert row["core_score"] is None
        assert all(value is None for value in row["role_scores"].values())
        assert row["bench_source"] == ""
        assert row["evidence"] == []
        assert "bench: no verified benchmark score" in row["line"]
    with world(load_scenario("google-ultra-opencode-go")) as w:
        vega = next(row for row in w.listed if row.model == "gemini-4-vega")
        assert vega.capability is None
        assert vega.core_score is None
        assert all(score is None for score in vega.role_scores.values())


def test_synthetic_sim_models_are_gated_to_synthetic_mode(tmp_path: Path) -> None:
    bad_models = tmp_path / "models.toml"
    bad_models.write_text(
        '[models."gpt-6.3-astra"]\nname = "GPT-6.3 Astra"\n'
        '[models."gpt-6.3-astra".bench]\naa_intelligence = 99.0\n',
        encoding="utf-8",
    )
    with pytest.raises(ScenarioError, match="real-named models load facts from the capability"):
        load_models(bad_models)

    hybrid = _scenario_file(
        tmp_path,
        _body("", '[scenario.providers."lab-sim-lab"]\n'),
    )
    with pytest.raises(ScenarioError, match='only allowed with capability_mode = "synthetic"'):
        load_scenario_file(hybrid)

    synthetic = _scenario_file(
        tmp_path,
        _body(
            'capability_mode = "synthetic"\nmain = "lab-sim-lab/sim-alpha"',
            '[scenario.providers."lab-sim-lab"]\n',
        ),
    )
    scenario = load_scenario_file(synthetic)
    assert scenario.capability_mode == "synthetic"
    with world(scenario) as w:
        alpha = next(row for row in w.listed if row.model == "sim-alpha")
        assert alpha.capability is not None
        assert alpha.capability.sources == ("synthetic-scenario",)
        assert "Terminal-Bench 4.1 (lab)" in alpha.line
        assert "synthetic-lab" in alpha.line
    report = build_report("plus-opencode-go-cold")
    row = next(item for item in report["listed"] if item["model"] == "gpt-6.3-astra")
    assert row["bench_source"] == "snapshot"
    assert row["snapshot_model"] == "openai/gpt-6.3-astra"
    assert any(
        item.get("signal") == "terminal_bench"
        and item.get("value") == 68.18
        and item.get("as_of") == "2026-12-11"
        and item.get("source") == "scorecard"
        for item in row["evidence"]
    )
    assert report["snapshot"]["captured_at"] == load_snapshot().captured_at
    markdown = format_markdown(report)
    assert "Capability snapshot" in markdown and "snapshot:" in markdown
    vega_report = build_report("google-ultra-opencode-go")
    vega_row = next(item for item in vega_report["listed"] if item["model"] == "gemini-4-vega")
    assert vega_row["bench_source"] == "" and vega_row["evidence"] == []
    assert "none (not in snapshot)" in format_markdown(vega_report)


def test_outcome_taxonomy_is_honest_not_pass_as_success() -> None:
    held = build_report("both-held-no-fallback")
    assert held["outcome"] == "INFEASIBLE"
    assert held["valid"] is True and held["feasible"] is False
    assert held["quality"] == "not_assessed"
    assert "missing_main" in held["degraded_reasons"]
    assert "missing_worker" in held["degraded_reasons"]
    markdown = format_markdown(held)
    assert "Outcome: **INFEASIBLE**" in markdown
    assert "Validation: PASS" not in markdown and "PASS" not in markdown

    single = build_report("single-chatgpt-plus")
    assert single["outcome"] == "DEGRADED"
    assert single["valid"] is True and single["feasible"] is True
    assert {"same_model_critical_roles", "reviewer_not_independent"} <= set(
        single["degraded_reasons"]
    )
    assert "researcher" not in " ".join(single["degraded_reasons"])
    assert "researcher_unavailable_no_web" in single["informational_reasons"]

    vision = build_report("goat-opencode-go-vision-gap")
    assert vision["outcome"] == "DEGRADED"
    assert {"missing_designer", "vision_missing"} <= set(vision["degraded_reasons"])

    feasible = build_report("goat-plus")
    assert feasible["outcome"] == "FEASIBLE"
    assert feasible["valid"] and feasible["feasible"] and feasible["degraded_reasons"] == []
    assert feasible["quality"] == "not_assessed"
    providers = {item["id"]: item for item in feasible["providers"]}
    assert providers["lab-commandcode-goat"]["fee_text"].startswith("$10/month")
    assert providers["lab-commandcode-goat"]["pool_usd"] == 100.0
    assert providers["lab-chatgpt-plus"]["fee_text"].startswith("$20/month")
    assert "$10/month" in format_markdown(feasible)

    with world(load_scenario("plus-claude-api")) as w:
        picks, _ = crew_proposal.check(reference_answer(w.listed), w.listed)
        invalid = assess_outcome(w.listed, picks, ["main: synthetic rule problem"])
        assert invalid["outcome"] == "INVALID"
        assert invalid["valid"] is False

    summary = format_list_markdown([held, single, vision, feasible])
    assert "Outcome" in summary and "Infeasible" not in summary
    assert "PASS" not in summary and "FAIL" not in summary
    assert "INFEASIBLE" in summary and "DEGRADED" in summary and "FEASIBLE" in summary


def test_start_held_and_mid_task_handover_are_distinguished() -> None:
    started = build_report("pro200-leader-exhausted-fallback")
    assert started["handover_stage"] == "start_held"
    assert started["scenario"]["handover_stage"] == "start_held"
    assert started["router_handover_target"] is None
    assert started["fallbacks"]["handover"]["stage"] == "start_held"
    assert "lab-chatgpt-pro-200" not in {row["provider"] for row in started["listed"]}
    assert started["scenario"]["mid_task_failure"] == []

    mid = build_report("pro200-mid-task-handover")
    assert mid["handover_stage"] == "mid_task_simulated"
    assert mid["scenario"]["handover_stage"] == "mid_task_simulated"
    assert mid["scenario"]["mid_task_failure"] == ["lab-chatgpt-pro-200"]
    assert "lab-chatgpt-pro-200" in {row["provider"] for row in mid["listed"]}
    choice = mid["router_handover_target"]
    assert choice is not None
    assert choice["target"] == "lab-anthropic-api/claude-opus-5-5"
    assert choice["code"] == "handover"
    assert choice["simulated"] is True and choice["agent_executed"] is False
    assert "router_handover_target simulation" in choice["label"]
    assert "Agent was not executed" in choice["label"]
    assert choice["target"] != mid["reference"]["picks"]["main"]["model"]
    policy = mid["fallbacks"]["policy"]
    assert policy["enabled"] is True
    assert policy["allow_metered"] is True and policy["allow_cross_provider_data"] is True
    assert policy["max_cost_usd"] == 2.0
    assert "router_handover_target simulation" in format_markdown(mid)


def test_negative_controls_are_rejected_by_real_check() -> None:
    with world(load_scenario("plus-claude-api")) as w:
        answer = copy.deepcopy(reference_answer(w.listed))
        luna = next(row for row in w.listed if row.id == "lab-chatgpt-plus/gpt-6-luna")
        sol = next(row for row in w.listed if row.id == "lab-chatgpt-plus/gpt-6.2-sol")
        fallback = {
            "model": "lab-anthropic-api/claude-opus-5-5",
            "effort": "medium",
            "reason": "cross-provider fallback for the negative control",
        }
        weak = copy.deepcopy(answer)
        weak["main"] = {
            "model": luna.id,
            "effort": "high",
            "reason": "cheap leader",
            "fallback": fallback,
        }
        weak["worker"] = {
            "model": sol.id,
            "effort": "high",
            "reason": "stronger worker",
            "fallback": fallback,
        }
        _, problems = crew_proposal.check(weak, w.listed)
        assert any("main: leader is weaker than worker" in p for p in problems)

        same_family = copy.deepcopy(answer)
        same_family["reviewer"] = {
            "model": sol.id,
            "effort": "high",
            "reason": "same-family reviewer",
            "fallback": fallback,
        }
        _, problems = crew_proposal.check(same_family, w.listed)
        assert any("reviewer: must be another model family" in p for p in problems)

    with world(load_scenario("plus-opencode-go-cold")) as w:
        answer = copy.deepcopy(reference_answer(w.listed))
        answer["worker"] = {
            "model": "lab-chatgpt-plus/gpt-6.2-sol",
            "effort": "high",
            "reason": "mid-cost worker while a cheap close candidate exists",
            "fallback": {
                "model": "lab-opencode-go/deepseek-v4.1-flash",
                "effort": "high",
                "reason": "cross-provider fallback",
            },
        }
        _, problems = crew_proposal.check(answer, w.listed)
        assert any(
            "worker: takes half the work; a cheaper candidate with close verified worker fit" in p
            for p in problems
        )

    with world(load_scenario("google-ultra-opencode-go")) as w:
        answer = copy.deepcopy(reference_answer(w.listed))
        answer["reviewer"] = {
            "model": "lab-google-ultra/gemini-4-vega",
            "effort": "medium",
            "reason": "unverified reviewer",
            "fallback": {
                "model": "lab-opencode-go/glm-5.3",
                "effort": "high",
                "reason": "cross-provider fallback",
            },
        }
        _, problems = crew_proposal.check(answer, w.listed)
        assert any(
            "reviewer: has no verified benchmark score while scored candidates exist" in p
            for p in problems
        )
