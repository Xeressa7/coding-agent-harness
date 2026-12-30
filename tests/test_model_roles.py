"""`model_roles` layer: tiers, plan pacing, overrides, budgets, fallbacks, and real use of the
role's model by compaction, prompt refinement and sub-agent launch."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from test_crew import child  # noqa: F401  # pyright: ignore[reportUnusedImport]

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core.agent import Agent
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, get_preset
from openhood.core.events import ContextCompacted, Event, HarnessIntervened
from openhood.core.permissions import PermissionManager
from openhood.core.roles import (
    PROFILES,
    Acquired,
    PlanConfig,
    Quota,
    RoleRouter,
    Target,
    pace,
    parse_config,
    parse_target,
    portable,
)
from openhood.llm.base import LLMError
from openhood.llm.limits import LimitWindow
from openhood.llm.pricing import price_of, price_provider
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    TokenUsage,
    ToolSpec,
    UserMessage,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]

# A provider without plan allowances: three distinct tiers by list price (strong > main > balanced).
GO_MAIN = Target("openai", "gpt-5.5")
FLASH_MAIN = Target("openai", "gpt-6-luna")


class Rig:
    """A router with fake clients; `quota` is what the provider reports (percent or None)."""

    def __init__(
        self,
        config_roles: dict[str, str] | None = None,
        *,
        main: Target = GO_MAIN,
        budgets: dict[str, dict[str, float]] | None = None,
        plan: dict[str, float] | None = None,
        ready: bool = True,
    ) -> None:
        self.percent: float | None = None
        self.now = 1_000_000.0
        self.built: dict[Target, ScriptedLLM] = {}
        self.main = main
        self.config = parse_config(config_roles, budgets, plan)
        assert not self.config.problems, self.config.problems
        self.router = RoleRouter(
            self.config,
            main=lambda: self.main,
            client=self._client,
            ready=lambda name: (ready, "" if ready else "anahtar yok"),
            limits=self._limits,
            clock=lambda: self.now,
        )

    def _client(self, target: Target) -> ScriptedLLM:
        return self.built.setdefault(target, ScriptedLLM([]))

    def _limits(self) -> list[LimitWindow]:
        return [] if self.percent is None else [LimitWindow("5 saat", self.percent)]


def book(rig: Rig, usd: float) -> None:
    """Books `usd` of main-model spend (gpt-5.5 output is $30 per million tokens)."""
    usage = TokenUsage(input_tokens=0, output_tokens=round(usd / 30 * 1e6))
    rig.router.record_main(GO_MAIN, usage)


def route_of(rig: Rig, role: str):  # noqa: ANN201
    return rig.router.resolve(role)


# --- the layer itself -------------------------------------------------------------------------


def test_layer_is_off_by_default_and_toggles_with_the_anatomy_name() -> None:
    assert "model_roles" in LAYERS
    assert not get_preset(DEFAULT_PRESET).model_roles
    assert not get_preset("bash").model_roles
    assert get_preset("bash+model_roles").model_roles


def test_profiles_only_name_models_with_a_known_price() -> None:
    for provider, tiers in PROFILES.items():
        assert set(tiers) == {"strong", "balanced", "cheap"}, provider
        for model in tiers.values():
            assert price_of(price_provider(provider), model) is not None, (provider, model)


# --- tier policy ------------------------------------------------------------------------------


def test_default_policy_without_config_is_cheap_cheap_balanced() -> None:
    rig = Rig()
    compact, refine, subagent = (route_of(rig, r) for r in ("compact", "refine", "worker"))
    assert compact.target == Target("openai", "gpt-6-luna")
    assert refine.target == Target("openai", "gpt-6-luna")
    assert subagent.target == Target("openai", "gpt-6.2-sol")
    assert (compact.rule, compact.tier) == ("default", "cheap")
    assert not any(r.upgrade for r in (compact, refine, subagent))  # all cheaper than gpt-5.5


def test_an_automatic_upgrade_needs_a_known_quota_below_the_step_down_line() -> None:
    rig = Rig(main=FLASH_MAIN)
    unknown = route_of(rig, "worker")  # balanced = gpt-6.2-sol, dearer than the flash main
    assert unknown.target is None and unknown.action == "inherit"
    assert "kota bilinmiyor" in unknown.reason and "ana model" in unknown.reason
    rig.percent = 30
    route = route_of(rig, "worker")
    assert route.target == Target("openai", "gpt-6.2-sol") and route.upgrade
    rig.percent = 70  # known, but above step_down: no upgrade either
    assert route_of(rig, "worker").target is None
    rig2 = Rig(main=FLASH_MAIN, plan={"window_hours": 5, "budget_usd": 1.0})
    assert route_of(rig2, "worker").upgrade  # a declared plan ledger counts as known


def test_role_whose_tier_model_is_the_main_model_inherits() -> None:
    rig = Rig(main=FLASH_MAIN)
    route = route_of(rig, "compact")
    assert route.target is None and route.action == "inherit"


def test_provider_without_a_profile_keeps_every_role_on_main() -> None:
    rig = Rig(main=Target("ollama", "qwen3-coder"))
    assert all(route_of(rig, r).target is None for r in ("compact", "refine", "worker"))


def test_configured_tier_replaces_the_default() -> None:
    rig = Rig({"subagent": "strong"})
    rig.percent = 10
    route = route_of(rig, "worker")
    assert route.target == Target("openai", "gpt-6.3-astra")
    assert (route.rule, route.tier) == ("configured", "strong")


def test_chatgpt_profile_uses_the_plan_models() -> None:
    rig = Rig({"subagent": "strong"}, main=Target("chatgpt", "gpt-6.2-sol"))
    rig.percent = 10
    assert route_of(rig, "worker").target == Target("chatgpt", "gpt-6.3-astra")
    assert route_of(rig, "compact").target == Target("chatgpt", "gpt-6-luna")


# --- quota pacing -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "tier", "expected"),
    [
        (0, "strong", "strong"),
        (60, "strong", "strong"),  # the threshold itself does not step down
        (60.5, "strong", "balanced"),
        (60.5, "balanced", "balanced"),
        (85, "balanced", "balanced"),
        (86, "balanced", "cheap"),
        (86, "strong", "cheap"),
        (99, "cheap", "cheap"),
        (100, "cheap", None),
        (140, "strong", None),
    ],
)
def test_pacing_ladder_thresholds(used: float, tier: str, expected: str | None) -> None:
    quota = Quota(used, "provider")
    assert pace(tier, quota, PlanConfig())[0] == expected


def test_unknown_quota_does_not_pace_and_says_so() -> None:
    chosen, why = pace("strong", Quota(None, "unknown"), PlanConfig())
    assert chosen == "strong" and "bilinmiyor" in why


def test_provider_percent_drives_the_ladder_on_the_routes() -> None:
    rig = Rig({"subagent": "strong"})
    rig.percent = 40
    assert route_of(rig, "worker").target == Target("openai", "gpt-6.3-astra")
    rig.percent = 71
    stepped = route_of(rig, "worker")
    assert stepped.target == Target("openai", "gpt-6.2-sol")
    assert (stepped.tier, stepped.effective_tier) == ("strong", "balanced")
    assert "kademe düştü" in stepped.reason
    rig.percent = 90
    assert route_of(rig, "worker").target == Target("openai", "gpt-6-luna")
    rig.percent = 100
    exhausted = route_of(rig, "worker")
    assert exhausted.target is None and exhausted.action == "fallback"
    assert "kota doldu" in (exhausted.fallback or "")


def test_thresholds_are_settings() -> None:
    rig = Rig({"subagent": "strong"}, plan={"step_down": 30, "cheap_only": 50})
    rig.percent = 35
    assert route_of(rig, "worker").effective_tier == "balanced"
    rig.percent = 55
    assert route_of(rig, "worker").effective_tier == "cheap"


def test_ledger_paces_against_a_declared_plan_budget_and_forgets_old_spend() -> None:
    rig = Rig({"subagent": "strong"}, plan={"window_hours": 5, "budget_usd": 1.0})
    assert rig.router.quota() == Quota(0.0, "ledger", "5 saat")
    book(rig, 0.7)
    quota = rig.router.quota()
    assert quota.source == "ledger" and quota.used == pytest.approx(70, abs=0.01)
    assert route_of(rig, "worker").effective_tier == "balanced"
    rig.now += 6 * 3600  # the spend left the 5-hour window
    assert rig.router.quota().used == 0
    assert route_of(rig, "worker").effective_tier == "strong"


def test_without_a_plan_and_without_provider_limits_the_quota_is_unknown() -> None:
    rig = Rig()
    book(rig, 5.0)
    assert rig.router.quota() == Quota(None, "unknown")
    assert rig.router.session_cost == pytest.approx(5.0, abs=0.001)


def test_provider_report_wins_over_the_ledger() -> None:
    rig = Rig(plan={"window_hours": 5, "budget_usd": 1.0})
    book(rig, 0.9)
    rig.percent = 12
    assert rig.router.quota() == Quota(12, "provider", "5 saat")


# --- overrides and budgets --------------------------------------------------------------------


def test_explicit_model_wins_over_tier_and_is_marked_when_it_costs_more() -> None:
    rig = Rig({"compact": "openai/gpt-6.3-astra#high"})
    route = route_of(rig, "compact")
    assert route.target == Target("openai", "gpt-6.3-astra", "high")
    assert route.rule == "override" and route.upgrade
    rig.percent = 90  # pacing does not step an explicit choice down
    assert route_of(rig, "compact").target is not None
    rig.percent = 100  # but an exhausted plan sends everything to main
    assert route_of(rig, "compact").target is None


def test_explicit_cheaper_model_is_not_an_upgrade() -> None:
    route = route_of(Rig({"refine": "deepseek/deepseek-v4-flash"}), "refine")
    assert route.target is not None and not route.upgrade


def test_explicit_model_on_a_provider_that_is_not_ready_falls_back_with_the_reason() -> None:
    rig = Rig({"compact": "anthropic/claude-haiku-5-5"}, ready=False)
    route = route_of(rig, "compact")
    assert route.target is None and route.action == "fallback"
    assert "hazır değil" in (route.fallback or "") and "anahtar yok" in (route.fallback or "")


def test_cost_budget_hit_falls_back_to_main_and_records_it() -> None:
    rig = Rig({"subagent": "strong"}, budgets={"subagent": {"max_cost_usd": 0.01}})
    rig.percent = 10
    first = rig.router.acquire("worker")
    assert first.route.target is not None
    usage = TokenUsage(input_tokens=100_000, output_tokens=1_000)  # gpt-6.3-astra: $0.21
    rig.router.record(first, usage)
    second = rig.router.acquire("worker")
    assert second.llm is None and second.route.action == "fallback"
    assert "rol bütçesi doldu" in (second.route.fallback or "")
    event = rig.router.take_events()[-1]
    assert (event.layer, event.action) == ("model_roles", "fallback")
    assert event.data and event.data["fallback"] and event.data["role"] == "worker"


def test_token_budget_hit_falls_back() -> None:
    rig = Rig(budgets={"refine": {"max_tokens": 1000}})
    acquired = rig.router.acquire("refine")
    rig.router.record(acquired, TokenUsage(input_tokens=900, output_tokens=200))
    assert rig.router.resolve("refine").action == "fallback"
    assert rig.router.resolve("compact").action == "route"  # other roles are not affected


def test_plan_percent_budget_falls_back_and_unknown_quota_cannot_satisfy_it() -> None:
    rig = Rig(budgets={"refine": {"max_plan_percent": 50}})
    assert rig.router.resolve("refine").action == "fallback"  # quota unknown
    rig.percent = 20
    assert rig.router.resolve("refine").action == "route"
    rig.percent = 55
    assert "rol tavanı" in (rig.router.resolve("refine").fallback or "")


def test_cost_cap_on_a_model_without_a_price_falls_back() -> None:
    rig = Rig(
        {"compact": "openrouter/some/unlisted-model"}, budgets={"compact": {"max_cost_usd": 1}}
    )
    route = rig.router.resolve("compact")
    assert route.action == "fallback" and "fiyatı bilinmiyor" in (route.fallback or "")


def test_unpriced_tier_model_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(PROFILES, "openai", {"cheap": "no-such-model"})
    route = route_of(Rig(), "compact")
    assert route.target is None and "fiyatı bilinmiyor" in (route.fallback or "")


def test_client_that_cannot_be_built_falls_back_and_is_not_tried_again() -> None:
    rig = Rig()
    calls: list[Target] = []

    def broken(target: Target):  # noqa: ANN202
        calls.append(target)
        raise LLMError("anahtar yok")

    rig.router._client = broken  # type: ignore[reportPrivateUsage]
    first = rig.router.acquire("compact")
    assert first.llm is None and first.route.action == "fallback"
    rig.router.acquire("compact")
    assert len(calls) == 1


def test_settings_are_validated_and_bad_entries_are_dropped() -> None:
    config = parse_config(
        {"compact": "cheap", "nope": "cheap", "refine": "noprovider/x", "subagent": "bad"},
        {"compact": {"max_cost_usd": -1}, "refine": {"max_tokens": 10, "oops": 1}},
        {"step_down": 90, "cheap_only": 80},
    )
    assert set(config.roles) == {"compact"}
    assert set(config.budgets) == {"refine"} and config.budgets["refine"].max_tokens == 10
    assert config.plan == PlanConfig()
    assert len(config.problems) == 6
    good = parse_config({"refine": "openai/gpt-5.5#low"}, {"refine": {"max_tokens": 5}}, {})
    assert good.roles["refine"] == Target("openai", "gpt-5.5", "low")
    assert parse_target("openrouter/openai/gpt-oss-120b").model == "openai/gpt-oss-120b"


def test_decision_event_carries_role_tier_model_quota_and_reason() -> None:
    rig = Rig({"subagent": "strong"})
    rig.percent = 71
    rig.router.acquire("worker")
    (event,) = rig.router.take_events()
    assert (event.layer, event.action) == ("model_roles", "route")
    data = event.data or {}
    assert data["role"] == "worker" and data["requested_tier"] == "strong"
    assert data["tier"] == "balanced" and data["model"] == "gpt-6.2-sol"
    assert data["quota_used"] == 71 and data["quota_source"] == "provider"
    assert "kademe düştü" in data["reason"]
    assert rig.router.take_events() == []


# --- compaction, refinement, sub-agent use the role's model -----------------------------------


def make_agent(
    root: Path, main: ScriptedLLM, rig: Rig, anatomy: str, model: str = "gpt-5.5"
) -> Agent:
    preset = get_preset(anatomy)
    tools = preset.tool_registry(root)
    return Agent(
        main,
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=preset,
        root=root,
        provider="openai",
        model_label=model,
        roles=rig.router,
    )


def seeded(agent: Agent) -> None:
    agent.history += [
        UserMessage(text="fix the parser"),
        AssistantMessage(
            text="working",
            provider_data={"signature": "x"},
            reasoning="thinking",
            usage=TokenUsage(input_tokens=100, output_tokens=10),
        ),
    ]


async def test_compaction_runs_on_the_role_model_with_portable_history(tmp_path: Path) -> None:
    rig = Rig()
    main = ScriptedLLM([])
    agent = make_agent(tmp_path, main, rig, "files+compaction+model_roles")
    seeded(agent)
    role_llm = rig._client(Target("openai", "gpt-6-luna"))
    role_llm._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(text="## summary", usage=TokenUsage(input_tokens=500, output_tokens=50))
    )
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted)
    assert (outcome.provider, outcome.model) == ("openai", "gpt-6-luna")
    assert main.received == []  # the main model was not asked
    sent = role_llm.received[0]
    assistants = [m for m in sent if isinstance(m, AssistantMessage)]
    assert assistants and all(a.provider_data is None and not a.reasoning for a in assistants)
    assert rig.router.spent["compact"].calls == 1 and rig.router.spent["compact"].tokens == 550
    decisions = agent._drain_roles()  # type: ignore[reportPrivateUsage]
    assert [d.data["model"] for d in decisions if d.data] == ["gpt-6-luna"]


async def test_failed_role_compaction_is_redone_on_main_with_a_recorded_reason(
    tmp_path: Path,
) -> None:
    rig = Rig()
    main = ScriptedLLM([AssistantMessage(text="## summary from main")])
    agent = make_agent(tmp_path, main, rig, "files+compaction+model_roles")
    seeded(agent)

    class Failing:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            raise LLMError("model unknown")

    rig.built[Target("openai", "gpt-6-luna")] = Failing()  # type: ignore[assignment]
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted) and outcome.model == "gpt-5.5"
    assert "main" in outcome.summary
    actions = [e.action for e in agent._drain_roles()]  # type: ignore[reportPrivateUsage]
    assert actions == ["route", "fallback"]
    assert rig.router.resolve("compact").action == "fallback"  # not tried again


async def test_without_the_layer_nothing_is_routed(tmp_path: Path) -> None:
    rig = Rig()
    main = ScriptedLLM([AssistantMessage(text="## summary")])
    agent = make_agent(tmp_path, main, rig, "files+compaction")
    seeded(agent)
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted) and outcome.model is None  # layer off: as before
    assert rig.built == {} and rig.router.take_events() == []


async def test_layer_on_without_a_profile_keeps_main_and_records_the_inheritance(
    tmp_path: Path,
) -> None:
    rig = Rig(main=Target("ollama", "qwen3-coder"))
    main = ScriptedLLM([AssistantMessage(text="## summary")])
    agent = make_agent(tmp_path, main, rig, "files+compaction+model_roles", "qwen3-coder")
    seeded(agent)
    await agent.compact()
    assert len(main.received) == 1 and rig.built == {}
    (event,) = agent._drain_roles()  # type: ignore[reportPrivateUsage]
    assert event.action == "inherit"


async def test_prompt_refine_runs_on_the_role_model(tmp_path: Path) -> None:
    rig = Rig()
    main = ScriptedLLM([AssistantMessage(text="done")])
    agent = make_agent(tmp_path, main, rig, "files+prompt_refine+model_roles")
    role_llm = rig._client(Target("openai", "gpt-6-luna"))
    role_llm._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(
            text="Fix the broken parser in the project\n=== ENGLISH ===\nFix the parser"
        )
    )
    events: list[Event] = []
    stream = agent.run("duzelt su bozuk ayristiriciyi lutfen")
    send: bool | str | None = None
    while True:
        try:
            event = await stream.asend(send)
        except StopAsyncIteration:
            break
        send = None
        events.append(event)
    assert len(role_llm.received) == 1  # the refinement call
    assert len(main.received) == 1  # only the real task
    routed = [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "model_roles"]
    assert [(e.action, (e.data or {}).get("role")) for e in routed] == [("route", "refine")]


async def test_main_spend_feeds_the_plan_ledger(tmp_path: Path) -> None:
    rig = Rig(plan={"window_hours": 5, "budget_usd": 0.01})
    main = ScriptedLLM(
        [AssistantMessage(text="ok", usage=TokenUsage(input_tokens=10_000, output_tokens=2_000))]
    )
    agent = make_agent(tmp_path, main, rig, "files+model_roles")
    async for _ in agent.run("say ok"):
        pass
    assert rig.router.quota().used and rig.router.quota().used > 50  # gpt-5.5 ~ $0.0228


# --- chat session: sub-agent flags and /status ------------------------------------------------


def make_session(tmp_path: Path, anatomy: str, **kwargs: object) -> ChatSession:
    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=lambda provider, name, effort: ScriptedLLM([]),
        load_models=lambda provider: _no_models(),
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (True, ""),
        **kwargs,  # type: ignore[arg-type]
    )


async def _no_models() -> list:  # type: ignore[type-arg]
    return []


def test_subagent_launch_passes_the_role_model_to_an_openhood_child(tmp_path: Path) -> None:
    session = make_session(tmp_path, "bash+subagents+model_roles")
    launch = session._role_launch("openhood")  # type: ignore[reportPrivateUsage]
    assert launch.flags == ["-m", "openai/gpt-6.2-sol"]
    assert session._role_launch("claude").flags == []  # type: ignore[reportPrivateUsage]
    assert session.roles.take_events() == []  # the decision is queued once the child started
    session.roles.subagent_started(launch.token)
    (event,) = session.roles.take_events()
    assert (event.data or {})["role"] == "worker"


@pytest.mark.parametrize("pin", [["-m", "x/y"], ["--model", "x/y"], ["--model=x/y"]])
def test_a_model_pinned_in_subagent_args_is_left_alone(tmp_path: Path, pin: list[str]) -> None:
    session = make_session(tmp_path, "bash+subagents+model_roles", subagent_args={"openhood": pin})
    launch = session._role_launch("openhood")  # type: ignore[reportPrivateUsage]
    assert launch.flags == [] and launch.provider is None
    session.roles.subagent_started(launch.token)  # the child runs on another model: recorded
    (event,) = session.roles.take_events()
    assert event.action == "unrouted" and (event.data or {})["code"] == "model_pinned"


def test_subagent_tool_gets_the_flags_at_each_launch(tmp_path: Path) -> None:
    session = make_session(tmp_path, "bash+subagents+model_roles")
    tool = session.tools.get("agent")
    assert tool is not None
    assert tool._launch_args("openhood", "worker").flags[:2] == ["-m", "openai/gpt-6.2-sol"]  # type: ignore[attr-defined]
    off = make_session(tmp_path, "bash+subagents")
    off_tool = off.tools.get("agent")
    assert off_tool is not None and off_tool._launch_args("openhood", "worker").flags == []  # type: ignore[attr-defined]


async def test_status_has_a_roles_group_with_tier_model_and_upgrade_marker(tmp_path: Path) -> None:
    config = parse_config({"compact": "openai/gpt-6.3-astra"}, {"compact": {"max_cost_usd": 0.2}})
    session = make_session(tmp_path, "bash+model_roles", role_config=config)
    text = (await session.run("/status")).text
    assert f"{copy.STATUS_ROLES}:" in text
    assert "gpt-6-luna" in text  # refine: default cheap tier
    assert "gpt-6.3-astra" in text and "↑" in text and "$0.2" in text
    assert "kota bilinmiyor" in text
    plain = (await make_session(tmp_path, "bash").run("/status")).text
    assert copy.STATUS_ROLES not in plain


def test_portable_history_keeps_text_and_drops_signed_blocks() -> None:
    history: list[Message] = [
        SystemMessage(text="s"),
        AssistantMessage(text="a", reasoning="r", provider_data={"k": 1}),
    ]
    out = portable(history)
    assert out[0] == history[0]
    assert isinstance(out[1], AssistantMessage) and out[1].text == "a"
    assert out[1].provider_data is None and out[1].reasoning == ""
    assert history[1].provider_data == {"k": 1}  # the original is untouched


def test_acquired_is_main_when_no_client() -> None:
    assert Acquired(route_of(Rig(main=Target("ollama", "x")), "compact"), None).llm is None


# --- review round: robustness, bookkeeping, freshness -----------------------------------------


def test_parse_config_never_raises_on_garbage() -> None:
    for roles, budgets, plan in [
        ("x", [], 5),
        ({"compact": 3, "refine": None}, {"compact": 7, "refine": {"max_tokens": 1.5}}, {"step_down": None}),  # noqa: E501
        (None, None, {"window_hours": "5", "budget_usd": True, "exhausted": float("nan")}),
        ({"compact": ["cheap"]}, {"subagent": {"max_tokens": 0}}, {"step_down": 90, "cheap_only": 80}),  # noqa: E501
    ]:  # fmt: skip
        config = parse_config(roles, budgets, plan)
        assert config.problems and config.plan.step_down < config.plan.cheap_only
    assert not parse_config().problems


def test_effort_is_checked_against_the_provider_levels() -> None:
    assert parse_config({"refine": "openai/gpt-6-luna#low"}).roles["refine"].effort == "low"  # type: ignore[union-attr]
    bad = parse_config({"refine": "openai/gpt-6-luna#turbo"})
    assert not bad.roles and "effort 'turbo'" in bad.problems[0]


def test_max_tokens_must_be_a_positive_whole_number() -> None:
    config = parse_config(budgets={"refine": {"max_tokens": 2.5}, "compact": {"max_tokens": 100.0}})
    assert set(config.budgets) == {"compact"} and config.budgets["compact"].max_tokens == 100
    assert len(config.problems) == 1


def test_a_broken_roles_setting_does_not_cost_the_settings_file(tmp_path: Path) -> None:
    from openhood.core.config import Settings, load_settings

    path = tmp_path / "settings.json"
    path.write_text(
        '{"model": "gpt-5.5", "roles": "oops", "role_budgets": [1], '
        '"plan": {"window_hours": null}}',
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.model == "gpt-5.5" and not (tmp_path / "settings.json.corrupt").exists()
    assert parse_config(settings.roles, settings.role_budgets, settings.plan).problems
    assert Settings.model_validate({"roles": {"compact": 5}}).roles == {"compact": 5}


async def test_a_bad_plan_does_not_stop_a_chat_with_the_layer_off(tmp_path: Path) -> None:
    session = make_session(tmp_path, "bash", role_config=parse_config(plan={"step_down": None}))
    assert "Roller" not in (await session.run("/status")).text


def test_explicit_model_without_a_price_is_marked() -> None:
    rig = Rig({"refine": "openrouter/some/unlisted-model"})
    acquired = rig.router.acquire("refine")
    assert acquired.route.target is not None and not acquired.route.price_known
    (event,) = rig.router.take_events()
    assert event.data and event.data["price_known"] is False
    assert "fiyat bilinmiyor" in event.summary


def test_subagent_decision_builds_no_client_and_resumed_sessions_keep_their_model() -> None:
    rig = Rig()
    assert rig.router.subagent_launch("openhood").flags == ["-m", "openai/gpt-6.2-sol"]
    assert rig.router.subagent_launch("claude").flags == []
    assert rig.built == {}  # decided without a client in this process


class FakeChild:
    """A finished child process as the tool sees it."""

    def __init__(self, agent_id: str, cost: float, subtype: str = "success") -> None:
        self.agent_id, self.harness, self.prompt = agent_id, "openhood", "p"
        self.background = self.stopped = self.reported = self.collected = False
        self.owner: object = None
        self.cost_seen: float | None = None
        self.tokens_seen: int | None = None
        self.may_write = False
        self.finished, self.exit_code, self.elapsed, self.stderr = True, 0, 0.1, ""
        error = str(subtype == "error").lower()
        self.stdout = (
            f'{{"type": "result", "subtype": "{subtype}", "is_error": {error}, '
            f'"result": "ok", "session_id": "s1", "error_kind": "provider", '
            f'"total_cost_usd": {cost}}}'
        )


class FakeTable:
    has_room = True

    def __init__(self, *children: FakeChild, fail_first: bool = False) -> None:
        self.children = list(children)
        self.argv: list[list[str]] = []
        self.fail_first = fail_first

    def start(self, harness: str, prompt: str, argv: list[str], *a: object, **k: object):  # noqa: ANN201
        self.argv.append(argv)
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("no room")
        return self.children.pop(0)


def child_tool(rig: Rig, table: FakeTable, tmp_path: Path):  # noqa: ANN201
    from openhood.tools.subagent import AgentTool

    return AgentTool(
        table,  # type: ignore[arg-type]
        tmp_path,
        launch_args=rig.router.subagent_launch,
        on_started=rig.router.subagent_started,
        on_finished=rig.router.child_done,
    )


async def test_a_resumed_subagent_keeps_its_model_and_its_cost_counts_for_the_role(
    tmp_path: Path,
) -> None:
    from openhood.tools.subagent import AgentParams

    rig = Rig(plan={"window_hours": 5, "budget_usd": 1.0})
    table = FakeTable(FakeChild("a1", 0.25), FakeChild("a2", 0.25))
    tool = child_tool(rig, table, tmp_path)
    await tool.run(AgentParams(harness="openhood", prompt="p"))
    await tool.run(AgentParams(harness="openhood", prompt="p", session_id="s1"))
    kept = ["-m", "openai/gpt-6.2-sol", "--effort", "default"]
    assert table.argv[0][7:9] == kept[:2]
    assert table.argv[1][7:13] == ["--session", "s1", *kept]
    assert rig.router.spent["worker"].cost_usd == 0.5
    assert rig.router.quota().used == pytest.approx(50)  # the ledger saw both children
    assert len(rig.router.take_events()) == 1  # the resumed launch made no decision


async def test_the_decision_is_queued_only_after_the_child_started(tmp_path: Path) -> None:
    import asyncio

    from openhood.tools.base import ToolError
    from openhood.tools.subagent import AgentParams

    rig = Rig()
    tool = child_tool(rig, FakeTable(fail_first=True), tmp_path)
    with pytest.raises((ToolError, RuntimeError)):
        await asyncio.wait_for(tool.run(AgentParams(harness="openhood", prompt="p")), 5)
    assert rig.router.take_events() == []


async def test_two_children_are_credited_to_their_own_launch(tmp_path: Path) -> None:
    from openhood.tools.subagent import AgentParams

    rig = Rig()
    table = FakeTable(FakeChild("a1", 0.1, "error"), FakeChild("a2", 0.3))
    tool = child_tool(rig, table, tmp_path)
    rig.percent = 10
    # the first launch is routed to gpt-6.2-sol; make the second one a different target
    await tool.run(AgentParams(harness="openhood", prompt="p"))  # fails on its model
    assert rig.router.resolve("worker").target is None  # that model is out
    await tool.run(AgentParams(harness="openhood", prompt="p"))  # inherited: main ran it
    assert rig.router.spent["worker"].cost_usd == 0.1  # the second child ran on main
    assert rig.router.session_cost == pytest.approx(0.4)


def test_a_claude_child_neither_marks_a_model_broken_nor_books_the_plan_ledger() -> None:
    from openhood.tools.subagent_harnesses import SubagentResult

    rig = Rig(plan={"window_hours": 5, "budget_usd": 1.0})
    launch = rig.router.subagent_launch("openhood")
    result = SubagentResult("claude", "error", True, "", total_cost_usd=0.5)
    rig.router.child_done(result, launch.token)
    assert rig.router.quota().used == 0 and rig.router.resolve("worker").target is not None
    mine = SubagentResult("openhood", "error", True, "", total_cost_usd=0.5, error_kind="provider")
    rig.router.child_done(mine, launch.token)
    assert rig.router.resolve("worker").target is None
    assert rig.router.quota().used == pytest.approx(50)


async def test_pinned_or_resumed_children_do_not_blame_a_stale_target() -> None:
    from openhood.tools.subagent_harnesses import SubagentResult

    rig = Rig()
    rig.router.subagent_launch("openhood")  # an earlier decision
    failed = SubagentResult("openhood", "error", True, "", total_cost_usd=0.1)
    rig.router.child_done(failed, None)  # a resumed child: no token
    assert rig.router.resolve("worker").target is not None


async def test_a_fallback_books_the_main_call_at_the_main_price(tmp_path: Path) -> None:
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=0)
    rig = Rig()
    main = ScriptedLLM([AssistantMessage(text="## summary", usage=usage)])
    agent = make_agent(tmp_path, main, rig, "files+compaction+model_roles")
    seeded(agent)

    class Failing:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            raise RuntimeError("boom")  # not an LLMError: still a fallback

    rig.built[Target("openai", "gpt-6-luna")] = Failing()  # type: ignore[assignment]
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted) and outcome.model == "gpt-5.5"
    assert rig.router.session_cost == pytest.approx(
        10.0
    )  # gpt-5.5 long-context input, not the luna price
    assert "compact" not in rig.router.spent  # the role's tally holds role-model calls only


async def test_a_role_model_overflow_is_not_retried_before_main_is_asked(tmp_path: Path) -> None:
    rig = Rig()
    main = ScriptedLLM([AssistantMessage(text="## summary")])
    agent = make_agent(tmp_path, main, rig, "files+compaction+model_roles")
    seeded(agent)
    calls = 0

    class Overflow:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            nonlocal calls
            calls += 1
            raise LLMError("context_length_exceeded", status=400)

    rig.built[Target("openai", "gpt-6-luna")] = Overflow()  # type: ignore[assignment]
    await agent.compact()
    assert calls == 1 and len(main.received) == 1


def test_compact_stays_on_main_when_the_cache_makes_main_cheaper() -> None:
    main = Target("opencode-go", "deepseek-v4-pro")  # cache read 0.022 against 0.15 cold
    rig = Rig(main=main)
    route = route_of(rig, "compact")
    assert route.target is None and "önbellek" in route.reason
    explicit = Rig(
        {"compact": "opencode-go/deepseek-v4.1-flash"},
        main=main,
    )
    assert route_of(explicit, "compact").target is not None  # the user's choice is kept


def test_a_context_that_does_not_fit_the_role_model_stays_on_main() -> None:
    rig = Rig()
    rig.router._window_of = lambda target: 10_000  # type: ignore[reportPrivateUsage]
    assert rig.router.resolve("compact", 20_000).target is None
    assert rig.router.resolve("compact", 2_000).target is not None


def test_chatgpt_main_spend_is_booked_at_the_openai_price() -> None:
    rig = Rig(main=Target("chatgpt", "gpt-6.2-sol"), plan={"window_hours": 5, "budget_usd": 1.0})
    rig.router.record_main(
        Target("chatgpt", "gpt-6.2-sol"), TokenUsage(input_tokens=0, output_tokens=10_000)
    )
    assert rig.router.quota().used == pytest.approx(10)  # $0.10 of a $1 plan


def test_a_window_that_already_reset_does_not_steer() -> None:
    from datetime import UTC, datetime, timedelta

    rig = Rig({"subagent": "strong"})
    past = datetime.fromtimestamp(rig.now, UTC) - timedelta(minutes=1)
    rig._limits = lambda: [LimitWindow("5 saat", 95, past)]  # type: ignore[method-assign]
    assert rig.router.quota().source == "unknown"


async def test_quota_refresh_is_bounded_and_not_retried_straight_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from openhood.core import roles

    monkeypatch.setattr(roles, "REFRESH_TIMEOUT", 0.05)
    calls = 0

    async def slow() -> None:
        nonlocal calls
        calls += 1
        await asyncio.sleep(5)

    rig = Rig()
    rig.router._refresh = slow  # type: ignore[reportPrivateUsage]
    await rig.router.refresh_quota()  # times out quietly
    await rig.router.refresh_quota()  # inside the back-off: not called again
    assert calls == 1 and rig.router.quota().source == "unknown"
    rig.now += roles.REFRESH_EVERY + 1
    await rig.router.refresh_quota()
    assert calls == 2


async def test_layer_off_logs_keep_their_old_shape(tmp_path: Path) -> None:
    from openhood.core.events import ModelReplied

    main = ScriptedLLM([AssistantMessage(text="ok")])
    agent = make_agent(tmp_path, main, Rig(), "files")
    events = [e async for e in agent.run("say ok")]
    replied = next(e for e in events if isinstance(e, ModelReplied))
    assert (
        '"model"' not in replied.model_dump_json() and '"provider"' not in replied.model_dump_json()
    )
    assert (
        '"data"'
        not in HarnessIntervened(step=0, layer="x", action="y", summary="z").model_dump_json()
    )


async def test_eval_run_with_roles_counts_refine_spend_by_model(tmp_path: Path) -> None:
    from openhood.core.evaluation import run_task

    task = tmp_path / "001-t"
    (task / "repo").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "task.md").write_text("please fix the calculator divide bug", encoding="utf-8")
    (task / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    rig = Rig()
    flash = rig._client(Target("openai", "gpt-6-luna"))
    flash._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(
            text="Fix the divide bug\n=== ENGLISH ===\nFix the calculator divide bug now",
            usage=TokenUsage(input_tokens=1_000_000, output_tokens=0),
        )
    )
    main = ScriptedLLM([AssistantMessage(text="done")])
    result = await run_task(
        task, main, get_preset("files+prompt_refine+model_roles"), "talimat",
        provider="openai", model="gpt-5.5", roles=rig.router,
    )  # fmt: skip
    assert len(flash.received) == 1  # the eval arm really used the role
    assert result.model_costs["openai/gpt-6-luna"] == pytest.approx(0.2)


# --- second review ----------------------------------------------------------------------------


def test_a_reset_time_without_an_offset_is_read_as_utc_and_does_not_crash() -> None:
    from openhood.llm.limits import _time  # type: ignore[reportPrivateUsage]

    parsed = _time("2026-12-14T12:00:00")
    assert parsed is not None and parsed.tzinfo is not None
    rig = Rig()
    naive = LimitWindow("5 saat", 95, __import__("datetime").datetime(2020, 1, 1))
    rig._limits = lambda: [naive]  # type: ignore[method-assign]
    assert rig.router.quota().source == "unknown"  # past and naive: ignored, no TypeError


def test_the_cold_price_check_uses_the_long_context_tier() -> None:
    sonnet = Target("anthropic", "claude-sonnet-5-5")  # haiku is the cheap tier of anthropic
    rig = Rig(main=sonnet)
    assert rig.router.resolve("compact", 50_000).target == Target("anthropic", "claude-haiku-5-5")
    long = rig.router.resolve("compact", 150_000)  # haiku's long tier is dearer than main's cache
    assert long.target is None and "önbellek" in long.reason


def test_two_launches_in_flight_are_credited_to_their_own_routes() -> None:
    from openhood.tools.subagent_harnesses import SubagentResult

    rig = Rig({"subagent": "strong"})
    rig.percent = 10
    first = rig.router.subagent_launch("openhood")
    rig.percent = 70
    second = rig.router.subagent_launch("openhood")
    assert first.flags[1] == "openai/gpt-6.3-astra"
    assert second.flags[1] == "openai/gpt-6.2-sol"
    failed = SubagentResult(
        "openhood", "error", True, "", total_cost_usd=0.2, error_kind="provider"
    )
    rig.router.child_done(failed, first.token)  # the older launch ends last-started-first
    assert rig.router.resolve("worker").target == Target("openai", "gpt-6.2-sol")
    rig.percent = 10
    assert rig.router.resolve("worker").target is None  # only kimi is out


def test_a_strong_tier_on_a_main_model_of_unknown_price_is_gated_like_an_upgrade() -> None:
    rig = Rig({"subagent": "strong"}, main=Target("openai", "some-unlisted-main"))
    assert rig.router.resolve("worker").target is None  # quota unknown
    rig.percent = 20
    assert rig.router.resolve("worker").target == Target("openai", "gpt-6.3-astra")


def test_settings_numbers_survive_huge_ints() -> None:
    config = parse_config(None, {"refine": {"max_cost_usd": 10**400}}, {"budget_usd": 10**400})
    assert not config.budgets and len(config.problems) == 2


async def test_manual_compact_writes_the_role_decision_before_the_outcome(tmp_path: Path) -> None:
    from openhood.core.session_log import read_session

    session = make_session(tmp_path, "bash+compaction+model_roles")
    session.agent.history += [UserMessage(text="fix the parser")]
    flash = ScriptedLLM([AssistantMessage(text="## summary")])
    session.roles._clients[Target("openai", "gpt-6-luna")] = flash  # type: ignore[reportPrivateUsage]
    session.roles.step = 7  # left over from the last task
    await session.run("/compact")
    events = read_session(session.log.path)
    kinds = [(type(e).__name__, getattr(e, "layer", None), e.step) for e in events]
    assert kinds[-2:] == [("HarnessIntervened", "model_roles", 0), ("ContextCompacted", None, 0)]


async def test_a_slow_quota_refresh_never_holds_the_turn_back(tmp_path: Path) -> None:
    import asyncio

    rig = Rig()

    async def slow() -> None:
        await asyncio.sleep(30)

    rig.router._refresh = slow  # type: ignore[reportPrivateUsage]
    main = ScriptedLLM([AssistantMessage(text="ok")])
    agent = make_agent(tmp_path, main, rig, "files+model_roles")

    async def run() -> None:
        async for _ in agent.run("say ok"):
            pass

    await asyncio.wait_for(run(), 1.0)  # the load runs in the background
    task = rig.router._refreshing  # type: ignore[reportPrivateUsage]
    assert task is not None and not task.done()
    task.cancel()


async def test_refine_spend_counts_the_same_with_the_layer_on_and_off(tmp_path: Path) -> None:
    from openhood.core.evaluation import run_task

    task = tmp_path / "001-t"
    (task / "repo").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "task.md").write_text("please fix the calculator divide bug", encoding="utf-8")
    (task / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=0)
    refined = "Fix the divide bug\n=== ENGLISH ===\nFix the calculator divide bug now"

    off_main = ScriptedLLM(
        [AssistantMessage(text=refined, usage=usage), AssistantMessage(text="ok")]
    )
    off = await run_task(
        task, off_main, get_preset("files+prompt_refine"), "talimat",
        provider="openai", model="gpt-5.5",
    )  # fmt: skip
    assert off.model_costs["openai/gpt-5.5"] == pytest.approx(10.0)  # refine on main

    rig = Rig()
    rig._client(Target("openai", "gpt-6-luna"))._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(text=refined, usage=usage)
    )
    on = await run_task(
        task, ScriptedLLM([AssistantMessage(text="ok")]),
        get_preset("files+prompt_refine+model_roles"), "talimat",
        provider="openai", model="gpt-5.5", roles=rig.router,
    )  # fmt: skip
    assert on.model_costs["openai/gpt-6-luna"] == pytest.approx(0.2)


async def test_layer_off_dumps_are_byte_identical_to_the_old_shape(tmp_path: Path) -> None:
    import json

    from openhood.core.events import ModelReplied

    main = ScriptedLLM([AssistantMessage(text="## summary"), AssistantMessage(text="ok")])
    agent = make_agent(tmp_path, main, Rig(), "files+compaction")
    seeded(agent)
    outcome = await agent.compact()
    events = [outcome, *[e async for e in agent.run("say ok")]]
    checked = 0
    for event in events:
        if isinstance(event, ContextCompacted | ModelReplied | HarnessIntervened):
            field = ("data",) if isinstance(event, HarnessIntervened) else ("provider", "model")
            dumped = event.model_dump_json()
            # the same bytes as a dump that never knew the new fields
            assert dumped == event.model_dump_json(exclude=set(field))
            assert not any(f'"{name}"' in dumped for name in field)
            json.loads(dumped)
            checked += 1
    assert checked >= 2


# --- last fixes -------------------------------------------------------------------------------


def finished(name: str, **details: object):  # noqa: ANN201
    from openhood.core.events import ToolFinished
    from openhood.messages import ToolCall, ToolResult

    return ToolFinished(
        call=ToolCall(id="c", name=name, arguments="{}"),
        result=ToolResult(tool_call_id="c", content="x"),
        details=dict(details),
    )


def test_background_child_cost_counts_once_however_often_it_is_polled() -> None:
    from openhood.core.evaluation import child_cost

    events = [
        finished("agent", agent_id="a1", running=True),  # started in the background: no cost yet
        finished("agent_output", agent_id="a1", total_cost_usd=0.2),
        finished("agent_output", agent_id="a1", total_cost_usd=0.2),  # polled again
        finished("agent_output", agent_id="a2", total_cost_usd=0.1),
        finished("agent", total_cost_usd=0.3),  # a foreground child has no id
        finished("bash", total_cost_usd=9.0),
    ]
    assert child_cost(events) == pytest.approx(0.6)


async def test_closing_the_router_cancels_a_running_quota_load() -> None:
    import asyncio

    rig = Rig()

    async def slow() -> None:
        await asyncio.sleep(30)

    rig.router._refresh = slow  # type: ignore[reportPrivateUsage]
    rig.router.kick_refresh()
    task = rig.router._refreshing  # type: ignore[reportPrivateUsage]
    assert task is not None and not task.done()
    await asyncio.wait_for(rig.router.aclose(), 2)
    assert task.cancelled() or task.done()


async def test_manual_compact_with_the_layer_off_leaves_role_decisions_alone(
    tmp_path: Path,
) -> None:
    session = make_session(tmp_path, "bash+compaction")
    session.agent.history += [UserMessage(text="fix the parser")]
    session.agent._llm = ScriptedLLM([AssistantMessage(text="## summary")])  # type: ignore[reportPrivateUsage]
    session.roles.pending.append(
        HarnessIntervened(step=0, layer="model_roles", action="route", summary="x")
    )
    await session.run("/compact")
    from openhood.core.session_log import read_session

    assert not [
        e for e in read_session(session.log.path) if getattr(e, "layer", "") == "model_roles"
    ]


async def test_turning_the_layer_off_drops_pending_decisions(tmp_path: Path) -> None:
    session = make_session(tmp_path, "bash+model_roles")
    session.roles.pending.append(
        HarnessIntervened(step=0, layer="model_roles", action="route", summary="x")
    )
    await session.run("/anatomy bash")
    assert session.roles.take_events() == []


@pytest.mark.parametrize("pin", ["-mx/y", "-m=x/y", "--model=x/y"])
def test_the_attached_model_forms_count_as_pinned(tmp_path: Path, pin: str) -> None:
    session = make_session(
        tmp_path, "bash+subagents+model_roles", subagent_args={"openhood": [pin]}
    )
    assert session._role_launch("openhood").flags == []  # type: ignore[reportPrivateUsage]


async def test_the_role_decision_is_published_before_the_child_finishes(child: Path) -> None:  # noqa: F811
    import asyncio

    from test_crew import agent_call, crew_session, script_of

    from openhood.core.events import SubagentPart, ToolFinished

    project = child / "roller"
    project.mkdir()
    session = crew_session(
        project,
        script_of(agent_call("wait", role="worker", title="Rol")),
        [],
        "files+subagents+model_roles",
    )
    seen: list[Event] = []

    async def run() -> None:
        async for event in session.agent.run("iş"):
            seen.append(event)
            if isinstance(event, HarnessIntervened) and event.layer == "model_roles":
                (child / "gate").write_text("go", encoding="utf-8")

    try:
        await asyncio.wait_for(run(), 30)
    finally:
        (child / "gate").write_text("go", encoding="utf-8")
        await session.aclose(own_only=True)

    decisions = [
        i
        for i, event in enumerate(seen)
        if isinstance(event, HarnessIntervened) and event.layer == "model_roles"
    ]
    done = next(
        i
        for i, event in enumerate(seen)
        if isinstance(event, SubagentPart) and event.phase == "done"
    )
    finished = next(i for i, event in enumerate(seen) if isinstance(event, ToolFinished))
    assert len(decisions) == 1
    assert decisions[0] < done < finished
    event = seen[decisions[0]]
    assert isinstance(event, HarnessIntervened) and event.data
    assert event.data["role"] == "worker"


async def test_role_decision_drains_during_a_pump_without_subagent_parts(tmp_path: Path) -> None:
    import asyncio

    rig = Rig()
    gate = asyncio.Event()

    class Blocking:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            await asyncio.wait_for(gate.wait(), 5)
            return AssistantMessage(
                text="Fix the broken parser in the project\n=== ENGLISH ===\nFix the parser"
            )

    rig.built[Target("openai", "gpt-6-luna")] = Blocking()  # type: ignore[assignment]
    main = ScriptedLLM([AssistantMessage(text="done")])
    agent = make_agent(tmp_path, main, rig, "files+prompt_refine+model_roles")
    assert agent._parts is None  # type: ignore[reportPrivateUsage]
    seen: list[Event] = []

    async def run() -> None:
        async for event in agent.run("duzelt su bozuk ayristiriciyi lutfen"):
            seen.append(event)
            if isinstance(event, HarnessIntervened) and event.layer == "model_roles":
                gate.set()  # only reachable if the decision drains while the role call waits

    await asyncio.wait_for(run(), 10)
    decisions = [
        event
        for event in seen
        if isinstance(event, HarnessIntervened) and event.layer == "model_roles"
    ]
    assert len(decisions) == 1 and decisions[0].action == "route"
