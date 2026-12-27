"""`design_guide` katmanı: mimari dokümanı harness yürütür (model yalnız aşamanın işini yapar).

Açıkken mimari/tasarım dokümanı isteği `architecture-docs` skill'inin betiğiyle aşamalara
bölünür: S0 olgular ve yapı analizi (harness) → S1 paket paket okuma (model, her paket ayrı bir
istem) → hikâye kartı (model, paket özetlerinden) → kartı kullanıcıya göster (soru yok; `--ask`
ile S2 görüşme) → S3 iskelet (harness) → S4 doldurma (model) → S5 doğrulama döngüsü (harness +
model) → S6 rapor (harness) → sondaki açık sorular listesi (kullanıcı isterse cevaplar, model
işler). Komutları harness çalıştırır, her aşamanın çıkışını modelsiz denetler (core/
design_checks.py), araçları aşamaya göre kısar. Bu modül model çağırmaz; `Agent` üç yerde
çağırır: görev başı (`start`/`receive`), araç çalışmadan önce (`allows`), "bitti" noktası
(`advance`). Her geçiş `HarnessIntervened(layer="design_guide")` olur.
"""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

from openhood.core import design_checks as checks
from openhood.core import design_sections as sections
from openhood.core import secure_fs
from openhood.core.design_checks import (
    CHECK_ROUNDS,
    DOC,
    QUESTION_BUDGET,
    REPROMPTS,
    TAG_RATIO_MIN,
    Card,
    Gap,
    Violation,
)
from openhood.core.design_entry import (
    PackagePlan,
    Plan,
    entry_candidates,
    package_facts,
    project_documents,
    reading_plan,
    readme_age,
    readme_is_stale,
    skim,
    structure_digest,
)
from openhood.core.design_jobs import Job, JobResult
from openhood.environments import links
from openhood.environments.git import git_environment, git_program, safe_git_args
from openhood.environments.local import command_environment
from openhood.environments.processes import NO_CURRENT_FOLDER, find_program
from openhood.messages import ToolCall, ToolResult
from openhood.tools import skill as skills_module
from openhood.tools.base import ToolOutput
from openhood.tools.skill import Skill, parse_skill, render_skill

LAYER = "design_guide"
SKILL_NAME = "architecture-docs"
Stage = Literal[
    "facts", "read", "story", "interview", "skeleton", "fill", "check", "render", "fold", "done"
]
PACKAGE_JOB_TOKENS = 3_500  # prompt of a reading job, without the files
TOKENS_PER_LINE = 11
FILE_TOKENS_CAP = 9_000  # what the start files of one package add at most
CARD_JOB_TOKENS = 12_000  # the card call carries every summary
CLOSING_TOKENS = 6_000
MAX_FACTS_CHARS = 12_000
MAX_LISTED = 20
SCRIPT_TIMEOUT = 180
DOC_EXISTS_NOTICE = (
    f"{DOC} already exists; the guided update path is not implemented, so the guide did not start"
)
MAX_GUIDE_QUESTIONS = 12  # questions one guide move may chain (offer, card, open answers)
MAX_GUIDE_ROUNDS = 24  # rounds of jobs one guide move may chain (read, fill, fix, check)
GUIDE_MIN_STEPS = 250  # a guided run needs far more steps than the usual task limit
BUDGET_FACTOR = 2  # unattended: the run stops at this many times its estimate
SOFT_FACTOR = 1.3  # attended: past this many times the estimate the user is asked
# Sections written together (by number prefix); a heading outside every group joins the last one.
SECTION_GROUPS = (
    ("Bu doküman hakkında", "0.", "1."),
    ("2.", "3.", "4."),
    ("5.",),
    ("6.", "7."),
    ("8.", "9.", "10.", "11."),
    ("12.",),
)
GROUP_LEVELS = ("brief", "brief", "full", "brief", "concepts", "concepts")  # summaries each sees
SUMMARY_TOKENS = {"brief": 700, "concepts": 1_800, "full": 3_500}
# The ledger slot an open row belongs to: the one section that writes its question.
SLOT_SECTION = {
    "hikâye": "Bu doküman hakkında",
    "amaç": "1.",
    "paydaş": "1.",
    "kalite": "10.",
    "kısıt": "2.",
    "karar": "9.",
    "terim": "12.",
}
SECTION_BASE_TOKENS = 3_000  # rules, card, ledger and scaffolding of one section job
PACKAGE_CALLS = 1.8  # calls per reading job, measured: 1 to 3, about 2 on average
# The guide's own state lives outside the project; `.openhood/` is the harness's (tool output).
SCOPE_EXEMPT = ("docs/architecture/", ".openhood/")
MAX_SNAPSHOT_FILES = 5000  # a longer `git status` (a home-folder repo) cannot be checked
MAX_HASHED_FILES = 500
MAX_HASHED_BYTES = 1_000_000
STATE_HOME = Path.home() / ".openhood" / "design-guide"  # tests point this at a temp folder


def state_dir_for(root: Path) -> Path:
    """The guide's state folder for one project: user level, keyed by the project's real path."""
    real = os.path.realpath(root)
    key = hashlib.sha1(os.path.normcase(real).encode("utf-8")).hexdigest()[:10]
    return STATE_HOME / f"{Path(real).name}-{key}"


_READ_TOOLS = frozenset({"read_file", "list_dir", "search", "glob"})
# Tools the model may call per stage; everything else is refused before the permission layer.
ALLOWED: dict[str, frozenset[str]] = {
    "read": _READ_TOOLS | {"update_plan"},
    "story": _READ_TOOLS | {"skill", "update_plan"},
    "interview": _READ_TOOLS | {"ask_user", "update_plan"},
    "fill": _READ_TOOLS | {"skill", "write_file", "edit_file", "update_plan"},
    "check": _READ_TOOLS | {"skill", "write_file", "edit_file", "update_plan"},
    "fold": _READ_TOOLS | {"write_file", "edit_file", "update_plan"},
}
STAGE_LABELS: dict[str, str] = {
    "read": "S1 okuma",
    "fold": "S7 cevapları işleme",
    "story": "S1 hikâye",
    "interview": "S2 görüşme",
    "fill": "S4 doldurma",
    "check": "S5 doğrulama",
}

NO_ANSWER = (
    'No answer. Write "Açık soru: <the question>" into the document. Do not guess and do not '
    "use your options as the answer; a guess may only appear as: Açık soru: … (tahmin: …)."
)


# --- texts the front end owns (user-visible; cli/copy.py supplies the Turkish ones) ---------


@dataclass(frozen=True)
class StoryView:
    purpose: str
    user: str
    flow: str
    constraint: str
    type_name: str
    proposed_type: str | None  # the model's own type, when it differs from the script's
    packages: tuple[str, ...] = ()  # short names of the packages that were summarised
    unreadable: tuple[str, ...] = ()  # packages whose summary stayed empty
    skipped_packages: int = 0  # packages beyond the cap
    files_read: int = 0  # what the card rests on
    modules: int = 0
    readme_days: int | None = None  # how far the code is ahead of the README; None: not stale
    conflict: str = ""  # where a document contradicts the code


@dataclass(frozen=True)
class ReportData:
    doc: str
    passed: bool
    check_errors: int
    tag_percent: int
    open_count: int
    user_tags: int
    asked: int
    answered: int
    open_questions: tuple[str, ...]
    render_path: str | None
    render_error: str
    warnings: tuple[str, ...]
    scope: tuple[str, ...] | None  # None: could not be checked (no git)
    packages: int = 0  # package summaries the card rests on
    files_read: int = 0
    seconds: float = 0.0
    model_calls: int = 0
    tokens: int | None = None
    stop_reason: str = ""  # why the run ended before every section was written


def _story_text(view: StoryView) -> str:
    names = ", ".join(view.packages[:5]) + ("..." if len(view.packages) > 5 else "")
    lines = [
        "This is how I understood the project:",
        f"Basis: {len(view.packages)} package summaries ({names}), {view.files_read} files read, "
        f"{view.modules} modules analysed."
        + (f" Not summarised: {', '.join(view.unreadable)}." if view.unreadable else ""),
        *(
            [f"Note: the README is {view.readme_days} days behind the code; used as a hint."]
            if view.readme_days is not None
            else []
        ),
        *([f"Conflict: {view.conflict}"] if view.conflict else []),
        f"- Purpose: {view.purpose}",
        f"- Users: {view.user}",
        f"- Main flow: {view.flow}",
        f"- Key constraint: {view.constraint}",
        f"- Type: {view.type_name}",
    ]
    if view.proposed_type:
        lines.append(
            f'  (The script said "{view.type_name}"; the model proposed "{view.proposed_type}".)'
        )
    return "\n".join([*lines, "Is that right?"])


def _report_text(data: ReportData) -> str:
    scope = "could not be checked" if data.scope is None else (", ".join(data.scope[:5]) or "none")
    return "\n".join(
        [
            f"Architecture document: {data.doc}",
            f"Check: {'PASSED' if data.passed else 'FAILED'} ({data.check_errors} errors)",
            f"Source-tag ratio: {data.tag_percent}% - open questions: {data.open_count} - "
            f"user tags: {data.user_tags}",
            f"Reading: {data.packages} packages, {data.files_read} files - "
            f"{data.seconds:.0f} s, {data.model_calls} model calls"
            + (f", {data.tokens} tokens" if data.tokens is not None else ""),
            *(
                [f"Stopped early: {data.stop_reason}. Run /design again to continue."]
                if data.stop_reason
                else []
            ),
            f"Interview: {data.asked} asked, {data.answered} answered.",
            *(
                ["Open questions: " + " | ".join(data.open_questions)]
                if data.open_questions
                else []
            ),
            f"Report: {data.render_path or 'not produced (' + data.render_error + ')'}",
            "Honesty warnings: " + (" | ".join(data.warnings[:5]) or "none"),
            f"Scope violations: {scope}",
        ]
    )


@dataclass(frozen=True)
class GuideTexts:
    """What the user reads; the front end passes its own language (core keeps English defaults)."""

    offer: str = (
        f"Start the architecture document guide? It asks at most 7 questions and writes `{DOC}`."
    )
    offer_options: tuple[str, str] = ("Yes", "No, continue normally")
    story: Callable[[StoryView], str] = _story_text
    story_options: tuple[str, str, str] = ("Correct", "Correct it", "Skip")
    story_fix: str = "What should be corrected? Write it briefly."
    story_row: str = "Is the story card right?"  # the question as the interview table shows it
    skip_option: str = "I don't know / skip"
    blocked_label: str = "blocked by the guide"
    report: Callable[[ReportData], str] = _report_text
    why: Callable[[str], str] = lambda slot: ""  # one dim line under a question: why it is asked
    open_offer: Callable[[int, int], str] = lambda n, total: (
        f"The report lists {total} open questions; {n} can be asked in plain words. Answer now?"
    )
    open_options: tuple[str, str] = ("Answer now", "Skip")
    open_why: str = "The code cannot answer this."
    budget: Callable[[int, int, int], str] = lambda tokens, calls, sections: (
        f"Estimated cost: ~{tokens} tokens, ~{calls} model calls ({sections} sections). Go on?"
    )
    budget_options: tuple[str, str] = ("Go on", "Cancel")
    overrun: Callable[[int, int, int], str] = lambda used, estimate, more: (
        f"The estimate is passed ({used} / {estimate} tokens). Going on costs about {more} more."
    )
    overrun_options: tuple[str, str] = ("Go on", "Stop here")
    progress: Callable[[int, int, str], str] = lambda i, n, name: (
        f"Reading packages {i}/{n}: {name}"
    )


DEFAULT_TEXTS = GuideTexts()


# --- what the guide hands to the agent -----------------------------------------------------


@dataclass
class Note:
    """One `HarnessIntervened(layer="design_guide")` the agent will emit."""

    action: str  # stage | block | reprompt | degrade | skip | done
    summary: str
    data: dict[str, Any] | None = None


@dataclass
class Ask:
    """A question the harness itself puts to the user (the agent yields `QuestionAsked`)."""

    kind: Literal["offer", "budget", "overrun", "story", "story_fix", "open_list", "open_answer"]
    question: str
    options: tuple[str, ...]
    why: str = ""


