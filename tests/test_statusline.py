"""Durum satırı bölümleri ve kullanım limitleri: renk eşiği, sığdırma, limit kaynakları."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from openhood.cli.statusline import (
    context_level,
    context_segment,
    cost_segment,
    fit,
    git_branch,
    level,
    limit_segment,
    segments,
)
from openhood.llm.limits import LimitWindow, codex_limits, fetch_limits, window_label
from openhood.llm.providers import get_provider

pytestmark = pytest.mark.anyio


def test_context_percent_bar_and_colors() -> None:
    assert level(10) == "$success" and level(70) == "$warning" and level(90) == "$error"
    assert context_level(70) == "$success" and context_level(71) == "$warning"
    assert context_level(90) == "$warning" and context_level(91) == "$error"
    half = context_segment(500_000, 1_000_000)
    assert half is not None and "▰▰▰▰▱▱▱▱" in half.markup and "%50" in half.markup
    assert "$success" in half.markup
    tiny = context_segment(3_000, 1_000_000)
    assert tiny is not None and "%<1" in tiny.markup
    unknown = context_segment(76_000, None)
    assert unknown is not None and "76k" in unknown.markup and "▰" not in unknown.markup
    assert context_segment(None, 1000) is None


def test_limits_show_reset_time_only_when_close() -> None:
    reset = datetime(2026, 11, 29, 16, 15, tzinfo=UTC)
    calm = limit_segment([LimitWindow("5 saat", 12, reset), LimitWindow("hafta", 3)])
    hot = limit_segment([LimitWindow("5 saat", 84, reset)], datetime(2026, 11, 29, tzinfo=UTC))
    assert calm is not None and "→" not in calm.markup and "hafta" in calm.markup
    assert hot is not None and "$error" not in hot.markup and "→ 16:15" in hot.markup
    credit = limit_segment([LimitWindow("kredi", detail="$4.20 kaldı")])
    assert credit is not None and "$4.20 kaldı" in credit.markup
    assert limit_segment([]) is None


def test_fit_drops_lowest_priority_first_and_keeps_order() -> None:
    found = segments(
        model="deepseek-v4.1-flash",
        effort="max",
        folder="coding_harness",
        branch="feat/skills",
        context=context_segment(240_000, 1_000_000),
        limits=limit_segment([LimitWindow("5 saat", 12)]),
        cost=cost_segment(0.4213),
    )
    wide, _ = fit(found, 200)
    narrow, width = fit(found, 70)
    assert wide.index("deepseek") < wide.index("bağlam") < wide.index("5 saat")
    assert "$0.42" in wide and "opencode-go" not in wide  # no provider name any more
    assert "5 saat" not in narrow and "bağlam" in narrow and "deepseek" in narrow  # limit first
    assert width <= 70
    assert cost_segment(None) is None  # unknown price: hidden, never a made-up number
    plain, _ = fit(
        segments(model="m", effort=None, folder="p", branch=None, context=None, limits=None), 80
    )
    badge, _ = fit(
        segments(
            model="m", effort=None, folder="p", branch=None, context=None, limits=None, bypass=True
        ),
        80,
    )
    assert (
        "Sormadan çalış" not in plain and "Sormadan çalış" in badge
    )  # only when not the default mode


def test_codex_headers_and_window_names() -> None:
    headers = {
        "x-codex-primary-used-percent": "23.5",
        "x-codex-primary-window-minutes": "300",
        "x-codex-primary-reset-at": "1795964400",
        "x-codex-secondary-used-percent": "4",
        "x-codex-secondary-window-minutes": "10080",
    }
    found = codex_limits(headers)
    assert [(w.label, w.percent) for w in found] == [("5 saat", 23.5), ("hafta", 4.0)]
    assert found[0].resets_at is not None and codex_limits({}) == []
    assert window_label(1440) == "gün" and window_label(45) == "45 dk"


async def test_opencode_go_usage_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/v1/usage")
        assert request.headers["authorization"] == "Bearer anahtar"
        return httpx.Response(
            200,
            json={
                "usage": {
                    "rolling": {
                        "status": "ok",
                        "percent": 12,
                        "resetsAt": "2026-11-29T19:15:51.000Z",
                    },
                    "weekly": {
                        "status": "ok",
                        "percent": 3,
                        "resetsAt": "2026-11-30T00:00:00.000Z",
                    },
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        found = await fetch_limits(
            get_provider("opencode-go"), http, {"OPENCODE_API_KEY": "anahtar"}
        )
        none = await fetch_limits(get_provider("opencode"), http, {"OPENCODE_API_KEY": "anahtar"})
        missing = await fetch_limits(get_provider("opencode-go"), http, {})
    assert [(w.label, w.percent) for w in found] == [("5 saat", 12.0), ("hafta", 3.0)]
    assert none == [] and missing == []


def test_git_branch_reads_head_and_worktree_pointer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/skills\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (tmp_path / "meta").mkdir()
    (tmp_path / "meta" / "HEAD").write_text("ref: refs/heads/deneme\n", encoding="utf-8")
    (worktree / ".git").write_text(f"gitdir: {tmp_path / 'meta'}\n", encoding="utf-8")
    detached = tmp_path / "d"
    (detached / ".git").mkdir(parents=True)
    (detached / ".git" / "HEAD").write_text("0123abcd\n", encoding="utf-8")

    assert git_branch(repo) == "feat/skills" and git_branch(worktree) == "deneme"
    assert git_branch(detached) is None and git_branch(tmp_path / "yok") is None
