"""Router: faz tespiti (has_edited), kural tabanlı politika, Agent'ın opsiyonel entegrasyonu."""

import json
from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.events import HarnessIntervened, ModelReplied
from openhood.core.permissions import PermissionManager
from openhood.core.router import ModelChoice, escalate_after_first_edit, has_edited
from openhood.llm.providers import PROVIDERS
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall, ToolResult, UserMessage
from openhood.tools.base import ToolRegistry

pytestmark = pytest.mark.anyio


def _edit_call(call_id: str = "c1") -> ToolCall:
    return ToolCall(id=call_id, name="edit_file", arguments=json.dumps({"path": "x.py"}))


def test_has_edited_false_before_any_tool_call() -> None:
    assert has_edited([UserMessage(text="selam")]) is False


def test_has_edited_true_after_a_successful_edit() -> None:
    call = _edit_call()
    history = [
        AssistantMessage(tool_calls=(call,)),
        ToolResult(tool_call_id=call.id, content="tamam"),
    ]
    assert has_edited(history) is True


def test_has_edited_false_when_the_edit_errored() -> None:
    call = _edit_call()
    history = [
        AssistantMessage(tool_calls=(call,)),
        ToolResult(tool_call_id=call.id, content="hata", is_error=True),
    ]
    assert has_edited(history) is False


def test_has_edited_false_for_non_edit_tools() -> None:
    call = ToolCall(id="c1", name="read_file", arguments="{}")
    history = [
        AssistantMessage(tool_calls=(call,)),
        ToolResult(tool_call_id=call.id, content="..."),
    ]
    assert has_edited(history) is False


def test_escalate_after_first_edit_drops_to_cheapest_in_discovery() -> None:
    policy = escalate_after_first_edit(PROVIDERS["opencode-go"])

    assert policy(1, "keşif", 0, PROVIDERS["opencode-go"]) == ModelChoice(
        "opencode-go", "deepseek-v4.1-flash"
    )


def test_escalate_after_first_edit_rises_to_default_once_editing() -> None:
    policy = escalate_after_first_edit(PROVIDERS["opencode-go"])

    assert policy(5, "düzenleme", 2_000, PROVIDERS["opencode-go"]) == ModelChoice(
        "opencode-go", "glm-5.3"
    )


def test_escalate_after_first_edit_is_a_noop_when_nothing_is_priced() -> None:
    policy = escalate_after_first_edit(PROVIDERS["chatgpt"])

    assert policy(1, "keşif", 0, PROVIDERS["chatgpt"]) is None
    assert policy(3, "düzenleme", 500, PROVIDERS["chatgpt"]) is None


async def test_agent_without_router_never_switches_models(tmp_path: Path) -> None:
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam")]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        provider="opencode-go",
        model_label="glm-5.3",
    )

    events = [event async for event in agent.run("selam")]

    assert not any(isinstance(e, HarnessIntervened) and e.layer == "router" for e in events)
    (reply,) = [e for e in events if isinstance(e, ModelReplied)]
    assert reply.model == "glm-5.3"


async def test_agent_with_router_switches_to_cheap_model_and_reports_it(tmp_path: Path) -> None:
    tools = ToolRegistry([])
    cheap_llm = ScriptedLLM([AssistantMessage(text="tamam")])
    built: list[tuple[str, str]] = []

    def factory(provider: object, model: str, effort: str | None) -> ScriptedLLM:
        built.append((model, effort or ""))
        return cheap_llm

    agent = Agent(
        ScriptedLLM([AssistantMessage(text="asla çağrılmaz")]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        provider="opencode-go",
        model_label="glm-5.3",
        router=escalate_after_first_edit(PROVIDERS["opencode-go"]),
        llm_factory=factory,
    )

    events = [event async for event in agent.run("selam")]

    switches = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "router"]
    assert len(switches) == 1
    (reply,) = [e for e in events if isinstance(e, ModelReplied)]
    assert reply.model == "deepseek-v4.1-flash"
    assert built == [("deepseek-v4.1-flash", "")]


async def test_agent_with_router_does_not_rebuild_when_already_on_target(
    tmp_path: Path,
) -> None:
    tools = ToolRegistry([])
    built = 0

    def factory(provider: object, model: str, effort: str | None) -> ScriptedLLM:
        nonlocal built
        built += 1
        return ScriptedLLM([AssistantMessage(text="tamam")])

    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam")]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        provider="opencode-go",
        model_label="deepseek-v4.1-flash",  # zaten keşif fazının hedefinde
        router=escalate_after_first_edit(PROVIDERS["opencode-go"]),
        llm_factory=factory,
    )

    events = [event async for event in agent.run("selam")]

    assert built == 0
    assert not any(isinstance(e, HarnessIntervened) and e.layer == "router" for e in events)
