"""Effort policy: supported ladders, per-provider cost bands, and role hints. Pure data."""

from types import SimpleNamespace

import pytest

from openhood.core import effort_policy as policy
from openhood.core.advisor import Candidate


def row(
    provider: str,
    model: str,
    *,
    task_usd: float | None = None,
    month_pct: float | None = None,
    unlimited: bool = False,
) -> Candidate:
    return Candidate(
        provider=provider,
        model=model,
        name=model,
        family="",
        release_date="",
        description="",
        context=None,
        efforts=(),
        task_usd=task_usd,
        month_pct=month_pct,
        unlimited=unlimited,
        training=False,
        zdr=None,
        limited_regions=False,
        featured=False,
    )


def test_supported_efforts_follow_provider_fixed_levels_and_model_lists() -> None:
    assert policy.supported_efforts("openai", ("low", "max"), None) == ("low",)
    assert policy.supported_efforts("openai", (), ["high", "low", "low"]) == ("low", "high")
    assert policy.supported_efforts("openai", (), None) == (
        "minimal", "low", "medium", "high",
    )  # fmt: skip
    assert policy.supported_efforts(
        "opencode-go", ("none", "low", "high", "max", "high"), ["medium"]
    ) == ("low", "medium", "high", "max")
    assert policy.supported_efforts("opencode-go", ("none",), None) == ()
    assert policy.supported_efforts("opencode-go", (), None) == ()
    assert policy.supported_efforts("openai", ("none",), None) == ()
    assert policy.supported_efforts("openai", (), [SimpleNamespace(name="none")]) == ()
    assert policy.supported_efforts("openai", ("HIGH", "Low"), None) == ("low", "high")
    assert policy.supported_efforts("deepseek", ("MAX", "low", "HIGH"), None) == (
        "low", "high", "max",
    )  # fmt: skip
    assert policy.supported_efforts("unknown-provider", ("medium", "low"), None) == (
        "low", "medium",
    )  # fmt: skip
    efforts = [SimpleNamespace(name="high"), SimpleNamespace(name="none")]
    assert policy.supported_efforts("opencode-go", (), efforts) == ("high",)


def test_cost_bands_use_plan_share_median_and_label_every_row() -> None:
    rows = [
        row("opencode-go", "m-cheap", month_pct=1.0),
        row("opencode-go", "m-mid-a", month_pct=10.0),
        row("opencode-go", "m-mid-b", month_pct=10.0),
        row("opencode-go", "m-expensive", month_pct=40.0),
        row("opencode-go", "m-free", month_pct=0.0, unlimited=True),
        row("opencode-go", "m-unknown", month_pct=None),
    ]
    bands = policy.cost_band("opencode-go", rows)
    assert bands["m-cheap"].band == "cheap"
    assert bands["m-cheap"].text == "cost: cheap (1% of plan per task)"
    assert bands["m-mid-a"].band == "mid" and bands["m-mid-b"].band == "mid"
    assert bands["m-mid-a"].text == "cost: mid (10% of plan per task)"
    assert bands["m-expensive"].band == "expensive"
    assert bands["m-expensive"].text == "cost: expensive (40% of plan per task)"
    assert bands["m-free"].band == "free"
    assert bands["m-free"].text == "cost: free (no quota limit)"
    assert bands["m-unknown"].band == "unknown"
    assert bands["m-unknown"].text == "cost: unknown (quota share unknown)"
    assert policy.cost_bands("opencode-go", rows) == bands