@dataclass
class Move:
    """What happens next: notes to record, then a question, a prompt, or the end."""

    notes: list[Note] = field(default_factory=lambda: [])
    prompt: str | None = None  # user message to add to the history
    question: Ask | None = None
    done: bool = False  # the guided run is over (final answer given)
    abort: bool = False  # the guide steps aside; the task continues as a normal one
    declined: bool = False  # the user said no to the offer
    jobs: list[Job] = field(default_factory=lambda: [])  # isolated model jobs the agent runs


@dataclass
class LedgerEntry:
    slot: str
    question: str
    answer: str | None
    status: Literal["answered", "unanswered", "open"]
    day: str


@dataclass(frozen=True)
class PackageRead:
    plan: PackagePlan
    summary: checks.PackageSummary
    files: tuple[str, ...]  # what the harness saw read while this package was open


@dataclass
class OpenItem:
    question: str
    why: str
    row: int | None  # ledger index; None: the question only lives in the document


class ScriptFailed(Exception):
    pass


# --- prompts (English: model-facing; the document and the questions follow the user) ---------

LANGUAGE_LINE = (
    "Write the document text and every question to the user in the user's language "
    "(the language of the request). Source tags stay exactly as written."
)
TAG_RULES = (
    "Source tags (every paragraph, list item and table row ends with exactly one): "
    "(çıkarım) you read code and wrote it · (belge: path) a project document says it · "
    "(kullanıcı #N, YYYY-AA-GG) ONLY a sentence that restates what the user said or confirmed "
    "in interview row N (the ledger below; for a confirmed card, the card's own sentences), with "
    "that row's number and date: a sentence you derived or extended from it (a number, a "
    "mechanism, a file, a detail) is (çıkarım: path) instead; "
    "(kod) is reserved for generated gen blocks: never write it."
)
READ_SYSTEM = (
    "You read one part of a software project with read-only file tools and summarise it for an "
    "architecture document. Be economical: read the named files in one step, then answer in the "
    "requested format."
)
R_PROMPT = """[design_guide S1/7 · read {index}/{total}] Request: {request}
The document rests on the code, not on a README (it may be missing or stale).
Package {index}/{total}: {name} ({lang}, {files} files, {lines} lines).
Uses: {uses}. Used by: {used_by}.
Structure analysis of this package (code, trustworthy): {facts}.
The central files of this package are given below, most central first (a long file as its head \
and excerpts at its definitions, with line numbers). Answer from them; read more with read_file \
(`start_line` and `end_line`) only when something important is missing: at most one round of \
{cap} files, then answer.{docs}
{outlines}{given_files}
Then reply with ONLY this block:

PAKET ÖZETİ
Paket: {name}
Ne yapar: <what it does for the business, 1-2 sentences, no file or function names>
Kavramlar: <up to 5 main concepts, separated by ;>
Arayüz: <what it exposes: endpoints, exported functions or classes, events; code names allowed>
Bağımlılık: <packages it depends on, from: {all}>
Okunan: <the files you read, separated by ,>
{language}"""
R_REPROMPT = (
    "[design_guide S1] The summary of {name} was not accepted: {violations}. Read the files "
    "first when you did not, then reply with the block starting at 'PAKET ÖZETİ'."
)
C_PROMPT = """[design_guide S1/7 · story] Request: {request}
You read the project package by package. Your summaries, with the files each rests on:
{summaries}
Structure analysis (code, trustworthy):
{digest}
Detected project type: {type} (signals: {signals}).
{readme}Project documents are only hints; the code is the truth. You may read a document or a \
file now if the summaries leave a gap; write nothing, run no commands, and do not ask the user.
Reply with ONLY this story card and nothing else:

HİKÂYE KARTI
Amaç: <what the system is for, one sentence> (tag)
Kullanıcı: <who uses it, for whom> (tag)
Ana akış: <the path from the user to the result, one sentence> (tag)
Kısıt: <the one constraint that shapes the design most> (tag)
Tür: {type} (kod)
Çelişki: <only when a document contradicts the code: what> (belge: path)
Kararlar:
- <decision> — neden: <reason (belge: path) | bilinmiyor>
Terimler:
- <term> — <meaning (tag) | bilinmiyor>

The first four lines are read by a product owner who is not a developer: business language only, \
no file, function, class or library names, no backticks. Tags: (belge: path) a project document \
states it · (çıkarım: path[, path]) you inferred it from files you read (paths from the lists \
above) · (bilinmiyor) not found. Every path in a tag must exist. The first four lines are at most \
200 characters. At most 3 Kararlar and 3 Terimler. A reason ("neden"), the purpose and "who for" \
do not come from code alone: unless a document states them, infer carefully and tag (çıkarım) or \
write bilinmiyor. Leave the Çelişki line out when nothing contradicts. If you disagree with the \
type, write "Tür: X (çıkarım: path)".
{language}"""
C_REPROMPT = (
    "[design_guide S1] The card was not accepted: {violations}. Read the files first if a path "
    "or a claim needs checking, then rewrite the whole card in the same format."
)
FOLD_NOTE = (
    "The user answered these open questions after the document was written. Replace the matching "
    '"Açık soru: …" text (find it by meaning) with the answer and end the sentence with the '
    "(kullanıcı #N, date) tag of its row; leave everything else and every unanswered question "
    "alone:\n{rows}"
)
S2_PROMPT = """[design_guide S2/6 · interview] The user's answer to the story card: {story}
Open topics, in this order (at most {budget} more questions): {gaps}
Ask each with the ask_user tool, one call per topic. The question starts with "[topic]"; first \
the question in the product owner's language (at most 300 characters): business and product \
concepts only, no file, function or library names, no backticks, no technical terms. The user is \
not the developer. Ask about the project as a whole (purpose, who uses it, the most important \
quality goal, where it runs, external systems, the most important decision and why), never \
about one helper module. 2-4 options that are your guesses from the code. Do not add an "I \
don't know" option. Do not ask what the code or a document already answers. A [kalite] \
question asks for a measure (seconds, days, percent). If there is no answer, do not guess. \
When the questions are \
done, reply "GÖRÜŞME BİTTİ".
{language}"""
EDGES_NOTE = (
    "Components of the code and what each depends on (the import graph). A diagram arrow "
    "`A->>B` needs `A → B` below; draw no return arrows between components and no pair that is "
    'not listed. When unsure, write an "Açık soru:" line instead of a diagram:\n{edges}\n'
)
SECTION_SYSTEM = (
    "You write one section of a Turkish architecture document (arc42) for a software project, "
    "from analysis notes, in one answer, without tools. Answer with ONLY the sections in "
    "Markdown, each with its own `## ` heading: no commentary, no code fence around them."
)
FILL_RULES = (
    "Tables: section 1 stakeholders `Rol | Beklenti | İletişim`; section 9 `Bağlam | Karar | "
    "Durum | Sonuçlar | Elenen alternatifler` with at least one row; section 10 a small quality "
    "tree (short items, each with a source tag), then `Kalite | Kaynak/Uyaran | Ortam | Yanıt | "
    'Ölçü`; an unknown cell is "Açık soru: …". Also: one-sentence responsibilities under the '
    "generated component blocks, the 0.2 sequence diagram, 6.1 flows, 6.2 activity diagram. "
    "Diagram rule: participants are class or module names from the summaries, every arrow a "
    'real call; if unsure write an "Açık soru:" line instead of drawing. '
    'Where you cannot fill, one line only: "Açık soru: <question?>" (someone could '
    'answer, nobody did now; optionally "(tahmin: …)") or "Bu bölüm için bilgi yok: <why>" '
    "(the project has no such thing; not allowed in sections 1, 9, 10). "
    'An "Açık soru:" is only for what a person (the product owner, the team) can answer: '
    "the business purpose, who it is "
    "for, organisation limits, quality targets with their measure, the reason of a decision (the "
    "reason of a decision is asked in section 9 only). Never ask what the code, git or this "
    "document's own making can answer: files, tests, commands, versions, commits, modules, "
    "methods, protocols, directions, diagrams. Write at most 3 "
    '"Açık soru:" lines per section, only for what the code cannot answer and this section '
    "needs, never the same question twice, and never one in every table row: put one line below "
    'the table and write "—" in the cells nobody can know. Interview-ledger questions belong '
    "only to the section they are given to. Do not pad with general "
    'knowledge or filler adjectives; no "(doldur)" left; do not copy the template hints; '
    "sentences that come from the template itself (the legend, the stakeholder and notation "
    "tables) need no tag: leave them as they are. In sections 1 and 10 a quality word needs a "
    'number and unit, else "Açık soru:". In sections 4 and 9 a reason ("çünkü", '
    '"amacıyla", "seçildi") needs a (kullanıcı #N, …) or (belge: …) tag; your own guess is '
    '"Açık soru: Neden …? (tahmin: …)".'
)
SECTION_PROMPT = """[design_guide S4 · section {title}] Request: {request}
Interview ledger (use as is; an answered row N is written with (kullanıcı #N, date); an \
unanswered or open row as "Açık soru: …"):
{ledger}
{correction}Story card (from the reading, corrected by the ledger above):
{card}
Package summaries (the reading; a package line ends with the files it rests on):
{summaries}
Structure analysis (code, trustworthy):
{digest}
{edges}Type views: {views}.
{rules}
{tags}
The sections to write, as they are now. Keep every line `<<gen:NAME>>` exactly where it is \
(generated content goes there); everything else you may rewrite. You cannot read files: write \
from what is given, and where it does not say, write an "Açık soru:" line:
{sections}
{problems}Reply with ONLY the new sections, in the same order, each starting with its own `## ` \
heading line exactly as given above.
{language}"""
CLOSING = "[design_guide · done] Give the user this summary verbatim, add nothing:\n{report}"
STOPPED = (
    "[design_guide · stopped] Tell the user, in their language, that the guided process stopped "
    "and why: {reason}"
)
SKIPPED = (
    "[design_guide] The guided process could not start ({reason}). Do the task yourself, "
    "following this skill:\n{skill}"
)


def builtin_skill() -> Skill | None:
    """The harness's own skill folder, never a project or user skill of the same name: the guide
    runs that folder's script, and a repository must not choose what runs."""
    path = skills_module.BUILTIN_DIR / SKILL_NAME / skills_module.SKILL_FILE
    found = parse_skill(path, "builtin") if path.is_file() else None
    return found if isinstance(found, Skill) else None


def find_python() -> str | None:
    """A real interpreter for the skill's stdlib script (a frozen build has no `sys.executable`
    that runs scripts)."""
    exe = sys.executable
    if exe and not getattr(sys, "frozen", False) and "python" in Path(exe).name.lower():
        return exe
    for name in ("python3", "python"):
        found = find_program(name)
        if found and _runs(found):
            return found
    return None


