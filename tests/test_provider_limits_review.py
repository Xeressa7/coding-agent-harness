"""Review fixes of the limit records: shared file, odd hints, rate-limit lookalikes."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from openhood.core.provider_limits import LimitStore
from openhood.llm.base import UsageLimitError, limit_from_text

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)


def test_two_stores_do_not_erase_each_others_records(tmp_path: Path) -> None:
    path = tmp_path / "l.json"
    first, second = LimitStore(path, clock=lambda: NOW), LimitStore(path, clock=lambda: NOW)
    second.limit_hit("opencode", UsageLimitError("balance", "insufficient_balance", "x"))
    first.reply_ok("chatgpt")  # a reply for a provider it never stored must not wipe B's record
    first.limit_hit("chatgpt", UsageLimitError("quota", "usage_limit_reached", "x"))
    assert set(LimitStore(path, clock=lambda: NOW).active()) == {"opencode", "chatgpt"}
    assert second.get("chatgpt") is not None  # picked up from the file
    first.reply_ok("opencode")
    assert set(LimitStore(path, clock=lambda: NOW).active()) == {"chatgpt"}
    assert not list(tmp_path.glob("*.tmp"))


def test_a_gemini_resource_exhausted_rate_limit_is_not_a_used_up_plan() -> None:
    text = "HTTP 429: You exceeded your current quota. status: RESOURCE_EXHAUSTED"
    assert limit_from_text(text, 429) is None


def test_odd_reset_hints_never_raise() -> None:
    text = "usage_limit_reached {'resets_in_seconds': 99999999999999999999}"
    huge = limit_from_text(text, now=NOW)
    assert huge is not None and huge.resets_at is None
    millis = int((NOW + timedelta(hours=1)).timestamp() * 1000)
    ms = limit_from_text(f"usage_limit_reached {{'resets_at': {millis}}}", now=NOW)
    assert ms is not None and ms.resets_at == NOW + timedelta(hours=1)


def test_anthropic_api_usage_limit_is_a_quota_with_its_regain_date() -> None:
    text = (
        "HTTP 400: You have reached your specified API usage limits. "
        "You will regain access on 2027-01-01 at 00:00 UTC."
    )
    found = limit_from_text(text, 400)
    assert found is not None and found.kind == "quota"
    assert found.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
