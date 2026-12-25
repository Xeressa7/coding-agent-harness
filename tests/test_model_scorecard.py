"""Model scorecard: rows come from a model but only the ones the page text shows survive."""

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from openhood.core import model_scorecard as ms
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage, UserMessage

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
TB_URL = "https://bench.example/leaderboard"
AA_URL = "https://index.example/models"

TB_PAGE = (
    '<html><script>self.push("{\\"rank\\":1,\\"metadata\\":{\\"date\\":\\"2026-08-14\\",'
    '\\"agent_display\\":{\\"label\\":\\"Claude Code\\"},\\"model_display\\":{\\"label\\":'
    '\\"GLM-5.3\\"}},\\"metrics\\":{\\"n_trials\\":330,\\"accuracy\\":41.21}}")</script>'
    '<script>self.push("{\\"rank\\":2,\\"metadata\\":{\\"date\\":\\"2026-09-01\\",'
    '\\"model_display\\":{\\"label\\":\\"GLM-5.3-Flash\\"}},\\"metrics\\":{\\"accuracy\\":36.97}}'
    '{\\"rank\\":3,\\"metadata\\":{\\"model_display\\":{\\"label\\":\\"Opus 5.5\\"}},'
    '\\"metrics\\":{\\"accuracy\\":65.76}}")</script></html>'
)
AA_PAGE = (
    "<html><body><table>"
    "<tr><td>GPT-6.3 Astra Max</td><td>64</td><td>$6.13</td></tr>"
    "<tr><td>GPT-6.3 Astra (Persistent)</td><td>63</td><td>$7.00</td></tr>"
    "<tr><td>GPT-6.3 Astra Healthcare</td><td>31</td><td>$1.00</td></tr>"
    "<tr><td>GPT-6 Luna Max</td><td>--</td><td>--</td></tr>"
    "<tr><td>GPT-6.2 Sol Max</td><td>57</td><td>$1.01</td></tr>"
    "<tr><td>Quasar 1.2 Max, Based on GLM-5.3</td><td>23</td></tr>"
    "</table></body></html>"
)

SOURCES = (
    ms.Source(
        "tb", "Terminal-Bench 4.1", TB_URL, "embedded", "coding", "resolution rate",
        score_re=r'"accuracy":\s*([0-9.]+)', before=300, after=150,
    ),
    ms.Source(
        "aa", "AA Index", AA_URL, "html", "general", "index", unit="index",
        score_re=r"\A[^\n]*\n([0-9]+(?:\.[0-9]+)?)\n", before=40, after=90,
    ),
)  # fmt: skip

CANDIDATES = [
    ms.Candidate("opencode-go", "gpt-6-luna"),
    ms.Candidate("opencode-go", "gpt-6.2-sol"),
    ms.Candidate("opencode-go", "glm-5.3"),
    ms.Candidate("chatgpt", "gpt-6.3-astra"),
    ms.Candidate("anthropic", "claude-opus-5-5"),
]


def server(pages: dict[str, str] | None = None) -> httpx.MockTransport:
    served = {TB_URL: TB_PAGE, AA_URL: AA_PAGE} if pages is None else pages

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url not in served:
            return httpx.Response(404, text="no")
        return httpx.Response(200, text=served[url], headers={"content-type": "text/html"})

    return httpx.MockTransport(handler)


def row(model: str, name: str, score: float, url: str = TB_URL, **extra: object) -> dict:
    return {
        "model": model, "benchmark": "B", "score": score, "unit": "percent",
        "source_url": url, "as_of": "", "matched_name": name, **extra,
    }  # fmt: skip


def llm(rows: list[dict] | str) -> ScriptedLLM:
    text = rows if isinstance(rows, str) else json.dumps(rows)
    return ScriptedLLM(
        [AssistantMessage(text=text, usage=TokenUsage(input_tokens=900, output_tokens=60))]
    )


async def run(
    rows: list[dict] | str, path: Path, *, now: datetime = NOW, transport=None
) -> tuple[ms.Refresh, ScriptedLLM]:
    model = llm(rows)
    done = await ms.refresh(
        model, CANDIDATES, extractor="opencode-go/x", price_of=("deepseek", "deepseek-flash"),
        now=now, path=path, sources=SOURCES, transport=transport or server(),
    )  # fmt: skip
    return done, model


