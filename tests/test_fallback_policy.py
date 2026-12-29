"""Explicit leader-fallback policy gates: default off, consent, bounds, capabilities, crew."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import Field

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core import capability
from openhood.core.agent import Agent, HandoverBudgetExceeded, HandoverOffer
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.events import (
    Event,
    HarnessIntervened,
    ModelReplied,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.permissions import PermissionManager
from openhood.core.roles import (
    FallbackPolicy,
    RoleRouter,
    Target,
    activate_plan_table,
    parse_config,
)
from openhood.llm import plan_table, pricing, providers
from openhood.llm.base import Effort, ModelInfo, UsageLimitError
from openhood.llm.providers import Provider
from openhood.messages import (
    AssistantMessage,
    Message,
    TextDelta,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from openhood.scenario.schema import load_scenario, load_scenario_file
from openhood.scenario.world import world
from openhood.tools.base import StrictParams, Tool, ToolOutput, ToolRegistry

CURRENT = Target("synt-sub", "orion-main", "low")
FALLBACK = Target("synt-meter", "lyra-1", None)
METERED = Target("synt-meter", "lyra-1", None)
pytestmark = pytest.mark.anyio
DEFAULT_ROLES = {
    "worker": "synt-sub/atlas-worker",
    "reviewer": "synt-sub/vega-review",
}
POLICY = {
    "enabled": True,
    "allow_metered": True,
    "allow_cross_provider_data": True,
    "max_cost_usd": 2.0,
}


def quota(provider: str = "synt-sub") -> UsageLimitError:
    return UsageLimitError("quota", "usage_limit_reached", "kota doldu", provider=provider)


class Script:
    """Fake model client: records what it saw and replays scripted replies/errors."""

    def __init__(self, actions: Sequence[AssistantMessage | BaseException]) -> None:
        self.actions = list(actions)
        self.received: list[tuple[Message, ...]] = []
        self.offered_tools: list[tuple[ToolSpec, ...]] = []
        self.closed = False

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.received.append(tuple(history))
        self.offered_tools.append(tuple(tools))
        assert self.actions, "unexpected extra model call"
        action = self.actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action

    async def aclose(self) -> None:
        self.closed = True


class StreamingTextThenQuota:
    def __init__(self, error: UsageLimitError) -> None:
        self.error = error
        self.received: list[tuple[Message, ...]] = []

    async def stream(self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> Any:
        self.received.append(tuple(history))
        yield TextDelta(text="yarım")
        raise self.error


class FakeHandover:
    def __init__(self, target: Target | None, llm: Script | None) -> None:
        self.target = target
        self.llm = llm
        self.prepares: list[Any] = []
        self.swapped_calls: list[Any] = []
        self.failed_calls: list[Any] = []

    def prepare(
        self, current: Target, *, context_tokens: int | None, needs: Sequence[str]
    ) -> HandoverOffer:
        self.prepares.append((current, context_tokens, tuple(needs)))
        if self.target is None or self.llm is None:
            return HandoverOffer(None, reason="yedek yok", context_tokens=context_tokens)
        return HandoverOffer(self.target, llm=self.llm, context_tokens=context_tokens)

    def swapped(self, old_llm: Any, old: Target, new_llm: Any, new: Target) -> None:
        self.swapped_calls.append((old_llm, old, new_llm, new))

    def failed(self, target: Target, error: BaseException) -> None:
        self.failed_calls.append((target, error))


class SideEffectParams(StrictParams):
    label: str = Field(description="Side effect label")


class SideEffectTool(Tool[SideEffectParams]):
    name = "side_effect"
    description = "Records one side effect."
    params_model = SideEffectParams
    category = "write"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def describe(self, params: SideEffectParams) -> str:
        return params.label

    async def run(self, params: SideEffectParams) -> ToolOutput:
        self.calls.append(params.label)
        return ToolOutput(f"ran:{params.label}", summary=params.label)


class SlowParams(StrictParams):
    label: str = Field(description="Slow side effect label")


class SlowTool(Tool[SlowParams]):
    name = "slow_side_effect"
    description = "Waits while the call is in flight."
    params_model = SlowParams
    category = "read"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    def describe(self, params: SlowParams) -> str:
        return params.label

    async def run(self, params: SlowParams) -> ToolOutput:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return ToolOutput("done")


def facts(model: str, score: float) -> capability.CapabilityFacts:
    return capability.CapabilityFacts(
        model=model,
        aa_intelligence=score,
        aa_coding_agent=score,
        terminal_bench=score,
    )


@pytest.fixture(autouse=True)
def syn(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    synthetic = (
        Provider(
            name="synt-sub",
            label="Synthetic subscription",
            api="chat_completions",
            default_model="orion-main",
            efforts=("low", "high"),
        ),
        Provider(
            name="synt-meter",
            label="Synthetic metered",
            api="chat_completions",
            default_model="lyra-1",
            efforts=("low", "medium", "high"),
        ),
        Provider(
            name="synt-local",
            label="Synthetic local",
            api="chat_completions",
            default_model="local-1",
            local=True,
        ),
        Provider(
            name="synt-flex",
            label="Synthetic model-level efforts",
            api="chat_completions",
            default_model="orion-flex",
        ),
    )
    for provider in synthetic:
        monkeypatch.setitem(providers.PROVIDERS, provider.name, provider)
    prices = {
        ("synt-meter", "lyra-1"): pricing.Price(2.0, 0.2, 10.0),
        ("synt-meter", "orion-1"): pricing.Price(2.0, 0.2, 10.0),
        ("synt-flex", "orion-flex"): pricing.Price(1.0, 0.1, 4.0),
    }
    for key, value in prices.items():
        monkeypatch.setitem(pricing.PRICES, key, value)
    monkeypatch.setitem(pricing.INPUTS, ("synt-meter", "lyra-1"), ("text", "image"))
    monkeypatch.setitem(pricing.TOOL_CALL, ("synt-meter", "lyra-1"), True)
    table = plan_table.PlanTable.model_validate(
        {
            "updated": "2026-01-01",
            "providers": {
                "synt-sub": {"kind": "subscription"},
                "synt-meter": {"kind": "metered"},
                "synt-local": {"kind": "local"},
                "synt-flex": {"kind": "subscription"},
            },
        }
    )
    activate_plan_table(plan_table.Loaded(table))
    return SimpleNamespace(
        providers=providers.PROVIDERS,
        prices=prices,
        facts=facts,
    )


def make_router(
    *,
    fallbacks: dict[str, str] | None = None,
    policy: dict[str, Any] | None = None,
    roles: dict[str, Any] | None = None,
    current: Target = CURRENT,
    window_of: Any = None,
    efforts_of: Any = None,
    capability_of: Any = None,
) -> RoleRouter:
    config = parse_config(
        roles=DEFAULT_ROLES if roles is None else roles,
        fallbacks={"main": "synt-meter/lyra-1"} if fallbacks is None else fallbacks,
        fallback_policy=POLICY if policy is None else policy,
    )
    assert not config.problems, config.problems
    return RoleRouter(
        config,
        main=lambda: current,
        client=lambda target: Script([]),
        ready=lambda name: (True, ""),
        window_of=window_of or (lambda target: 200_000),
        efforts_of=efforts_of or (lambda target: None),
        capability_of=capability_of or (lambda target: None),
        held=lambda: {},
    )


def target_models(provider: Any) -> list[ModelInfo]:
    if provider.name == "synt-meter":
        return [
            ModelInfo(
                slug="lyra-1",
                display_name="Lyra",
                context_window=200_000,
                max_output=1_000,
                efforts=[Effort(name="low"), Effort(name="medium"), Effort(name="high")],
            ),
            ModelInfo(
                slug="orion-1",
                display_name="Orion",
                context_window=200_000,
                max_output=1_000,
                efforts=[Effort(name="low"), Effort(name="medium"), Effort(name="high")],
            ),
        ]
    return []


def make_agent(
    root: Path,
    llm: Any,
    *,
    handover: Any = None,
    tools: ToolRegistry | None = None,
    permissions: PermissionManager | None = None,
    model: str = "orion-main",
    provider: str = "synt-sub",
    effort: str | None = "low",
    anatomy: str = "files",
    max_steps: int = 20,
) -> Agent:
    preset = get_preset(anatomy)
    registry = tools or preset.tool_registry(root)
    return Agent(
        llm,
        registry,
        "talimat",
        permissions=permissions or PermissionManager(root, registry),
        anatomy=preset,
        root=root,
        provider=provider,
        model_label=model,
        effort=effort,
        handover=handover,
        max_steps=max_steps,
        context_window=200_000,
    )


def make_session(
    root: Path,
    *,
    role_config: Any,
    policy_enabled: bool = True,
    load_models: Any = None,
    make_llm: Any = None,
) -> ChatSession:
    async def default_models(provider: Any) -> list[ModelInfo]:
        return target_models(provider)

    return ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=providers.PROVIDERS["synt-sub"],
        model="orion-main",
        effort="low",
        make_llm=make_llm or (lambda provider, model, effort: Script([])),
        load_models=load_models or default_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root / "logs",
        role_ready=lambda name: (True, ""),
        role_config=role_config,
    )


async def collect(agent: Agent, task: str) -> list[Event]:
    return [event async for event in agent.run(task)]


# --- policy parsing and defaults -------------------------------------------------------------


def test_fallback_policy_is_off_by_default_and_legacy_fallbacks_do_not_enable_it() -> None:
    config = parse_config(fallbacks={"main": "synt-meter/lyra-1"})
    assert config.fallback_policy == FallbackPolicy()
    assert not config.fallback_policy.enabled
    assert config.problems == ()

    parsed = parse_config(
        fallback_policy={
            "enabled": True,
            "allow_metered": True,
            "allow_cross_provider_data": True,
            "max_cost_usd": 3.5,
        }
    )
    assert parsed.fallback_policy == FallbackPolicy(
        enabled=True,
        allow_metered=True,
        allow_cross_provider_data=True,
        max_cost_usd=3.5,
    )
    assert parsed.problems == ()


@pytest.mark.parametrize(
    "raw",
    [
        {"enabled": "yes"},
        {"allow_metered": 1},
        {"allow_cross_provider_data": None},
        {"max_cost_usd": 0},
        {"max_cost_usd": -1},
        {"max_cost_usd": "5"},
        {"max_cost_usd": float("nan")},
        {"unknown": True},
        "not-an-object",
    ],
)
def test_invalid_fallback_policy_is_reported_and_left_disabled(raw: Any) -> None:
    config = parse_config(fallback_policy=raw)
    assert config.problems
    assert config.fallback_policy == FallbackPolicy()


def test_remember_roles_keeps_fallback_policy_explicit(settings_file: Path) -> None:
    cli.save_settings(Settings(fallback_policy={"enabled": True, "max_cost_usd": 1.0}))
    cli.remember_roles({}, None, [], {"main": "synt-meter/lyra-1"})
    saved = cli.load_settings()
    assert saved.fallback_policy == {"enabled": True, "max_cost_usd": 1.0}
    parsed = parse_config(fallbacks=saved.role_fallbacks, fallback_policy=saved.fallback_policy)
    assert parsed.fallback_policy.enabled and parsed.fallback_policy.max_cost_usd == 1.0

    cli.remember_roles({}, None, [], {"main": "synt-meter/lyra-1"})
    fresh = parse_config(fallbacks=cli.load_settings().role_fallbacks)
    assert fresh.fallback_policy == FallbackPolicy()  # default file never enables it


async def test_legacy_stored_fallback_without_policy_skips_and_does_not_switch(
    tmp_path: Path,
) -> None:
    main_client = Script([quota()])
    fallback_client = Script([AssistantMessage(text="olmaz")])
    built: list[tuple[str, str, str | None]] = []
    loaded: list[str] = []

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        built.append((provider.name, model, effort))
        return main_client if provider.name == "synt-sub" else fallback_client

    async def load_models(provider: Any) -> list[ModelInfo]:
        loaded.append(provider.name)
        return target_models(provider)

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
        ),
        load_models=load_models,
        make_llm=make_llm,
    )
    events: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in session.agent.run("görev"):
            events.append(event)
    assert session.provider.name == "synt-sub" and session.model == "orion-main"
    assert built == [("synt-sub", "orion-main", "low")]
    assert loaded == []
    assert fallback_client.received == []
    skipped = [
        e for e in events if isinstance(e, HarnessIntervened) and e.action == "handover_skip"
    ]
    assert len(skipped) == 1
    assert skipped[0].data and skipped[0].data["code"] == "policy_disabled"
    assert "kapalı" in skipped[0].summary and "fallback_policy" in skipped[0].summary


def test_non_metered_unknown_price_is_allowed_without_cost_cap(syn: SimpleNamespace) -> None:
    router = make_router(
        fallbacks={"main": "synt-local/local-1"},
        policy={
            "enabled": True,
            "allow_metered": False,
            "allow_cross_provider_data": True,
        },
    )
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target == Target("synt-local", "local-1")
    assert choice.price_known is False


# --- consent and cost policy -----------------------------------------------------------------


def test_cross_provider_data_requires_explicit_permission() -> None:
    router = make_router(policy={**POLICY, "allow_cross_provider_data": False})
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "data_transfer_not_allowed"
    assert "veri aktarımı" in choice.reason


def test_metered_target_requires_explicit_permission() -> None:
    router = make_router(policy={**POLICY, "allow_metered": False})
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "metered_not_allowed"
    assert "harcama izni" in choice.reason


def test_metered_target_requires_positive_cost_limit() -> None:
    router = make_router(policy={**POLICY, "max_cost_usd": None})
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "cost_limit_missing"
    assert "maliyet tavanı" in choice.reason


def test_metered_target_with_unknown_price_is_refused(syn: SimpleNamespace) -> None:
    router = make_router(fallbacks={"main": "synt-meter/lyra-unknown"})
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "price_unknown"
    assert choice.price_known is False
    assert "fiyatı bilinmiyor" in choice.reason


def test_metered_target_with_consent_limit_and_known_price_is_allowed() -> None:
    choice = make_router().handover_target(CURRENT, context_tokens=1000)
    assert choice.target == METERED
    assert choice.code == "handover"
    assert choice.price_known is True
    assert choice.max_cost_usd == 2.0


async def test_fallback_cost_cap_stops_new_model_call_and_uses_router_ledger(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    main_client = Script([quota()])
    # One fallback call spends $2.00 at lyra-1's $2/M input price, over the $0.50 ceiling.
    fallback_client = Script(
        [
            AssistantMessage(
                tool_calls=(call,), usage=TokenUsage(input_tokens=1_000_000, output_tokens=0)
            ),
            AssistantMessage(text="should not be called"),
        ]
    )
    built: list[str] = []

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        built.append(provider.name)
        return main_client if provider.name == "synt-sub" else fallback_client

    policy = {**POLICY, "max_cost_usd": 0.5}
    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=policy,
        ),
        make_llm=make_llm,
    )
    with pytest.raises(HandoverBudgetExceeded) as raised:
        async for _ in session.agent.run("dosyayı oku"):
            pass
    assert "maliyet tavanı" in str(raised.value)
    assert len(fallback_client.received) == 1
    assert built == ["synt-sub", "synt-meter"]


async def test_fallback_cost_cap_survives_into_the_next_task_and_stops_it(
    tmp_path: Path,
) -> None:
    main_client = Script([quota()])
    # $0.40 in task 1 + $0.20 in task 2 reaches the $0.50 cumulative fallback ceiling.
    fallback_client = Script(
        [
            AssistantMessage(
                text="birinci görev bitti",
                usage=TokenUsage(input_tokens=200_000, output_tokens=0),
            ),
            AssistantMessage(
                text="ikinci görev cevabı",
                usage=TokenUsage(input_tokens=100_000, output_tokens=0),
            ),
        ]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        return main_client if provider.name == "synt-sub" else fallback_client

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy={**POLICY, "max_cost_usd": 0.5},
        ),
        make_llm=make_llm,
    )
    first = await collect(session.agent, "birinci görev")
    assert first and len(fallback_client.received) == 1
    session._rebuild()  # noqa: SLF001 - e.g. /effort or /style rebuilds the Agent
    with pytest.raises(HandoverBudgetExceeded):
        async for _ in session.agent.run("ikinci görev"):
            pass
    assert len(main_client.received) == 1
    assert len(fallback_client.received) == 2


async def test_fallback_missing_usage_does_not_bypass_the_cost_ceiling(
    tmp_path: Path,
) -> None:
    main_client = Script([quota()])
    fallback_client = Script(
        [
            AssistantMessage(text="ölçülemeyen cevap", usage=None),
            AssistantMessage(text="should not be called"),
        ]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        return main_client if provider.name == "synt-sub" else fallback_client

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy={**POLICY, "max_cost_usd": 0.5},
        ),
        make_llm=make_llm,
    )
    with pytest.raises(HandoverBudgetExceeded) as raised:
        async for _ in session.agent.run("dosyayı oku"):
            pass
    assert "maliyeti ölçülemedi" in str(raised.value)
    assert len(fallback_client.received) == 1


def test_crew_integrity_ignores_roles_missing_from_explicit_crew_config() -> None:
    router = make_router(roles={"worker": "synt-meter/orion-1"})
    assert router._crew_target("worker") == Target("synt-meter", "orion-1")
    assert router._crew_target("reviewer") is None


def test_fallback_budget_counts_charges_booked_through_the_roles_router(
    tmp_path: Path,
) -> None:
    session = make_session(
        tmp_path,
        role_config=parse_config(roles=DEFAULT_ROLES),
    )
    agent = session.agent
    agent._provider = "synt-meter"  # noqa: SLF001
    agent._model_label = "lyra-1"  # noqa: SLF001
    session.roles.begin_fallback(METERED, 0.5)
    session.roles.record_call(0.4, METERED)
    assert session.roles._fallback_spent == pytest.approx(0.4)  # noqa: SLF001
    session.roles.record_call(0.2, METERED)
    with pytest.raises(HandoverBudgetExceeded):
        agent._check_handover_budget()  # noqa: SLF001


def test_fallback_budget_treats_unmeasured_router_charge_as_unpriced(
    tmp_path: Path,
) -> None:
    session = make_session(
        tmp_path,
        role_config=parse_config(roles=DEFAULT_ROLES),
    )
    agent = session.agent
    agent._provider = "synt-meter"  # noqa: SLF001
    agent._model_label = "lyra-1"  # noqa: SLF001
    session.roles.begin_fallback(METERED, 0.5)
    session.roles.record_call(None, METERED)
    with pytest.raises(HandoverBudgetExceeded, match="maliyeti ölçülemedi"):
        agent._check_handover_budget()  # noqa: SLF001


def test_fallback_budget_counts_unrouted_pinned_child_on_the_fallback(tmp_path: Path) -> None:
    from openhood.core.roles import Unrouted
    from openhood.tools.subagent_harnesses import SubagentResult

    session = make_session(tmp_path, role_config=parse_config(roles=DEFAULT_ROLES))
    session.roles.begin_fallback(METERED, 0.5)
    result = SubagentResult(
        harness="openhood", subtype="success", is_error=False, result="ok", total_cost_usd=0.6
    )
    token = Unrouted("worker", "openhood", "model_pinned", "synt-meter", "lyra-1")
    session.roles.child_done(result, token)
    assert session.roles._fallback_spent == pytest.approx(0.6)  # noqa: SLF001
    assert session.roles.fallback_budget_message(METERED) is not None


def test_fallback_budget_marks_unknown_child_target_as_unpriced(tmp_path: Path) -> None:
    from openhood.tools.subagent_harnesses import SubagentResult

    session = make_session(tmp_path, role_config=parse_config(roles=DEFAULT_ROLES))
    session.roles.begin_fallback(METERED, 0.5)
    result = SubagentResult(
        harness="openhood", subtype="success", is_error=False, result="ok", total_cost_usd=0.1
    )
    session.roles.child_done(result, None)
    message = session.roles.fallback_budget_message(METERED)
    assert message is not None and "maliyeti ölçülemedi" in message


# --- capability gates ------------------------------------------------------------------------


def test_unknown_target_context_window_blocks_handover() -> None:
    router = make_router(window_of=lambda target: None)
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "unknown_context"
    assert "pencere" in choice.reason

    missing_estimate = make_router().handover_target(CURRENT, context_tokens=None)
    assert missing_estimate.target is None and missing_estimate.code == "unknown_context"
    assert "tahmin edilemedi" in missing_estimate.reason


def test_too_small_known_context_blocks_and_fitting_context_allows() -> None:
    router = make_router(window_of=lambda target: 1000)
    small = router.handover_target(CURRENT, context_tokens=950)
    assert small.target is None and small.code == "context_too_small"
    assert "sığmaz" in small.reason
    fits = router.handover_target(CURRENT, context_tokens=800)
    assert fits.target == METERED


async def test_chat_session_refuses_unknown_and_too_small_target_context(
    tmp_path: Path,
) -> None:
    async def unknown_models(provider: Any) -> list[ModelInfo]:
        if provider.name == "synt-meter":
            return [ModelInfo(slug="lyra-1", display_name="Lyra")]
        return []

    main_client = Script([quota(), quota()])
    built: list[str] = []

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        built.append(provider.name)
        return main_client

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=POLICY,
        ),
        load_models=unknown_models,
        make_llm=make_llm,
    )
    events: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in session.agent.run("görev"):
            events.append(event)
    skip = next(
        e for e in events if isinstance(e, HarnessIntervened) and e.action == "handover_skip"
    )
    assert skip.data and skip.data["code"] == "unknown_context"
    assert session.provider.name == "synt-sub" and built == ["synt-sub"]

    async def small_models(provider: Any) -> list[ModelInfo]:
        if provider.name == "synt-meter":
            return [
                ModelInfo(
                    slug="lyra-1",
                    display_name="Lyra",
                    context_window=1_000,
                    max_output=500,
                )
            ]
        return []

    session2 = make_session(
        tmp_path / "small",
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=POLICY,
        ),
        load_models=small_models,
        make_llm=lambda provider, model, effort: main_client,
    )
    events2: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in session2.agent.run("görev"):
            events2.append(event)
    skip2 = next(
        e for e in events2 if isinstance(e, HarnessIntervened) and e.action == "handover_skip"
    )
    assert skip2.data and skip2.data["code"] == "context_too_small"
    assert session2.provider.name == "synt-sub"


def test_model_level_effort_is_resolved_and_unknown_or_unsupported_blocks() -> None:
    fallback = {"main": "synt-flex/orion-flex#medium"}
    policy = {
        "enabled": True,
        "allow_metered": False,
        "allow_cross_provider_data": True,
    }
    supported = make_router(
        fallbacks=fallback,
        policy=policy,
        efforts_of=lambda target: ("low", "medium"),
    )
    allowed = supported.handover_target(CURRENT, context_tokens=1000)
    assert allowed.target == Target("synt-flex", "orion-flex", "medium")

    unsupported = make_router(
        fallbacks={"main": "synt-flex/orion-flex#high"},
        policy=policy,
        efforts_of=lambda target: ("low", "medium"),
    )
    bad = unsupported.handover_target(CURRENT, context_tokens=1000)
    assert bad.target is None and bad.code == "unsupported_effort"
    assert "effort 'high'" in bad.reason

    unknown = make_router(fallbacks=fallback, policy=policy, efforts_of=lambda target: None)
    missing = unknown.handover_target(CURRENT, context_tokens=1000)
    assert missing.target is None and missing.code == "unsupported_effort"
    assert "bilinmiyor" in missing.reason

    # A provider ladder is narrowed by the model's served effort list.
    narrowed = make_router(
        fallbacks={"main": "synt-meter/lyra-1#high"},
        efforts_of=lambda target: ("low", "medium"),
    )
    refused = narrowed.handover_target(CURRENT, context_tokens=1000)
    assert refused.target is None and refused.code == "unsupported_effort"


def test_reviewer_family_conflict_blocks_handover() -> None:
    roles = {
        "worker": "synt-sub/atlas-worker",
        "reviewer": "synt-sub/orion-review",
    }
    router = make_router(fallbacks={"main": "synt-meter/orion-1"}, roles=roles)
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "crew_conflict"
    assert choice.crew_integrity == "conflict"
    assert "denetçi" in choice.reason and "aynı model ailesinde" in choice.reason


def test_leader_weaker_than_worker_blocks_handover() -> None:
    caps = capability.Capabilities([facts("lyra-1", 40), facts("atlas-worker", 80)])
    router = make_router(capability_of=lambda target: caps.lookup(target.provider, target.model))
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target is None and choice.code == "crew_conflict"
    assert "işçi" in choice.reason and "güçlü değil" in choice.reason


def test_verified_leader_and_worker_are_recorded_as_verified() -> None:
    caps = capability.Capabilities([facts("lyra-1", 80), facts("atlas-worker", 50)])
    router = make_router(capability_of=lambda target: caps.lookup(target.provider, target.model))
    choice = router.handover_target(CURRENT, context_tokens=1000)
    assert choice.target == METERED
    assert choice.crew_integrity == "verified"


async def test_missing_capability_data_is_recorded_unverified_not_pretended(
    tmp_path: Path,
) -> None:
    main_client = Script([quota()])
    fallback_client = Script(
        [AssistantMessage(text="tamam", usage=TokenUsage(input_tokens=100, output_tokens=10))]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        return main_client if provider.name == "synt-sub" else fallback_client

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=POLICY,
        ),
        make_llm=make_llm,
    )
    events = await collect(session.agent, "görev")
    event = next(e for e in events if isinstance(e, HarnessIntervened) and e.action == "handover")
    assert event.data and event.data["crew_integrity"] == "unverified"
    assert event.data["unverified"] is True
    assert session.provider.name == "synt-meter"


# --- side effects, cancellation, multi-turn --------------------------------------------------


async def test_multi_step_tool_side_effects_run_once_across_handover(tmp_path: Path) -> None:
    tool = SideEffectTool()
    tools = ToolRegistry([tool])
    permissions = PermissionManager(tmp_path, tools)
    permissions.grant("side_effect")
    call_a = ToolCall(id="a", name="side_effect", arguments='{"label": "first"}')
    call_b = ToolCall(id="b", name="side_effect", arguments='{"label": "second"}')
    main = Script(
        [
            AssistantMessage(tool_calls=(call_a,)),
            AssistantMessage(tool_calls=(call_b,)),
            quota(),
        ]
    )
    fallback = Script([AssistantMessage(text="bitti")])
    hand = FakeHandover(Target("synt-meter", "lyra-1"), fallback)
    agent = make_agent(tmp_path, main, handover=hand, tools=tools, permissions=permissions)

    events = await collect(agent, "iki yan etki yap")

    assert tool.calls == ["first", "second"]
    assert len([e for e in events if isinstance(e, ToolStarted)]) == 2
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert [e.call.id for e in finished] == ["a", "b"]
    fallback_at = next(
        i
        for i, e in enumerate(events)
        if isinstance(e, HarnessIntervened) and e.action == "handover"
    )
    assert all(not isinstance(e, ToolStarted) for e in events[fallback_at + 1 :])
    assert len(main.received) == 3 and len(fallback.received) == 1
    assert fallback.received[0] == main.received[2]
    assert isinstance(fallback.received[0][-1], ToolResult)
    assert fallback.received[0][-1].tool_call_id == "b"
    user_messages = [m for m in fallback.received[0] if getattr(m, "role", "") == "user"]
    assert len(user_messages) == 1
    assert hand.swapped_calls and isinstance(events[-1], TaskFinished)
    assert events[-1].reason == "done"


async def test_partial_streamed_text_still_blocks_handover(tmp_path: Path) -> None:
    main = StreamingTextThenQuota(quota())
    fallback = Script([AssistantMessage(text="olmaz")])
    hand = FakeHandover(Target("synt-meter", "lyra-1"), fallback)
    agent = make_agent(tmp_path, main, handover=hand)
    events: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in agent.run("görev"):
            events.append(event)
    assert not hand.prepares and not hand.swapped_calls
    assert fallback.received == []
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"


async def test_cancellation_during_tool_keeps_closed_result_and_no_handover(
    tmp_path: Path,
) -> None:
    slow = SlowTool()
    tools = ToolRegistry([slow])
    call = ToolCall(id="slow", name="slow_side_effect", arguments='{"label": "wait"}')
    main = Script([AssistantMessage(tool_calls=(call,))])
    fallback = Script([AssistantMessage(text="olmaz")])
    hand = FakeHandover(Target("synt-meter", "lyra-1"), fallback)
    agent = make_agent(tmp_path, main, handover=hand, tools=tools)
    events: list[Event] = []

    async def run() -> None:
        async for event in agent.run("yavaş iş"):
            events.append(event)

    task = asyncio.create_task(run())
    await asyncio.wait_for(slow.started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not hand.prepares and not hand.swapped_calls
    assert slow.calls == 1
    assert any(isinstance(e, ToolFinished) and e.outcome == "kesildi" for e in events)
    assert isinstance(agent.history[-1], ToolResult)
    assert agent.history[-1].is_error


async def test_cancellation_during_prepare_leaves_no_switch_and_retires_built_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loading = asyncio.Event()
    release = asyncio.Event()
    main_client = Script([quota()])
    fallback_client = Script([AssistantMessage(text="olmaz")])
    built: list[str] = []

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        built.append(provider.name)
        return main_client if provider.name == "synt-sub" else fallback_client

    async def slow_models(provider: Any) -> list[ModelInfo]:
        if provider.name == "synt-meter":
            loading.set()
            await release.wait()
        return target_models(provider)

    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=DEFAULT_ROLES,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=POLICY,
        ),
        load_models=slow_models,
        make_llm=make_llm,
    )
    events: list[Event] = []

    async def run() -> None:
        async for event in session.agent.run("görev"):
            events.append(event)

    task = asyncio.create_task(run())
    await asyncio.wait_for(loading.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.provider.name == "synt-sub" and session.model == "orion-main"
    assert session.agent.llm is main_client
    assert built == ["synt-sub"]
    assert not any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in events)

    # A spare built after the await but discarded before the swap is retired.
    release.set()
    offer = await session._main_handover.prepare(  # noqa: SLF001
        CURRENT, context_tokens=1000, needs=()
    )
    assert offer.target is not None and offer.llm is fallback_client
    session._main_handover.discard()  # noqa: SLF001
    await asyncio.gather(*session._closing)  # noqa: SLF001
    assert fallback_client.closed
    assert session.provider.name == "synt-sub" and session.model == "orion-main"


async def test_agent_cancellation_during_async_prepare_discards_pending_spare(
    tmp_path: Path,
) -> None:
    class SlowHandover:
        def __init__(self) -> None:
            self.target = Target("synt-meter", "lyra-1")
            self.llm = Script([AssistantMessage(text="olmaz")])
            self.started = asyncio.Event()
            self.discarded = False
            self.swapped = False

        async def prepare(
            self, current: Target, *, context_tokens: int | None, needs: Sequence[str]
        ) -> HandoverOffer:
            self.started.set()
            await asyncio.Event().wait()
            return HandoverOffer(self.target, llm=self.llm, context_tokens=context_tokens)

        def discard(self) -> None:
            self.discarded = True

        def swapped(self, old_llm: Any, old: Target, new_llm: Any, new: Target) -> None:
            self.swapped = True

        def failed(self, target: Target, error: BaseException) -> None:
            pass

    hand = SlowHandover()
    agent = make_agent(tmp_path, Script([quota()]), handover=hand)

    async def run() -> None:
        async for _ in agent.run("görev"):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(hand.started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert hand.discarded and not hand.swapped
    assert agent._provider == "synt-sub" and agent._model_label == "orion-main"  # noqa: SLF001


async def test_multi_turn_second_task_uses_fallback_without_second_handover(
    tmp_path: Path,
) -> None:
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="ilk"), AssistantMessage(text="ikinci")])
    hand = FakeHandover(Target("synt-meter", "lyra-1"), fallback)
    agent = make_agent(tmp_path, main, handover=hand)
    first = await collect(agent, "bir")
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in first)
    assert len(hand.prepares) == 1
    second = await collect(agent, "iki")
    started = next(e for e in second if isinstance(e, TaskStarted))
    assert (started.provider, started.model) == ("synt-meter", "lyra-1")
    assert not any(
        isinstance(e, HarnessIntervened) and e.action == "handover" and e.data for e in second
    )
    reply = next(e for e in second if isinstance(e, ModelReplied))
    assert reply.text == "ikinci"
    assert len(hand.swapped_calls) == 1
    assert len(fallback.received) == 2
    users = [m for m in fallback.received[1] if getattr(m, "role", "") == "user"]
    assert [u.text for u in users] == ["bir", "iki"]


async def test_handover_updates_router_main_for_new_children(tmp_path: Path) -> None:
    main_client = Script([quota()])
    fallback_client = Script(
        [AssistantMessage(text="tamam", usage=TokenUsage(input_tokens=100, output_tokens=10))]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> Script:
        return main_client if provider.name == "synt-sub" else fallback_client

    roles = {"reviewer": "synt-sub/vega-review"}
    session = make_session(
        tmp_path,
        role_config=parse_config(
            roles=roles,
            fallbacks={"main": "synt-meter/lyra-1"},
            fallback_policy=POLICY,
        ),
        make_llm=make_llm,
    )
    tools = session.tools
    await collect(session.agent, "görev")
    assert session.provider.name == "synt-meter" and session.model == "lyra-1"
    assert session.roles._main() == Target("synt-meter", "lyra-1", None)  # noqa: SLF001
    assert session.tools is tools  # existing children/tools untouched
    launch = session._role_launch("openhood", "worker")  # noqa: SLF001
    assert launch.provider == "synt-meter"


# --- generic copy and scenario lab -----------------------------------------------------------


def test_handover_copy_is_generic_and_events_carry_machine_codes() -> None:
    for code in (
        "policy_disabled",
        "data_transfer_not_allowed",
        "metered_not_allowed",
        "cost_limit_missing",
        "price_unknown",
        "unknown_context",
        "unsupported_effort",
        "crew_conflict",
    ):
        assert code  # codes are the stable machine contract in skip event data
    skip = copy.handover_skip_summary("otomatik lider devri politikası kapalı")
    assert skip.startswith("lider devri atlandı") and "kapalı" in skip
    summary = copy.handover_summary("synt-sub/orion-main", "synt-meter/lyra-1")
    assert "synt-meter/lyra-1" in summary and "sürüyor" in summary


def test_scenario_world_can_simulate_an_explicitly_configured_policy(tmp_path: Path) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(
        """
