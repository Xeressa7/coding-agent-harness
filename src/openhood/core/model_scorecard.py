"""Model scorecard: open coding-benchmark scores per candidate model, read from the web and checked.

The advisor knows prices and quotas, not whether a model is good at coding. This module closes
that gap without a hand-kept quality table:

1. the harness itself downloads public leaderboard pages (`SOURCES`, same guards as `fetch_url`);
2. a cheap model reads short excerpts around the candidates' names and returns rows
   `{model, benchmark, score, unit, source_url, as_of, matched_name}`;
3. every row is CHECKED against the page text: the model name (or an accepted spelling variant,
   never another version) and the score must stand together in the page. A row the page does not
   show is thrown away and counted ("could not be verified");
4. the verified rows are cached in `~/.openhood/scorecard.json` (0600, 7 days).

Read-only interface for the advisor: `Scorecard.lookup(provider, model)` and
`Scorecard.coding_summary(provider, model)`. Scores of different benchmarks are never merged into
one number; the summary lists what exists, with its source. No instruction text is involved
beyond the extraction call; the checks are plain code.
"""

import asyncio
import contextlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, NamedTuple

import httpx

from openhood.core.advisor import Advice, AdvisorInputs, advise
from openhood.core.config import OPENHOOD_HOME
from openhood.core.instructions import prompt_text
from openhood.llm import pricing
from openhood.llm.base import LLMClient
from openhood.messages import SystemMessage, TokenUsage, UserMessage
from openhood.tools.base import ToolError
from openhood.tools.fetch_url import FetchUrl, html_to_text

CACHE_FILE = OPENHOOD_HOME / "scorecard.json"
TTL = timedelta(days=7)
VERSION = 1
MAX_CANDIDATES = 12
MAX_PER_CANDIDATE = 8  # excerpt windows per candidate and source
SOURCE_CHARS = 9_000  # excerpt budget per source
TOTAL_CHARS = 30_000  # excerpt budget of the whole call
CALL_TIMEOUT = 180
MAX_DROPPED_KEPT = 60  # dropped rows kept in the cache for audit

Domain = Literal["coding", "general"]
Kind = Literal["html", "embedded", "raw"]


@dataclass(frozen=True)
class Source:
    """A public page with benchmark scores. `kind`: `html` is read as text, `embedded` is HTML
    whose table is JSON inside scripts (read raw), `raw` is JSON/YAML/text as served."""

    id: str
    benchmark: str
    url: str
    kind: Kind
    domain: Domain
    measures: str
    unit: str = "percent"  # unit of the scores on the page
    fetch: bool = True
    why_not: str = ""  # for `fetch=False`: why the page cannot be used
    score_re: str | None = None  # group 1 = the score; default: any number after the name
    first_only: bool = True  # only the first score after the name belongs to it
    before: int = 200  # excerpt window around a name, characters
    after: int = 200
    max_bytes: int = 3_000_000