async def test_a_row_the_page_shows_passes(tmp_path: Path) -> None:
    rows = [
        row("glm-5.3", "GLM-5.3", 41.21, as_of="2026-08-14", agent="Claude Code"),
        row("gpt-6.3-astra", "GPT-6.3 Astra Max", 64, AA_URL),
        row("claude-opus-5-5", "Opus 5.5", 65.76),
    ]
    done, _ = await run(rows, tmp_path / "s.json")

    assert done.card is not None and done.card.dropped_total == 0
    glm = done.card.lookup("opencode-go", "glm-5.3")
    assert [(r.score, r.as_of, r.as_of_kind, r.agent) for r in glm] == [
        (41.21, "2026-08-14", "entry", "Claude Code")
    ]
    opus = done.card.coding_summary("anthropic", "claude-opus-5-5")
    assert opus.has_coding_evidence and opus.scores[0].as_of_kind == "fetched"
    astra = done.card.coding_summary("chatgpt", "gpt-6.3-astra")
    assert not astra.has_coding_evidence and astra.general[0].score == 64  # general, not coding
    assert done.event["rows_verified"] == 3 and done.cost_usd is not None


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (row("glm-5.3", "GLM-5.3", 77.7), "score_not_near_name"),  # invented score
        (row("glm-5.3", "GLM-5.3", 330), "score_not_near_name"),  # a number elsewhere in the row
        (row("glm-5.3", "GLM-5.3-Flash", 36.97), "name_mismatch"),  # another model
        (row("glm-5.3", "GLM 5.4", 41.21), "name_mismatch"),
        (row("claude-opus-5-5", "Sonnet 5.5", 65.76), "name_mismatch"),
        (row("claude-opus-5-5", "Opus 5.5 Pro", 65.76), "name_mismatch"),
        (
            row("gpt-6.3-astra", "GPT-6.3 Astra", 31, AA_URL),
            "score_not_near_name",
        ),  # Healthcare row
        (row("gpt-6.3-astra", "GPT-6.3 Astra", 63, AA_URL), "score_not_near_name"),  # (Persistent)
        (row("gpt-6-luna", "GPT-6 Luna", 6.3, AA_URL), "score_not_near_name"),  # next name's number
        (row("gpt-6-luna", "GPT-6 Luna", 57, AA_URL), "score_not_near_name"),  # next row's index
        (row("glm-5.3", "GLM-5.3", 23, AA_URL), "name_not_in_page"),  # tail of another name
        (row("gpt-6.3-astra", "GPT-6.3 Astra", 68.18), "name_not_in_page"),  # not on this page
        (row("glm-5.3", "GLM-5.3", 41.21, "https://other.example/"), "unknown_source"),
        (row("some-model", "GLM-5.3", 41.21), "unknown_model"),
        ({"model": "glm-5.3"}, "bad_row"),
        (row("glm-5.3", "GLM-5.3", "41.21"), "bad_row"),  # a string is not a number
        ("not a row", "bad_row"),
    ],
)
async def test_a_row_the_page_does_not_back_is_dropped(
    tmp_path: Path, bad: object, reason: str
) -> None:
    good = row("claude-opus-5-5", "Opus 5.5", 65.76)
    done, _ = await run([bad, good], tmp_path / "s.json")

    assert done.card is not None
    assert [r.model for r in done.card.rows] == ["claude-opus-5-5"]
    assert done.card.dropped_total == 1 and done.card.dropped[0].reason == reason
    assert done.event["rows_dropped"] == 1


async def test_a_rounded_score_passes_but_a_different_one_does_not(tmp_path: Path) -> None:
    rows = [row("glm-5.3", "GLM-5.3", 41.2), row("claude-opus-5-5", "Opus 5.5", 65)]
    done, _ = await run(rows, tmp_path / "s.json")

    assert done.card is not None
    assert [r.model for r in done.card.rows] == ["glm-5.3"]  # 65 is not 65.76 rounded to 1 place


