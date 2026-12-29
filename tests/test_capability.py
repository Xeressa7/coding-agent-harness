"""Capability facts: OpenRouter catalog cache, scorecard merge, matching and role scores."""

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from openhood.core import capability as cap
from openhood.core import model_scorecard as ms

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)

CATALOG = {
    "data": [
        {
            "id": "openai/gpt-6.3-astra:batch",
            "name": "GPT-6.3 Astra batch",
            "context_length": 1000,
            "architecture": {"input_modalities": ["text", "image"]},
            "benchmarks": {
                "artificial_analysis": {"intelligence_index": 1, "coding_agent_index": 1},
            },
        },
        {
            "id": "openai/gpt-6.3-astra",
            "name": "GPT-6.3 Astra",
            "context_length": 1048576,
            "architecture": {"input_modalities": ["text", "image"]},
            "pricing": {"prompt": "0.00001", "completion": "0.00003"},
            "benchmarks": {
                "artificial_analysis": {"intelligence_index": 61, "coding_agent_index": 55},
                "design_arena": [
                    {"arena": "models", "category": "website", "elo": 1439, "win_rate": 60.8},
                    {"arena": "models", "category": "uicomponent", "elo": 1410, "win_rate": 58.0},
                ],
            },
        },
        {
            "id": "~openai/gpt-6.3-astra",
            "name": "alias",
            "benchmarks": {"artificial_analysis": {"intelligence_index": 2}},
        },
        {
            "id": "deepseek/deepseek-v4.1-flash",
            "benchmarks": {
                "artificial_analysis": {"intelligence_index": 40, "coding_agent_index": 44}
            },
        },
        {
            "id": "anthropic/claude-haiku-5-5",
            "benchmarks": {"artificial_analysis": {"intelligence_index": 33}},
        },
        {
            "id": "z-ai/glm-5.3",
            "benchmarks": {"artificial_analysis": {"intelligence_index": 41}},
        },
        {
            "id": "z-ai/glm-5.3-flash",
            "benchmarks": {"artificial_analysis": {"intelligence_index": 25}},
        },
        {
            "id": "tencent/hy4-flash",
            "benchmarks": {"artificial_analysis": {"intelligence_index": 22}},
        },
    ]
}


def transport_for(payload: object = CATALOG, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, text="no")
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


async def test_refresh_stores_a_compact_owner_only_catalog_and_dedupes_variants(
    tmp_path: Path,
) -> None:
    path = tmp_path / "deep" / "openrouter.json"
    assert await cap.refresh_openrouter(path, transport=transport_for()) is True

    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["version"] == cap.VERSION and stored["fetched"]
    models = stored["models"]
    assert "openai/gpt-6.3-astra" in models
    assert not any(":" in key or key.startswith("~") for key in models)
    astra = models["openai/gpt-6.3-astra"]
    assert astra["benchmarks"]["artificial_analysis"] == {
        "intelligence_index": 61,
        "coding_agent_index": 55,
    }
    assert astra["context"] == 1048576
    assert astra["inputs"] == ["text", "image"]
    assert astra["pricing"]["prompt"] == "0.00001"
    assert len(astra["benchmarks"]["design_arena"]) == 2


async def test_refresh_failure_keeps_the_existing_cache(tmp_path: Path) -> None:
    path = tmp_path / "openrouter.json"
    await cap.refresh_openrouter(path, transport=transport_for())
    before = path.read_text(encoding="utf-8")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    failed = await cap.refresh_openrouter(path, transport=httpx.MockTransport(down))
    assert failed is False and path.read_text(encoding="utf-8") == before
    assert await cap.refresh_openrouter(path, transport=transport_for(status=500)) is False
    assert path.read_text(encoding="utf-8") == before
    assert (
        await cap.refresh_openrouter(path, transport=transport_for({"unexpected": []})) is False
    )
    assert path.read_text(encoding="utf-8") == before


