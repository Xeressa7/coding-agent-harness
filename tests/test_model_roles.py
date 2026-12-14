"""`model_roles` layer: tiers, plan pacing, overrides, budgets, fallbacks, and real use of the
role's model by compaction, prompt refinement and sub-agent launch."""

from collections.abc import Sequence
from pathlib import Path

import pytest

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

pytestmark = pytest.mark.anyio

GO_MAIN = Target("opencode-go", "glm-5.3")
FLASH_MAIN = Target("opencode-go", "deepseek-v4.1-flash")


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
    """Books `usd` of main-model spend (glm-5.3 output is $4.4 per million tokens)."""
    usage = TokenUsage(input_tokens=0, output_tokens=round(usd / 4.4 * 1e6))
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
    compact, refine, subagent = (route_of(rig, r) for r in ("compact", "refine", "subagent"))
    assert compact.target == Target("opencode-go", "deepseek-v4.1-flash")
    assert refine.target == Target("opencode-go", "deepseek-v4.1-flash")
    assert subagent.target == Target("opencode-go", "deepseek-v4-pro")
    assert (compact.rule, compact.tier) == ("default", "cheap")
    assert not any(r.upgrade for r in (compact, refine, subagent))  # all cheaper than glm-5.3


def test_an_automatic_upgrade_needs_a_known_quota_below_the_step_down_line() -> None:
    rig = Rig(main=FLASH_MAIN)
    unknown = route_of(rig, "subagent")  # balanced = deepseek-v4-pro, dearer than the flash main
    assert unknown.target is None and unknown.action == "inherit"
    assert "kota bilinmiyor" in unknown.reason and "ana model" in unknown.reason
    rig.percent = 30
    route = route_of(rig, "subagent")
    assert route.target == Target("opencode-go", "deepseek-v4-pro") and route.upgrade
    rig.percent = 70  # known, but above step_down: no upgrade either
    assert route_of(rig, "subagent").target is None
    rig2 = Rig(main=FLASH_MAIN, plan={"window_hours": 5, "budget_usd": 1.0})
    assert route_of(rig2, "subagent").upgrade  # a declared plan ledger counts as known


def test_role_whose_tier_model_is_the_main_model_inherits() -> None:
    rig = Rig(main=FLASH_MAIN)
    route = route_of(rig, "compact")
    assert route.target is None and route.action == "inherit"


def test_provider_without_a_profile_keeps_every_role_on_main() -> None:
    rig = Rig(main=Target("ollama", "qwen3-coder"))
    assert all(route_of(rig, r).target is None for r in ("compact", "refine", "subagent"))


def test_configured_tier_replaces_the_default() -> None:
    rig = Rig({"subagent": "strong"})
    rig.percent = 10
    route = route_of(rig, "subagent")
    assert route.target == Target("opencode-go", "kimi-k3.1-pro")
    assert (route.rule, route.tier) == ("configured", "strong")


def test_chatgpt_profile_uses_the_plan_models() -> None:
    rig = Rig({"subagent": "strong"}, main=Target("chatgpt", "gpt-6.2-sol"))
    rig.percent = 10
    assert route_of(rig, "subagent").target == Target("chatgpt", "gpt-6.3-astra")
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
    assert route_of(rig, "subagent").target == Target("opencode-go", "kimi-k3.1-pro")
    rig.percent = 71
    stepped = route_of(rig, "subagent")
    assert stepped.target == Target("opencode-go", "deepseek-v4-pro")
    assert (stepped.tier, stepped.effective_tier) == ("strong", "balanced")
    assert "kademe düştü" in stepped.reason
    rig.percent = 90
    assert route_of(rig, "subagent").target == Target("opencode-go", "deepseek-v4.1-flash")
    rig.percent = 100
    exhausted = route_of(rig, "subagent")
    assert exhausted.target is None and exhausted.action == "fallback"
    assert "kota doldu" in (exhausted.fallback or "")


def test_thresholds_are_settings() -> None:
    rig = Rig({"subagent": "strong"}, plan={"step_down": 30, "cheap_only": 50})
    rig.percent = 35
    assert route_of(rig, "subagent").effective_tier == "balanced"
    rig.percent = 55
    assert route_of(rig, "subagent").effective_tier == "cheap"


def test_ledger_paces_against_a_declared_plan_budget_and_forgets_old_spend() -> None:
    rig = Rig({"subagent": "strong"}, plan={"window_hours": 5, "budget_usd": 1.0})
    assert rig.router.quota() == Quota(0.0, "ledger", "5 saat")
    book(rig, 0.7)
    quota = rig.router.quota()
    assert quota.source == "ledger" and quota.used == pytest.approx(70)
    assert route_of(rig, "subagent").effective_tier == "balanced"
    rig.now += 6 * 3600  # the spend left the 5-hour window
    assert rig.router.quota().used == 0
    assert route_of(rig, "subagent").effective_tier == "strong"