# Data, not code: pages found by hand on 2026-12-16 (GET only). A page that renders its table
# with JavaScript and gives no text is listed with `fetch=False` and the reason.
SOURCES: tuple[Source, ...] = (
    Source(
        id="terminal-bench",
        benchmark="Terminal-Bench 4.1",
        url="https://www.tbench.ai/leaderboard",
        kind="embedded",
        domain="coding",
        measures="Resolution rate (%) of agent runs on terminal tasks; one row per model and agent",
        score_re=r'"accuracy":\s*([0-9]+(?:\.[0-9]+)?)',
        before=420,
        after=220,
    ),
    Source(
        id="aa-intelligence",
        benchmark="Artificial Analysis Intelligence Index",
        url="https://artificialanalysis.ai/leaderboards/models",
        kind="html",
        domain="general",
        measures="General intelligence index (0-100, not coding-only); the number follows the name",
        unit="index",
        score_re=r"\A[^\n]*\n([0-9]+(?:\.[0-9]+)?)\n",
        before=60,
        after=90,
        max_bytes=2_000_000,
    ),
    Source(
        id="aider-polyglot",
        benchmark="Aider Polyglot",
        url="https://raw.githubusercontent.com/Aider-AI/aider/main/aider/website/_data/polyglot_leaderboard.yml",
        kind="raw",
        domain="coding",
        measures="Share (%) of 225 Exercism tasks solved after a second try (pass_rate_2)",
        score_re=r"pass_rate_2:\s*([0-9]+(?:\.[0-9]+)?)",
        before=260,
        after=700,
    ),
    Source(
        id="swe-bench",
        benchmark="SWE-bench Verified",
        url="https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json",
        kind="raw",
        domain="coding",
        measures="Share (%) of issues resolved",
        fetch=False,
        why_not="4 MB JSON with all leaderboard variants in one file; newest entry 2026-02",
    ),
    Source(
        id="livecodebench",
        benchmark="LiveCodeBench",
        url="https://livecodebench.github.io/leaderboard.html",
        kind="html",
        domain="coding",
        measures="Pass@1 on fresh contest problems",
        fetch=False,
        why_not="table is drawn by JavaScript; the raw data is per question and ends 2025-04",
    ),
    Source(
        id="aa-coding-agent-index",
        benchmark="Artificial Analysis Coding Agent Index",
        url="https://artificialanalysis.ai/models/capabilities/coding",
        kind="html",
        domain="coding",
        measures="Composite of FrontierCode-AA, Terminal-Bench and SWE-Atlas-QnA",
        fetch=False,
        why_not="chart is drawn by JavaScript; the page text has no per-model numbers",
    ),
)


class Candidate(NamedTuple):
    provider: str
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


def _distinct(found: Sequence[Candidate]) -> list[Candidate]:
    """One candidate per model: the same model on two providers is asked about once."""
    seen: dict[tuple[str, ...], Candidate] = {}
    for candidate in found:
        seen.setdefault(tuple(name_tokens(candidate.model)), candidate)
    return list(seen.values())[:MAX_CANDIDATES]


def candidates_for(advice: "Advice") -> list[Candidate]:
    """Models the advisor judged: tiers of the connected providers, models it may recommend or
    exclude, and the current models of a plan whose quota share is not documented."""
    found = [Candidate(i.provider, m) for i in advice.providers for m in (i.tiers or {}).values()]
    found += [Candidate(u.provider, u.model) for u in advice.unverified]
    picked = [advice.leader, *advice.roles.values(), *advice.hard]
    found += [Candidate(x.target.provider, x.target.model) for x in picked if x is not None]
    found += [Candidate(v.provider, v.model) for v in advice.excluded]
    return _distinct(found)


def candidates_from(
    connected: Sequence[str], served: Mapping[str, Sequence[str]] | None = None
) -> list[Candidate]:
    """The same, without an advice at hand (the command line): the advisor is asked offline."""
    return candidates_for(advise(AdvisorInputs(tuple(connected), served=served or {})))


# -- model names ---------------------------------------------------------------------------

_SPLIT = re.compile(r"[\s\-_,()\[\]:|]+")
_DIGITS = re.compile(r"\d{1,2}")
# Words a page may append to the SAME model: reasoning effort, or a fallback/default note. A
# release date (4-8 digits) is accepted too. Anything else (flash, pro, healthcare, preview)
# names another model.
_EXTRA_WORDS = frozenset(
    {
        "max", "xhigh", "high", "medium", "low", "minimal", "default", "fallback", "reasoning",
        "thinking", "adaptive", "latest",
    }
)  # fmt: skip


def name_tokens(text: str) -> list[str]:
    """`Claude Opus 5.5 (max)` and `claude-opus-5-5` both become ['opus', '5.5', ...]."""
    tokens = [t for t in _SPLIT.split(text.casefold().rsplit("/", 1)[-1]) if t and t != "claude"]
    merged: list[str] = []
    for token in tokens:
        if merged and _DIGITS.fullmatch(token) and _DIGITS.fullmatch(merged[-1]):
            merged[-1] = f"{merged[-1]}.{token}"  # 5-5 -> 5.5
        else:
            merged.append(token)
    return merged


