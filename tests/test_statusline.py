"""Durum satırı bölümleri ve kullanım limitleri: renk eşiği, sığdırma, limit kaynakları."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from openhood.cli.statusline import (
    badge_segment,
    context_level,
    context_segment,
    cost_segment,
    footer_line,
    git_branch,
    level,
    limit_segment,
    top_line,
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
    assert "$success" not in half.markup  # quiet until the context fills up
    hot = context_segment(950_000, 1_000_000)
    assert hot is not None and "$error" in hot.markup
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


def test_top_line_puts_project_left_and_model_right_and_drops_the_branch_first() -> None:
    wide = top_line(
        folder="coding_harness", branch="feat/rotalar", model="sol", effort="high", width=80
    )
    assert wide.index("coding_harness") < wide.index("feat/rotalar") < wide.index("sol")
    assert "sol · high" in wide and len(wide.replace("[$text-muted]", "").replace("[/]", "")) <= 80
    narrow = top_line(
        folder="coding_harness", branch="feat/rotalar", model="sol", effort="high", width=34
    )
    assert "feat/rotalar" not in narrow and "sol · high" in narrow
    tight = top_line(folder="coding_harness", branch=None, model="sol", effort="high", width=24)
    assert "high" not in tight and "sol" in tight
    assert "sol" not in top_line(folder="p", branch=None, model="sol", effort=None, width=4)


def test_footer_drops_limit_then_cost_then_the_hint_and_keeps_the_context() -> None:
    context = context_segment(240_000, 1_000_000)
    assert context is not None
    left = [
        context,
        cost_segment(0.4213),
        limit_segment([LimitWindow("5 saat", 12)]),
    ]
    found = [s for s in left if s is not None]
    wide, hint = footer_line(found, 21, 120)
    assert hint and wide.index("bağlam") < wide.index("$0.42") < wide.index("5 saat")
    mid, hint = footer_line(found, 21, 50)
    assert "5 saat" not in mid and "bağlam" in mid  # the limit goes first
    narrow, hint = footer_line(found, 21, 30)
    assert "$0.42" not in narrow and "bağlam" in narrow and not hint  # then cost, then the hint
    assert cost_segment(None) is None  # unknown price: hidden, never a made-up number
    plain, _ = footer_line([context], 21, 80)
    badge, _ = footer_line([badge_segment(), context], 21, 80)
    assert "Sormadan çalış" not in plain and "Sormadan çalış" in badge  # only when not default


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