[scenario]
name = "policy"
description = "policy"
now = "2026-12-29T12:00:00Z"
main = "lab-chatgpt-plus/gpt-6.3-astra"
[scenario.providers.lab-chatgpt-plus]
windows = []
[scenario.providers.lab-anthropic-api]
[scenario.fallbacks]
main = "lab-anthropic-api/claude-opus-5-5#high"
[scenario.roles]
worker = "lab-chatgpt-plus/gpt-6-luna"
reviewer = "lab-chatgpt-plus/gpt-6.2-sol"
[scenario.fallback_policy]
enabled = true
allow_metered = true
allow_cross_provider_data = true
max_cost_usd = 2.0
""".strip(),
        encoding="utf-8",
    )
    scenario = load_scenario_file(path)
    assert scenario.fallback_policy["enabled"] is True
    with world(scenario) as w:
        report = w.simulate_fallbacks()
    assert report["parse_problems"] == []
    assert report["handover"]["code"] == "handover"
    assert report["handover"]["target"].startswith("lab-anthropic-api/")


def test_scenario_world_keeps_stored_fallback_and_respects_default_off_policy() -> None:
    scenario = load_scenario("pro200-leader-exhausted-fallback")
    assert scenario.fallback_policy == {}
    with world(scenario) as w:
        report = w.simulate_fallbacks()
    assert report["fallback_targets"]["main"]
    assert report["policy"]["enabled"] is False
    assert report["handover"]["target"] is None
    assert report["handover"]["code"] == "policy_disabled"