def _extra_ok(token: str) -> bool:
    return token in _EXTRA_WORDS or re.fullmatch(r"\d{4,8}", token) is not None


def same_model(candidate: str, matched: str) -> bool:
    """`matched` is the candidate itself in another spelling, optionally with effort/date words."""
    want, got = name_tokens(candidate), name_tokens(matched)
    return bool(want) and got[: len(want)] == want and all(_extra_ok(t) for t in got[len(want) :])


def _piece(token: str) -> str:
    if re.fullmatch(r"\d{1,2}(?:\.\d{1,2})+", token):
        return r"[.\-\s]".join(token.split("."))
    return re.escape(token)


def _name_regex(tokens: Sequence[str], joiner: str) -> re.Pattern[str]:
    return re.compile(joiner.join(_piece(t) for t in tokens), re.IGNORECASE)


_STRICT_JOIN = r"[\s\-_,()]+"
_LOOSE_JOIN = r"[\s\-_]*"
# A record starts on its own line independently of the candidate list: a list entry with a
# key (`- model: x`, `- name: y`) or a table/paragraph line shaped like a model name.
_RECORD_LINE = re.compile(r"^-\s+[\w.-]+\s*:")
_MODEL_LINE = re.compile(r"^[A-Z][\w.-]*(?:[\s._/-]+[A-Za-z0-9][\w.()+-]*)+$")
# A score/measurement line (`Score 92.4`, `SWE-bench 92.4`, `pass_rate: 41.2`) belongs to the
# candidate's own record; it is not the next model's name line.
_MEASURE_LINE = re.compile(r"(?i)(?:\bscore\b|\bswe-bench\b|\bpass_rate\b|%)")


# -- rows ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Score:
    model: str  # catalog name of the candidate
    benchmark: str
    score: float
    unit: str
    source_url: str
    as_of: str  # YYYY-MM-DD
    as_of_kind: Literal["entry", "fetched"]  # the page shows this date, or it is the fetch date
    matched_name: str  # how the page writes the model
    source: str  # `Source.id`
    domain: Domain
    agent: str = ""  # harness the entry was run with, when the page shows it

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class SourceRead:
    id: str
    url: str
    status: str  # "ok" | "no_candidates" | "failed" | "skipped"
    detail: str = ""
    chars: int = 0  # page text size
    excerpt_chars: int = 0  # what went to the model


@dataclass(frozen=True)
class Dropped:
    reason: str  # bad_row | unknown_model | unknown_source | name_mismatch | name_not_in_page
    # | score_not_near_name
    row: Mapping[str, Any]


@dataclass(frozen=True)
class CodingSummary:
    """What is known about one model, benchmark by benchmark. Nothing is normalized or merged."""

    model: str
    scores: tuple[Score, ...]  # coding benchmarks only
    general: tuple[Score, ...]  # general indices (shown, never mistaken for coding evidence)

    @property
    def has_coding_evidence(self) -> bool:
        return bool(self.scores)

    @property
    def benchmarks(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s.benchmark for s in self.scores))