async def test_the_model_sees_short_excerpts_not_whole_pages(tmp_path: Path) -> None:
    filler = "<p>" + "x " * 20_000 + "</p>"
    big = {TB_URL: TB_PAGE + filler, AA_URL: AA_PAGE + filler}
    _, model = await run("[]", tmp_path / "s.json", transport=server(big))

    sent = next(m for m in model.received[0] if isinstance(m, UserMessage)).text
    assert len(sent) < 6000 and "GLM-5.3" in sent and sent.count("x ") < 200
    assert "model: gpt-6.3-astra (provider: chatgpt)" in sent and f"### SOURCE {TB_URL}" in sent


async def test_no_candidate_on_any_page_costs_no_model_call(tmp_path: Path) -> None:
    pages = {TB_URL: "<p>nothing here</p>", AA_URL: "<p>nor here</p>"}
    done, model = await run("[]", tmp_path / "s.json", transport=server(pages))

    assert model.received == [] and done.card is not None and done.card.rows == ()
    assert {s.status for s in done.card.sources} == {"no_candidates"}


async def test_fenced_or_wrapped_answers_and_one_retry(tmp_path: Path) -> None:
    fenced = "```json\n" + json.dumps({"rows": [row("glm-5.3", "GLM-5.3", 41.21)]}) + "\n```"
    done, _ = await run(fenced, tmp_path / "a.json")
    assert done.card is not None and len(done.card.rows) == 1

    model = ScriptedLLM(
        [AssistantMessage(text="Sorry, here is prose."), AssistantMessage(text="[]")]
    )
    again = await ms.refresh(
        model, CANDIDATES, now=NOW, path=tmp_path / "b.json", sources=SOURCES, transport=server()
    )
    assert again.card is not None and len(model.received) == 2

    hopeless = ScriptedLLM([AssistantMessage(text="no"), AssistantMessage(text="no")])
    failed = await ms.refresh(
        hopeless, CANDIDATES, now=NOW, path=tmp_path / "c.json", sources=SOURCES, transport=server()
    )
    assert failed.card is None and failed.error and not (tmp_path / "c.json").exists()


