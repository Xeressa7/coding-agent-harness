"""Real LLM probe runner for scenario-lab prompts (explicitly budgeted, never in CI).

Inside a scenario `world()` this captures the real production prompt/listing, then calls a real
LLM through the production provider adapters and the real `crew_proposal.ask/check` loop.
Tests inject an async LLM client, so no network or credential is needed in the default suite.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from openhood.core import crew_proposal
from openhood.llm import pricing, providers
from openhood.llm.base import LLMClient
from openhood.messages import AssistantMessage, Message, TokenUsage, ToolSpec
from openhood.scenario.evaluate import QUALITY_NOTE, assess_outcome
from openhood.scenario.schema import load_scenario
from openhood.scenario.world import world

CALLS_PER_RUN = crew_proposal.MAX_ATTEMPTS  # worst case: one answer plus each correction
CHARS_PER_TOKEN = 4
ASSUMED_OUTPUT_TOKENS = 1200
HTTP_TIMEOUT_SECONDS = 180.0
PROBE_LABEL = "Real LLM probe — not the lab reference; quality not assessed"


class ProbeError(Exception):
    """A probe could not start or could not be tracked safely."""


class ProbeBudgetError(ProbeError):
    """The explicit budget does not cover the estimated/actual call cost."""


def _usage_dict(usage: TokenUsage | None) -> dict[str, int | None]:
    if usage is None:
        return {
            "input_tokens": None,
            "output_tokens": None,
            "cached_tokens": None,
            "reasoning_tokens": None,
        }
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cached_tokens": usage.cached_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
    }


def _picks_json(picks: dict[str, crew_proposal.Pick]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for role, pick in picks.items():
        out[role] = {
            "model": pick.target.label,
            "effort": pick.target.effort,
            "reason": pick.reason,
            "fallback": pick.fallback.label if pick.fallback else None,
            "fallback_effort": pick.fallback.effort if pick.fallback else None,
            "fallback_reason": pick.fallback_reason,
        }
    return out


class _RecordingLLM:
    """Wraps the real/injected client and records raw replies, usage and latency."""

    def __init__(self, inner: LLMClient) -> None:
        self.inner = inner
        self.attempts: list[dict[str, Any]] = []
        self._started = 0.0

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self._started = time.perf_counter()
        before = len(self.attempts)
        reply = await self.inner.complete(history, tools)
        latency_ms = round((time.perf_counter() - self._started) * 1000, 2)
        self.attempts.append(
            {
                "index": before + 1,
                "text": reply.text or "",
                "usage": _usage_dict(reply.usage),
                "latency_ms": latency_ms,
            }
        )
        return reply

    def finish_attempt(
        self,
        index: int,
        *,
        listed: Sequence[crew_proposal.Listed],
        provider: str,
        model: str,
        at: datetime,
        usage_model: TokenUsage | None,
    ) -> None:
        attempt = self.attempts[index]
        parsed = crew_proposal.parse_answer(attempt["text"])
        picks, problems = crew_proposal.check(parsed, listed)
        cost = pricing.cost_usd(
            pricing.price_provider(provider) or provider, model, usage_model, at
        )
        attempt["parsed"] = parsed
        attempt["picks"] = _picks_json(dict(picks))
        attempt["problems"] = list(problems)
        attempt["cost_usd"] = cost


class _ReplyRecorder(LLMClient):
    """Protocol wrapper around `_RecordingLLM` used by `crew_proposal.ask`."""

    def __init__(self, recorder: _RecordingLLM) -> None:
        self._recorder = recorder

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        return await self._recorder.complete(history, tools)


def _parse_llm_spec(spec: str) -> tuple[str, str]:
    provider, separator, model = spec.strip().partition("/")
    if not separator or not provider or not model:
        raise ProbeError("--llm must be provider/model")
    return provider, model


def _estimate_run_usd(prompt: str, price: pricing.Price) -> float:
    input_tokens = math.ceil(len(prompt) / CHARS_PER_TOKEN) + 300
    return (
        CALLS_PER_RUN
        * (input_tokens * price.input + ASSUMED_OUTPUT_TOKENS * price.output)
        / 1_000_000
    )


def _prepare_scenarios(names: Sequence[str]) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for name in names:
        scenario = load_scenario(name)
        with world(scenario) as w:
            prepared.append(
                {
                    "name": name,
                    "prompt": w.prompt(),
                    "now": scenario.now,
                }
            )
    return prepared


async def run_probes(
    names: Sequence[str],
    *,
    llm_spec: str,
    effort: str | None = None,
    runs: int = 1,
    max_usd: float,
    out: Path | str | None = None,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    """Run real (or injected) LLM probes for scenarios with a hard cost ceiling."""
    if not names:
        raise ProbeError("at least one scenario name is required")
    if not math.isfinite(max_usd) or max_usd <= 0:
        raise ProbeBudgetError(
            "--max-usd must be a positive number; the probe refuses to call a real LLM "
            "without an explicit budget (0 = no network)"
        )
    if runs < 1:
        raise ProbeError("--runs must be at least 1")
    provider_name, model = _parse_llm_spec(llm_spec)
    try:
        provider = providers.get_provider(provider_name)
    except providers.ProviderError as exc:
        raise ProbeError(str(exc)) from exc
    if effort and provider.efforts and effort not in provider.efforts:
        raise ProbeError(
            f"effort '{effort}' is not a level of {provider_name} "
            f"(known: {', '.join(provider.efforts)})"
        )
    price = pricing.price_of(pricing.price_provider(provider_name) or provider_name, model)
    if price is None:
        raise ProbeError(
            f"price unknown for {provider_name}/{model}; cannot enforce --max-usd, refusing"
        )
    scenario_names = list(names)
    prepared = _prepare_scenarios(scenario_names)
    estimates = {item["name"]: _estimate_run_usd(item["prompt"], price) for item in prepared}
    estimated_total = sum(estimates.values()) * runs
    if estimated_total > max_usd:
        raise ProbeBudgetError(
            f"estimated cost ${estimated_total:.4f} for {len(prepared)} scenario(s) x {runs} "
            f"run(s) exceeds --max-usd ${max_usd:.4f}; reduce scope or raise the budget"
        )

    http: httpx.AsyncClient | None = None
    client: LLMClient
    if llm is not None:
        client = llm
    else:
        ready, missing = providers.readiness(provider)
        if not ready:
            raise ProbeError(f"provider {provider_name} not ready: {missing}")
        http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
        try:
            client = providers.make_llm(provider, model, effort, http)
        except Exception:
            await http.aclose()
            raise

    spent = 0.0
    stopped: str | None = None
    stop_message = ""
    scenario_payloads: list[dict[str, Any]] = []
    try:
        for item in prepared:
            if stopped:
                break
            result_runs: list[dict[str, Any]] = []
            with world(load_scenario(item["name"])) as w:
                scenario = w.scenario
                listed = tuple(w.listed)
                user_plans = dict(w.built.user_plans)
                windows = dict(w.built.windows)
                prompt = w.prompt()
                for run_index in range(1, runs + 1):
                    if stopped:
                        break
                    estimate_run = estimates[item["name"]]
                    if spent + estimate_run > max_usd:
                        stopped = "budget_before_run"
                        stop_message = (
                            f"stopped before {item['name']} run {run_index}: spent ${spent:.4f} + "
                            f"estimated next run ${estimate_run:.4f} exceeds "
                            f"--max-usd ${max_usd:.4f}"
                        )
                        break
                    recorder = _RecordingLLM(client)
                    started = time.perf_counter()
                    error_code = ""
                    error_detail = ""
                    picks: dict[str, crew_proposal.Pick] = {}
                    problems: list[str] = []
                    usage_models: list[TokenUsage | None] = []
                    try:
                        picks, usages = await crew_proposal.ask(
                            _ReplyRecorder(recorder),
                            listed,
                            user_plans,
                            windows,
                            scenario.now,
                        )
                        problems = []
                        usage_models = list(usages)
                    except crew_proposal.ProposalFailed as exc:
                        error_code = exc.code
                        error_detail = exc.detail
                        usage_models = list(exc.usages)
                    except Exception as exc:  # adapter/network failure: report, never fabricate
                        error_code = "model"
                        error_detail = f"{type(exc).__name__}: {exc}"
                    latency_ms = round((time.perf_counter() - started) * 1000, 2)

                    # Reconstruct per-attempt checks with the real `check` using that attempt's
                    # text while the scenario world (plan/subscription globals) is still active.
                    attempt_costs: list[float | None] = []
                    for index in range(len(recorder.attempts)):
                        usage = usage_models[index] if index < len(usage_models) else None
                        recorder.finish_attempt(
                            index,
                            listed=listed,
                            provider=provider_name,
                            model=model,
                            at=scenario.now,
                            usage_model=usage,
                        )
                        attempt_costs.append(recorder.attempts[index]["cost_usd"])
                    if recorder.attempts and not error_code:
                        last = recorder.attempts[-1]
                        problems = list(last["problems"])
                    elif recorder.attempts and error_code == "invalid":
                        last = recorder.attempts[-1]
                        problems = list(last["problems"]) or [f"{error_code}: {error_detail}"]
                        parsed = last.get("parsed")
                        picks, _ = crew_proposal.check(parsed, listed)
                    elif error_code:
                        problems = (
                            [f"{error_code}: {error_detail}"] if error_detail else [error_code]
                        )

                    outcome = assess_outcome(listed, picks, problems)
                    if attempt_costs and all(cost is not None for cost in attempt_costs):
                        run_cost: float | None = sum(cost or 0.0 for cost in attempt_costs)
                    else:
                        run_cost = None
                    run_payload: dict[str, Any] = {
                        "run": run_index,
                        "attempts": [dict(attempt) for attempt in recorder.attempts],
                        "picks": _picks_json(picks),
                        "problems": problems,
                        "valid": outcome["valid"],
                        "feasible": outcome["feasible"],
                        "degraded_reasons": outcome["degraded_reasons"],
                        "outcome": outcome["outcome"],
                        "quality": outcome["quality"],
                        "informational_reasons": outcome["informational_reasons"],
                        "latency_ms": latency_ms,
                        "cost_usd": run_cost,
                        "error_code": error_code,
                        "error_detail": error_detail,
                    }
                    result_runs.append(run_payload)
                    if run_cost is None:
                        if not recorder.attempts and error_code:
                            stopped = error_code
                            stop_message = (
                                f"stopped after {item['name']} run {run_index}: "
                                f"{error_code}: {error_detail}"
                            )
                        else:
                            stopped = "usage_missing"
                            stop_message = (
                                f"stopped after {item['name']} run {run_index}: provider did not "
                                "report token usage, cost cannot be tracked against --max-usd"
                            )
                        break
                    spent += run_cost
                    if spent > max_usd:
                        stopped = "budget_exceeded_after_call"
                        stop_message = (
                            f"stopped after {item['name']} run {run_index}: actual cost "
                            f"${spent:.4f} exceeds --max-usd ${max_usd:.4f}"
                        )
                        break
            scenario_payloads.append(
                {
                    "scenario": item["name"],
                    "prompt": prompt,
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    "runs": result_runs,
                }
            )
    finally:
        if http is not None:
            await http.aclose()

    payload: dict[str, Any] = {
        "kind": "real_llm_probe",
        "label": PROBE_LABEL,
        "quality_note": QUALITY_NOTE,
        "proposer": {
            "spec": llm_spec,
            "provider": provider_name,
            "model": model,
            "effort": effort,
            "injected": llm is not None,
        },
        "scenario_names": scenario_names,
        "runs_per_scenario": runs,
        "max_usd": max_usd,
        "estimated_usd": round(estimated_total, 6),
        "spent_usd": round(spent, 6),
        "stopped": stopped,
        "stop_message": stop_message,
        "scenarios": scenario_payloads,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if out is not None:
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
    return payload


def format_probe_table(payload: dict[str, Any]) -> str:
    proposer = payload["proposer"]
    lines = [
        "# Real LLM probe (not the lab reference; quality = not_assessed)",
        "",
        f"proposer: `{proposer['spec']}` effort={proposer['effort'] or '-'} "
        f"injected={proposer['injected']}; runs/scenario={payload['runs_per_scenario']}; "
        f"max_usd=${payload['max_usd']:.4f}; estimated=${payload['estimated_usd']:.4f}; "
        f"spent=${payload['spent_usd']:.4f}",
        "",
        "| Scenario | Run | Outcome | Valid | Feasible | Degraded | Attempts | Cost USD |"
        " Latency ms | Error |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for scenario in payload["scenarios"]:
        for run in scenario["runs"]:
            cost = "-" if run["cost_usd"] is None else f"{run['cost_usd']:.4f}"
            lines.append(
                f"| `{scenario['scenario']}` | {run['run']} | {run['outcome']} | "
                f"{run['valid']} | {run['feasible']} | "
                f"{', '.join(run['degraded_reasons']) or '-'} | {len(run['attempts'])} | "
                f"{cost} | {run['latency_ms']:.1f} | {run['error_code'] or '-'} |"
            )
    if payload.get("stop_message"):
        lines += ["", f"Stopped: {payload['stop_message']}"]
    return "\n".join(lines) + "\n"


__all__ = [
    "PROBE_LABEL",
    "ProbeBudgetError",
    "ProbeError",
    "format_probe_table",
    "run_probes",
]