@dataclass(frozen=True)
class Scorecard:
    generated_at: datetime
    candidates: tuple[str, ...]  # "provider/model" asked for
    rows: tuple[Score, ...]
    sources: tuple[SourceRead, ...]
    dropped: tuple[Dropped, ...] = ()
    dropped_total: int = 0
    extractor: str = ""  # "provider/model" that read the pages
    complete: bool = True  # False: a source could not be read, its older rows were carried over

    def fresh(self, now: datetime | None = None) -> bool:
        return self.complete and (now or datetime.now(UTC)) - self.generated_at < TTL

    def covers(self, candidates: Sequence[Candidate]) -> bool:
        return {c.label for c in candidates} <= set(self.candidates)

    def lookup(self, provider: str, model: str) -> list[Score]:
        """Verified rows of one model; the provider only picks the spelling of the name."""
        want = name_tokens(model)
        return [r for r in self.rows if name_tokens(r.model) == want]

    def coding_summary(self, provider: str, model: str) -> CodingSummary:
        found = self.lookup(provider, model)
        return CodingSummary(
            model,
            tuple(r for r in found if r.domain == "coding"),
            tuple(r for r in found if r.domain == "general"),
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "generated_at": self.generated_at.astimezone(UTC).isoformat(timespec="seconds"),
            "ttl_days": TTL.days,
            "extractor": self.extractor,
            "complete": self.complete,
            "candidates": list(self.candidates),
            "rows": [r.as_json() for r in self.rows],
            "sources": [s.__dict__ for s in self.sources],
            "dropped_total": self.dropped_total,
            "dropped": [{"reason": d.reason, "row": dict(d.row)} for d in self.dropped],
        }


def scorecard_from_json(data: Any) -> Scorecard | None:
    """None for anything that is not a card of this version (a corrupt cache is just missing)."""
    try:
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return None
        generated_at = datetime.fromisoformat(data["generated_at"])
        if generated_at.tzinfo is None:
            return None  # a naive timestamp cannot be compared with "now" (corrupt cache)
        return Scorecard(
            generated_at=generated_at,
            candidates=tuple(str(c) for c in data["candidates"]),
            rows=tuple(Score(**r) for r in data["rows"]),
            sources=tuple(SourceRead(**s) for s in data["sources"]),
            dropped=tuple(Dropped(str(d["reason"]), dict(d["row"])) for d in data["dropped"]),
            dropped_total=int(data.get("dropped_total", 0)),
            extractor=str(data.get("extractor", "")),
            complete=bool(data.get("complete", True)),
        )
    except (KeyError, TypeError, ValueError):
        return None


# -- cache ---------------------------------------------------------------------------------


def load_cache(path: Path | None = None) -> Scorecard | None:
    path = path or CACHE_FILE
    try:
        return scorecard_from_json(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save_cache(card: Scorecard, path: Path | None = None) -> None:
    """Atomic, owner-only: a half-written or world-readable file is never left behind."""
    path = path or CACHE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".scorecard-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(card.as_json(), out, ensure_ascii=False, indent=2)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def cached(
    candidates: Sequence[Candidate], now: datetime | None = None, path: Path | None = None
) -> Scorecard | None:
    """The stored card when it is fresh and was made for (at least) these candidates."""
    card = load_cache(path)
    return card if card and card.fresh(now) and card.covers(candidates) else None


# -- pages ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Page:
    source: Source
    text: str  # what the checks and the excerpts read


_CELL_END = re.compile(r"</t[dh]\s*>", re.IGNORECASE)


def page_text(source: Source, body: str) -> str:
    if source.kind == "html":
        # Table cells on their own lines: a name must not run into the next cell's words.
        return html_to_text(_CELL_END.sub(lambda m: m.group(0) + "<br>", body))
    if source.kind == "embedded":
        return body.replace('\\"', '"').replace("\\u0026", "&").replace("\\\\", "\\")
    return body


async def fetch_pages(
    sources: Sequence[Source], transport: httpx.AsyncBaseTransport | None = None
) -> tuple[list[Page], list[SourceRead]]:
    """Downloads the usable sources side by side; a page that fails is reported, not fatal."""
    fetcher = FetchUrl(transport)

    async def one(source: Source) -> Page | str:
        try:
            got = await fetcher.download(source.url, source.max_bytes)
        except ToolError as exc:
            return " ".join(str(exc).split())[:200]
        if got.status >= 400:
            return f"HTTP {got.status}"
        return Page(source, page_text(source, got.text))

    usable = [s for s in sources if s.fetch]
    done = await asyncio.gather(*(one(s) for s in usable))
    pages: list[Page] = []
    reads: list[SourceRead] = [
        SourceRead(s.id, s.url, "skipped", s.why_not) for s in sources if not s.fetch
    ]
    for source, result in zip(usable, done, strict=True):
        if isinstance(result, Page):
            pages.append(result)
        else:
            reads.append(SourceRead(source.id, source.url, "failed", result))
    return pages, reads