async def test_the_card_is_stored_owner_only_and_expires_after_a_week(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "scorecard.json"
    done, _ = await run([row("glm-5.3", "GLM-5.3", 41.21)], path)

    assert done.card is not None
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    stored = ms.load_cache(path)
    assert stored is not None and stored.rows == done.card.rows
    assert ms.cached(CANDIDATES, NOW + timedelta(days=6, hours=23), path) is not None
    assert ms.cached(CANDIDATES, NOW + timedelta(days=7, minutes=1), path) is None
    extra = [*CANDIDATES, ms.Candidate("deepseek", "deepseek-v4-pro")]
    assert ms.cached(extra, NOW, path) is None  # made for other candidates
    path.write_text("{broken", encoding="utf-8")
    assert ms.load_cache(path) is None


async def test_without_network_the_stored_card_stays(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    await run([row("glm-5.3", "GLM-5.3", 41.21)], path)
    before = path.read_text(encoding="utf-8")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    model = llm("[]")
    later = NOW + timedelta(days=30)  # expired, still better than nothing
    done = await ms.refresh(
        model,
        CANDIDATES,
        now=later,
        path=path,
        sources=SOURCES,
        transport=httpx.MockTransport(down),
    )

    assert done.from_cache and done.card is not None and len(done.card.rows) == 1
    assert done.error and model.received == [] and path.read_text(encoding="utf-8") == before


async def test_unusable_sources_are_listed_not_fetched(tmp_path: Path) -> None:
    skipped = ms.Source(
        "js", "JS", "https://js.example/", "html", "coding", "x", fetch=False, why_not="JS"
    )
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        return httpx.Response(200, text="<p>x</p>", headers={"content-type": "text/html"})

    done = await ms.refresh(
        llm("[]"), CANDIDATES, now=NOW, path=tmp_path / "s.json",
        sources=(skipped, SOURCES[1]), transport=httpx.MockTransport(handler),
    )  # fmt: skip
    assert hits == [AA_URL]
    assert done.card is not None and done.card.sources[0].status == "skipped"


def test_the_shipped_source_list_is_data_with_reasons() -> None:
    assert len({s.id for s in ms.SOURCES}) == len(ms.SOURCES)
    assert all(s.url.startswith("https://") for s in ms.SOURCES)
    assert all(s.why_not for s in ms.SOURCES if not s.fetch)
    assert {s.id for s in ms.SOURCES if s.fetch} >= {"terminal-bench"}


@pytest.mark.parametrize(
    ("candidate", "page", "same"),
    [
        ("claude-opus-5-5", "Claude Opus 5.5 (max)", True),
        ("claude-opus-5-5", "Opus 5.5", True),
        ("claude-opus-5-5", "Opus 5", False),
        ("claude-opus-5", "Opus 5.5", False),
        ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash 1017", True),
        ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash Vision", False),
        ("glm-5.3", "GLM-5.3-Flash", False),
        ("glm-5.3", "GLM 5.3", True),
        ("gpt-6.3-astra", "GPT-6.3 Astra Healthcare", False),
        ("kimi-k3.1-pro", "Kimi K3.1 Pro", True),
        ("kimi-k3.1-pro", "Kimi K3", False),
    ],
)
def test_same_model_accepts_spellings_not_other_versions(
    candidate: str, page: str, same: bool
) -> None:
    assert ms.same_model(candidate, page) is same


async def test_benchmark_and_unit_come_from_the_source_not_the_model(tmp_path: Path) -> None:
    lie = row("glm-5.3", "GLM-5.3", 41.21, benchmark="Some Other Bench", unit="points")
    done, _ = await run([lie], tmp_path / "s.json")

    assert done.card is not None
    assert [(r.benchmark, r.unit) for r in done.card.rows] == [("Terminal-Bench 4.1", "percent")]


def test_the_same_model_on_two_providers_is_one_candidate() -> None:
    both = [ms.Candidate("chatgpt", "gpt-6.3-astra"), ms.Candidate("openai", "gpt-6.3-astra")]
    many = [ms.Candidate("p", f"model-{i}") for i in range(11)]
    glm = ms.Candidate("opencode-go", "glm-5.3")

    found = ms._distinct([*both, *both, *many[:10], glm])
    assert found == [both[0], *many[:10], glm]
    assert len(ms._distinct([*both, *both])) == 1


def _score(model: str, kind: str, date: str) -> ms.Score:
    return ms.Score(model, "B", 1.0, "percent", "u", date, kind, model, "s", "coding")  # type: ignore[arg-type]


def test_a_dated_entry_beats_an_undated_one() -> None:
    undated = _score("m", "fetched", "2026-12-16")
    old = _score("m", "entry", "2026-01-01")
    new = _score("m", "entry", "2026-06-01")

    assert ms._newest([undated, old]) == [old]
    assert ms._newest([old, undated, new]) == [new]


async def test_an_unreadable_source_keeps_its_older_rows_and_the_card_is_not_fresh(
    tmp_path: Path,
) -> None:
    path = tmp_path / "s.json"
    first = [
        row("glm-5.3", "GLM-5.3", 41.21),
        row("gpt-6.3-astra", "GPT-6.3 Astra Max", 64, AA_URL),
    ]
    await run(first, path)

    def half(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AA_URL:
            raise httpx.ConnectError("down")
        return httpx.Response(200, text=TB_PAGE, headers={"content-type": "text/html"})

    later = NOW + timedelta(days=1)
    done = await ms.refresh(
        llm([row("glm-5.3", "GLM-5.3", 41.21)]), CANDIDATES, now=later, path=path,
        sources=SOURCES, transport=httpx.MockTransport(half),
    )  # fmt: skip

    assert done.card is not None and not done.card.complete and not done.card.fresh(later)
    assert {(r.model, r.source) for r in done.card.rows} == {
        ("glm-5.3", "tb"),
        ("gpt-6.3-astra", "aa"),
    }
    assert ms.cached(CANDIDATES, later, path) is None  # incomplete: asked for again


async def test_a_failed_model_call_is_told_apart_and_keeps_the_stored_card(
    tmp_path: Path,
) -> None:
    path = tmp_path / "s.json"
    await run([row("glm-5.3", "GLM-5.3", 41.21)], path)

    done = await ms.refresh(
        ScriptedLLM([]), CANDIDATES, now=NOW, path=path, sources=SOURCES, transport=server()
    )

    assert done.failed == "model" and done.from_cache and done.card is not None
    assert len(done.card.rows) == 1 and done.error


def test_candidates_come_from_the_advisor_pool_without_repeats() -> None:
    found = ms.candidates_from(["chatgpt", "openai", "opencode-go", "anthropic"])
    names = [c.model for c in found]

    assert len(names) == len({tuple(ms.name_tokens(n)) for n in names}) <= ms.MAX_CANDIDATES
    assert "glm-5.3" in names and "gpt-6.3-astra" in names


def test_skip_reasons_and_unpriced_subscription_cost_are_shown_in_turkish() -> None:
    from openhood.cli import copy

    skipped = tuple(
        ms.SourceRead(s.id, s.url, "skipped", s.why_not) for s in ms.SOURCES if not s.fetch
    )
    assert {r.id for r in skipped} <= set(copy.SCORECARD_WHY_NOT)
    card = ms.Scorecard(NOW, (), (), skipped)
    text = copy.scorecard_panel(card)
    assert "JavaScript çiziyor" in text and "drawn by" not in text

    usage = TokenUsage(input_tokens=10, output_tokens=5)
    free = ms.Refresh(card, event={"extractor": "opencode-go/x"}, usage=usage)
    assert copy.SUBSCRIPTION_NOTE in copy.scorecard_cost(free)
    other = ms.Refresh(card, event={"extractor": "deepseek/x"}, usage=usage)
    assert "—" in copy.scorecard_cost(other)


def test_a_score_on_the_next_models_line_does_not_belong_to_the_candidate() -> None:
    url = "https://aider.example/leaderboard.yml"
    source = ms.Source(
        "aider", "Aider Polyglot", url, "raw", "coding", "pass rate",
        score_re=r"pass_rate_2:\s*([0-9]+(?:\.[0-9]+)?)", before=100, after=700,
    )  # fmt: skip
    page_text = "- model: gpt-6-luna\n- model: gpt-6.2-sol\n  pass_rate_2: 77.5\n"
    page = ms.Page(source, page_text)
    candidates = {
        "gpt-6-luna": ms.Candidate("opencode-go", "gpt-6-luna"),
        "gpt-6.2-sol": ms.Candidate("opencode-go", "gpt-6.2-sol"),
    }
    checked = ms.check_row(
        row("gpt-6-luna", "GPT-6 Luna", 77.5, url),
        candidates,
        {url: page},
        NOW,
    )
    assert checked.score is None and checked.reason == "score_not_near_name"


def test_a_score_on_the_next_line_of_the_same_record_still_counts() -> None:
    url = "https://aider.example/leaderboard.yml"
    source = ms.Source(
        "aider", "Aider Polyglot", url, "raw", "coding", "pass rate",
        score_re=r"pass_rate_2:\s*([0-9]+(?:\.[0-9]+)?)", before=100, after=700,
    )  # fmt: skip
    page_text = (
        "- model: gpt-6-luna\n  pass_rate_2: 41.2\n- model: gpt-6.2-sol\n  pass_rate_2: 77.5\n"
    )
    page = ms.Page(source, page_text)
    candidates = {
        "gpt-6-luna": ms.Candidate("opencode-go", "gpt-6-luna"),
        "gpt-6.2-sol": ms.Candidate("opencode-go", "gpt-6.2-sol"),
    }
    checked = ms.check_row(
        row("gpt-6-luna", "GPT-6 Luna", 41.2, url),
        candidates,
        {url: page},
        NOW,
    )
    assert checked.score is not None and checked.score.score == 41.2


def test_a_neighbour_model_outside_the_candidates_does_not_lend_its_score() -> None:
    url = "https://aider.example/leaderboard.yml"
    source = ms.Source(
        "aider", "Aider Polyglot", url, "raw", "coding", "pass rate",
        score_re=r"pass_rate_2:\s*([0-9]+(?:\.[0-9]+)?)", before=100, after=700,
    )  # fmt: skip
    page_without_own_score = "- model: gpt-6-luna\n  rank: 1\n"
    page_without_own_score += "- model: other-9\n  pass_rate_2: 77.5\n"
    page_with_score = (
        "- model: gpt-6-luna\n  pass_rate_2: 41.2\n- model: other-9\n  pass_rate_2: 77.5\n"
    )
    candidates = {"gpt-6-luna": ms.Candidate("opencode-go", "gpt-6-luna")}
    rejected = ms.check_row(
        row("gpt-6-luna", "GPT-6 Luna", 77.5, url),
        candidates,
        {url: ms.Page(source, page_without_own_score)},
        NOW,
    )
    accepted = ms.check_row(
        row("gpt-6-luna", "GPT-6 Luna", 41.2, url),
        candidates,
        {url: ms.Page(source, page_with_score)},
        NOW,
    )

    assert rejected.score is None and rejected.reason == "score_not_near_name"
    assert accepted.score is not None and accepted.score.score == 41.2


def test_a_name_list_entry_outside_the_candidates_is_also_a_record_boundary() -> None:
    url = "https://aider.example/leaderboard.yml"
    source = ms.Source(
        "aider", "Aider Polyglot", url, "raw", "coding", "pass rate",
        score_re=r"pass_rate_2:\s*([0-9]+(?:\.[0-9]+)?)", before=100, after=700,
    )  # fmt: skip
    page = ms.Page(source, "- name: gpt-6-luna\n  rank: 1\n- name: other-9\n  pass_rate_2: 77.5\n")
    candidates = {"gpt-6-luna": ms.Candidate("opencode-go", "gpt-6-luna")}
    rejected = ms.check_row(
        row("gpt-6-luna", "GPT-6 Luna", 77.5, url), candidates, {url: page}, NOW
    )
    assert rejected.score is None and rejected.reason == "score_not_near_name"


def test_a_table_row_for_another_model_outside_the_candidates_is_a_boundary() -> None:
    source = ms.Source(
        "aa", "AA Index", AA_URL, "html", "general", "index", unit="index",
        before=40, after=90,
    )  # fmt: skip
    page = ms.Page(source, "GPT-6.3 Astra Max\n--\n$--\nGPT-6.2 Sol Max\n57\n$1.01\n")
    candidates = {"gpt-6.3-astra": ms.Candidate("chatgpt", "gpt-6.3-astra")}
    rejected = ms.check_row(
        row("gpt-6.3-astra", "GPT-6.3 Astra Max", 57, AA_URL), candidates, {AA_URL: page}, NOW
    )

    assert rejected.score is None and rejected.reason == "score_not_near_name"


@pytest.mark.parametrize("score_line", ["Score 92.4", "SWE-bench 92.4"])
def test_a_score_line_after_the_name_is_not_a_model_boundary(score_line: str) -> None:
    url = "https://bench.example/leaderboard"
    source = ms.Source("bench", "Bench", url, "raw", "coding", "score", before=100, after=300)
    page = ms.Page(source, f"GLM-5.3\n{score_line}\n")
    candidates = {"glm-5.3": ms.Candidate("opencode-go", "glm-5.3")}
    checked = ms.check_row(row("glm-5.3", "GLM-5.3", 92.4, url), candidates, {url: page}, NOW)

    assert checked.score is not None and checked.score.score == 92.4


def test_a_neighbour_model_line_still_ends_the_score_window() -> None:
    url = "https://bench.example/leaderboard"
    source = ms.Source("bench", "Bench", url, "raw", "coding", "score", before=100, after=300)
    page = ms.Page(source, "GLM-5.3\nGPT-6.2 Sol Max\n92.4\n")
    candidates = {"glm-5.3": ms.Candidate("opencode-go", "glm-5.3")}
    checked = ms.check_row(row("glm-5.3", "GLM-5.3", 92.4, url), candidates, {url: page}, NOW)

    assert checked.score is None and checked.reason == "score_not_near_name"


def test_a_naive_generated_at_is_a_corrupt_cache_not_a_crash() -> None:
    data = {
        "version": ms.VERSION,
        "generated_at": "2026-12-16T12:00:00",
        "candidates": [],
        "rows": [],
        "sources": [],
        "dropped": [],
    }
    assert ms.scorecard_from_json(data) is None


def test_a_timezone_aware_generated_at_still_loads() -> None:
    data = {
        "version": ms.VERSION,
        "generated_at": NOW.isoformat(),
        "candidates": [],
        "rows": [],
        "sources": [],
        "dropped": [],
    }
    card = ms.scorecard_from_json(data)
    assert card is not None and card.fresh(NOW)