def _runs(python: str) -> bool:
    """The candidate really starts (a Windows Store stub on the PATH does not)."""
    try:
        done = subprocess.run(
            [python, "-I", "-c", "import sys"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def doc_state(root: Path) -> Literal["none", "empty", "filled"]:
    """Whether the architecture document exists; an empty file counts as absent."""
    path = root / DOC
    if not path.exists():
        return "none"
    try:
        return "filled" if path.read_text(encoding="utf-8", errors="replace").strip() else "empty"
    except OSError:
        return "filled"


def _inside(path: str | Path, root: str | Path) -> bool:
    a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    return os.path.commonpath([a, b]) == b


WARNING_TR = {
    "Y1": "kalite hedefinde sayı ve birim yok",
    "Y2": "(kullanıcı) etiketi kullanıcının söylemediği bir cümlede",
    "Y3": "gerekçe kaynaksız yazılmış",
    "Y4": "yer tutucu ya da şablon yazısı kalmış",
    "Y5": "olmayan bir belge yoluna dayanıyor",
    "blocks": "üretilen blok elle değişmiş",
    "tags": "kaynak etiketi eksik",
    "ledger": "açık soru sayısı görüşme kaydıyla uyuşmuyor",
    "view": "zorunlu görünüm boş",
    "headings": "şablon başlığı eksik",
}


def user_warning(violation: Violation) -> str:
    """A violation for the user's report: Turkish, short, never the instruction text to a model."""
    where = f" (satır {violation.line})" if violation.line else ""
    return WARNING_TR.get(violation.code, "dürüstlük denetimi uyardı") + where


SECTION_COUNT = 14  # the template's `##` sections (see `section_count`)


def _package_tokens(pkg: PackagePlan) -> int:
    """One reading job: its prompt, the files handed in, and the calls the model made (measured:
    1.8 on average, a second call after a read carries the first one again)."""
    files = min(pkg.reading_lines * TOKENS_PER_LINE, FILE_TOKENS_CAP)
    return int((PACKAGE_JOB_TOKENS + files) * PACKAGE_CALLS) + 700


def estimate_cost(plan: Plan, template_sections: list[str] | None = None) -> tuple[int, int]:
    """(input plus output tokens, model calls) a run is expected to take: reading jobs, the
    card, one call per section group, the closing report. Unit prices come from measured runs."""
    titles = template_sections or [f"{n}." for n in range(13)]
    groups = _group_all(titles)
    tokens = sum(_package_tokens(p) for p in plan.packages)
    tokens += CARD_JOB_TOKENS + 1_000
    for group in groups:
        level = _level_all(group)
        tokens += (
            SECTION_BASE_TOKENS + SUMMARY_TOKENS[level] + 900 * len(group) + 1_200 * len(group)
        )
    tokens += CLOSING_TOKENS
    calls = int(len(plan.packages) * PACKAGE_CALLS + 0.5) + 1 + len(groups) + 1
    return tokens, calls


def _group_all(titles: list[str]) -> list[list[str]]:
    groups: list[list[str]] = [[] for _ in SECTION_GROUPS]
    for title in titles:
        for index, prefixes in enumerate(SECTION_GROUPS):
            if any(title.startswith(p) for p in prefixes):
                groups[index].append(title)
                break
        else:
            groups[-1].append(title)
    return [g for g in groups if g]


def _level_all(group: list[str]) -> str:
    for index, prefixes in enumerate(SECTION_GROUPS):
        if any(group[0].startswith(p) for p in prefixes):
            return GROUP_LEVELS[index]
    return "concepts"


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", checks.fold(text)) if len(w) > 2}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 20] + "\n… (kısaltıldı)"


def _named_documents(root: Path) -> list[Path]:
    """Markdown files under `docs/` whose name says plan, decision or design, in path order."""
    found = sorted(
        folder / name
        for folder, _, names in links.walk(root / "docs")
        for name in names
        if name.endswith(".md")
    )
    wanted = r"plan|karar|decision|adr|mimari|architecture|tasarim|design"
    return [
        p
        for p in found
        if re.search(wanted, checks.fold(p.name)) and DOC not in p.relative_to(root).as_posix()
    ]


class DesignGuide:
    """Durum makinesi; model çağırmaz. Bir `Agent.run` görevi boyunca yaşar."""

    def __init__(
        self,
        root: Path,
        *,
        request: str,
        skill: Skill,
        ask_tool: bool,
        agents_md_loaded: bool = True,
        today: date | None = None,
        python: str | None = None,
        pdf: bool = False,
        texts: GuideTexts | None = None,
        ask: bool = False,
        attended: bool = True,
    ) -> None:
        self.texts = texts or DEFAULT_TEXTS
        self.ask_mode = ask  # `/design --ask`: the old interview before the document
        self.attended = attended  # somebody can answer (not -p, not eval)
        self.root = root.resolve()
        self.state_dir = state_dir_for(self.root)
        self.request = request
        self.skill = skill
        self.ask_tool = ask_tool
        self.agents_md_loaded = agents_md_loaded
        self.today = today or date.today()
        self.day = self.today.isoformat()
        self.python = python or find_python()
        self.pdf = pdf
        self.script = skill.folder / "scripts" / "archdoc.py"
        self.template_path = skill.folder / "references" / "arc42-template.md"
        self.stage: Stage = "facts"
        self.facts = ""
        self.type_name = "unknown"
        self.type_info: dict[str, Any] = {"type": "unknown", "secondary": [], "signals": []}
        self.must_read: list[str] = []
        self.read_paths: set[str] = set()
        self.structure: dict[str, Any] = {}
        self.plan = Plan((), 0)
        self.summaries: list[PackageRead] = []
        self.readme_days: int | None = None
        self.model_calls = 0
        self.tokens: int | None = None
        self.job_tokens = 0
        self.sections_total = SECTION_COUNT
        self.job_calls = 0
        self.estimate = (0, 0)  # tokens, model calls
        self.limit = 0  # tokens; past this the run stops and keeps what it has
        self.stop_reason = ""
        self.sections_done: set[str] = set()
        self._retries: dict[str, int] = {}  # section title -> rewrites it had (at most one)
        self._overrun: tuple[int, int] | None = None  # (used, estimate) waiting for the user
        self._soft_ok = False  # the user said go on past the estimate
        self._head: str | None = None  # git HEAD, read once
        self.resume_note = ""  # why a half document could not be continued
        self._package_reads: dict[int, PackageRead] = {}
        self._cache: dict[str, str] = {}  # card, summaries and digest of an earlier run (resume)
        self._open_items: list[OpenItem] = []
        self._open_pos = 0
        self._open_offered = False
        self._folded: list[str] = []
        self._basis_files = 0  # files read when the card was accepted
        self.card = Card()
        self.story_status = "unanswered"
        self.story_text: str | None = None
        self.ledger: list[LedgerEntry] = []
        self.queue: list[Gap] = []
        self.asked_total = 0
        self.stopped = False
        self.round = 0
        self.check_status = ""
        self.check_errors: list[str] = []
        self.remaining: list[str] = []
        self.render_path: str | None = None
        self.render_error = ""
        self.scope_violations: list[str] | None = []
        self.notes: list[Note] = []  # recorded while a tool call is checked (degrade)
        self._asking: str | None = None
        self._pending: tuple[int, checks.Asked] | None = None
        self._rejects: dict[str, int] = {}
        self._reprompts = {"story": 0, "fill": 0}
        self._git_before: dict[str, str] | None = None
        self._story_pending: str | None = None
        self._gen_snapshot: dict[str, str] = {}
        self._views = checks.required_views(self.type_name)
        self._stage_started = time.perf_counter()
        self._started = self._stage_started
        self._stage_seconds: dict[str, float] = {}
        self._events: list[dict[str, str]] = []
        self._template_text: str | None = None

    # --- small helpers ----------------------------------------------------------------------

    @property
    def template(self) -> str:
        if self._template_text is None:
            try:
                self._template_text = self.template_path.read_text(encoding="utf-8")
            except OSError:
                self._template_text = ""
        return self._template_text

    @property
    def doc_path(self) -> Path:
        return self.root / DOC

    def _read_doc(self) -> str:
        return self.doc_path.read_text(encoding="utf-8")

    def _write_doc(self, text: str) -> None:
        self.doc_path.parent.mkdir(parents=True, exist_ok=True)
        self.doc_path.write_text(text, encoding="utf-8", newline="\n")

    def _answered_rows(self) -> dict[int, str]:
        """Interview row number -> date, for the rows the user really answered."""
        return {n: e.day for n, e in enumerate(self.ledger, 1) if e.status == "answered"}

    def _unanswered(self) -> int:
        return sum(1 for e in self.ledger if e.status != "answered")

    def _move(
        self,
        notes: list[Note],
        prompt: str | None = None,
        **flags: Any,
    ) -> Move:
        """A move whose prompt (if any) rides on the last note, so a log can rebuild it."""
        if prompt is not None and notes:
            last = notes[-1]
            last.data = {**(last.data or {}), "prompt": prompt}
        return Move(notes=notes, prompt=prompt, **flags)

    def _goto(self, stage: Stage, summary: str, **data: Any) -> Note:
        now = time.perf_counter()
        key = self.stage
        self._stage_seconds[key] = self._stage_seconds.get(key, 0.0) + now - self._stage_started
        self._stage_started = now
        self.stage = stage
        payload = {"stage": stage, **data}
        self._events.append({"stage": stage, "summary": summary})
        self._save()
        return Note("stage", summary, payload)

    def drain(self) -> list[Note]:
        found, self.notes = self.notes, []
        return found

    def _head_commit(self) -> str:
        if self._head is None:
            try:
                done = subprocess.run(
                    [git_program(), *safe_git_args(self.root), "rev-parse", "HEAD"],
                    cwd=self.root,
                    env=git_environment(),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self._head = done.stdout.decode().strip() if done.returncode == 0 else ""
            except (OSError, subprocess.SubprocessError):
                self._head = ""
        return self._head

    @staticmethod
    def _hand_edited(doc: str, title: str, saved: str | None) -> bool:
        """The section's text is not what the guide wrote (kept as it is on resume)."""
        section = sections.find(doc, title)
        if section is None or saved is None:
            return False
        body = sections.body_of(doc, section)
        return hashlib.sha1(body.encode("utf-8")).hexdigest() != saved

    def _section_hashes(self) -> dict[str, str]:
        """Fingerprint of every section the guide wrote, to see a hand edit on resume."""
        if not self.sections_done or not self.doc_path.is_file():
            return {}
        doc = self._read_doc()
        found: dict[str, str] = {}
        for title in self.sections_done:
            section = sections.find(doc, title)
            if section is not None:
                body = sections.body_of(doc, section)
                found[title] = hashlib.sha1(body.encode("utf-8")).hexdigest()
        return found

    def _save(self) -> None:
        state = {
            "stage": self.stage,
            "type": self.type_info,
            "must_read": self.must_read,
            "packages": [
                {
                    "id": r.plan.id,
                    "files": list(r.files),
                    "summary": r.summary.does,
                    "known": r.summary.known,
                }
                for r in self.summaries
            ],
            "readme_days": self.readme_days,
            "incomplete": self.stage != "done" or bool(self.stop_reason),
            "head": self._head_commit(),
            "section_hashes": self._section_hashes(),
            "stop_reason": self.stop_reason,
            "sections_done": sorted(self.sections_done),
            "resume": {
                "card": self._card_text() if self.card.found or "card" in self._cache else "",
                "summaries": self._summaries_text() if self.summaries or self._cache else "",
                "digest": self._digest(),
                "edges": self._edges(),
            },
            "tokens": (self.tokens or 0) + self.job_tokens,
            "story": {"status": self.story_status, "text": self.story_text},
            "ledger": [e.__dict__ for e in self.ledger],
            "asked": self.asked_total,
            "check": {"status": self.check_status, "errors": self.check_errors},
            "remaining": self.remaining,
            "stage_seconds": {k: round(v, 3) for k, v in self._stage_seconds.items()},
            "events": self._events,
        }
        try:
            folder = self.state_dir
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n"
            )
        except OSError:
            pass  # the state file is a measurement aid, never a reason to stop

    # --- subprocesses (the skill's stdlib script) -------------------------------------------

    def _run_blocking(self, cmd: list[str], label: str) -> tuple[int, str]:
        try:
            done = subprocess.run(
                cmd,
                cwd=self.root,
                env={**command_environment(), **NO_CURRENT_FOLDER},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=SCRIPT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ScriptFailed(f"{label}: {exc}") from exc
        return done.returncode, _decode(done.stdout, done.stderr, done.returncode)

    async def _run(self, *args: str) -> tuple[int, str]:
        """The skill's script in its own process; cancelling the task kills it (and, on Windows,
        the browser it started for a PDF). Its temp files go to a folder removed afterwards."""
        if self.python is None:
            raise ScriptFailed("no python interpreter found for the skill script")
        # -E: a PYTHONPATH entry of the project must not stand in for a standard module.
        cmd = [self.python, "-E", "-X", "utf8", str(self.script), *args]
        scratch = tempfile.mkdtemp(prefix="openhood-guide-")
        env = {
            **command_environment(),
            **NO_CURRENT_FOLDER,
            "TEMP": scratch,
            "TMP": scratch,
            "TMPDIR": scratch,
        }
        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=self.root,
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except NotImplementedError:  # an event loop without subprocess support
                return await asyncio.to_thread(self._run_blocking, cmd, args[0])
            except OSError as exc:
                raise ScriptFailed(f"{args[0]}: {exc}") from exc
            try:
                out, err = await asyncio.wait_for(proc.communicate(), SCRIPT_TIMEOUT)
            except TimeoutError as exc:
                await _kill_tree(proc)
                raise ScriptFailed(f"{args[0]}: timed out") from exc
            except BaseException:  # Esc cancels the task: do not leave the script running
                await _kill_tree(proc)
                raise
            return proc.returncode or 0, _decode(out, err, proc.returncode or 0)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    async def _git_snapshot(self) -> dict[str, str] | None:
        """Path (relative to the project) -> change signature of what git reports as changed or
        untracked under the project folder. The project may sit inside a larger repository: only
        its own paths count. None when git cannot tell (no repo, or a listing too long to trust,
        such as a home-folder repository without commits)."""

        def git(*args: str) -> bytes | None:
            try:
                done = subprocess.run(
                    [git_program(), *safe_git_args(self.root), *args],
                    cwd=self.root,
                    env=git_environment(),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            return done.stdout if done.returncode == 0 else None

        def run() -> dict[str, str] | None:
            prefix = git("rev-parse", "--show-prefix")
            listing = git("status", "--porcelain", "-z", "-uall", "--", ".")
            if prefix is None or listing is None:
                return None
            strip = prefix.decode("utf-8", "replace").strip()
            found: dict[str, str] = {}
            skip_next = False
            hashed = 0
            for part in listing.decode("utf-8", "replace").split("\0"):
                if skip_next:  # the origin path of a rename or copy
                    skip_next = False
                    continue
                if len(part) < 4:
                    continue
                skip_next = part[0] in "RC" or part[1] in "RC"
                path = part[3:]
                if strip and path.startswith(strip):
                    path = path[len(strip) :]
                if len(found) >= MAX_SNAPSHOT_FILES:
                    return None
                signature, did_hash = _signature(self.root / path, hashed < MAX_HASHED_FILES)
                hashed += did_hash
                found[path] = signature
            return found

        return await asyncio.to_thread(run)

    # --- entry: offer, S0 --------------------------------------------------------------------

    async def start(self, *, offer: bool) -> Move:
        try:
            if offer:
                self._asking = "offer"
                return Move(
                    question=Ask("offer", self.texts.offer, self.texts.offer_options),
                )
            return await self.open()
        except Exception as exc:
            return self._crash(exc)

    async def open(self) -> Move:
        """S0: facts and type by the harness, then the S1 prompt."""
        if not _inside(self.root / DOC, self.root):  # a link or junction must not lead elsewhere
            return self._stop([], f"{DOC} leads outside the project (a link or junction)")
        state = doc_state(self.root)
        if state == "empty":  # an empty file would keep `write` from using the template
            self.doc_path.unlink()
        if state == "filled":
            resumed = await self._resume()
            if resumed is not None:
                return resumed
            why = f" ({self.resume_note})" if self.resume_note else ""
            return self._stop(
                [],
                f"{DOC} already exists and the guided update path is not implemented yet{why}; "
                "nothing was changed. Ask the user to move or delete it for a fresh guided run, "
                "or continue without the guide",
            )
        try:
            code, facts = await self._run("facts", ".")
            if code != 0:
                return self._skip(f"facts exit code {code}")
            code, typed = await self._run("type", ".")
            if code != 0:
                return self._skip(f"type exit code {code}")
            self.type_info = json.loads(typed.strip().splitlines()[-1])
        except (ScriptFailed, ValueError, IndexError) as exc:
            return self._skip(str(exc))
        self.facts = facts
        self.type_name = str(self.type_info.get("type", "unknown"))
        self._views = checks.required_views(self.type_name)
        try:  # the structure analysis is a bonus: without it the guide reads the usual files
            code, found = await self._run("structure", ".")
            self.structure = json.loads(found.strip().splitlines()[-1]) if code == 0 else {}
        except (ScriptFailed, ValueError, IndexError):
            self.structure = {}
        self.plan = reading_plan(self.structure)
        self.must_read = self._pick_reading()
        if not self.plan.packages:  # nothing analysable: one package made of the usual files
            start = tuple((rel, "document or entry") for rel in self.must_read)
            self.plan = Plan(
                (PackagePlan(".", "", "-", 0, 0, (), (), start),),
                self.plan.files,
                0,
                self.structure,
            )
        folders = tuple(
            str(p["path"]) for p in self.structure.get("projects", []) if p["path"] != "."
        )
        days = await asyncio.to_thread(readme_age, self.root, folders)
        self.readme_days = days if readme_is_stale(days) else None
        self._git_before = await self._git_snapshot()
        folder = self.state_dir
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "facts.txt").write_text(facts, encoding="utf-8", newline="\n")
            (folder / "type.json").write_text(
                json.dumps(self.type_info, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            (folder / "structure.json").write_text(
                json.dumps(self.structure, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
        except OSError:
            pass
        template_titles = checks.doc_headings(self.template)
        self.sections_total = len(template_titles) or SECTION_COUNT
        self.estimate = estimate_cost(self.plan, template_titles or None)
        self.limit = self.estimate[0] * BUDGET_FACTOR
        note = self._goto(
            "read",
            f"S0 olgular ve yapı analizi tamam ({self.type_name}, {self.plan.files} dosya) "
            f"→ tahmin ~{self.estimate[0] // 1000}k token, ~{self.estimate[1]} model çağrısı",
            type=self.type_name,
            packages=[p.id for p in self.plan.packages],
            skipped=self.plan.skipped,
            estimate={"tokens": self.estimate[0], "calls": self.estimate[1]},
        )
        if self.ask_tool and self.attended:
            self._asking = "budget"
            text = self.texts.budget(self.estimate[0], self.estimate[1], self.sections_total)
            return Move(notes=[note], question=Ask("budget", text, self.texts.budget_options))
        return self._start_reading([note])

    def _start_reading(self, notes: list[Note]) -> Move:
        """S1: one isolated job per package; their conversations never enter the main history."""
        total = len(self.plan.packages)
        jobs: list[Job] = []
        for index, pkg in enumerate(self.plan.packages):
            notes.append(
                Note(
                    "stage",
                    self.texts.progress(index + 1, total, pkg.label),
                    {"package": pkg.id, "index": index + 1, "total": total},
                )
            )
            jobs.append(self._package_job(index, pkg, total))
        return Move(notes=notes, jobs=jobs)

    def _package_job(self, index: int, pkg: PackagePlan, total: int) -> Job:
        outlines = dict(pkg.outlines)
        given: list[str] = []
        blocks: list[str] = []
        for rel, why in pkg.start_files:
            shown, count = skim(self.root, rel, outlines.get(rel, ()))
            if shown:
                given.append(rel)
                blocks.append(f"### {rel} ({count} lines; {why})\n{shown}")
        files_text = "\n\n".join(blocks) or "(no start files: choose yourself)"
        docs = ""
        if pkg.id == ".":
            docs = " These are documents and entry files: read them, then summarise the project."
        prompt = R_PROMPT.format(
            request=self.request,
            index=index + 1,
            total=total,
            name=pkg.id,
            lang=pkg.lang,
            files=pkg.files,
            lines=pkg.lines,
            uses=", ".join(pkg.uses) or "none",
            used_by=", ".join(pkg.used_by) or "none",
            facts=package_facts(pkg),
            given_files=files_text,
            outlines="".join(
                f"Outline of {f}: {' | '.join(items[:30])}\n" for f, items in pkg.outlines
            ),
            cap=3,
            docs=docs,
            all=", ".join(p.id for p in self.plan.packages),
            language=LANGUAGE_LINE,
        )

        def check(text: str, result: JobResult) -> str | None:
            problems = checks.summary_problems(
                checks.parse_package_summary(text), len(result.files) + len(given)
            )
            if not problems:
                return None
            return R_REPROMPT.format(name=pkg.id, violations="; ".join(problems))

        return Job(
            id=f"pkg:{index}",
            kind="package",
            label=pkg.label,
            system=READ_SYSTEM,
            prompt=prompt,
            max_steps=1,  # one round of extra reads at most, then the answer
            read_cap=3,
            check=check,
            data={"index": index, "given": given},
        )

    def _skip(self, reason: str) -> Move:
        self.stage = "done"
        prompt = SKIPPED.format(reason=reason, skill=render_skill(self.skill, self.root))
        note = Note("skip", f"S0 çalışmadı ({reason}); skill göreve gömüldü")
        return self._move([note], prompt, abort=True)

    def _pick_reading(self) -> list[str]:
        root = self.root
        found: list[str] = []

        def add(path: Path | None) -> None:
            if path is None:
                return
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                return
            if not secure_fs.is_regular(root, rel):
                return
            if rel not in found:
                found.append(rel)

        readmes = sorted(p for p in root.glob("README*") if p.is_file())
        add(readmes[0] if readmes else None)
        if not self.agents_md_loaded:
            add(next((p for p in (root / "AGENTS.md", root / "CLAUDE.md") if p.is_file()), None))
        for p in _named_documents(root)[:2]:
            add(p)
        add(self._entry_file())
        for path in project_documents(root, 3):
            add(path)
        for name in ("pyproject.toml", "package.json", "pom.xml", "Cargo.toml", "go.mod"):
            if (root / name).is_file():
                add(root / name)
                break
        return found[:6]

    def _entry_file(self) -> Path | None:
        ranked = entry_candidates(self.root, self.facts)
        return ranked[0] if ranked else None

    # --- tool gate ---------------------------------------------------------------------------

    def allows(self, call: ToolCall) -> str | None:
        """None = allowed; text = why the call is refused (it goes back to the model)."""
        allowed = ALLOWED.get(self.stage, frozenset())
        if call.name not in allowed:
            names = ", ".join(sorted(allowed)) or "none"
            return (
                f"[design_guide] {call.name} is not available in this stage "
                f"({STAGE_LABELS.get(self.stage, self.stage)}). Available now: {names}."
            )
        args = _arguments(call)
        if call.name in {"write_file", "edit_file"} and not self._is_doc(args.get("path")):
            return f"[design_guide] Only {DOC} may be written; {args.get('path')!r} is refused."
        if call.name == "skill" and (args.get("name") != SKILL_NAME or not args.get("file")):
            return (
                f"[design_guide] The skill text is not loaded in a guided run (the stage prompts "
                f"carry what you need); only a supporting file of {SKILL_NAME} may be read "
                f"(name={SKILL_NAME!r}, file=...), for example references/arc42-template.md."
            )
        if call.name == "ask_user":
            return self._gate_question(call)
        return None

    def _is_doc(self, path: object) -> bool:
        if not isinstance(path, str) or not path.strip():
            return False
        raw = Path(path)
        if ".." in raw.parts:
            return False
        target = raw if raw.is_absolute() else self.root / raw
        try:
            relative = target.relative_to(self.root)
        except ValueError:
            try:
                relative = target.resolve().relative_to(self.root)
            except (ValueError, OSError):
                return False
        walk = self.root
        for part in relative.parts:  # a link anywhere on the way is refused
            walk = walk / part
            if walk.is_symlink() or walk.is_junction():
                return False
        try:
            return target.resolve() == (self.root / DOC).resolve()
        except OSError:
            return False

    def _gate_question(self, call: ToolCall) -> str | None:
        from openhood.tools.ask_user import question_of  # not at import: copy.py loads this module

        params = question_of(call)
        if params is None:
            return None  # the tool reports its own parameter error
        asked = checks.parse_question(params.question, params.options)
        if self.stopped or self.asked_total >= QUESTION_BUDGET or not self.queue:
            return self._reject(
                asked.slot,
                [
                    "the interview is over (budget used, the user stopped, or no open topic left): "
                    'reply "GÖRÜŞME BİTTİ"'
                ],
                count=False,
            )
        problems = list(asked.problems)
        index = next((i for i, g in enumerate(self.queue) if g.slot == asked.slot), None)
        if asked.slot and index is None:
            open_slots = ", ".join(dict.fromkeys(f"[{g.slot}]" for g in self.queue))
            problems.append(
                f"[{asked.slot}] is not an open topic: the card, the user or a document already "
                f"answered it, or it was asked. Open topics: {open_slots}"
            )
        if problems:
            return self._reject(asked.slot, problems)
        assert index is not None
        self._pending = (index, asked)
        return None

    def question_why(self, question: str) -> str:
        """One line saying why the model's question is asked (shown apart from the question)."""
        slot = checks.parse_question(question, ()).slot
        return self.texts.why(slot) if slot else ""

    def _reject(self, slot: str, problems: list[str], *, count: bool = True) -> str:
        if count:
            self._rejects[slot] = self._rejects.get(slot, 0) + 1
            if self._rejects[slot] >= 2 and any(g.slot == slot for g in self.queue):
                self._degrade(slot)
        return (
            "[design_guide] Question rejected (it does not use the question budget): "
            + "; ".join(problems)
            + ". Ask again in the form: [topic] question in product language "
            "(no code names); 2-4 options."
        )

    def _degrade(self, slot: str) -> None:
        kept: list[Gap] = []
        for gap in self.queue:
            if gap.slot == slot:
                self.ledger.append(LedgerEntry(slot, gap.question, None, "open", self.day))
            else:
                kept.append(gap)
        self.queue = kept
        self.notes.append(Note("degrade", f"[{slot}] iki kez reddedildi: Açık soru olacak"))

    # --- interview answers (the agent asks the user, then calls these) ------------------------

    def question_options(self, options: tuple[str, ...]) -> tuple[str, ...]:
        """What the user sees: the model's options plus the harness's own skip entry."""
        kept = tuple(o for o in options if checks.classify_answer(o) is not None)
        return (*kept, self.texts.skip_option)

    def answer(self, question: str, reply: str | None) -> ToolOutput:
        """Result of an `ask_user` call that the gate accepted."""
        assert self._pending is not None
        index, asked = self._pending
        self._pending = None
        gap = self.queue[index]
        for skipped in self.queue[:index]:  # the model went past these topics
            self.ledger.append(LedgerEntry(skipped.slot, skipped.question, None, "open", self.day))
        self.queue = self.queue[index + 1 :]
        stop = checks.wants_stop(reply, yes_no=checks.is_yes_no(asked.options))
        skipped_option = reply is not None and checks.fold(reply) == checks.fold(
            self.texts.skip_option
        )
        answer = None if skipped_option or stop else checks.classify_answer(reply)
        self.asked_total += 1
        number = len(self.ledger) + 1
        self.ledger.append(
            LedgerEntry(
                gap.slot,
                asked.body,
                answer,
                "answered" if answer else "unanswered",
                self.day,
            )
        )
        if stop:
            self._close_interview("kullanıcı görüşmeyi bitirdi")
        last = self.asked_total >= QUESTION_BUDGET or not self.queue
        if answer:
            text = (
                f"The user answered: «{answer}». Write it into the document without changing its "
                f"meaning and end the sentence with (kullanıcı #{number}, {self.day})."
            )
        else:
            text = NO_ANSWER
        if stop:
            text += ' The user wants no more questions: reply "GÖRÜŞME BİTTİ" now.'
        elif last:
            text += ' That was the last question: reply "GÖRÜŞME BİTTİ".'
        return ToolOutput(
            text,
            summary="cevap" if answer else "cevap yok",
            details={"answered": answer is not None, "question": question},
        )

    def _close_interview(self, why: str) -> None:
        self.stopped = True
        for gap in self.queue:
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
        self.queue = []
        self.notes.append(Note("degrade", f"görüşme bitti ({why}); kalan boşluklar Açık soru"))

    def saw(self, call: ToolCall, result: ToolResult, details: dict[str, Any]) -> None:
        """Reading ledger: which files the model read (the story card checks it)."""
        if result.is_error:
            return
        if call.name == "read_file":
            path = _arguments(call).get("path")
            if isinstance(path, str):
                self.read_paths.add(self._norm(path))

    def _norm(self, path: str) -> str:
        raw = Path(path)
        target = raw if raw.is_absolute() else self.root / raw
        try:
            return target.resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError):
            return path.replace("\\", "/")

    # --- reply handlers ----------------------------------------------------------------------

    async def receive(self, reply: str | None) -> Move:
        """The user's answer to a question the harness asked (`Move.question`)."""
        kind, self._asking = self._asking, None
        try:
            if kind == "offer":
                if reply is not None and not checks.fold(reply).strip().startswith(("hayir", "no")):
                    return await self.open()
                note = Note("skip", "kullanıcı rehberi reddetti; normal devam")
                return Move(notes=[note], abort=True, declined=True)
            if kind == "budget":
                go = reply is not None and checks.fold(reply).strip() in {
                    checks.fold(self.texts.budget_options[0]).strip(),
                    "evet",
                    "yes",
                    "devam",
                }
                if go:
                    return self._start_reading([])
                self.stage = "done"
                note = Note("skip", "kullanıcı tahmini maliyeti onaylamadı: rehber başlamadı")
                return Move(notes=[note], done=True)
            if kind == "overrun":
                return await self._overrun_answered(reply)
            if kind == "story_fix":
                return await self._story_continue("corrected", checks.classify_answer(reply))
            if kind == "open_list":
                return self._open_list_answered(reply)
            if kind == "open_answer":
                return await self._open_answered(reply)
            return await self._story_received(reply)
        except Exception as exc:
            return self._crash(exc)

    async def tick(self, step: int, cap: int) -> Move | None:
        """Called before each model step of the main conversation (counted for the report)."""
        self.model_calls += 1
        return None

    def add_usage(self, usage: Any) -> None:
        """Tokens of one model reply (input plus output), for the closing report."""
        total = (getattr(usage, "input_tokens", None) or 0) + (
            getattr(usage, "output_tokens", None) or 0
        )
        if total:
            self.tokens = (self.tokens or 0) + total

    async def advance(self, final_text: str) -> Move:
        """The model stopped calling tools: judge the stage, move on, or ask once more."""
        try:
            if self.stage == "story":
                return await self._advance_story(final_text)
            if self.stage == "interview":
                return await self._leave_interview()
            if self.stage in {"read", "fill", "check", "fold"}:  # the jobs own these stages
                return self._stop([], f"the model answered in the {self.stage} stage")
            self._save()
            offer = self._offer_open_list()
            if offer is not None:
                return offer
            return Move(
                notes=[Note("done", "rehber bitti", {"check": self.check_status})], done=True
            )
        except Exception as exc:  # the guide must never take the task down with it
            return self._crash(exc)

    def _crash(self, exc: Exception) -> Move:
        self.stage = "done"
        reason = f"unexpected error {type(exc).__name__}: {exc}"
        note = Note("skip", f"rehber durdu: {type(exc).__name__}: {exc}")
        return self._move([note], STOPPED.format(reason=reason))

    # S1 -------------------------------------------------------------------------------------

    def _summaries_text(self, level: str = "full") -> str:
        """Package summaries for a prompt: `brief` (what it does), `concepts` (plus its ideas)
        or `full` (plus surface, dependencies and sources)."""
        if not self.summaries and "summaries" in self._cache:
            return self._cache["summaries"]
        blocks: list[str] = []
        for read in self.summaries:
            s = read.summary
            if not s.known:
                blocks.append(f"- {read.plan.id}: not summarised")
                continue
            line = f"- {read.plan.id}: {_clip(s.does, 300)}"
            if level in {"concepts", "full"}:
                line += f" Concepts: {_clip('; '.join(s.concepts) or '-', 300)}."
            if level == "full":
                line += (
                    f" Surface: {_clip(s.surface or '-', 500)}. Depends on: "
                    f"{', '.join(s.depends) or '-'}. Read: {', '.join(read.files[:6]) or '-'}"
                )
            blocks.append(line)
        return "\n".join(blocks)

    def _edges(self) -> str:
        """The component dependency lines of the facts: the only calls a diagram may show."""
        if not self.facts and "edges" in self._cache:
            return self._cache["edges"]
        part = self.facts.split("## Bileşenler ve bağımlılıklar", 1)[-1].split("\n## ", 1)[0]
        lines = [ln for ln in part.splitlines() if ln.startswith("- ")]
        return _clip("\n".join(lines), 2_500) if "## Bileşenler" in self.facts else ""

    def _digest(self) -> str:
        if not self.structure and "digest" in self._cache:
            return self._cache["digest"]
        return structure_digest(self.structure) if self.structure else ""

    def _begin_story(self, notes: list[Note]) -> Move:
        notes.append(
            self._goto(
                "story",
                f"S1 {len(self.summaries)} paket özeti tamam → hikâye kartı",
                files=len(self.read_paths),
            )
        )
        readme = ""
        if self.readme_days is not None:
            readme = (
                f"The README is {self.readme_days} days older than the latest code change: "
                "treat it as a weak hint and say so on the Çelişki line when it is wrong.\n"
            )
        prompt = C_PROMPT.format(
            request=self.request,
            summaries=self._summaries_text("full"),
            digest=_clip(self._digest(), MAX_FACTS_CHARS),
            type=self.type_name,
            signals=", ".join(str(s) for s in self.type_info.get("signals", [])) or "none",
            readme=readme,
            language=LANGUAGE_LINE,
        )
        return self._move(notes, prompt)

    async def _advance_story(self, text: str) -> Move:
        card = checks.parse_card(text)
        problems = checks.card_problems(card, self.root)
        if problems and self._reprompts["story"] < REPROMPTS:
            self._reprompts["story"] += 1
            note = Note(
                "reprompt", f"S1 kart kabul edilmedi: {len(problems)} sorun", {"problems": problems}
            )
            return self._move([note], C_REPROMPT.format(violations="; ".join(problems)))
        notes: list[Note] = []
        if problems:
            notes.append(Note("degrade", "S1 kartın bozuk alanları (bilinmiyor) sayıldı"))
        self.card = checks.sanitize_card(card, self.root)
        self._basis_files = len(self.read_paths)
        if not self.ask_tool:
            self._open_all(self.card)
            return await self._build_skeleton(notes)
        self._asking = "story"
        notes.append(self._goto("interview", "S1 kart tamam → kullanıcıya gösteriliyor"))
        return Move(notes=notes, question=self._story_ask())

    def _story_ask(self) -> Ask:
        card = self.card

        def show(tagged: checks.Tagged) -> str:
            return tagged.text if tagged.kind not in {"bilinmiyor", ""} else "?"

        said = card.type.text
        proposed = (
            said if card.type.kind not in {"kod", "bilinmiyor"} and said != self.type_name else None
        )
        conflict = card.conflict.text if card.conflict.kind not in {"bilinmiyor", ""} else ""
        view = StoryView(
            show(card.purpose),
            show(card.user),
            show(card.flow),
            show(card.constraint),
            self.type_name,
            proposed or None,
            packages=tuple(r.plan.label for r in self.summaries if r.summary.known),
            unreadable=tuple(r.plan.label for r in self.summaries if not r.summary.known),
            skipped_packages=self.plan.skipped,
            files_read=self._basis_files,
            modules=self.plan.files,
            readme_days=self.readme_days,
            conflict=conflict,
        )
        return Ask("story", self.texts.story(view), self.texts.story_options)

    def _open_all(self, card: Card) -> None:
        """No interview (no ask tool): every gap is an open question."""
        for gap in checks.compute_gaps(card, confirmed=False):
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))

    # S2 -------------------------------------------------------------------------------------

    async def _story_received(self, reply: str | None) -> Move:
        partial = self.texts.story_options[1:2]  # "correct it"; the last option skips
        verdict, text = checks.story_verdict(reply, partial)
        if verdict == "corrected" and text is None:  # "partly / wrong" picked, nothing written
            self._asking = "story_fix"
            return Move(question=Ask("story_fix", self.texts.story_fix, ()))
        return await self._story_continue(verdict, text)

    async def _story_continue(self, verdict: str, text: str | None) -> Move:
        self.story_status, self.story_text = verdict, text
        self.asked_total = 1
        story_q = self.texts.story_row
        if verdict == "unanswered":
            self.ledger.append(LedgerEntry("hikâye", story_q, None, "unanswered", self.day))
        else:
            shown = "Doğru" if verdict == "confirmed" else (text or "Kart doğru değil")
            self.ledger.append(LedgerEntry("hikâye", story_q, shown, "answered", self.day))
        confirmed = verdict == "confirmed"
        every = checks.compute_gaps(self.card, confirmed=confirmed)
        for gap in every:
            if not gap.ask:  # same source as an asked topic: never asked, never lost
                self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
        gaps = [g for g in every if g.ask]
        if not self.ask_mode:  # the default: no interview; what the code cannot say stays open
            for gap in gaps:
                self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
            self._save()
            return await self._build_skeleton(
                [Note("stage", f"hikâye onayı: {verdict}", {"story": verdict, "gaps": 0})]
            )
        room = max(QUESTION_BUDGET - self.asked_total, 0)
        self.queue, cut = gaps[:room], gaps[room:]
        for gap in cut:
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
        listing = "; ".join(
            f"[{g.slot}]" + (f" {g.subject}" if g.subject else "") for g in self.queue
        )
        story = {
            "confirmed": "confirmed: the card is right (interview row 1; card sentences may carry "
            f"(kullanıcı #1, {self.day})).",
            "corrected": f"corrected (overrides the card): «{text}»"
            if text
            else "the card is wrong; no details were given.",
            "unanswered": "no answer.",
        }[verdict]
        notes = [
            Note("stage", f"hikâye onayı: {verdict}", {"story": verdict, "gaps": len(self.queue)})
        ]
        self._save()
        if not self.queue:
            return await self._leave_interview(notes)
        prompt = S2_PROMPT.format(
            story=story,
            budget=len(self.queue),
            gaps=listing,
            language=LANGUAGE_LINE,
        )
        return self._move(notes, prompt)

    async def _leave_interview(self, notes: list[Note] | None = None) -> Move:
        for gap in self.queue:
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
        self.queue = []
        return await self._build_skeleton(notes or [])

    # S3 -------------------------------------------------------------------------------------

    def _interview_rows(self) -> list[list[str]]:
        rows: list[list[str]] = []
        for number, e in enumerate(self.ledger, 1):
            answer = e.answer if e.status == "answered" and e.answer else "— (cevap yok)"
            rows.append(
                [str(number), e.slot, e.question, answer, e.day if e.status != "open" else "—"]
            )
        return rows

    async def _build_skeleton(self, notes: list[Note], *, prompt: bool = True) -> Move:
        label = "S2 görüşme bitti" if self.ask_mode else "kart onaylandı"
        notes.append(self._goto("skeleton", f"{label} → S3 iskelet"))
        try:
            code, out = await self._run("write", DOC, ".")
        except ScriptFailed as exc:
            code, out = 1, str(exc)
        if code != 0:
            return self._stop(notes, f"iskelet kurulamadı (write çıkış kodu {code}): {out[:300]}")
        doc = checks.add_view_headings(self._read_doc(), self._views)
        doc = checks.set_interview_block(doc, self._interview_rows())
        self._write_doc(doc)
        absent = checks.missing_headings(doc, self.template)
        if absent:
            return self._stop(notes, f"iskelette şablon başlıkları eksik: {', '.join(absent)}")
        self._gen_snapshot = checks.gen_bodies(doc)
        notes.append(self._goto("fill", "S3 iskelet tamam → S4 doldurma (bölüm bölüm)"))
        if not prompt:
            return self._move(notes)
        jobs = self._section_jobs([s.title for s in sections.sections(doc)])
        return Move(notes=notes, jobs=jobs)

    def _stop(self, notes: list[Note], reason: str) -> Move:
        self.stage = "done"
        notes.append(Note("skip", f"rehber durdu: {reason}"))
        return self._move(notes, STOPPED.format(reason=reason))

    def _user_refs(self) -> dict[int, str]:
        """Interview row -> the text a `(kullanıcı #N)` sentence must be made of: the answer and
        its question, and for the confirmed (or corrected) story card the card itself."""
        refs: dict[int, str] = {}
        for number, e in enumerate(self.ledger, 1):
            if e.status != "answered":
                continue
            text = f"{e.question} {e.answer or ''}"
            if e.slot == "hikâye":
                text += f" {self._card_text()} {self.story_text or ''}"
            refs[number] = text
        return refs

    def _owns(self, slot: str, titles: list[str] | None) -> bool:
        if titles is None:
            return True
        prefix = SLOT_SECTION.get(slot, "1.")
        return any(t.startswith(prefix) for t in titles)

    def _ledger_text(self, titles: list[str] | None = None) -> str:
        """The interview rows a job needs: every answered one (tags), and the open ones of the
        sections it writes (each question is written once, by its owner section)."""
        lines: list[str] = []
        for number, e in enumerate(self.ledger, 1):
            if e.status != "answered" and not self._owns(e.slot, titles):
                continue
            if e.status == "answered":
                what = f"answered «{e.answer}» -> tag (kullanıcı #{number}, {e.day})"
            elif e.status == "unanswered":
                what = f'asked, no answer -> write "Açık soru: {e.question}"'
            else:
                what = f'not asked -> write "Açık soru: {e.question}"'
            lines.append(f"{number}. [{e.slot}] {what}")
        return "\n".join(lines) or "(no interview)"

    def _card_text(self) -> str:
        if not self.card.found and "card" in self._cache:
            return self._cache["card"]
        c = self.card

        def line(label: str, t: checks.Tagged) -> str:
            return f"{label}: {t.render()}"

        rows = [
            line("Amaç", c.purpose),
            line("Kullanıcı", c.user),
            line("Ana akış", c.flow),
            line("Kısıt", c.constraint),
            f"Tür: {self.type_name}",
        ]
        rows += [f"Karar: {d.text} — neden: {d.why.render()}" for d in c.decisions]
        rows += [f"Terim: {t.name} — {t.meaning.render()}" for t in c.terms]
        return "\n".join(rows)

    def _correction(self) -> str:
        if self.story_text:
            return f"User correction of the card (overrides it): «{self.story_text}»\n"
        if self.story_status == "confirmed":
            return (
                "The user confirmed the card: its sentences may carry "
                f"(kullanıcı #1, {self.day}).\n"
            )
        return ""

    def _group_titles(self, titles: list[str]) -> list[list[str]]:
        """The sections to write, in the document's order, as the groups that share one job."""
        groups: list[list[str]] = [[] for _ in SECTION_GROUPS]
        for title in titles:
            for index, prefixes in enumerate(SECTION_GROUPS):
                if any(title.startswith(p) for p in prefixes):
                    groups[index].append(title)
                    break
            else:
                groups[-1].append(title)
        return [g for g in groups if g]

    def _level_of(self, titles: list[str]) -> str:
        for index, prefixes in enumerate(SECTION_GROUPS):
            if any(titles[0].startswith(p) for p in prefixes):
                return GROUP_LEVELS[index]
        return "concepts"

    def _group_job(
        self, titles: list[str], problems: dict[str, list[str]] | None = None
    ) -> Job | None:
        """One job, one answer, no tools: the given sections written from the notes."""
        doc = self._read_doc()
        blocks: list[str] = []
        found: list[str] = []
        notes: list[str] = []
        for title in titles:
            section = sections.find(doc, title)
            if section is None:
                continue
            masked, _ = sections.mask(sections.body_of(doc, section))
            blocks.append(f"<<<SECTION {title}\n{masked.strip(chr(10))}\nSECTION>>>")
            found.append(title)
            if problems and problems.get(title):
                notes.append(
                    f"Fix exactly these problems of the current text of {title}:\n"
                    + "\n".join(f"- {x}" for x in problems[title][:MAX_LISTED])
                )
        if not found:
            return None
        level = self._level_of(found)
        diagrams = any(t.startswith(("Bu doküman", "0.", "5.", "6.")) for t in found)
        edges = EDGES_NOTE.format(edges=self._edges()) if diagrams and self._edges() else ""
        wide = level == "full" or any(t.startswith("7.") for t in found)
        views = ", ".join(
            f"{v.number} {v.title}: {v.hint}"
            for v in self._views
            if any(t.startswith(v.number.split(".")[0] + ".") for t in found)
        )
        prompt = SECTION_PROMPT.format(
            title=" + ".join(found),
            request=self.request,
            ledger=self._ledger_text(found),
            correction=self._correction(),
            card=self._card_text(),
            summaries=self._summaries_text(level),
            digest=_clip(self._digest(), 3_000 if wide else 1_200),
            edges=edges,
            views=views or "none",
            rules=FILL_RULES,
            tags=TAG_RULES,
            sections="\n".join(blocks),
            problems="\n".join(notes) + ("\n" if notes else ""),
            language=LANGUAGE_LINE,
        )
        return Job(
            id=f"sec:{found[0]}",
            kind="section",
            label=" + ".join(t.split(" ", 1)[0] for t in found),
            system=SECTION_SYSTEM,
            prompt=prompt,
            tools=frozenset(),
            max_steps=0,
            read_cap=0,
            data={"titles": found},
        )

    def _section_jobs(
        self, titles: list[str], problems: dict[str, list[str]] | None = None
    ) -> list[Job]:
        """Jobs for these sections (those already written are skipped). A rewrite (`problems`)
        is allowed once per section; later problems are left in the document."""
        if problems:
            wanted = [t for t in titles if self._retries.get(t, 0) < 1]
            for title in wanted:
                self._retries[title] = self._retries.get(title, 0) + 1
        else:
            wanted = [t for t in titles if t not in self.sections_done]
        jobs = [self._group_job(group, problems) for group in self._group_titles(wanted)]
        return [job for job in jobs if job is not None]

    # S4 / S5 --------------------------------------------------------------------------------

    def honesty(self, doc: str) -> list[Violation]:
        found = [
            Violation(
                "blocks", 0, "", f"generated block `{name}` was edited: leave gen blocks alone"
            )
            for name in checks.changed_blocks(self._gen_snapshot, doc)
        ]
        found += checks.view_violations(doc, self._views)
        stats = checks.tag_stats(doc, self.template)
        if stats.ratio < TAG_RATIO_MIN:
            found.append(
                Violation(
                    "tags",
                    0,
                    "",
                    f"source-tag ratio {stats.ratio:.0%} is below {TAG_RATIO_MIN:.0%}: "
                    f"{len(stats.untagged)} paragraph(s), item(s) or row(s) end without a tag",
                )
            )
            found += [
                Violation("tags", u.line, u.text, "ends without a source tag")
                for u in stats.untagged[:8]
            ]
        found += checks.scan_forbidden(doc, self.root, self.template)
        found += [
            Violation(
                "Y2",
                line,
                text,
                f"(kullanıcı #{row}) sentence is not what the user said or confirmed in row {row}: "
                "write (çıkarım: path) instead",
            )
            for line, text, row in checks.unbacked_user_tags(doc, self._user_refs())
        ]
        found += checks.ledger_violations(
            doc, self._answered_rows(), self._unanswered(), self.template
        )
        found += [
            Violation("headings", 0, "", f"template heading missing: ## {h}")
            for h in checks.missing_headings(doc, self.template)
        ]
        return found

    async def _repair(self) -> list[str]:
        """Deterministic repairs: weaken a tag or show a gap; never add a claim."""
        done: list[str] = []
        doc = self._read_doc()
        if checks.changed_blocks(self._gen_snapshot, doc):
            code, _ = await self._run("write", DOC, ".")
            if code == 0:
                doc = checks.set_interview_block(self._read_doc(), self._interview_rows())
                self._gen_snapshot = checks.gen_bodies(doc)
                done.append("gen blokları yeniden üretildi")
        masked, blocks = sections.mask(doc)  # a tag inside generated text is the script's own
        masked, users = checks.repair_user_tags(masked, self._answered_rows())
        masked, loose = checks.repair_unbacked_user_tags(masked, self._user_refs())
        users += loose
        if users:
            done.append(f"{users} karşılıksız (kullanıcı) etiketi (çıkarım) yapıldı")
        masked, docs = checks.repair_doc_tags(masked, self.root)
        if docs:
            done.append(f"{docs} olmayan (belge) etiketi (çıkarım) yapıldı")
        doc = sections.unmask(masked, blocks)
        doc = self._fixed_lines(doc)
        protect = [_words(e.question) for e in self.ledger if e.status != "answered"]
        doc, trimmed = sections.trim_open(doc, protect)
        if trimmed:
            done.append(
                f"{trimmed} tekrar eden, fazla ya da insanın cevaplayamayacağı soru kaldırıldı"
            )
        diagrams = self._flow_diagrams()
        if diagrams:
            doc, added = sections.ensure_flow(doc, diagrams[0])
            if added:
                done.append("ana akış diyagramı gerçek import zincirinden üretildi")
        doc, empty = checks.fill_empty(doc)
        if empty:
            done.append(f"{empty} boş bölüme Açık soru yazıldı")
        self._write_doc(doc)
        return done

    def _fixed_lines(self, doc: str) -> str:
        """Lines the template owns (the version) go back as they were: the header holds the
        commit and date, nobody asks them."""
        template = re.search(r"^\*\*Sürüm:\*\*.*$", self.template, re.MULTILINE)
        if template is None:
            return doc
        return re.sub(r"^\*\*Sürüm:\*\*.*$", lambda _m: template.group(0), doc, count=1, flags=re.M)

    def _flow_diagrams(self) -> list[str]:
        """Sequence diagrams of the real import chains from the entry files (modelless)."""
        flows = self.structure.get("flows") or []
        return [sections.flow_diagram(f["steps"]) for f in flows if len(f.get("steps", [])) >= 2]

    async def _check(self) -> tuple[int, list[str]]:
        code, out = await self._run("check", DOC, ".")
        if code not in {0, 1}:
            raise ScriptFailed(f"check exit code {code}: {out[:200]}")
        errors = [ln[len("HATA:") :].strip() for ln in out.splitlines() if ln.startswith("HATA:")]
        return code, errors

    def _problems_by_section(
        self, errors: list[str], violations: list[Violation]
    ) -> dict[str, list[str]]:
        """What is wrong, filed under the section it is in (what has no place is left out)."""
        doc = self._read_doc()
        found: dict[str, list[str]] = {}
        for violation in violations:
            title = sections.section_of_line(doc, violation.line) if violation.line else None
            if title:
                found.setdefault(title, []).append(violation.render())
        for error in errors:
            title = sections.section_of_check_error(doc, error)
            if title:
                found.setdefault(title, []).append(f"archdoc check: {error}")
        return found

    async def _after_sections(self) -> Move:
        """All section jobs of a round are done: stop, repair, or check the document."""
        if self.stop_reason:
            return await self._settle_stopped()
        if self.stage in {"fill", "fold"}:
            violations = self.honesty(self._read_doc())
            if violations and self._reprompts["fill"] < REPROMPTS:
                self._reprompts["fill"] += 1
                found = self._problems_by_section([], violations)
                jobs = self._section_jobs(list(found), found)
                if jobs:
                    note = Note(
                        "reprompt",
                        f"S4 dürüstlük denetimi: {len(violations)} ihlal, "
                        f"{len(jobs)} bölüm yeniden yazılıyor",
                        {"sections": list(found)},
                    )
                    return Move(notes=[note], jobs=jobs)
            repairs = await self._repair()
            notes = [self._goto("check", "S4 doldurma bitti → S5 doğrulama", repairs=repairs)]
            return await self._check_round(notes)
        return await self._check_round([])

    async def _check_round(self, notes: list[Note]) -> Move:
        code, errors = await self._check()
        violations = self.honesty(self._read_doc())
        doc_problems = [v.render() for v in violations]
        problems = [*(f"HATA: {e}" for e in errors), *doc_problems]
        self.check_errors = errors
        notes.append(
            Note(
                "stage",
                f"S5 check: {'GEÇTİ' if code == 0 else 'KALDI'} · {len(errors)} hata"
                f" · {len(doc_problems)} dürüstlük ihlali",
                {"exit": code, "round": self.round, "errors": errors[:MAX_LISTED]},
            )
        )
        if not problems:
            return await self._finish(notes, passed=True)
        if self.round >= CHECK_ROUNDS:
            return await self._settle(notes)
        found = self._problems_by_section(errors, violations)
        jobs = self._section_jobs(list(found), found)
        if not jobs:
            return await self._settle(notes)
        self.round += 1
        notes.append(
            Note(
                "reprompt",
                f"S5 deneme {self.round}/{CHECK_ROUNDS}: {len(problems)} sorun, "
                f"{len(jobs)} bölüm yeniden yazılıyor",
                {"sections": list(found)},
            )
        )
        return Move(notes=notes, jobs=jobs)

    # the jobs: what the agent reports back ---------------------------------------------------

    def stop_check(self) -> str:
        """Non-empty when no further job may start. At `BUDGET_FACTOR` times the estimate the run
        stops, attended or not. Attended it is also asked once at `SOFT_FACTOR` (`_overrun_move`).
        A quota error or a stop found by one job stops the others too."""
        if self.stop_reason:
            return self.stop_reason
        used = (self.tokens or 0) + self.job_tokens
        if self.limit and used >= self.limit:
            return f"token sınırı aşıldı ({used} / {self.limit}, tahminin {BUDGET_FACTOR:g} katı)"
        if self._overrun is not None:
            return "tahmin aşıldı, kullanıcı bekleniyor"
        asking = self.ask_tool and self.attended and not self._soft_ok and self.estimate[0]
        if asking and used >= int(self.estimate[0] * SOFT_FACTOR):
            self._overrun = (used, self.estimate[0])
            return "tahmin aşıldı, kullanıcı bekleniyor"
        return ""

    def book_job_usage(self, usage: Any) -> None:
        """One model call of a job, booked the moment it is answered."""
        self.job_calls += 1
        self.job_tokens += (getattr(usage, "input_tokens", None) or 0) + (
            getattr(usage, "output_tokens", None) or 0
        )

    async def job_finished(self, job: Job, result: JobResult) -> list[Note]:
        """One job of a batch is done: book its cost, then take what it wrote."""
        self.read_paths.update(result.files, job.data.get("given", []))
        usage = {"calls": result.calls, "tokens": result.tokens, "seconds": round(result.seconds)}
        notes: list[Note] = []
        try:
            if result.stopped or result.error:
                reason = result.stopped or (
                    f"kota doldu: {result.error}"
                    if result.quota
                    else f"model hatası: {result.error}"
                )
                waiting = self._overrun is not None and result.stopped and not self.stop_reason
                if (result.stopped and not waiting) or result.quota:
                    self.stop_reason = self.stop_reason or reason
                notes.append(Note("degrade", f"{job.label}: {reason}", {"usage": usage}))
            if job.kind == "package" and not (result.stopped or result.error):
                notes += self._package_done(job, result, usage)
            elif job.kind == "section" and result.text and not (result.stopped or result.error):
                notes += self._section_done(job, result, usage)
        except Exception as exc:  # one job's text never takes the run down
            notes.append(Note("skip", f"{job.label}: {type(exc).__name__}: {exc}"))
        return notes

    def _package_done(self, job: Job, result: JobResult, usage: dict[str, Any]) -> list[Note]:
        index = int(job.data["index"])
        pkg = self.plan.packages[index]
        summary = checks.parse_package_summary(result.text)
        files = [
            *job.data.get("given", []),
            *(f for f in result.files if f not in job.data.get("given", [])),
        ]
        problems = checks.summary_problems(summary, len(files))
        notes: list[Note] = []
        if problems:
            summary = checks.PackageSummary(package=pkg.id, found=summary.found)
            notes.append(
                Note("degrade", f"S1 {pkg.label} özetlenemedi: paket 'bilinmiyor' sayıldı")
            )
        self._package_reads[index] = PackageRead(pkg, summary, tuple(files))
        notes.append(
            Note(
                "read",
                f"Paket özeti {len(self._package_reads)}/{len(self.plan.packages)}: {pkg.label} "
                f"← {len(files)} dosyadan",
                {
                    "package": pkg.id,
                    "files": files,
                    "does": summary.does,
                    "concepts": list(summary.concepts),
                    "surface": summary.surface,
                    "depends": list(summary.depends),
                    "usage": usage,
                },
            )
        )
        return notes

    def _section_done(self, job: Job, result: JobResult, usage: dict[str, Any]) -> list[Note]:
        titles = list(job.data["titles"])
        parts = sections.split_output(result.text, titles)
        notes: list[Note] = []
        doc = self._read_doc()
        for title in titles:
            merged = sections.merge(doc, title, parts.get(title, "")) if title in parts else None
            if merged is None:
                notes.append(Note("degrade", f"{title}: bölüm gelmedi, iskelet kaldı"))
                continue
            doc = merged
            self.sections_done.add(title)
        self._write_doc(doc)
        self._save()
        done = [t for t in titles if t in self.sections_done]
        notes.append(
            Note(
                "stage",
                f"Bölüm yazıldı: {', '.join(done) or '-'}",
                {"sections": done, "usage": usage},
            )
        )
        return notes

    async def jobs_done(self) -> Move:
        """Every job of a batch has reported: the next stage."""
        try:
            if self._overrun is not None and not self.stop_reason:
                return self._overrun_move()
            if self.stage == "read":
                self.summaries = [self._package_reads[i] for i in sorted(self._package_reads)]
                if self.stop_reason:
                    return self._stop([], self.stop_reason)
                return self._begin_story([])
            return await self._after_sections()
        except Exception as exc:
            return self._crash(exc)

    def _remaining_tokens(self) -> int:
        """What the work still to do is expected to cost (same unit prices as the estimate)."""
        if self.stage == "read":
            left = [p for i, p in enumerate(self.plan.packages) if i not in self._package_reads]
            return (
                sum(_package_tokens(p) for p in left)
                + CARD_JOB_TOKENS
                + self._sections_tokens(None)
                + CLOSING_TOKENS
            )
        pending = [
            s.title
            for s in sections.sections(self._read_doc())
            if s.title not in self.sections_done
        ]
        return self._sections_tokens(pending) + CLOSING_TOKENS

    def _sections_tokens(self, titles: list[str] | None) -> int:
        names = titles
        if names is None:
            names = [s.title for s in sections.sections(self.template)]
        return sum(
            SECTION_BASE_TOKENS
            + SUMMARY_TOKENS[self._level_of(group)]
            + 900 * len(group)
            + 1_200 * len(group)
            for group in self._group_titles(names)
        )

    def _overrun_move(self) -> Move:
        """The estimate is passed: say so and let the user choose (`Devam` / `Burada bitir`)."""
        assert self._overrun is not None
        used, estimate = self._overrun
        self._asking = "overrun"
        text = self.texts.overrun(used, estimate, self._remaining_tokens())
        note = Note("stage", f"tahmin aşıldı ({used // 1000}k / {estimate // 1000}k token)")
        return Move(notes=[note], question=Ask("overrun", text, self.texts.overrun_options))

    async def _overrun_answered(self, reply: str | None) -> Move:
        go = reply is not None and checks.fold(reply).strip() in {
            checks.fold(self.texts.overrun_options[0]).strip(),
            "evet",
            "yes",
            "devam",
        }
        used = self._overrun[0] if self._overrun else 0
        self._overrun = None
        if not go:
            self.stop_reason = f"kullanıcı tahmin aşımında burada bitirdi ({used // 1000}k token)"
            if self.stage == "read":
                return self._stop([], self.stop_reason)
            return await self._settle_stopped()
        self._soft_ok = True
        note = Note("stage", "kullanıcı devam dedi: kalan işler sürüyor")
        if self.stage == "read":
            missing = [i for i in range(len(self.plan.packages)) if i not in self._package_reads]
            if missing:
                total = len(self.plan.packages)
                jobs = [self._package_job(i, self.plan.packages[i], total) for i in missing]
                return Move(notes=[note], jobs=jobs)
            self.summaries = [self._package_reads[i] for i in sorted(self._package_reads)]
            return self._begin_story([note])
        left = [
            s.title
            for s in sections.sections(self._read_doc())
            if s.title not in self.sections_done
        ]
        jobs = self._section_jobs(left)
        if not jobs:
            return await self._after_sections()
        return Move(notes=[note], jobs=jobs)

    async def _settle_stopped(self) -> Move:
        """Budget or quota ended the run: whatever is not written becomes an open question, the
        document is checked and reported, and the state says where `/design` continues."""
        doc = self._read_doc()
        doc = sections.replace_outside_gen(doc, "(doldur)", checks.EMPTY_FILL)
        self._write_doc(doc)
        notes = [Note("degrade", f"rehber erken durdu: {self.stop_reason}")]
        return await self._settle(notes)

    async def _resume(self) -> Move | None:
        """An earlier run stopped half way: its summaries, card and ledger come back and only the
        sections not yet written are written. Anything off (an unreadable or old record, other
        code since, no record) is None with `resume_note` saying why: nothing is overwritten."""
        try:
            saved = json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or not saved.get("incomplete"):
                return None
            resume = saved.get("resume") or {}
            if not isinstance(resume, dict) or not resume.get("card"):
                self.resume_note = "kayıtta devam için gereken kart yok"
                return None
            ledger = [LedgerEntry(**e) for e in saved.get("ledger", [])]
            done = {str(t) for t in saved.get("sections_done", [])}
            hashes = dict(saved.get("section_hashes") or {})
            story = saved.get("story") or {}
            kept_head = str(saved.get("head") or "")
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.resume_note = "yarım kalan koşunun kaydı okunamadı ya da eski biçimde"
            return None
        if kept_head and self._head_commit() and kept_head != self._head_commit():
            self.resume_note = "kod yarım kalan koşudan beri değişti (commit farklı)"
            return None
        self.type_info = saved.get("type") or self.type_info
        self.type_name = str(self.type_info.get("type", "unknown"))
        self._views = checks.required_views(self.type_name)
        self._cache = {k: str(resume.get(k, "")) for k in ("card", "summaries", "digest", "edges")}
        self.ledger = ledger
        self.story_status, self.story_text = story.get("status", "unanswered"), story.get("text")
        self.asked_total = int(saved.get("asked", 0))
        self.sections_done = done
        self._git_before = await self._git_snapshot()
        doc = self._read_doc()
        edited = [
            t
            for t in sorted(done)
            if (s := sections.find(doc, t)) is not None
            and hashes.get(t)
            not in {None, hashlib.sha1(sections.body_of(doc, s).encode()).hexdigest()}
        ]  # touched by hand since: kept as they are
        self._gen_snapshot = checks.gen_bodies(doc)
        self.stage = "fill"
        remaining = self._remaining_tokens()
        self.estimate = (remaining, 0)  # what is left, priced as a fresh run
        self.limit = remaining * BUDGET_FACTOR
        left = [s.title for s in sections.sections(doc) if s.title not in self.sections_done]
        note = self._goto(
            "fill",
            f"yarım doküman bulundu → {len(left)} bölüm kaldığı yerden yazılıyor"
            + (f"; elle değişen bölümlere dokunulmuyor: {', '.join(edited)}" if edited else ""),
            left=left,
            edited=edited,
        )
        jobs = self._section_jobs(left)
        if not jobs:
            return await self._after_sections()
        return Move(notes=[note], jobs=jobs)

    async def _settle(self, notes: list[Note]) -> Move:
        """No more model turns: repair, check once more, warn if it still fails, report."""
        await self._repair()
        code, errors = await self._check()
        if code != 0 and any(e.startswith("diyagram") for e in errors):
            doc, dropped = sections.drop_diagrams(self._read_doc(), errors, self._flow_diagrams())
            if dropped:
                self._write_doc(doc)
                notes.append(
                    Note("degrade", f"{dropped} doğrulanamayan diyagram koddan üretilenle değişti")
                )
                code, errors = await self._check()
        self.check_errors = errors
        self.remaining = [user_warning(v) for v in self.honesty(self._read_doc())]
        if code != 0:
            self._write_doc(checks.set_warning(self._read_doc(), len(errors), self.day))
        return await self._finish(notes, passed=code == 0)

    def _is_done(self) -> bool:
        return self.stage == "done"

    async def wrap_up(self) -> Move:
        """The step limit hit during a guided run: finish the stages without the model, so the
        document is never left half done."""
        if self.stage == "done":
            return Move()
        try:
            notes = [Note("stage", "adım sınırı: rehber kalan aşamaları modelsiz tamamlıyor")]
            if self.stage in {"facts", "render"}:
                return self._stop(notes, "the step limit was reached before the guide could write")
            if self.stage == "fold":
                return await self._settle(notes)
            if self.stage in {"read", "story", "interview"}:
                if self.stage in {"read", "story"}:
                    self._open_all(self.card)
                for gap in self.queue:
                    self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
                self.queue = []
                built = await self._build_skeleton(notes, prompt=False)
                if self._is_done():
                    return built
                notes = built.notes
            return await self._settle(notes)
        except Exception as exc:
            return self._crash(exc)

    async def _advance_check(self) -> Move:
        return await self._check_round([])

    # open questions after the report -------------------------------------------------------

    def _collect_open_items(self) -> list[OpenItem]:
        """Product-language questions the document still has: ledger gaps first, then the
        model's own open lines (code names left out), at most the interview budget."""
        items = [
            OpenItem(e.question, self.texts.why(e.slot) or self.texts.open_why, row)
            for row, e in enumerate(self.ledger)
            if e.status == "open" and not checks.code_names(e.question)
        ]
        known = [_words(i.question) for i in items]
        doc = self._read_doc() if self.doc_path.is_file() else ""
        for question in checks.open_questions(doc, self.template, limit=30):
            if checks.code_names(question) or len(question) > checks.MAX_QUESTION_CHARS:
                continue
            words = _words(question)
            if any(len(words & k) >= 0.6 * min(len(words), len(k) or 1) for k in known):
                continue
            known.append(words)
            items.append(OpenItem(question, self.texts.open_why, None))
        return items[:QUESTION_BUDGET]

    def _offer_open_list(self) -> Move | None:
        if self._open_offered or not (self.ask_tool and self.attended):
            return None
        self._open_offered = True
        self._open_items = self._collect_open_items()
        if not self._open_items:
            return None
        self._asking = "open_list"
        note = Note("stage", f"{len(self._open_items)} açık soru kullanıcıya sunuluyor")
        doc = self._read_doc() if self.doc_path.is_file() else ""
        total = max(checks.open_question_count(doc, self.template), len(self._open_items))
        ask = Ask(
            "open_list",
            self.texts.open_offer(len(self._open_items), total),
            self.texts.open_options,
        )
        return Move(notes=[note], question=ask)

    def _next_open_question(self) -> Move:
        item = self._open_items[self._open_pos]
        self._asking = "open_answer"
        return Move(question=Ask("open_answer", item.question, (), why=item.why))

    def _open_list_answered(self, reply: str | None) -> Move:
        yes = reply is not None and checks.fold(reply).strip() == checks.fold(
            self.texts.open_options[0]
        )
        if not yes:
            return Move(notes=[Note("skip", "kullanıcı açık soruları geçti")], done=True)
        self._open_pos = 0
        return self._next_open_question()

    async def _open_answered(self, reply: str | None) -> Move:
        item = self._open_items[self._open_pos]
        stop = checks.wants_stop(reply)
        answer = None if stop else checks.classify_answer(reply)
        self._open_pos += 1
        if answer:
            self.asked_total += 1
            if item.row is not None:
                entry = self.ledger[item.row]
                entry.answer, entry.status, entry.day = answer, "answered", self.day
                number = item.row + 1
            else:
                self.ledger.append(LedgerEntry("açık", item.question, answer, "answered", self.day))
                number = len(self.ledger)
            self._folded.append(
                f"{number}. «{item.question}» answered «{answer}» "
                f"-> (kullanıcı #{number}, {self.day})"
            )
        if not stop and self._open_pos < len(self._open_items):
            return self._next_open_question()
        if not self._folded:
            return Move(notes=[Note("skip", "açık sorulardan cevaplanan yok")], done=True)
        return await self._fold_answers()

    async def _fold_answers(self) -> Move:
        """Answers into the document: the table by the harness, the sentences by the model, one
        section job for each section that holds a matching open question."""
        doc = checks.set_interview_block(self._read_doc(), self._interview_rows())
        self._write_doc(doc)
        self._gen_snapshot = checks.gen_bodies(doc)
        self._reprompts["fill"] = 0
        self._retries = {}
        self.round = 0
        self.stop_reason = ""
        note = self._goto("fold", f"{len(self._folded)} cevap dokümana işleniyor")
        wanted = _words(" ".join(self._folded))
        titles = [
            s.title
            for s in sections.sections(doc)
            if checks.OPEN_QUESTION in sections.body_of(doc, s)
            and len(wanted & _words(sections.body_of(doc, s))) >= 2
        ] or [
            s.title
            for s in sections.sections(doc)
            if checks.OPEN_QUESTION in sections.body_of(doc, s)
        ][:4]
        fold = FOLD_NOTE.format(rows="\n".join(self._folded))
        jobs = [j for t in titles if (j := self._group_job([t], {t: [fold]})) is not None]
        if not jobs:
            return await self._after_sections()
        return Move(notes=[note], jobs=jobs)

    # S6 -------------------------------------------------------------------------------------

    async def _finish(self, notes: list[Note], *, passed: bool) -> Move:
        self.check_status = "GEÇTİ" if passed else "KALDI"
        if passed:
            self.remaining = [user_warning(v) for v in self.honesty(self._read_doc())]
        notes.append(self._goto("render", f"S5 {self.check_status} → S6 rapor"))
        args = ["render", DOC, "--project", self.root.name]
        if self.pdf:
            args.append("--pdf")
        try:
            code, out = await self._run(*args)
        except ScriptFailed as exc:
            code, out = 1, str(exc)
        html = self.doc_path.with_suffix(".html")
        if code == 0 and html.is_file():
            self.render_path = html.relative_to(self.root).as_posix()
        else:
            self.render_error = out.strip().splitlines()[-1][:120] if out.strip() else str(code)
        after = await self._git_snapshot()
        if self._git_before is None or after is None:
            self.scope_violations = None
        else:
            self.scope_violations = _changed_outside(self._git_before, after)
        report = self.report()
        notes.append(
            self._goto(
                "done", f"S6 rapor hazır · check {self.check_status}", scope=self.scope_violations
            )
        )
        return self._move(notes, CLOSING.format(report=report))

    def report(self) -> str:
        doc = self._read_doc() if self.doc_path.is_file() else ""
        stats = checks.tag_stats(doc, self.template)
        asked = [e for e in self.ledger if e.status != "open"]
        answered = [e for e in self.ledger if e.status == "answered"]
        return self.texts.report(
            ReportData(
                doc=DOC,
                passed=self.check_status == "GEÇTİ",
                check_errors=len(self.check_errors),
                tag_percent=round(stats.ratio * 100),
                open_count=checks.open_question_count(doc, self.template),
                user_tags=len(checks.USER_TAG.findall(checks.strip_generated(doc))),
                asked=len(asked),
                answered=len(answered),
                open_questions=tuple(checks.open_questions(doc, self.template, limit=12)),
                render_path=self.render_path,
                render_error=self.render_error,
                warnings=tuple(self.remaining),
                scope=None if self.scope_violations is None else tuple(self.scope_violations),
                packages=sum(1 for r in self.summaries if r.summary.known),
                files_read=self._basis_files or len(self.read_paths),
                seconds=time.perf_counter() - self._started,
                model_calls=self.model_calls + self.job_calls,
                tokens=(self.tokens or 0) + self.job_tokens or None,
                stop_reason=self.stop_reason,
            )
        )


def _decode(out: bytes | None, err: bytes | None, code: int) -> str:
    text = (out or b"").decode("utf-8", errors="replace")
    extra = (err or b"").decode("utf-8", errors="replace")
    return (text + ("\n" + extra if extra.strip() and code else "")).strip()


def _signature(path: Path, may_hash: bool) -> tuple[str, int]:
    """ "size:mtime:hash" (hash empty for large files or past the hashing budget), and 1 if
    the file was hashed. A deleted file is "gone"."""
    try:
        info = path.stat()
    except OSError:
        return "0:0:gone", 0
    if may_hash and info.st_size <= MAX_HASHED_BYTES:
        try:
            return (
                f"{info.st_size}:{info.st_mtime_ns}:{hashlib.sha1(path.read_bytes()).hexdigest()}",
                1,
            )
        except OSError:
            pass
    return f"{info.st_size}:{info.st_mtime_ns}:", 0


def _arguments(call: ToolCall) -> dict[str, Any]:
    try:
        data = json.loads(call.arguments)
    except ValueError:
        return {}
    return cast(dict[str, Any], data) if isinstance(data, dict) else {}


def _changed_outside(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Paths added, changed, reverted or deleted since the start (either snapshot), outside the
    document folder and the harness state."""
    return sorted(
        path
        for path in before.keys() | after.keys()
        if not _same(before.get(path), after.get(path))
        and not path.replace("\\", "/").startswith(SCOPE_EXEMPT)
    )


def _same(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a == b
    size_a, mtime_a, hash_a = a.split(":", 2)
    size_b, mtime_b, hash_b = b.split(":", 2)
    if size_a != size_b:
        return False
    if hash_a and hash_b:
        return hash_a == hash_b
    return mtime_a == mtime_b


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and its children (a PDF browser), then reap it."""
    if os.name == "nt" and proc.pid:
        await asyncio.to_thread(
            subprocess.run,
            [find_program("taskkill.exe") or "taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    else:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), 10)
