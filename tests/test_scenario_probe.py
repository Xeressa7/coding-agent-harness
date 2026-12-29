"""Real LLM probe runner tests: fake async LLM, budget ceiling, parse/retry, CLI smoke.

No test opens a network connection or reads a real credential.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli.app import app as cli_app
from openhood.llm import live_plans, plan_table, plans, pricing, providers
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage
from openhood.scenario.evaluate import build_report
from openhood.scenario.probe import (
    ProbeBudgetError,
    format_probe_table,
    run_probes,
)

SPEC = "openai/gpt-6.3-astra"


def _usage(input_tokens: int = 1000, output_tokens: int = 200) -> TokenUsage:
    return TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens, cached_tokens=0)


def _valid_answer() -> dict:
    return copy.deepcopy(build_report("plus-claude-api")["reference"]["answer"])


def _scenario_box() -> tuple[dict, dict, dict]:
    report = build_report("plus-claude-api")
    return report, report["prompt"], _valid_answer()


def test_probe_valid_answer_uses_real_prompt_and_cleans_up_world(tmp_path: Path) -> None:
    report, prompt, answer = _scenario_box()
    before_providers = dict(providers.PROVIDERS)
    before_table = plan_table.active()
    before_allowance = copy.deepcopy(plans.ALLOWANCE_USD)
    fake = ScriptedLLM([AssistantMessage(text=json.dumps(answer), usage=_usage())])
    out = tmp_path / "probe.json"
    payload = asyncio.run(
        run_probes(
            ["plus-claude-api"],
            llm_spec=SPEC,
            max_usd=5.0,
            runs=1,
            out=out,
            llm=fake,
        )
    )
    assert payload["kind"] == "real_llm_probe"
    assert "not the lab reference" in payload["label"]
    assert payload["proposer"]["provider"] == "openai"
    assert payload["proposer"]["model"] == "gpt-6.3-astra"
    assert payload["proposer"]["injected"] is True
    assert payload["stopped"] is None
    scenario = payload["scenarios"][0]
    assert scenario["scenario"] == "plus-claude-api"
    assert scenario["prompt"] == prompt
    assert "lab-chatgpt-plus/gpt-6.3-astra" in scenario["prompt"]
    assert "bench:" in scenario["prompt"]
    assert fake.received and fake.received[0][0].text == prompt  # type: ignore[union-attr]
    run = scenario["runs"][0]
    assert run["valid"] is True and run["outcome"] in {"FEASIBLE", "DEGRADED"}
    assert run["quality"] == "not_assessed"
    assert run["problems"] == []
    assert len(run["attempts"]) == 1
    attempt = run["attempts"][0]
    assert attempt["text"] == json.dumps(answer)
    assert attempt["parsed"] is not None
    assert attempt["problems"] == []
    assert attempt["parsed"]["main"]["model"]
    assert run["picks"]["main"]["model"] == report["reference"]["picks"]["main"]["model"]
    expected_cost = pricing.cost_usd(
        "openai",
        "gpt-6.3-astra",
        _usage(),
        datetime.fromisoformat(report["scenario"]["now"]),
    )
    assert expected_cost is not None and expected_cost > 0
    assert run["cost_usd"] == pytest.approx(expected_cost)
    assert payload["spent_usd"] == pytest.approx(expected_cost)
    assert run["latency_ms"] >= 0
    assert out.exists()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["proposer"]["spec"] == SPEC
    assert saved["spent_usd"] == pytest.approx(expected_cost)
    assert "plus-claude-api" in format_probe_table(payload)
    assert "not the lab reference" in format_probe_table(payload)
    assert before_providers == providers.PROVIDERS
    assert plan_table.active() is before_table
    assert before_allowance == plans.ALLOWANCE_USD
    assert live_plans.tier() == "go"


def test_probe_invalid_answer_retries_through_real_ask() -> None:
    _, _, answer = _scenario_box()
    invalid = copy.deepcopy(answer)
    invalid["main"].pop("fallback")
    fake = ScriptedLLM(
        [
            AssistantMessage(text=json.dumps(invalid), usage=_usage()),
            AssistantMessage(text=json.dumps(answer), usage=_usage()),
        ]
    )
    payload = asyncio.run(run_probes(["plus-claude-api"], llm_spec=SPEC, max_usd=5.0, llm=fake))
    run = payload["scenarios"][0]["runs"][0]
    assert len(run["attempts"]) == 2
    assert len(fake.received) == 2
    first, second = run["attempts"]
    assert first["text"] == json.dumps(invalid)
    assert any("fallback from another provider is required" in p for p in first["problems"])
    assert second["problems"] == [] and second["picks"]
    assert run["valid"] is True and run["problems"] == []
    retry = fake.received[1][-1]
    assert "Your answer breaks these rules" in retry.text  # type: ignore[union-attr]
    assert "fallback from another provider is required" in retry.text  # type: ignore[union-attr]


def test_probe_parse_failure_is_invalid_with_raw_attempts() -> None:
    fake = ScriptedLLM(
        [
            AssistantMessage(text="not json at all", usage=_usage()),
            AssistantMessage(text="still not json", usage=_usage()),
            AssistantMessage(text="still not json again", usage=_usage()),
        ]
    )
    payload = asyncio.run(run_probes(["plus-claude-api"], llm_spec=SPEC, max_usd=5.0, llm=fake))
    run = payload["scenarios"][0]["runs"][0]
    assert len(run["attempts"]) == 3
    assert [attempt["text"] for attempt in run["attempts"]] == [
        "not json at all",
        "still not json",
        "still not json again",
    ]
    assert all(attempt["parsed"] is None for attempt in run["attempts"])
    assert run["problems"] == ["the answer is not a JSON object"]
    assert run["valid"] is False
    assert run["outcome"] == "INVALID"
    assert run["error_code"] == "invalid"
    assert run["picks"] == {}


def test_probe_budget_refuses_before_calls_and_stops_after_overrun() -> None:
    fake = ScriptedLLM([AssistantMessage(text="{}", usage=_usage())])
    with pytest.raises(ProbeBudgetError, match="explicit budget"):
        asyncio.run(run_probes(["plus-claude-api"], llm_spec=SPEC, max_usd=0, llm=fake))
    with pytest.raises(ProbeBudgetError, match="estimated cost"):
        asyncio.run(run_probes(["plus-claude-api"], llm_spec=SPEC, max_usd=1e-9, llm=fake))
    assert fake.received == []

    _, _, answer = _scenario_box()
    huge_usage = TokenUsage(input_tokens=10_000_000, output_tokens=1_000_000, cached_tokens=0)
    overrun = ScriptedLLM([AssistantMessage(text=json.dumps(answer), usage=huge_usage)])
    payload = asyncio.run(
        run_probes(
            ["plus-claude-api"],
            llm_spec=SPEC,
            max_usd=1.0,
            runs=2,
            llm=overrun,
        )
    )
    assert len(overrun.received) == 1
    assert payload["stopped"] == "budget_exceeded_after_call"
    assert "exceeds --max-usd" in payload["stop_message"]
    assert len(payload["scenarios"][0]["runs"]) == 1
    assert payload["spent_usd"] == pytest.approx(120.0)
    assert payload["spent_usd"] > payload["max_usd"]


def test_probe_rejects_unknown_price_or_bad_spec() -> None:
    from openhood.scenario.probe import ProbeError

    fake = ScriptedLLM([])
    with pytest.raises(ProbeError, match="provider/model"):
        asyncio.run(run_probes(["plus-claude-api"], llm_spec="bad", max_usd=5.0, llm=fake))
    with pytest.raises(ProbeError, match="price unknown"):
        asyncio.run(
            run_probes(
                ["plus-claude-api"],
                llm_spec="openai/not-a-priced-model",
                max_usd=5.0,
                llm=fake,
            )
        )
    with pytest.raises(ProbeError, match="not a level"):
        asyncio.run(
            run_probes(
                ["plus-claude-api"],
                llm_spec=SPEC,
                effort="bogus",
                max_usd=5.0,
                llm=fake,
            )
        )
    with pytest.raises(ProbeError, match="sağlayıcı yok"):
        asyncio.run(
            run_probes(
                ["plus-claude-api"],
                llm_spec="no-such-provider/model",
                max_usd=5.0,
                llm=fake,
            )
        )
    assert fake.received == []


def test_probe_estimate_uses_the_real_attempt_cap() -> None:
    from openhood.core import crew_proposal
    from openhood.scenario import probe

    assert probe.CALLS_PER_RUN == crew_proposal.MAX_ATTEMPTS == 3


def test_probe_first_call_error_is_not_labelled_as_missing_usage() -> None:
    class BrokenLLM:
        async def complete(self, history, tools=()):  # type: ignore[no-untyped-def]
            raise RuntimeError("adapter patladı")

    payload = asyncio.run(
        run_probes(["plus-claude-api"], llm_spec=SPEC, max_usd=5.0, llm=BrokenLLM())
    )
    assert payload["stopped"] != "usage_missing"
    assert payload["stopped"] == "model"
    assert "adapter patladı" in payload["stop_message"]
    assert payload["scenarios"][0]["runs"][0]["attempts"] == []


def test_probe_cli_help_and_budget_refusal_no_network() -> None:
    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["scenario", "probe", "--help"])
    assert help_result.exit_code == 0, help_result.output
    for option in ("--llm", "--effort", "--runs", "--max-usd", "--out"):
        assert option in help_result.output

    missing_budget = runner.invoke(cli_app, ["scenario", "probe", "plus-claude-api", "--llm", SPEC])
    assert missing_budget.exit_code == 2
    assert "--max-usd" in missing_budget.output

    zero_budget = runner.invoke(
        cli_app,
        ["scenario", "probe", "plus-claude-api", "--llm", SPEC, "--max-usd", "0"],
    )
    assert zero_budget.exit_code == 2
    assert "--max-usd" in zero_budget.output

    tiny_budget = runner.invoke(
        cli_app,
        ["scenario", "probe", "plus-claude-api", "--llm", SPEC, "--max-usd", "0.000001"],
    )
    assert tiny_budget.exit_code == 2
    assert "estimated cost" in tiny_budget.output