async def test_refresh_refuses_oversized_body_and_keeps_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "openrouter.json"
    await cap.refresh_openrouter(path, transport=transport_for())
    before = path.read_text(encoding="utf-8")
    monkeypatch.setattr(cap, "MAX_RESPONSE_BYTES", 100)
    assert await cap.refresh_openrouter(path, transport=transport_for()) is False
    assert path.read_text(encoding="utf-8") == before


async def test_refresh_timeout_is_bounded_and_keeps_cache(tmp_path: Path) -> None:
    path = tmp_path / "openrouter.json"
    await cap.refresh_openrouter(path, transport=transport_for())
    before = path.read_text(encoding="utf-8")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert cap.TIMEOUT_SECONDS <= 20
    assert await cap.refresh_openrouter(path, transport=httpx.MockTransport(slow)) is False
    assert path.read_text(encoding="utf-8") == before


def test_malformed_cache_entries_load_without_crashing(tmp_path: Path) -> None:
    path = tmp_path / "openrouter.json"
    path.write_text(
        json.dumps(
            {
                "version": cap.VERSION,
                "models": {
                    "bad-model": {"benchmarks": "oops", "inputs": "text", "context": "lots"},
                    "weird-model": {
                        "benchmarks": {
                            "artificial_analysis": "bad",
                            "design_arena": [1, None, {"elo": "bad"}, {"category": "website"}],
                        }
                    },
                    "not-a-model": [1, 2, 3],
                },
            }
        ),
        encoding="utf-8",
    )
    caps = cap.load_capabilities(path, card=None)
    bad = caps.lookup("p", "bad-model")
    assert bad is not None and bad.design_arena is None and bad.aa_intelligence is None
    assert bad.bench_text() == "bench: no verified benchmark score"
    weird = caps.lookup("p", "weird-model")
    assert weird is not None and weird.design_arena is not None
    assert weird.design_arena.best_elo is None and weird.design_arena.categories == 1
    assert weird.role_score("designer") is None  # only design signal: coverage .45 < .5
    assert caps.lookup("p", "not-a-model") is None


def _score(
    model: str,
    value: float,
    *,
    benchmark: str = "Terminal-Bench 4.1",
    source: str = "terminal-bench",
    domain: str = "coding",
    as_of: str = "2026-12-11",
    agent: str = "Codex",
) -> ms.Score:
    return ms.Score(
        model, benchmark, value, "percent", "https://x/", as_of, "entry", model,
        source, domain, agent,
    )  # fmt: skip


def _card(*rows: ms.Score) -> ms.Scorecard:
    return ms.Scorecard(NOW, tuple(r.model for r in rows), rows, ())


async def test_load_merges_openrouter_and_scorecard_and_matches_name_variants(
    tmp_path: Path,
) -> None:
    path = tmp_path / "openrouter.json"
    await cap.refresh_openrouter(path, transport=transport_for())
    card = _card(
        _score("gpt-6.3-astra", 68.18),
        _score("deepseek-v4.1-flash", 56.97, as_of="2026-12-14", agent="Claude Code"),
        _score("claude-haiku-5-5", 30.0, as_of="2026-10-20", agent="mini-swe-agent"),
        _score("hy4-flash", 11.82, as_of="2026-11-16", agent="mini-swe-agent"),
    )
    caps = cap.load_capabilities(path, card)

    astra = caps.lookup("chatgpt", "gpt-6.3-astra")
    assert astra is not None
    assert (astra.aa_intelligence, astra.aa_coding_agent) == (61, 55)
    assert astra.terminal_bench == 68.18 and astra.terminal_bench_agent == "Codex"
    assert astra.terminal_bench_as_of == "2026-12-11"
    assert astra.design_arena is not None and astra.design_arena.best_elo == 1439
    assert astra.design_arena.categories == 2
    assert "Design Arena Elo 1439 (2 categories)" in astra.bench_text()
    assert astra.inputs == ("text", "image") and astra.context == 1048576
    assert set(astra.sources) == {"openrouter", "scorecard"}

    dated = caps.lookup("opencode-go", "deepseek-v4.1-flash-1214")
    assert dated is not None and dated.aa_intelligence == 40
    assert dated.terminal_bench == 56.97 and dated.terminal_bench_agent == "Claude Code"

    haiku = caps.lookup("anthropic", "claude-haiku-5.5")
    assert haiku is not None and haiku.aa_intelligence == 33 and haiku.terminal_bench == 30.0

    hy4 = caps.lookup("opencode-go", "hy4-flash")
    assert hy4 is not None and hy4.aa_intelligence == 22 and hy4.terminal_bench == 11.82

    # never merge a flash/non-flash or opus/sonnet variant
    glm = caps.lookup("opencode-go", "glm-5.3")
    flash = caps.lookup("opencode-go", "glm-5.3-flash")
    assert glm is not None and flash is not None
    assert glm.aa_intelligence == 41 and flash.aa_intelligence == 25
    assert caps.lookup("anthropic", "claude-opus-5-5") is None