# -- excerpts ------------------------------------------------------------------------------


def excerpt(page: Page, candidates: Sequence[Candidate], cap: int = SOURCE_CHARS) -> str:
    """Windows of the page around every candidate's name, round-robin over candidates, so a
    page of megabytes costs a few thousand characters."""
    text, source = page.text, page.source
    per_candidate: list[list[tuple[int, int]]] = []
    for candidate in candidates:
        tokens = name_tokens(candidate.model)
        spans: list[tuple[int, int]] = []
        if tokens:
            for m in _name_regex(tokens, _LOOSE_JOIN).finditer(text):
                window = (max(0, m.start() - source.before), min(len(text), m.end() + source.after))
                if not spans or window[0] >= spans[-1][1]:
                    spans.append(window)
                if len(spans) >= MAX_PER_CANDIDATE:
                    break
        per_candidate.append(spans)
    chosen: list[tuple[int, int]] = []
    used = 0
    for rank in range(MAX_PER_CANDIDATE):
        for spans in per_candidate:
            if rank < len(spans):
                size = spans[rank][1] - spans[rank][0]
                if used + size > cap:
                    continue
                chosen.append(spans[rank])
                used += size
    merged: list[list[int]] = []
    for start, end in sorted(chosen):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return "\n…\n".join(text[a:b].strip() for a, b in merged)


def build_input(candidates: Sequence[Candidate], parts: Sequence[tuple[Source, str]]) -> str:
    lines = ["Candidate models (use `model` exactly as written):"]
    lines += [f"- model: {c.model} (provider: {c.provider})" for c in candidates]
    for source, body in parts:
        lines += [
            "",
            f"### SOURCE {source.url}",
            f"Measures: {source.benchmark} - {source.measures}",
            body,
        ]
    return "\n".join(lines)


# -- checks --------------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.\-])(\d+(?:\.\d+)?)(?![\w])")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _decimals(value: Decimal) -> int:
    exponent = int(value.as_tuple().exponent)  # type: ignore[arg-type]
    return max(0, -exponent)


def same_number(claimed: Decimal, page: Decimal) -> bool:
    """Equal, or `claimed` is the page value rounded to fewer (but at least one) decimals."""
    if claimed == page:
        return True
    places = _decimals(claimed)
    return 1 <= places < _decimals(page) and round(page, places) == claimed


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _standalone(text: str, start: int, end: int) -> bool:
    """The occurrence is a whole model name: not the tail of a longer name on its line
    (`Based on GLM-5.3`) and not the head of one (`GLM-5.3-Flash`, `GPT-6.3 Astra Healthcare`)."""
    line_start = text.rfind("\n", 0, start) + 1
    before = text[line_start:start].rstrip()
    if re.search(r"[A-Za-z0-9]$", before) and not before.casefold().endswith("claude"):
        return False
    line_end = text.find("\n", end)
    after = text[end : line_end if line_end >= 0 else len(text)]
    note = re.match(r"\s*\(([^)]*)\)", after)
    if note:  # `(Persistent)` names another variant; `(max)` is only an effort note
        if not all(_extra_ok(w) for w in _SPLIT.split(note.group(1).casefold()) if w):
            return False
        after = after[note.end() :]
    follow = re.match(r"([-_.]|\s+)([A-Za-z0-9][A-Za-z0-9.]*)", after)
    if follow is None:
        return True
    word = follow.group(2).casefold().rstrip(".")
    if follow.group(1).isspace():
        return not word[0].isalpha() or _extra_ok(word)
    return _extra_ok(word)


