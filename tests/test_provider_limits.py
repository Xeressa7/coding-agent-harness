"""Used-up allowance and balance: classified errors, no retry, the stored refusal, the advisor
and the pickers that act on it."""

import json
import stat
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.statusline import limit_hit_segment
from openhood.core.advisor import AdvisorInputs, advise
from openhood.core.anatomy import get_preset
from openhood.core.provider_limits import LimitStore, ProviderLimit
from openhood.llm.base import (
    Effort,
    LLMError,
    ModelInfo,
    UsageLimitError,
    limit_from_text,
    parse_limit_text,
)
from openhood.llm.providers import Provider, get_provider
from openhood.llm.retry import RetryingLLM, RetryPolicy, with_retry
from openhood.messages import AssistantMessage, Message, ToolSpec

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
CHATGPT_RAW = (
    "Akış hatası: subscription_sharing_usage_limit_exceeded: {'message': 'The ChatGPT user "
    "has reached their Subscription Sharing usage limit. Ask the user to try again after their "
    "usage limit resets or use an API key instead.', 'type': 'invalid_request_error', "
    "'param': None, 'code': 'subscription_sharing_usage_limit_exceeded'}"
)
ZEN_RAW = (
    "HTTP 402: This model is from OpenCode API, which is billed from your balance, not your "
    "Go subscription. Your balance is empty."
)


def test_each_quota_code_becomes_a_structured_limit() -> None:
    for code in (
        "subscription_sharing_usage_limit_exceeded",
        "usage_limit_reached",
        "usage_limit_exceeded",
        "insufficient_quota",
        "quota_exceeded",
    ):
        found = limit_from_text(f"Model hata verdi: {code}: {{'code': '{code}'}}", now=NOW)
        assert found is not None
        assert (found.kind, found.code) == ("quota", code)


def test_a_balance_refusal_is_a_balance_limit() -> None:
    by_status = limit_from_text("HTTP 402: nope", 402)
    by_words = limit_from_text(ZEN_RAW)
    assert by_status is not None and by_words is not None
    assert by_status.kind == by_words.kind == "balance"


def test_reset_time_and_plan_come_from_the_body() -> None:
    body = "usage_limit_reached {'plan_type': 'plus', 'resets_in_seconds': 3600}"
    found = limit_from_text(body, now=NOW)
    assert found is not None
    assert found.resets_at == NOW + timedelta(hours=1)
    assert found.plan == "plus"
    stamped = int((NOW + timedelta(minutes=5)).timestamp())
    at = limit_from_text(f"usage_limit_reached {{'resets_at': {stamped}}}", now=NOW)
    assert at is not None and at.resets_at == NOW + timedelta(minutes=5)


def test_plain_rate_limit_and_overflow_are_not_a_used_up_plan() -> None:
    assert limit_from_text("HTTP 429: Too many requests, slow down", 429) is None
    assert limit_from_text("rate_limit_exceeded: try again in 2s") is None
    assert limit_from_text("context_length_exceeded") is None


def test_the_error_text_survives_a_round_trip_through_a_string() -> None:
    error = UsageLimitError("quota", "usage_limit_reached", "x", provider="chatgpt", plan="plus")
    again = parse_limit_text(str(error))
    assert again is not None
    assert (again.provider, again.plan, again.code) == ("chatgpt", "plus", "usage_limit_reached")


@pytest.mark.parametrize(
    "code",
    [
        "subscription_sharing_usage_limit_exceeded",
        "usage_limit_reached",
        "usage_limit_exceeded",
        "insufficient_quota",
        "quota_exceeded",
    ],
)
def test_quota_text_is_plain_turkish_for_every_code(code: str) -> None:
    error = UsageLimitError(
        "quota", code, f"raw {code} {{'a': 1}}", provider="chatgpt", plan="plus"
    )
    text = copy.error_text(error)
    assert text.startswith("ChatGPT Plus kullanım sınırı doldu")
    assert "/model" in text
    assert "Akış hatası" not in text and "{" not in text and code not in text


def test_the_raw_chatgpt_failure_shows_without_the_stream_prefix_or_dict() -> None:
    for source in (CHATGPT_RAW, LLMError(CHATGPT_RAW)):
        text = copy.error_text(source)
        assert "Akış hatası" not in text and "{" not in text
        assert "doldu" in text