async def test_a_vendor_display_name_alias_still_matches(tmp_path: Path) -> None:
    path = tmp_path / "openrouter.json"
    payload = {
        "data": [
            {
                "id": "tencent/hy4",
                "name": "Tencent Hy4 Flash",
                "benchmarks": {"artificial_analysis": {"intelligence_index": 22}},
            }
        ]
    }
    await cap.refresh_openrouter(path, transport=transport_for(payload))
    card = _card(_score("hy4-flash", 11.82, as_of="2026-11-16", agent="mini-swe-agent"))
    caps = cap.load_capabilities(path, card)
    found = caps.lookup("opencode-go", "hy4-flash")
    assert found is not None and found.aa_intelligence == 22 and found.terminal_bench == 11.82


async def test_scorecard_rows_only_model_is_also_available(tmp_path: Path) -> None:
    path = tmp_path / "openrouter.json"
    card = _card(_score("solo-model", 50.0))
    caps = cap.load_capabilities(path, card)
    facts = caps.lookup("some-provider", "solo-model")
    assert facts is not None and facts.terminal_bench == 50.0
    assert facts.aa_intelligence is None and facts.sources == ("scorecard",)


async def test_the_newest_terminal_bench_row_keeps_its_own_harness_label(tmp_path: Path) -> None:
    card = _card(
        _score("m", 40.0, as_of="2026-08-01", agent="Claude Code"),
        _score("m", 50.0, as_of="2026-12-01", agent="Codex"),
    )
    caps = cap.load_capabilities(tmp_path / "none.json", card)
    facts = caps.lookup("p", "m")
    assert facts is not None
    assert facts.terminal_bench == 50.0
    assert facts.terminal_bench_agent == "Codex"
    assert "Terminal-Bench 4.1 50.0% (Codex, 2026-12-01)" in facts.bench_text()


def test_role_and_core_scores_use_only_role_relevant_weighted_evidence() -> None:
    facts = cap.CapabilityFacts(
        model="m",
        aa_intelligence=60.0,
        aa_coding_agent=50.0,
        terminal_bench=40.0,
        context=4_000_000,
    )
    assert facts.role_score("main") == pytest.approx(52.5)
    assert facts.role_score("worker") == pytest.approx(47.5)
    assert facts.role_score("reviewer") == pytest.approx(48.5)
    assert facts.role_score("researcher") == pytest.approx(56.0)
    designer_raw = (0.30 * 60 + 0.25 * 50) / 0.55
    assert facts.role_score("designer") == pytest.approx(designer_raw * (0.60 + 0.40 * 0.55))
    assert facts.role_coverage("designer") == pytest.approx(0.55)
    assert facts.role_coverage("main") == pytest.approx(1.0)
    assert facts.core_score() == pytest.approx(0.55 * 50 + 0.45 * 40)
    assert facts.core_coverage() == pytest.approx(1.0)

    sparse = cap.CapabilityFacts(aa_intelligence=70.0, context=4_000_000)
    assert sparse.role_score("main") is None  # coverage .45 < .5
    assert sparse.role_score("worker") is None
    assert sparse.role_score("reviewer") is None
    assert sparse.role_score("researcher") == pytest.approx(70.0 * (0.60 + 0.40 * 0.60))
    assert sparse.role_coverage("researcher") == pytest.approx(0.60)
    assert sparse.role_score("designer") is None  # coverage .30 < .50
    assert sparse.core_score() is None and sparse.core_coverage() == 0.0

    coding = cap.CapabilityFacts(aa_coding_agent=80.0)
    assert coding.core_score() == pytest.approx(80.0 * (0.60 + 0.40 * 0.55))
    assert coding.core_coverage() == pytest.approx(0.55)
    assert cap.CapabilityFacts(terminal_bench=90.0).core_score() is None