def test_without_a_plan_and_without_provider_limits_the_quota_is_unknown() -> None:
    rig = Rig()
    book(rig, 5.0)
    assert rig.router.quota() == Quota(None, "unknown")
    assert rig.router.session_cost == pytest.approx(5.0)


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
    rig = Rig({"compact": "openai/gpt-6-luna"}, ready=False)
    route = route_of(rig, "compact")
    assert route.target is None and route.action == "fallback"
    assert "hazır değil" in (route.fallback or "") and "anahtar yok" in (route.fallback or "")


def test_cost_budget_hit_falls_back_to_main_and_records_it() -> None:
    rig = Rig({"subagent": "strong"}, budgets={"subagent": {"max_cost_usd": 0.01}})
    rig.percent = 10
    first = rig.router.acquire("subagent")
    assert first.route.target is not None
    usage = TokenUsage(input_tokens=100_000, output_tokens=1_000)  # kimi-k3.1-pro: $0.21
    rig.router.record(first, usage)
    second = rig.router.acquire("subagent")
    assert second.llm is None and second.route.action == "fallback"
    assert "rol bütçesi doldu" in (second.route.fallback or "")
    event = rig.router.take_events()[-1]
    assert (event.layer, event.action) == ("model_roles", "fallback")
    assert event.data and event.data["fallback"] and event.data["role"] == "subagent"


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
    monkeypatch.setitem(PROFILES, "opencode-go", {"cheap": "no-such-model"})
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
    good = parse_config({"refine": "opencode-go/glm-5.3#low"}, {"refine": {"max_tokens": 5}}, {})
    assert good.roles["refine"] == Target("opencode-go", "glm-5.3", "low")
    assert parse_target("openrouter/openai/gpt-oss-120b").model == "openai/gpt-oss-120b"


def test_decision_event_carries_role_tier_model_quota_and_reason() -> None:
    rig = Rig({"subagent": "strong"})
    rig.percent = 71
    rig.router.acquire("subagent")
    (event,) = rig.router.take_events()
    assert (event.layer, event.action) == ("model_roles", "route")
    data = event.data or {}
    assert data["role"] == "subagent" and data["requested_tier"] == "strong"
    assert data["tier"] == "balanced" and data["model"] == "deepseek-v4-pro"
    assert data["quota_used"] == 71 and data["quota_source"] == "provider"
    assert "kademe düştü" in data["reason"]
    assert rig.router.take_events() == []


# --- compaction, refinement, sub-agent use the role's model -----------------------------------


def make_agent(
    root: Path, main: ScriptedLLM, rig: Rig, anatomy: str, model: str = "glm-5.3"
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
        provider="opencode-go",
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
    role_llm = rig._client(Target("opencode-go", "deepseek-v4.1-flash"))
    role_llm._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(text="## summary", usage=TokenUsage(input_tokens=500, output_tokens=50))
    )
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted)
    assert (outcome.provider, outcome.model) == ("opencode-go", "deepseek-v4.1-flash")
    assert main.received == []  # the main model was not asked
    sent = role_llm.received[0]
    assistants = [m for m in sent if isinstance(m, AssistantMessage)]
    assert assistants and all(a.provider_data is None and not a.reasoning for a in assistants)
    assert rig.router.spent["compact"].calls == 1 and rig.router.spent["compact"].tokens == 550
    decisions = agent._drain_roles()  # type: ignore[reportPrivateUsage]
    assert [d.data["model"] for d in decisions if d.data] == ["deepseek-v4.1-flash"]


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

    rig.built[Target("opencode-go", "deepseek-v4.1-flash")] = Failing()  # type: ignore[assignment]
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted) and outcome.model == "glm-5.3"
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
    role_llm = rig._client(Target("opencode-go", "deepseek-v4.1-flash"))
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
    assert rig.router.quota().used and rig.router.quota().used > 50  # glm-5.3 ~ $0.0228


# --- chat session: sub-agent flags and /status ------------------------------------------------


def make_session(tmp_path: Path, anatomy: str, **kwargs: object) -> ChatSession:
    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy),
        provider=get_provider("opencode-go"),
        model="glm-5.3",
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
    assert session._role_flags("openhood") == ["-m", "opencode-go/deepseek-v4-pro"]  # type: ignore[reportPrivateUsage]
    assert session._role_flags("claude") == []  # type: ignore[reportPrivateUsage]
    (event,) = session.roles.take_events()
    assert (event.data or {})["role"] == "subagent"


def test_a_model_pinned_in_subagent_args_is_left_alone(tmp_path: Path) -> None:
    session = make_session(
        tmp_path, "bash+subagents+model_roles", subagent_args={"openhood": ["-m", "x/y"]}
    )
    assert session._role_flags("openhood") == []  # type: ignore[reportPrivateUsage]
    assert session.roles.take_events() == []