def test_reset_clock_is_in_the_text_when_known() -> None:
    resets = datetime.now(UTC) + timedelta(hours=2)
    error = UsageLimitError(
        "quota", "usage_limit_reached", "x", provider="chatgpt", resets_at=resets
    )
    assert f"{resets.astimezone():%H:%M}" in copy.error_text(error)


def test_zen_balance_text_names_go_and_the_balance() -> None:
    error = UsageLimitError("balance", "insufficient_balance", ZEN_RAW, provider="opencode")
    text = copy.error_text(error)
    assert text.startswith("OpenCode Zen bakiyesi boş")
    assert "bakiyeden faturalanır" in text and "opencode-go" in text
    assert "HTTP 402" not in text
    assert "bakiyesi boş" in copy.error_text(ZEN_RAW)


class Failing:
    def __init__(self, error: BaseException | None) -> None:
        self.error, self.calls = error, 0

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return AssistantMessage(text="tamam")


class Recorder:
    def __init__(self) -> None:
        self.hits: list[tuple[str, UsageLimitError]] = []
        self.ok: list[str] = []

    def limit_hit(self, provider: str, error: UsageLimitError) -> None:
        self.hits.append((provider, error))

    def reply_ok(self, provider: str) -> None:
        self.ok.append(provider)


async def test_a_used_up_plan_is_not_retried_and_is_reported() -> None:
    inner = Failing(LLMError(CHATGPT_RAW, status=400))
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    seen = Recorder()
    llm = RetryingLLM(inner, RetryPolicy(jitter=0), sleep, provider="chatgpt", observer=seen)
    with pytest.raises(UsageLimitError) as raised:
        await llm.complete([])
    assert inner.calls == 1 and slept == []
    assert raised.value.provider == "chatgpt"
    assert [p for p, _ in seen.hits] == ["chatgpt"]


async def test_a_429_with_a_quota_code_is_not_retried_either() -> None:
    inner = Failing(LLMError("HTTP 429: usage_limit_reached", status=429, retry_after=2))
    llm = with_retry(inner, provider="chatgpt")
    with pytest.raises(UsageLimitError):
        await llm.complete([])
    assert inner.calls == 1


async def test_an_answer_tells_the_observer_the_provider_is_open() -> None:
    seen = Recorder()
    await with_retry(Failing(None), provider="chatgpt", observer=seen).complete([])
    assert seen.ok == ["chatgpt"]


def test_store_writes_privately_and_a_reply_deletes_the_record(tmp_path: Path) -> None:
    path = tmp_path / "provider_limits.json"
    store = LimitStore(path, clock=lambda: NOW)
    error = UsageLimitError("quota", "usage_limit_reached", "x", plan="plus")
    store.limit_hit("chatgpt", error)
    if sys.platform != "win32":  # Windows keeps the profile folder's ACL instead of modes
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = LimitStore(path, clock=lambda: NOW)
    held = again.get("chatgpt")
    assert held is not None and held.plan == "plus" and held.hit_at == NOW
    again.reply_ok("chatgpt")
    assert LimitStore(path, clock=lambda: NOW).get("chatgpt") is None
    assert json.loads(path.read_text())["limits"] == {}


def test_without_a_reset_time_the_default_wait_applies_then_it_lapses(tmp_path: Path) -> None:
    store = LimitStore(tmp_path / "l.json", clock=lambda: NOW)
    store.limit_hit("chatgpt", UsageLimitError("quota", "usage_limit_reached", "x"))
    assert store.get("chatgpt", NOW + timedelta(minutes=59)) is not None
    assert store.get("chatgpt", NOW + timedelta(minutes=61)) is None
    store.limit_hit(
        "opencode-go",
        UsageLimitError("quota", "usage_limit_reached", "x", resets_at=NOW + timedelta(hours=5)),
    )
    assert store.get("opencode-go", NOW + timedelta(hours=4)) is not None
    assert store.get("opencode-go", NOW + timedelta(hours=6)) is None


def test_a_broken_store_file_reads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "l.json"
    path.write_text("{ not json")
    assert LimitStore(path).active() == {}


def refused(provider: str = "chatgpt", kind: str = "quota") -> ProviderLimit:
    return ProviderLimit(provider, kind, "usage_limit_reached", NOW)  # type: ignore[arg-type]