def _scores_after(
    source: Source, text: str, end: int, other_names: Sequence[Sequence[str]] = ()
) -> list[Decimal]:
    """Scores after a name, inside its own record only: the window stops at a blank line (the
    next paragraph/record), before a following line that starts a new record (a list entry,
    or another model-name line) or that names another known model."""
    window_end = min(len(text), end + source.after)
    line_end = text.find("\n", end)
    pos = line_end + 1 if 0 <= line_end < window_end else window_end
    while pos < window_end:
        next_end = text.find("\n", pos)
        line = text[pos : next_end if next_end >= 0 else len(text)]
        stripped = line.strip()
        if not stripped:
            window_end = min(window_end, pos)
            break
        if _RECORD_LINE.match(stripped) or (
            _MODEL_LINE.match(stripped) and not _MEASURE_LINE.search(stripped)
        ):
            window_end = min(window_end, pos)
            break
        if any(_name_regex(tokens, _STRICT_JOIN).search(line) for tokens in other_names):
            window_end = min(window_end, pos)
            break
        if next_end < 0:
            break
        pos = next_end + 1
    window = text[end:window_end]
    pattern = re.compile(source.score_re) if source.score_re else _NUMBER
    found = [m.group(1) for m in pattern.finditer(window)]
    numbers = [d for d in (_decimal(x) for x in found) if d is not None]
    return numbers[:1] if source.first_only else numbers


@dataclass(frozen=True)
class Checked:
    score: Score | None
    reason: str = ""


def check_row(
    raw: Any, candidates: Mapping[str, Candidate], pages: Mapping[str, Page], fetched: datetime
) -> Checked:
    """One row of the model's answer against the page it cites. The page text decides."""
    if not isinstance(raw, dict):
        return Checked(None, "bad_row")
    model, matched = raw.get("model"), raw.get("matched_name")
    url, as_of = raw.get("source_url"), raw.get("as_of", "")
    claimed = _decimal(raw.get("score")) if not isinstance(raw.get("score"), str) else None
    if not all(isinstance(x, str) and x.strip() for x in (model, matched, url)):
        return Checked(None, "bad_row")
    if claimed is None or not isinstance(as_of, str):
        return Checked(None, "bad_row")
    assert isinstance(model, str) and isinstance(matched, str) and isinstance(url, str)
    candidate = candidates.get(model.strip())
    if candidate is None:
        return Checked(None, "unknown_model")
    page = pages.get(url.strip())
    if page is None:
        return Checked(None, "unknown_source")
    if not same_model(candidate.model, matched):
        return Checked(None, "name_mismatch")
    tokens = name_tokens(matched)
    own = name_tokens(candidate.model)
    other_names = [
        other
        for c in candidates.values()
        if (other := name_tokens(c.model)) and other != own and other != tokens
    ]
    seen_name = False
    for m in _name_regex(tokens, _STRICT_JOIN).finditer(page.text):
        if not _standalone(page.text, m.start(), m.end()):
            continue
        seen_name = True
        if not any(
            same_number(claimed, n)
            for n in _scores_after(page.source, page.text, m.end(), other_names)
        ):
            continue
        around = page.text[max(0, m.start() - 500) : m.end() + 500]
        date = as_of.strip()
        entry = bool(_DATE.fullmatch(date)) and date in around
        agent = str(raw.get("agent") or "").strip()
        agent = agent if agent and agent.casefold() in around.casefold() else ""
        return Checked(
            Score(
                model=candidate.model,
                benchmark=page.source.benchmark,
                score=float(claimed),
                unit=page.source.unit,
                source_url=page.source.url,
                as_of=date if entry else fetched.date().isoformat(),
                as_of_kind="entry" if entry else "fetched",
                matched_name=matched.strip()[:80],
                source=page.source.id,
                domain=page.source.domain,
                agent=agent[:40],
            )
        )
    return Checked(None, "score_not_near_name" if seen_name else "name_not_in_page")


def parse_rows(reply: str) -> list[Any] | None:
    """The JSON array of the answer; tolerates a code fence or `{"rows": [...]}`."""
    text = reply.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    for chunk in (text, text[text.find("[") : text.rfind("]") + 1]):
        with contextlib.suppress(ValueError):
            data = json.loads(chunk)
            if isinstance(data, dict) and isinstance(data.get("rows"), list):
                data = data["rows"]
            if isinstance(data, list):
                return data
    return None