def test_subagent_tool_gets_the_flags_at_each_launch(tmp_path: Path) -> None:
    session = make_session(tmp_path, "bash+subagents+model_roles")
    tool = session.tools.get("agent")
    assert tool is not None
    assert tool._launch_args("openhood")[:2] == ["-m", "opencode-go/deepseek-v4-pro"]  # type: ignore[attr-defined]
    off = make_session(tmp_path, "bash+subagents")
    off_tool = off.tools.get("agent")
    assert off_tool is not None and off_tool._launch_args("openhood") == []  # type: ignore[attr-defined]


async def test_status_has_a_roles_group_with_tier_model_and_upgrade_marker(tmp_path: Path) -> None:
    config = parse_config({"compact": "openai/gpt-6.3-astra"}, {"compact": {"max_cost_usd": 0.2}})
    session = make_session(tmp_path, "bash+model_roles", role_config=config)
    text = (await session.run("/status")).text
    assert f"{copy.STATUS_ROLES}:" in text
    assert "deepseek-v4.1-flash" in text  # refine: default cheap tier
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
        '{"model": "glm-5.3", "roles": "oops", "role_budgets": [1], '
        '"plan": {"window_hours": null}}',
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.model == "glm-5.3" and not (tmp_path / "settings.json.corrupt").exists()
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
    assert rig.router.subagent_flags("openhood") == ["-m", "opencode-go/deepseek-v4-pro"]
    assert rig.router.subagent_flags("claude") == []
    assert rig.built == {}  # decided without a client in this process


async def test_resumed_subagent_gets_no_new_model_flag_and_the_child_cost_is_booked(
    tmp_path: Path,
) -> None:
    from openhood.tools.subagent import AgentParams, AgentTool

    rig = Rig(plan={"window_hours": 5, "budget_usd": 1.0})
    seen: list[list[str]] = []

    class Done:
        agent_id, harness, prompt = "a1", "openhood", "p"
        background = stopped = reported = False
        finished, exit_code, elapsed, stderr = True, 0, 0.1, ""
        stdout = (
            '{"type": "result", "subtype": "success", "is_error": false, '
            '"result": "ok", "total_cost_usd": 0.25}'
        )

    class Table:
        def start(self, harness: str, prompt: str, argv: list[str], *a: object, **k: object):  # noqa: ANN201
            seen.append(argv)
            return Done()

    tool = AgentTool(
        Table(),  # type: ignore[arg-type]
        tmp_path,
        launch_args=rig.router.subagent_flags,
        on_finished=rig.router.child_done,
    )
    await tool.run(AgentParams(harness="openhood", prompt="p"))
    await tool.run(AgentParams(harness="openhood", prompt="p", session_id="s1"))
    assert "-m" in seen[0] and "-m" not in seen[1]
    assert rig.router.spent["subagent"].cost_usd == 0.5  # two children, $0.25 each
    assert rig.router.quota().used == pytest.approx(50)  # the ledger saw the children's cost


def test_a_child_that_failed_on_the_routed_model_keeps_the_role_off_it() -> None:
    rig = Rig()
    rig.router.subagent_flags("openhood")
    rig.router.subagent_done(None, failed=True)
    route = rig.router.resolve("subagent")
    assert route.target is None and "başarısız" in (route.fallback or "")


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

    rig.built[Target("opencode-go", "deepseek-v4.1-flash")] = Failing()  # type: ignore[assignment]
    outcome = await agent.compact()
    assert isinstance(outcome, ContextCompacted) and outcome.model == "glm-5.3"
    assert rig.router.session_cost == pytest.approx(1.4)  # glm-5.3 input, not the flash price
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

    rig.built[Target("opencode-go", "deepseek-v4.1-flash")] = Overflow()  # type: ignore[assignment]
    await agent.compact()
    assert calls == 1 and len(main.received) == 1


def test_compact_stays_on_main_when_the_cache_makes_main_cheaper() -> None:
    rig = Rig(main=Target("opencode-go", "deepseek-v4-pro"))  # cache read 0.022 against 0.15 cold
    route = route_of(rig, "compact")
    assert route.target is None and "önbellek" in route.reason
    explicit = Rig(
        {"compact": "opencode-go/deepseek-v4.1-flash"},
        main=Target("opencode-go", "deepseek-v4-pro"),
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
    flash = rig._client(Target("opencode-go", "deepseek-v4.1-flash"))
    flash._replies.append(  # type: ignore[reportPrivateUsage]
        AssistantMessage(
            text="Fix the divide bug\n=== ENGLISH ===\nFix the calculator divide bug now",
            usage=TokenUsage(input_tokens=1_000_000, output_tokens=0),
        )
    )
    main = ScriptedLLM([AssistantMessage(text="done")])
    result = await run_task(
        task, main, get_preset("files+prompt_refine+model_roles"), "talimat",
        provider="opencode-go", model="glm-5.3", roles=rig.router,
    )  # fmt: skip
    assert len(flash.received) == 1  # the eval arm really used the role
    assert result.model_costs["opencode-go/deepseek-v4.1-flash"] == pytest.approx(0.15)