def test_the_advisor_does_not_recommend_a_provider_that_refused() -> None:
    open_ = advise(AdvisorInputs(("chatgpt",), now=NOW))
    assert open_.leader is not None and open_.leader.target.provider == "chatgpt"
    held = advise(AdvisorInputs(("chatgpt",), now=NOW, limited={"chatgpt": refused()}))
    assert held.leader is None
    assert all(r.target.provider != "chatgpt" for r in held.roles.values())
    assert all(h.target.provider != "chatgpt" for h in held.hard)
    assert [i.provider for i in held.limited] == ["chatgpt"]


def test_the_panel_lists_the_refusal_under_not_recommended_with_both_times() -> None:
    held = advise(AdvisorInputs(("chatgpt",), now=NOW, limited={"chatgpt": refused()}))
    panel = copy.advise_panel(held, NOW, True)
    section = panel.split(f"**{copy.ADVISE_HEAD_EXCLUDED}**")[1]
    assert "`chatgpt` · kullanım sınırı doldu" in section
    assert "tahmini açılış" in section
    assert copy.advise_limited_note(refused()) in panel


def test_the_footer_says_when_the_main_provider_is_shut() -> None:
    segment = limit_hit_segment(refused())
    assert "sınır doldu" in segment.content.plain
    assert copy.statusline_limit(refused("opencode", "balance")) == "bakiye boş"


MODELS = [
    ModelInfo(
        slug="glm-5.3",
        display_name="glm-5.3",
        description="",
        default_effort="medium",
        efforts=[Effort(name="medium", description="orta")],
    )
]


def session_on(
    tmp_path: Path, provider: str, limits: LimitStore | None, monkeypatch: pytest.MonkeyPatch
) -> ChatSession:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OPENCODE_API_KEY", "key")

    async def load_models(_: Provider) -> list[ModelInfo]:
        return MODELS

    class Quiet:
        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            return AssistantMessage(text="")

    return ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider(provider),
        model="glm-5.3",
        effort=None,
        make_llm=lambda p, m, e: Quiet(),
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
        limit_store=limits,
    )


async def test_zen_models_say_they_bill_the_balance_and_point_to_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_on(tmp_path, "opencode", None, monkeypatch)
    picker = (await session.run("/model")).picker
    assert picker is not None
    zen = next(c for c in picker.choices if c.value == "opencode/glm-5.3")
    assert copy.MODEL_BILLED_BALANCE in zen.detail
    assert "Go aboneliğinde de var: opencode-go/glm-5.3" in zen.detail


async def test_zen_is_marked_empty_after_a_402(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LimitStore(tmp_path / "l.json")
    store.limit_hit("opencode", UsageLimitError("balance", "insufficient_balance", ZEN_RAW))
    session = session_on(tmp_path, "opencode", store, monkeypatch)
    picker = (await session.run("/model")).picker
    assert picker is not None
    zen = next(c for c in picker.choices if c.value == "opencode/glm-5.3")
    assert copy.MODEL_BALANCE_EMPTY in zen.detail
    assert copy.MODEL_BILLED_BALANCE not in zen.detail


async def test_choosing_a_model_of_a_shut_provider_warns_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LimitStore(tmp_path / "l.json")
    store.limit_hit("opencode-go", UsageLimitError("quota", "usage_limit_reached", "x"))
    session = session_on(tmp_path, "opencode", store, monkeypatch)
    reply = await session.run("/model opencode-go/glm-5.3")
    lines = reply.text.splitlines()
    assert len(lines) == 2
    assert "opencode-go/glm-5.3" in lines[1] and "kullanım sınırı doldu" in lines[1]


async def test_choosing_a_model_that_would_not_pass_the_gate_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_on(tmp_path, "opencode", None, monkeypatch)
    verdict_calls: list[str] = []

    from openhood.core import capacity

    def fake_verdict(target: object, *, leader: bool = False) -> capacity.Verdict:
        verdict_calls.append("x")
        return capacity.Verdict(
            "opencode-go", "glm-5.3", None, (capacity.Reason("window", "5 saat", 80.0, 60.0),)
        )

    monkeypatch.setattr(session.roles, "verdict", fake_verdict)
    reply = await session.run("/model opencode-go/glm-5.3")
    assert verdict_calls
    assert "kapıdan geçmezdi" in reply.text and "5 saatlik pencerenin" in reply.text