def test_sparse_high_signal_is_shrunk_below_complete_moderate_evidence() -> None:
    sparse = cap.CapabilityFacts(aa_coding_agent=70.0)
    complete = cap.CapabilityFacts(aa_coding_agent=65.0, terminal_bench=55.0)
    assert sparse.core_score() == pytest.approx(70.0 * (0.60 + 0.40 * 0.55))
    assert complete.core_score() == pytest.approx(0.55 * 65 + 0.45 * 55)
    assert complete.core_score() > sparse.core_score()


def test_design_arena_scores_designer_and_clamps_elo() -> None:
    facts = cap.CapabilityFacts(
        aa_intelligence=60.0,
        aa_coding_agent=50.0,
        design_arena=cap.DesignArenaSummary(best_elo=1439.0, categories=2),
    )
    elo_score = (1439.0 - 1000.0) / 7.0
    assert facts.role_score("designer") == pytest.approx(
        0.45 * elo_score + 0.30 * 60 + 0.25 * 50
    )
    assert facts.role_coverage("designer") == pytest.approx(1.0)

    low = cap.CapabilityFacts(
        aa_intelligence=60.0,
        aa_coding_agent=50.0,
        design_arena=cap.DesignArenaSummary(best_elo=500.0, categories=1),
    )
    high = cap.CapabilityFacts(
        aa_intelligence=60.0,
        aa_coding_agent=50.0,
        design_arena=cap.DesignArenaSummary(best_elo=2000.0, categories=1),
    )
    assert low.role_score("designer") == pytest.approx(0.30 * 60 + 0.25 * 50)
    assert high.role_score("designer") == pytest.approx(0.45 * 100 + 0.30 * 60 + 0.25 * 50)

    no_elo = cap.CapabilityFacts(
        aa_intelligence=60.0,
        aa_coding_agent=50.0,
        design_arena=cap.DesignArenaSummary(best_elo=None, categories=2),
    )
    assert no_elo.role_coverage("designer") == pytest.approx(0.55)
    assert no_elo.role_score("designer") == pytest.approx(
        ((0.30 * 60 + 0.25 * 50) / 0.55) * (0.60 + 0.40 * 0.55)
    )


def test_bench_text_is_compact_neutral_and_explicit_about_no_evidence() -> None:
    facts = cap.CapabilityFacts(
        model="m",
        aa_intelligence=61.0,
        aa_coding_agent=55.0,
        terminal_bench=68.18,
        terminal_bench_agent="Codex",
        terminal_bench_as_of="2026-12-11",
        terminal_bench_benchmark="Terminal-Bench 4.1",
    )
    assert facts.bench_text() == (
        "bench: AA Intelligence 61 (best config); AA Coding Agent 55 (best config); "
        "Terminal-Bench 4.1 68.2% (Codex, 2026-12-11)"
    )
    assert facts.line() == facts.bench_text()
    empty = cap.CapabilityFacts(model="m", context=1_000_000)
    assert empty.bench_text() == "bench: no verified benchmark score"
