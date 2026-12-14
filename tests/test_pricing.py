"""Maliyet: fiyat tablosu, adım ve oturum toplamı, -p json'daki `total_cost_usd`."""

from pathlib import Path

import pytest

from openhood.cli.headless import result_object
from openhood.core.agent import Agent
from openhood.core.events import ModelReplied, TaskFinished
from openhood.core.permissions import PermissionManager
from openhood.llm.pricing import PRICES, Price, Tiered, cost_usd, format_cost, price_of, total_cost
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage
from openhood.tools.base import ToolRegistry

pytestmark = pytest.mark.anyio


def test_cost_prices_cached_input_separately() -> None:
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=100_000, cached_tokens=400_000)

    cost = cost_usd("opencode-go", "deepseek-v4.1-flash", usage)

    # 600k taze × 0,15 + 400k önbellek × 0,003 + 100k çıktı × 0,6 (USD / 1M)
    assert cost == pytest.approx(0.1512)


def test_context_tier_switches_to_the_long_price() -> None:
    low = TokenUsage(input_tokens=100_000, output_tokens=1_000)
    high = TokenUsage(input_tokens=100_001, output_tokens=1_000)

    assert cost_usd("anthropic", "claude-haiku-5-5", low) == pytest.approx(
        (100_000 * 0.1 + 1_000 * 0.5) / 1e6
    )
    assert cost_usd("anthropic", "claude-haiku-5-5", high) == pytest.approx(
        (100_001 * 0.5 + 1_000 * 2.5) / 1e6
    )


def test_unknown_price_or_usage_is_none_never_invented() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=10)

    assert cost_usd("chatgpt", "gpt-6-luna", usage) is None  # abonelik: token fiyatı yok
    assert cost_usd("openrouter", "openai/gpt-oss-120b", usage) is None
    assert cost_usd("anthropic", "claude-yeni", usage) is None
    assert cost_usd(None, None, usage) is None
    assert cost_usd("anthropic", "claude-opus-5-5", None) is None
    assert cost_usd("anthropic", "claude-opus-5-5", TokenUsage(input_tokens=5)) is None
    assert price_of("anthropic", "claude-yeni") is None
    assert total_cost([None, None]) is None and total_cost([]) is None
    assert total_cost([0.5, None, 0.25]) == 0.75
    assert format_cost(None) == "—" and format_cost(0.01234) == "$0.0123"
    assert format_cost(12.3456) == "$12.35"


def test_table_is_sane() -> None:
    assert price_of("opencode-go", "DeepSeek-V4.1-Flash") == Price(0.15, 0.003, 0.6)
    for (provider, model), entry in PRICES.items():
        prices = [entry.base, entry.long] if isinstance(entry, Tiered) else [entry]
        assert provider and model == model.lower()
        assert all(p.input > 0 and p.output > 0 and 0 <= p.cached <= p.input for p in prices)


async def test_agent_puts_the_cost_on_each_reply_and_the_json_result_sums_it(
    tmp_path: Path,
) -> None:
    tools = ToolRegistry([])
    usage = TokenUsage(input_tokens=2_000_000, output_tokens=0, cached_tokens=0)
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam", usage=usage)]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        provider="opencode-go",
        model_label="deepseek-v4.1-flash",
    )

    events = [event async for event in agent.run("selam")]

    (reply,) = [e for e in events if isinstance(e, ModelReplied)]
    assert reply.cost_usd == pytest.approx(0.3)
    assert reply.provider == "opencode-go"
    assert reply.model == "deepseek-v4.1-flash"
    result = result_object(events, session_id="s", log_path=None, duration_ms=1)
    assert result["total_cost_usd"] == pytest.approx(0.3)


async def test_unpriced_model_leaves_cost_unknown_in_events_and_json(tmp_path: Path) -> None:
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM(
            [AssistantMessage(text="tamam", usage=TokenUsage(input_tokens=5, output_tokens=5))]
        ),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        provider="chatgpt",
        model_label="gpt-6-luna",
    )

    events = [event async for event in agent.run("selam")]

    assert all(e.cost_usd is None for e in events if isinstance(e, ModelReplied))
    assert isinstance(events[-1], TaskFinished)
    assert (
        result_object(events, session_id=None, log_path=None, duration_ms=1)["total_cost_usd"]
        is None
    )


def test_old_model_replied_records_still_read() -> None:
    old = ModelReplied.model_validate({"kind": "model_replied", "step": 1, "text": "x"})

    assert old.cost_usd is None
    assert old.provider is None
    assert old.model is None
