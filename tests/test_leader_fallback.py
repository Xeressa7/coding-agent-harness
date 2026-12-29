"""Running-leader fallback: one handover to the stored main spare on a quota refusal."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core.agent import Agent, HandoverOffer
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.events import (
    ContextAssembled,
    Event,
    HarnessIntervened,
    ModelReplied,
    ModelTextDelta,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.history import STEP_LIMIT_NOTE
from openhood.core.permissions import PermissionManager
from openhood.core.roles import (
    FallbackPolicy,
    RoleConfig,
    RoleRouter,
    Target,
    parse_config,
)
from openhood.core.session_log import SessionLogger, history_from_events, read_session
from openhood.llm import pricing
from openhood.llm.base import LLMError, ReplyCutOff, UsageLimitError
from openhood.llm.providers import get_provider
from openhood.messages import (
    AssistantMessage,
    ImageAttachment,
    Message,
    TextDelta,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]

CURRENT = Target("openai", "gpt-5.5", "low")
FALLBACK = Target("anthropic", "claude-opus-5-5", "high")
FALLBACK_POLICY = {
    "enabled": True,
    "allow_metered": True,
    "allow_cross_provider_data": True,
    "max_cost_usd": 5.0,
}
KNOWN_POLICY = FallbackPolicy(
    enabled=True, allow_metered=True, allow_cross_provider_data=True, max_cost_usd=5.0
)


def target_models(provider: Any) -> list[Any]:
    from openhood.llm.base import Effort, ModelInfo

    if provider.name == "anthropic":
        return [
            ModelInfo(
                slug="claude-opus-5-5",
                display_name="Opus",
                context_window=200_000,
                max_output=16_000,
                efforts=[Effort(name="low"), Effort(name="high")],
            )
        ]
    return []


def quota(provider: str = "openai", code: str = "usage_limit_reached") -> UsageLimitError:
    return UsageLimitError("quota", code, "kota doldu", provider=provider, plan="plus")


class Script:
    """Records what each model call saw; replies or raises from a scripted list."""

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


class TextThenQuota:
    """A streaming client that shows text and only then reports a used-up plan."""

    def __init__(self, error: UsageLimitError) -> None:
        self.error = error
        self.received: list[tuple[Message, ...]] = []

    async def stream(self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> Any:
        self.received.append(tuple(history))
        yield TextDelta(text="yarım cevap")
        raise self.error


class FakeHandover:
    def __init__(
        self,
        target: Target | None = FALLBACK,
        llm: Script | None = None,
        *,
        reason: str = "yedek yok",
        error: BaseException | None = None,
    ) -> None:
        self.target = target
        self.llm = llm
        self.reason = reason
        self.error = error
        self.prepares: list[tuple[Target, int | None, tuple[str, ...]]] = []
        self.swapped_calls: list[tuple[object, Target, object, Target]] = []
        self.failed_calls: list[tuple[Target, BaseException]] = []

    def prepare(
        self, current: Target, *, context_tokens: int | None, needs: Sequence[str]
    ) -> HandoverOffer:
        self.prepares.append((current, context_tokens, tuple(needs)))
        if self.error is not None:
            raise self.error
        if self.target is None or self.llm is None:
            return HandoverOffer(
                None,
                reason=self.reason,
                skip_summary=copy.handover_skip_summary(self.reason),
                context_tokens=context_tokens,
            )
        return HandoverOffer(
            self.target,
            llm=self.llm,
            reason="yedek",
            summary=copy.handover_summary(current.label, self.target.label),
            context_tokens=context_tokens,
        )

    def swapped(self, old_llm: object, old: Target, new_llm: object, new: Target) -> None:
        self.swapped_calls.append((old_llm, old, new_llm, new))

    def failed(self, target: Target, error: BaseException) -> None:
        self.failed_calls.append((target, error))


def make_agent(
    root: Path,
    llm: Any,
    *,
    handover: FakeHandover | None,
    anatomy: str = "files",
    model: str = "gpt-5.5",
    effort: str | None = "low",
    roles: RoleRouter | None = None,
    max_steps: int = 20,
    context_window: int | None = None,
) -> Agent:
    preset = get_preset(anatomy)
    tools = preset.tool_registry(root)
    return Agent(
        llm,
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=preset,
        root=root,
        provider="openai",
        model_label=model,
        effort=effort,
        roles=roles,
        handover=handover,
        max_steps=max_steps,
        context_window=context_window,
    )


async def collect(agent: Agent, task: str, **kwargs: Any) -> list[Event]:
    return [event async for event in agent.run(task, **kwargs)]


def make_router(
    *,
    fallback: str | None = "anthropic/claude-opus-5-5#high",
    held: Sequence[str] = (),
    ready: bool = True,
    window_of: Any = None,
    main: Target = CURRENT,
) -> RoleRouter:
    config = parse_config(
        fallbacks={"main": fallback} if fallback else {},
        fallback_policy=FALLBACK_POLICY,
    )
    assert not config.problems, config.problems
    return RoleRouter(
        config,
        main=lambda: main,
        client=lambda target: Script([]),
        ready=lambda name: (ready and name not in held, "" if ready else "anahtar yok"),
        window_of=window_of or (lambda target: 200_000),
        held=lambda: {name: "held" for name in held},
    )


# --- router selection -------------------------------------------------------------------------


def test_handover_target_returns_the_stored_main_spare() -> None:
    choice = make_router().handover_target(CURRENT, context_tokens=1000)
    assert choice.target == FALLBACK
    assert choice.price_known is True
    assert "claude-opus-5-5" in choice.reason


def test_handover_target_rejects_same_target_and_same_provider() -> None:
    same = make_router(fallback="openai/gpt-5.5").handover_target(CURRENT, context_tokens=1000)
    assert same.target is None and "aynı" in same.reason
    same_provider = make_router(fallback="openai/gpt-6.2-sol").handover_target(
        CURRENT, context_tokens=1000
    )
    assert same_provider.target is None and "aynı sağlayıcıda" in same_provider.reason


def test_handover_target_rejects_missing_held_broken_and_unready_spares() -> None:
    missing = make_router(fallback=None).handover_target(CURRENT, context_tokens=1000)
    assert missing.target is None and "tanımlı değil" in missing.reason

    held = make_router(held=["anthropic"]).handover_target(CURRENT, context_tokens=1000)
    assert held.target is None and "kullanılamıyor" in held.reason

    router = make_router()
    router.mark_broken(FALLBACK, "önceki hata")
    broken = router.handover_target(CURRENT, context_tokens=1000)
    assert broken.target is None and "daha önce başarısız" in broken.reason

    unready = make_router(ready=False).handover_target(CURRENT, context_tokens=1000)
    assert unready.target is None and "hazır değil" in unready.reason


def test_handover_target_rejects_bad_effort_missing_tools_images_and_small_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_effort = RoleConfig(
        fallbacks={"main": Target("anthropic", "claude-opus-5-5", "turbo")},
        fallback_policy=KNOWN_POLICY,
    )
    router = RoleRouter(
        bad_effort,
        main=lambda: CURRENT,
        client=lambda target: Script([]),
        ready=lambda name: (True, ""),
        window_of=lambda target: 200_000,
    )
    bad = router.handover_target(CURRENT, context_tokens=1000)
    assert bad.target is None and "effort 'turbo'" in bad.reason

    no_tools = make_router()
    monkeypatch.setattr(pricing, "tool_call", lambda provider, model: False)
    tools = no_tools.handover_target(CURRENT, context_tokens=1000)
    assert tools.target is None and "araç çağıramıyor" in tools.reason

    monkeypatch.setattr(pricing, "tool_call", lambda provider, model: None)
    monkeypatch.setattr(pricing, "input_types", lambda provider, model: ("text",))
    images = make_router().handover_target(CURRENT, context_tokens=1000, needs=("image",))
    assert images.target is None and "image girdisini almıyor" in images.reason

    sized = make_router(window_of=lambda target: 1000)
    small = sized.handover_target(CURRENT, context_tokens=950)
    assert small.target is None and "sığmaz" in small.reason
    fits = sized.handover_target(CURRENT, context_tokens=800)
    assert fits.target == FALLBACK


# --- agent handover ---------------------------------------------------------------------------


async def test_agent_handover_before_text_retries_same_call_and_books_fallback(
    tmp_path: Path,
) -> None:
    usage = TokenUsage(input_tokens=1000, output_tokens=100)
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="bitti", usage=usage)])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand, context_window=200_000)

    events = await collect(agent, "görevi yap")

    started = next(e for e in events if isinstance(e, TaskStarted))
    assert (started.provider, started.model, started.effort) == ("openai", "gpt-5.5", "low")
    handover_at = next(
        i
        for i, e in enumerate(events)
        if isinstance(e, HarnessIntervened) and e.layer == "model_roles" and e.action == "handover"
    )
    event = events[handover_at]
    assert isinstance(event, HarnessIntervened)
    data = event.data or {}
    assert data["role"] == "main" and data["handover_count"] == 1
    assert (data["from_provider"], data["from_model"], data["from_effort"]) == (
        "openai",
        "gpt-5.5",
        "low",
    )
    assert (data["provider"], data["model"], data["effort"]) == (
        "anthropic",
        "claude-opus-5-5",
        "high",
    )
    assert data["reason"].startswith("quota/usage_limit_reached")
    assert "doldu" in event.summary and "claude-opus-5-5" in event.summary

    # exact canonical history and tools: one user message, no duplicate, same schemas
    assert len(main.received) == 1 and len(fallback.received) == 1
    assert fallback.received[0] == main.received[0]
    assert fallback.offered_tools[0] == main.offered_tools[0]
    user_messages = [m for m in fallback.received[0] if isinstance(m, UserMessage)]
    assert len(user_messages) == 1 and user_messages[0].text == "görevi yap"
    assert len([e for e in events if isinstance(e, ContextAssembled)]) == 2

    replies = [e for e in events if isinstance(e, ModelReplied) and not e.side]
    assert len(replies) == 1
    reply = replies[0]
    assert (reply.provider, reply.model) == ("anthropic", "claude-opus-5-5")
    expected = pricing.cost_usd("anthropic", "claude-opus-5-5", usage, datetime.now(UTC))
    assert reply.cost_usd == pytest.approx(expected, abs=1e-9)
    assert reply.cost_usd and reply.cost_usd > 0
    assert events[handover_at + 1].kind in ("context_assembled", "model_started")
    assert hand.swapped_calls and hand.swapped_calls[0][1] == CURRENT
    assert hand.swapped_calls[0][3] == FALLBACK
    assert agent._context_window is None and agent._window_asked is False  # noqa: SLF001
    finish = events[-1]
    assert isinstance(finish, TaskFinished) and finish.reason == "done"


async def test_agent_tool_boundary_handover_keeps_settled_tool_result(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("merhaba", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    main = Script([AssistantMessage(tool_calls=(call,)), quota()])
    fallback = Script([AssistantMessage(text="okundu")])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand)

    events = await collect(agent, "dosyayı oku")

    results = [e for e in events if isinstance(e, ToolResult)]
    assert not results
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert len(finished) == 1 and finished[0].call.id == "c1"
    assert isinstance(fallback.received[0][-1], ToolResult)
    assert fallback.received[0][-1].tool_call_id == "c1"
    assert "merhaba" in fallback.received[0][-1].content
    assert len([e for e in events if isinstance(e, ToolStarted)]) == 1
    handover_at = next(
        i
        for i, e in enumerate(events)
        if isinstance(e, HarnessIntervened) and e.action == "handover"
    )
    tool_at = next(i for i, e in enumerate(events) if isinstance(e, ToolFinished))
    assert handover_at > tool_at
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_mid_stream_quota_after_visible_text_does_not_hand_over(tmp_path: Path) -> None:
    main = TextThenQuota(quota())
    fallback = Script([AssistantMessage(text="olmaz")])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand)

    events: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in agent.run("görevi yap"):
            events.append(event)

    assert not hand.prepares and not hand.swapped_calls
    assert fallback.received == []
    assert any(isinstance(e, ModelTextDelta) and e.text == "yarım cevap" for e in events)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"
    assert not any(
        isinstance(e, AssistantMessage) for e in agent.history if isinstance(e, AssistantMessage)
    )


@pytest.mark.parametrize(
    "error",
    [
        LLMError("HTTP 429: too many requests", status=429),
        LLMError("HTTP 500: server error", status=500),
        LLMError("HTTP 401: invalid key", status=401),
        LLMError("HTTP 403: forbidden", status=403),
        LLMError("context_length_exceeded: prompt is too long", status=400),
    ],
)
async def test_transient_auth_and_overflow_errors_do_not_hand_over(
    tmp_path: Path, error: BaseException
) -> None:
    main = Script([error])
    fallback = Script([AssistantMessage(text="olmaz")])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand)

    events: list[Event] = []
    with pytest.raises(LLMError):
        async for event in agent.run("görevi yap"):
            events.append(event)

    assert not hand.prepares and fallback.received == []
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"


async def test_fallback_also_out_of_quota_stops_naming_both_and_marks_it_failed(
    tmp_path: Path,
) -> None:
    main = Script([quota("openai")])
    second = quota("anthropic")
    fallback = Script([second])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand)

    events: list[Event] = []
    with pytest.raises(UsageLimitError) as raised:
        async for event in agent.run("görevi yap"):
            events.append(event)

    assert len(hand.prepares) == 1 and len(hand.swapped_calls) == 1
    assert hand.failed_calls == [(FALLBACK, second)]
    text = str(raised.value)
    assert "openai/gpt-5.5" in text and "anthropic/claude-opus-5-5" in text
    assert "kotayı doldurdu" in text
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"
    assert len([e for e in events if isinstance(e, ModelReplied)]) == 0


async def test_no_spare_or_prepare_failure_emits_one_skip_note_and_keeps_original_error(
    tmp_path: Path,
) -> None:
    for hand, fragment in [
        (FakeHandover(None, None, reason="yedek lider tanımlı değil"), "tanımlı değil"),
        (FakeHandover(error=RuntimeError("anahtar yok")), "kurulamadı"),
    ]:
        main = Script([quota()])
        agent = make_agent(tmp_path, main, handover=hand)
        events: list[Event] = []
        with pytest.raises(UsageLimitError) as raised:
            async for event in agent.run("görevi yap"):
                events.append(event)
        assert str(raised.value).startswith("Usage limit (quota/usage_limit_reached)")
        skipped = [
            e for e in events if isinstance(e, HarnessIntervened) and e.action == "handover_skip"
        ]
        assert len(skipped) == 1 and skipped[0].layer == "model_roles"
        assert fragment in skipped[0].summary
        assert skipped[0].data and fragment in skipped[0].data["skipped_reason"]
        assert not hand.swapped_calls
        assert isinstance(events[-1], TaskFinished) and events[-1].reason == "error"


async def test_image_history_blocks_an_image_less_spare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pricing, "input_types", lambda provider, model: ("text",))
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="olmaz")])
    hand = FakeHandover(None, None, reason="anthropic/claude-opus-5-5 image girdisini almıyor")
    agent = make_agent(tmp_path, main, handover=hand)
    image = ImageAttachment(path=str(tmp_path / "x.png"), media_type="image/png")
    events: list[Event] = []
    with pytest.raises(UsageLimitError):
        async for event in agent.run("şu resme bak", images=(image,)):
            events.append(event)
    assert hand.prepares and hand.prepares[0][2] == ("image",)
    assert fallback.received == []
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover_skip" for e in events)


async def test_window_cache_resets_and_layer_off_names_the_fallback(tmp_path: Path) -> None:
    usage = TokenUsage(input_tokens=100, output_tokens=10)
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="ok", usage=usage)])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand, anatomy="files", context_window=200_000)
    assert agent._routed is False  # noqa: SLF001
    events = await collect(agent, "görevi yap")
    assert agent._routed is True  # noqa: SLF001
    assert agent._context_window is None and agent._window_asked is False  # noqa: SLF001
    reply = next(e for e in events if isinstance(e, ModelReplied) and not e.side)
    assert (reply.provider, reply.model) == ("anthropic", "claude-opus-5-5")


async def test_roles_ledger_books_the_fallback_target(tmp_path: Path) -> None:
    router = make_router()
    usage = TokenUsage(input_tokens=1000, output_tokens=100)
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="ok", usage=usage)])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(
        tmp_path,
        main,
        handover=hand,
        anatomy="files+model_roles",
        roles=router,
    )
    await collect(agent, "görevi yap")
    assert router._provider_usd.get("anthropic", 0) > 0  # noqa: SLF001
    assert router._provider_usd.get("openai", 0) == 0  # noqa: SLF001


async def test_closing_call_handover_writes_the_report_on_the_fallback(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')
    main = Script([AssistantMessage(tool_calls=(call,)), quota()])
    fallback = Script([AssistantMessage(text="kapanış raporu")])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand, max_steps=1)

    events = await collect(agent, "dosyayı oku")
    assert isinstance(fallback.received[0][-1], UserMessage)
    assert fallback.received[0][-1].text == STEP_LIMIT_NOTE
    replies = [e for e in events if isinstance(e, ModelReplied) and not e.tool_calls]
    assert len(replies) == 1 and replies[0].text == "kapanış raporu"
    assert (replies[0].provider, replies[0].model) == ("anthropic", "claude-opus-5-5")
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in events)
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"


# --- ChatSession integration ------------------------------------------------------------------


class SessionModel(Script):
    pass


async def test_chat_session_swaps_in_memory_preserving_settings_grants_and_tools(
    tmp_path: Path,
) -> None:
    main_client = SessionModel([quota()])
    built: list[tuple[str, str, str | None]] = []

    def make_llm(provider: Any, model: str, effort: str | None) -> SessionModel:
        built.append((provider.name, model, effort))
        if provider.name == "openai":
            return main_client
        if provider.name == "anthropic":
            return fallback_client
        raise AssertionError(f"unexpected provider {provider.name}")

    async def load_models(provider: Any) -> list:
        return target_models(provider)

    usage = TokenUsage(input_tokens=100, output_tokens=10)
    fallback_client = SessionModel(
        [
            AssistantMessage(text="ilk cevap", usage=usage),
            AssistantMessage(text="ikinci cevap", usage=usage),
        ]
    )

    saved: list[Any] = []
    saved_roles: list[Any] = []
    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files+model_roles"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort="low",
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (True, ""),
        role_config=parse_config(
            fallbacks={"main": "anthropic/claude-opus-5-5#high"},
            fallback_policy=FALLBACK_POLICY,
        ),
        save_choice=lambda s: saved.append(s),
        save_roles=lambda *args: saved_roles.append(args),
    )
    session.grant("write_file")
    permissions = session.permissions
    tools = session.tools
    tracker = session.file_tracker
    checkpoints = session.checkpoints

    first = [event async for event in session.agent.run("ilk görev")]
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in first)
    assert session.provider.name == "anthropic"
    assert session.model == "claude-opus-5-5" and session.effort == "high"
    assert session.model_chosen is False and session.effort_chosen is False
    assert saved == [] and saved_roles == []
    assert session.permissions is permissions and session.tools is tools
    assert session.file_tracker is tracker and session.checkpoints is checkpoints
    assert "write_file" in session.session_grants
    assert session.agent.permissions is permissions and session.agent._tools is tools  # noqa: SLF001
    assert session.agent.llm is fallback_client
    await __import__("asyncio").gather(*session._closing)  # noqa: SLF001
    assert main_client.closed and not fallback_client.closed
    assert built == [("openai", "gpt-5.5", "low"), ("anthropic", "claude-opus-5-5", "high")]
    assert session.roles._provider_usd.get("anthropic", 0) > 0  # noqa: SLF001

    second = [event async for event in session.agent.run("ikinci görev")]
    started = next(e for e in second if isinstance(e, TaskStarted))
    assert (started.provider, started.model, started.effort) == (
        "anthropic",
        "claude-opus-5-5",
        "high",
    )
    reply = next(e for e in second if isinstance(e, ModelReplied))
    assert reply.text == "ikinci cevap"
    assert len(built) == 2  # no rebuild: same fallback client served the next task


async def test_chat_session_marks_a_quota_failed_fallback_broken(
    tmp_path: Path,
) -> None:
    main_client = SessionModel([quota()])
    fallback_client = SessionModel([quota("anthropic")])

    def make_llm(provider: Any, model: str, effort: str | None) -> SessionModel:
        return main_client if provider.name == "openai" else fallback_client

    async def load_models(provider: Any) -> list:
        return target_models(provider)

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files+model_roles"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort=None,
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (True, ""),
        role_config=parse_config(
            fallbacks={"main": "anthropic/claude-opus-5-5#high"},
            fallback_policy=FALLBACK_POLICY,
        ),
    )
    with pytest.raises(UsageLimitError) as raised:
        async for _ in session.agent.run("görev"):
            pass
    assert "openai/gpt-5.5" in str(raised.value)
    assert "anthropic/claude-opus-5-5" in str(raised.value)
    assert FALLBACK in session.roles._broken  # noqa: SLF001
    assert session.model == "claude-opus-5-5"


# --- copy and log round-trip ------------------------------------------------------------------


async def test_a_later_save_does_not_persist_the_automatic_fallback(
    tmp_path: Path, settings_file: Path
) -> None:
    cli.save_settings(Settings(provider="openai", model="gpt-5.5", effort="low"))
    main_client = SessionModel([quota()])
    fallback_client = SessionModel(
        [AssistantMessage(text="cevap", usage=TokenUsage(input_tokens=100, output_tokens=10))]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> SessionModel:
        return main_client if provider.name == "openai" else fallback_client

    async def load_models(provider: Any) -> list:
        return target_models(provider)

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files+model_roles"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort="low",
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (True, ""),
        role_config=parse_config(
            fallbacks={"main": "anthropic/claude-opus-5-5#high"},
            fallback_policy=FALLBACK_POLICY,
        ),
        save_choice=cli.remember,
    )
    session.model_chosen = True  # as if /model had selected the original leader this session
    events = [event async for event in session.agent.run("görev")]
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in events)
    assert session.provider.name == "anthropic" and session.model == "claude-opus-5-5"
    session._save()  # noqa: SLF001 - e.g. a later /theme save
    saved = cli.load_settings()
    assert (saved.provider, saved.model, saved.effort) == ("openai", "gpt-5.5", "low")


async def test_changing_effort_after_handover_still_does_not_save_the_fallback_model(
    tmp_path: Path, settings_file: Path
) -> None:
    cli.save_settings(Settings(provider="openai", model="gpt-5.5", effort="low"))
    main_client = SessionModel([quota()])
    fallback_client = SessionModel(
        [AssistantMessage(text="cevap", usage=TokenUsage(input_tokens=100, output_tokens=10))]
    )

    def make_llm(provider: Any, model: str, effort: str | None) -> SessionModel:
        return main_client if provider.name == "openai" else fallback_client

    async def load_models(provider: Any) -> list:
        return target_models(provider)

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files+model_roles"),
        provider=get_provider("openai"),
        model="gpt-5.5",
        effort="low",
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (True, ""),
        role_config=parse_config(
            fallbacks={"main": "anthropic/claude-opus-5-5#high"},
            fallback_policy=FALLBACK_POLICY,
        ),
        save_choice=cli.remember,
    )
    session.model_chosen = True  # /model had selected the original leader earlier in the chat
    events = [event async for event in session.agent.run("görev")]
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in events)
    assert session.model_chosen is False and session.effort_chosen is False

    # What the manual `/effort` path does after a handover.
    session.effort = "high"
    session.effort_chosen = True
    session.handover_choice = None
    session._save()  # noqa: SLF001
    saved = cli.load_settings()
    assert (saved.provider, saved.model, saved.effort) == ("openai", "gpt-5.5", "low")


async def test_handover_state_does_not_leak_into_the_next_task(tmp_path: Path) -> None:
    main_client = Script([quota()])
    fallback_client = Script([AssistantMessage(text="ilk cevap"), quota("anthropic")])
    hand = FakeHandover(FALLBACK, fallback_client)
    agent = make_agent(tmp_path, main_client, handover=hand)
    first = [event async for event in agent.run("ilk görev")]
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover" for e in first)
    assert agent._handover_origin is None and agent._handover_target is None  # noqa: SLF001

    hand.target, hand.llm = None, None  # no further spare on the next task
    second: list[Event] = []
    with pytest.raises(UsageLimitError) as raised:
        async for event in agent.run("ikinci görev"):
            second.append(event)
    assert "asıl lider" not in str(raised.value)  # not the previous task's origin
    assert any(isinstance(e, HarnessIntervened) and e.action == "handover_skip" for e in second)


async def test_non_quota_failure_on_the_fallback_keeps_the_cutoff_reason(tmp_path: Path) -> None:
    main_client = Script([quota()])
    fallback_client = Script([ReplyCutOff("output_limit", "cevap kesildi")])
    hand = FakeHandover(FALLBACK, fallback_client)
    agent = make_agent(tmp_path, main_client, handover=hand)
    with pytest.raises(ReplyCutOff) as raised:
        async for _ in agent.run("görev"):
            pass
    assert raised.value.reason == "output_limit"
    assert "asıl lider" in str(raised.value) and "yedek" in str(raised.value)


async def test_combined_quota_failure_is_rendered_with_both_leaders(tmp_path: Path) -> None:
    main_client = Script([quota()])
    fallback_client = Script([quota("anthropic")])
    hand = FakeHandover(FALLBACK, fallback_client)
    agent = make_agent(tmp_path, main_client, handover=hand)
    with pytest.raises(UsageLimitError) as raised:
        async for _ in agent.run("görev"):
            pass
    assert "devir:" in str(raised.value)
    for value in (copy.error_text(raised.value), copy.error_text(str(raised.value))):
        assert "devir:" in value
        assert "openai/gpt-5.5" in value and "anthropic/claude-opus-5-5" in value


# --- copy and log round-trip ------------------------------------------------------------------


async def test_handover_copy_and_session_log_round_trip(tmp_path: Path) -> None:
    assert copy.action_label("model_roles", "handover") == copy.ACTIONS["handover"]
    assert copy.action_label("model_roles", "handover_skip") == copy.ACTIONS["handover_skip"]
    line = copy.handover_summary("openai/gpt-5.5", "anthropic/claude-opus-5-5")
    assert "openai/gpt-5.5" in line and "claude-opus-5-5" in line and "sürüyor" in line
    assert "atan" not in copy.handover_skip_summary("x")

    usage = TokenUsage(input_tokens=1000, output_tokens=100)
    main = Script([quota()])
    fallback = Script([AssistantMessage(text="cevap", usage=usage)])
    hand = FakeHandover(FALLBACK, fallback)
    agent = make_agent(tmp_path, main, handover=hand)
    log = SessionLogger(tmp_path / "session.jsonl")
    events: list[Event] = []
    async for event in agent.run("görevi yap"):
        log.write(event)
        events.append(event)

    read = read_session(log.path)
    handover = next(e for e in read if isinstance(e, HarnessIntervened) and e.action == "handover")
    assert handover.layer == "model_roles" and handover.data
    assert handover.data["provider"] == "anthropic"
    assert (
        copy.intervention_text(handover.layer, handover.summary, handover.data) == handover.summary
    )
    replies = [e for e in read if isinstance(e, ModelReplied) and not e.side]
    assert replies and replies[0].provider == "anthropic" and replies[0].model == "claude-opus-5-5"
    history = history_from_events(read)
    users = [m for m in history if isinstance(m, UserMessage)]
    assert len(users) == 1 and users[0].text == "görevi yap"
    assert any(isinstance(m, AssistantMessage) and m.text == "cevap" for m in history)