def _newest(rows: Sequence[Score]) -> list[Score]:
    """One row per (model, benchmark, source): a dated entry beats an undated one, then the
    newest date wins; the first row stays on a tie."""
    best: dict[tuple[str, str, str], Score] = {}
    for row in rows:
        key = (row.model, row.benchmark, row.source)
        rank = (row.as_of_kind == "entry", row.as_of if row.as_of_kind == "entry" else "")
        if key not in best:
            best[key] = row
            continue
        old = best[key]
        if rank > (old.as_of_kind == "entry", old.as_of if old.as_of_kind == "entry" else ""):
            best[key] = row
    return list(best.values())


# -- refresh -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Refresh:
    card: Scorecard | None
    from_cache: bool = False  # nothing could be read: the stored card is shown as it is
    failed: Literal["", "pages", "model"] = ""  # what went wrong when `error` is set
    error: str = ""
    event: Mapping[str, Any] = field(default_factory=lambda: {})
    usage: TokenUsage | None = None
    cost_usd: float | None = None
    usage_missing: bool = False  # at least one contributing model call omitted usage


async def refresh(
    llm: LLMClient,
    candidates: Sequence[Candidate],
    *,
    extractor: str = "",
    price_of: tuple[str, str] | None = None,
    now: datetime | None = None,
    path: Path | None = None,
    sources: Sequence[Source] = SOURCES,
    transport: httpx.AsyncBaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> Refresh:
    """Downloads the pages, has `llm` extract rows, keeps only the verified ones, stores them.

    `on_progress` gets the step code: fetch, extract, verify.

    `price_of`: (provider, model) the call is priced as. When no page can be read at all the
    stored card (even an expired one) comes back with `from_cache`: no network, no card change.
    """
    moment = now or datetime.now(UTC)
    wanted = _distinct(candidates)
    say = on_progress or (lambda _: None)
    say("fetch")
    pages, reads = await fetch_pages(sources, transport)
    if not pages:
        stored = load_cache(path)
        why = "; ".join(f"{r.id}: {r.detail}" for r in reads if r.status == "failed")
        event = {"sources": [r.__dict__ for r in reads], "candidates": [c.label for c in wanted]}
        return Refresh(
            stored,
            from_cache=stored is not None,
            failed="pages",
            error=why or "no page",
            event=event,
        )

    parts: list[tuple[Source, str]] = []
    used = 0
    finished: list[SourceRead] = [r for r in reads]
    for page in pages:
        body = excerpt(page, wanted, min(SOURCE_CHARS, max(0, TOTAL_CHARS - used)))
        if not body:
            finished.append(
                SourceRead(page.source.id, page.source.url, "no_candidates", "", len(page.text))
            )
            continue
        used += len(body)
        parts.append((page.source, body))
        finished.append(
            SourceRead(page.source.id, page.source.url, "ok", "", len(page.text), len(body))
        )
    by_url = {p.source.url: p for p in pages}
    by_name = {c.model: c for c in wanted}

    usage: TokenUsage | None = None
    usage_missing = False
    answers: list[Any] = []
    if parts:
        say("extract")
        request = (
            SystemMessage(text=prompt_text("model_scorecard.md")),
            UserMessage(text=build_input(wanted, parts)),
        )
        parsed: list[Any] | None = None
        for _ in range(2):  # a second try for an answer that is not a JSON array
            try:
                reply = await asyncio.wait_for(llm.complete(request), CALL_TIMEOUT)
            except TimeoutError:
                return _model_failed(
                    path,
                    f"{CALL_TIMEOUT} sn'de cevap gelmedi",
                    usage,
                    price_of,
                    moment,
                    usage_missing=usage_missing,
                )
            except Exception as exc:
                return _model_failed(
                    path,
                    str(exc) or type(exc).__name__,
                    usage,
                    price_of,
                    moment,
                    usage_missing=usage_missing,
                )
            if reply.usage is None:
                usage_missing = True
            usage = _add_usage(usage, reply.usage)
            parsed = parse_rows(reply.text)
            if parsed is not None:
                break
        if parsed is None:
            return _model_failed(
                path,
                "cevap JSON dizisi değil",
                usage,
                price_of,
                moment,
                usage_missing=usage_missing,
            )
        answers = parsed

    say("verify")
    verified: list[Score] = []
    dropped: list[Dropped] = []
    for raw in answers:
        result = check_row(raw, by_name, by_url, moment)
        if result.score is not None:
            verified.append(result.score)
        else:
            row = raw if isinstance(raw, dict) else {"value": str(raw)[:80]}
            dropped.append(Dropped(result.reason, {str(k): v for k, v in row.items()}))
    rows = _newest(verified)
    unread = {r.id for r in finished if r.status == "failed"}
    carried = 0
    if unread:  # a page that could not be read keeps its older rows; the card is not complete
        old = load_cache(path)
        known = {tuple(name_tokens(c.model)) for c in wanted}
        for kept in old.rows if old else ():
            if kept.source in unread and tuple(name_tokens(kept.model)) in known:
                rows.append(kept)
                carried += 1
    card = Scorecard(
        generated_at=moment,
        candidates=tuple(c.label for c in wanted),
        rows=tuple(rows),
        sources=tuple(finished),
        dropped=tuple(dropped[:MAX_DROPPED_KEPT]),
        dropped_total=len(dropped),
        extractor=extractor,
        complete=not unread,
    )
    try:
        save_cache(card, path)
    except OSError as exc:
        return Refresh(
            card,
            error=f"önbellek yazılamadı: {exc}",
            usage=usage,
            cost_usd=_cost(price_of, usage, moment),
            usage_missing=usage_missing,
        )
    cost = _cost(price_of, usage, moment)
    event = {
        "candidates": list(card.candidates),
        "sources": [r.__dict__ for r in finished],
        "extractor": extractor,
        "rows_returned": len(answers),
        "rows_verified": len(rows),
        "rows_dropped": len(dropped),
        "rows_carried": carried,
        "dropped": [{"reason": d.reason, "row": dict(d.row)} for d in card.dropped],
        "verified": [r.as_json() for r in rows],
        "input_tokens": usage.input_tokens if usage else None,
        "output_tokens": usage.output_tokens if usage else None,
        "cost_usd": cost,
    }
    return Refresh(
        card, event=event, usage=usage, cost_usd=cost, usage_missing=usage_missing
    )


def _model_failed(
    path: Path | None,
    error: str,
    usage: TokenUsage | None,
    price_of: tuple[str, str] | None,
    at: datetime,
    *,
    usage_missing: bool = False,
) -> Refresh:
    """The pages were read but the model gave nothing usable: the stored card stays."""
    stored = load_cache(path)
    return Refresh(
        stored,
        from_cache=stored is not None,
        failed="model",
        error=error,
        usage=usage,
        cost_usd=_cost(price_of, usage, at),
        usage_missing=usage_missing,
    )


def _add_usage(total: TokenUsage | None, extra: TokenUsage | None) -> TokenUsage | None:
    if extra is None:
        return total
    if total is None:
        return extra

    def plus(a: int | None, b: int | None) -> int | None:
        return None if a is None and b is None else (a or 0) + (b or 0)

    return TokenUsage(
        input_tokens=plus(total.input_tokens, extra.input_tokens),
        output_tokens=plus(total.output_tokens, extra.output_tokens),
        cached_tokens=plus(total.cached_tokens, extra.cached_tokens),
        reasoning_tokens=plus(total.reasoning_tokens, extra.reasoning_tokens),
    )


def _cost(price_of: tuple[str, str] | None, usage: TokenUsage | None, at: datetime) -> float | None:
    if price_of is None:
        return None
    value = pricing.cost_usd(price_of[0], price_of[1], usage, at)
    return None if value is None or not math.isfinite(value) else value