def test_cost_bands_for_metered_rows_single_row_and_free_or_local() -> None:
    rows = [
        row("openai", "m-cheap", task_usd=0.10),
        row("openai", "m-mid", task_usd=1.0),
        row("openai", "m-expensive", task_usd=4.0),
        row("openai", "m-zero", task_usd=0.0),
        row("openai", "m-unknown", task_usd=None),
    ]
    bands = policy.cost_band("openai", rows)
    assert bands["m-cheap"].band == "cheap"
    assert bands["m-cheap"].text == "cost: cheap ($0.10 per task)"
    assert bands["m-mid"].band == "mid"
    assert bands["m-expensive"].band == "expensive"
    assert bands["m-expensive"].text == "cost: expensive ($4.00 per task)"
    assert bands["m-zero"].band == "free"
    assert bands["m-zero"].text == "cost: free ($0 per task)"
    assert bands["m-unknown"].band == "unknown"
    assert bands["m-unknown"].text == "cost: unknown (price unknown)"

    tiny = policy.cost_band(
        "openai",
        [
            row("openai", "m-tiny", task_usd=0.00001),
            row("openai", "m-small", task_usd=0.0002),
            row("openai", "m-mid", task_usd=1.0),
            row("openai", "m-big", task_usd=4.0),
        ],
    )
    assert tiny["m-tiny"].text == "cost: cheap (<$0.0001 per task)"
    assert tiny["m-small"].text == "cost: cheap ($0.0002 per task)"

    single = policy.cost_band("openai", [row("openai", "only", task_usd=1.5)])
    assert single["only"].band == "mid"
    local = policy.cost_band("ollama", [row("ollama", "local-model")])
    assert local["local-model"].band == "free"
    assert local["local-model"].text == "cost: free (local model)"


def test_cost_band_does_not_depend_on_model_names() -> None:
    first = [row("openai", n, task_usd=cost) for n, cost in (("a", 0.1), ("b", 1.0), ("c", 4.0))]
    second = [row("openai", n, task_usd=cost) for n, cost in (("x", 4.0), ("y", 0.1), ("z", 1.0))]
    bands_first = {b.band for b in policy.cost_band("openai", first).values()}
    bands_second = {b.band for b in policy.cost_band("openai", second).values()}
    assert bands_first == bands_second == {"cheap", "mid", "expensive"}


LADDER = ("low", "medium", "high")


@pytest.mark.parametrize(
    ("role", "band", "expected"),
    [
        ("main", "cheap", "high"),
        ("worker", "cheap", "high"),
        ("researcher", "cheap", "high"),
        ("designer", "free", "high"),
        ("reviewer", "free", "high"),
        ("main", "mid", "high"),
        ("reviewer", "mid", "high"),
        ("worker", "mid", "medium"),
        ("designer", "mid", "medium"),
        ("researcher", "mid", "low"),
        ("main", "expensive", "medium"),
        ("reviewer", "expensive", "medium"),
        ("worker", "expensive", "medium"),
        ("researcher", "expensive", "medium"),
        ("designer", "expensive", "medium"),
        ("main", "unknown", "medium"),
        ("worker", "unknown", "medium"),
        ("researcher", "unknown", "medium"),
    ],
)
def test_hints_follow_the_cost_aware_role_matrix(role: str, band: str, expected: str) -> None:
    level = policy.hint(role, LADDER, band)
    assert level == expected and level in LADDER


def test_hints_handle_other_ladders_and_never_return_none() -> None:
    assert policy.hint("worker", ("low", "high", "max"), "cheap") == "high"
    assert policy.hint("worker", ("low", "max"), "cheap") == "max"
    assert policy.hint("researcher", ("low", "high", "max"), "mid") == "low"
    assert policy.hint("worker", ("medium",), "expensive") == "medium"
    assert policy.hint("worker", ("low", "high"), "mid") == "low"
    assert policy.hint("main", ("low", "high"), "mid") == "high"
    assert policy.hint("worker", ("low", "medium", "high", "xhigh", "max"), "cheap") == "high"
    assert policy.hint("researcher", ("minimal", "low", "medium", "high"), "mid") == "low"
    assert policy.hint("worker", ("none", "low"), "cheap") == "low"
    assert policy.hint("worker", (), "cheap") is None
    assert policy.hint("worker", ("none",), "cheap") is None
    for band in ("free", "cheap", "mid", "expensive", "unknown", ""):
        for role in ("main", "worker", "researcher", "designer", "reviewer"):
            assert policy.hint(role, ("low", "medium", "high"), band) != "none"
    assert policy.hints(LADDER, "mid") == {
        "main": "high",
        "worker": "medium",
        "researcher": "low",
        "designer": "medium",
        "reviewer": "high",
    }
