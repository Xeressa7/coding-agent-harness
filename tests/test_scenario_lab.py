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
from openhood.core import crew_proposal, roles
from openhood.llm import live_plans, plan_table, plans, pricing, providers
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage
from openhood.scenario.evaluate import (
    LAB_NOTE,
    build_report,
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
    scenario = load_scenario("single-opencode-go")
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
        assert build_report("single-opencode-go")["metrics"]["training_models"] == [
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
    assert report["reference"]["validation_passed"] is True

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
    assert report["reference"]["validation_passed"] is True, report["reference"][
        "validation_problems"
    ]
    assert report["metrics"]["validation_problems"] == []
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

    held = build_report("both-held-no-fallback")
    assert held["listed"] == [] and held["fallbacks"]["fallback_targets"]["main"] is None
    assert set(held["metrics"]["roles_unavailable"]) == set(crew_proposal.PROPOSAL_ROLES)
    assert set(held["fallbacks"]["unavailable_roles"]) == set(roles.CREW_ROLES)


def test_capability_facts_are_marked_synthetic_in_listing() -> None:
    with world(load_scenario("plus-opencode-go-cold")) as w:
        assert all(
            row.capability is not None for row in w.listed if row.model != "beam-contributor"
        )
        astra = next(row for row in w.listed if row.model == "gpt-6.3-astra")
        assert astra.capability is not None
        assert astra.capability.sources == ("synthetic-scenario",)
        assert "Terminal-Bench 4.1 (lab)" in astra.line
        assert "synthetic-lab" in astra.line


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
    assert report["reference"]["validation_passed"] is True
    assert report["reference"]["picks"]["main"]["model"]

    text = runner.invoke(cli_app, ["scenario", "run", "plus-opencode-go-cold"])
    assert text.exit_code == 0, text.output
    assert "lab reference" in text.output.lower() and "Providers" in text.output

    all_text = runner.invoke(cli_app, ["scenario", "run"])
    assert all_text.exit_code == 0, all_text.output
    assert "plus-opencode-go-cold" in all_text.output

    missing = runner.invoke(cli_app, ["scenario", "run", "does-not-exist"])
    assert missing.exit_code != 0
