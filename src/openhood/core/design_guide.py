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
    MAX_READS,
    PackagePlan,
    Plan,
    entry_candidates,
    package_facts,
    project_documents,
    reading_plan,
    readme_age,
    readme_is_stale,
    structure_digest,
)
from openhood.environments.git import git_environment, safe_git_args
from openhood.environments.local import command_environment
from openhood.messages import ToolCall, ToolResult
from openhood.tools import skill as skills_module
from openhood.tools.ask_user import question_of
from openhood.tools.base import ToolOutput
from openhood.tools.skill import Skill, parse_skill, render_skill

LAYER = "design_guide"
SKILL_NAME = "architecture-docs"
Stage = Literal[
    "facts", "read", "story", "interview", "skeleton", "fill", "check", "render", "fold", "done"
]
MAX_FACTS_CHARS = 12_000
MAX_LISTED = 20
SCRIPT_TIMEOUT = 180
DOC_EXISTS_NOTICE = (
    f"{DOC} already exists; the guided update path is not implemented, so the guide did not start"
)
MAX_GUIDE_QUESTIONS = 12  # questions one guide move may chain (offer, card, open answers)
GUIDE_MIN_STEPS = 250  # a guided run needs far more steps than the usual task limit
FILL_STEP_SHARE = 0.6  # of the steps left when S4 starts; then S5 and S6 run with room to spare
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

    kind: Literal["offer", "story", "story_fix", "open_list", "open_answer"]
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
    prune_ids: tuple[str, ...] = ()  # tool calls whose results the agent shortens ...
    prune_note: str = ""  # ... to this note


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
    "(kullanıcı #N, YYYY-AA-GG) ONLY what the user said in interview row N (the ledger below), "
    "with that row's number and date; "
    "(kod) is reserved for generated gen blocks: never write it."
)
R_PROMPT = """[design_guide S1/7 · read {index}/{total}] Request: {request}
A harness-driven process builds the architecture document in stages. In this stage you read \
the project package by package, so the document rests on the code and not on a README (a \
README may be missing or stale). Read-only: write nothing and run no commands (no shell).
Package {index}/{total}: {name} ({lang}, {files} files, {lines} lines).
Uses: {uses}. Used by: {used_by}.
Structure analysis of this package (code, trustworthy): {facts}.
Start with these files, most central first. Read them in one step as parallel read_file calls. \
A file of 300 lines or more comes with an outline (definitions with line numbers): read the \
part you need with `start_line` and `end_line` (about 150-250 lines), never just the imports at \
the top: {start}
{outlines}Read other files of this package only when needed; at most {cap} successful read_file \
calls for it.{docs}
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
S7_PROMPT = """[design_guide S7 · answers] After the document was written the user answered some \
open questions. Ledger rows (use as is):
{rows}
Edit only {doc}: replace the matching "Açık soru: …" text (find it by meaning) with the answer \
and end the sentence with (kullanıcı #N, date) of its row. Leave other lines, gen blocks and \
every unanswered question alone. When done reply "İŞLEME BİTTİ".
{language}"""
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
S4_PROMPT = """[design_guide S4/6 · fill] The skeleton is ready: {doc}. Edit only this file.
Interview ledger (use as is; an answered row N is written with (kullanıcı #N, date); an \
unanswered or open row as "Açık soru: …"):
{ledger}
{correction}Story card (from your reading, corrected by the ledger above):
{card}
Fill: {sections}. Type views: {views}. Tables: section 1 stakeholders \
`Rol | Beklenti | İletişim`; section 9 `Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler` \
with at least one row; section 10 a small quality tree (short items, each with a source \
tag), then `Kalite | Kaynak/Uyaran | Ortam | Yanıt | Ölçü`; an unknown cell is "Açık soru: …". \
Also: one-sentence responsibilities under the generated \
component blocks, the 0.2 sequence diagram, 6.1 flows, 6.2 activity diagram. Diagram rule: \
participants are class or module names from the code, every arrow a real call; if unsure read \
the code; if still unsure write an "Açık soru:" line instead of drawing.
{tags}
Where you cannot fill, one line only: "Açık soru: <question?>" (someone could answer, nobody did \
now; optionally "(tahmin: …)") or "Bu bölüm için bilgi yok: <why>" (the project has no such \
thing; not allowed in sections 1, 9, 10). Do not pad with general knowledge or filler adjectives; \
no "(doldur)" left; do not copy the template hints; sentences that come from the template \
itself (the legend, the stakeholder and notation tables) need no tag: leave them as they are; \
do not touch gen blocks (the interview \
table included). In sections 1 and 10 a quality word needs a number and unit, else "Açık soru:". \
In sections 4 and 9 a reason ("çünkü", "amacıyla", "seçildi") needs a (kullanıcı #N, …) or \
(belge: …) tag; your own guess is "Açık soru: Neden …? (tahmin: …)". No commands. When done reply \
"DOLDURMA BİTTİ".
{language}"""
S4_REPROMPT = (
    '[design_guide S4] Fix these (touch only them):\n{violations}\nThen reply "DOLDURMA BİTTİ".'
)
S5_PROMPT = """[design_guide S5 · check {round}/{max}] archdoc.py check result and honesty checks:
{errors}
For each item: read the code, fix the arrow or name to match the real call, or replace the diagram \
with an "Açık soru:" line. Do not draw what the code does not have. Run no command; the harness \
checks again. When done reply "DÜZELTME BİTTİ"."""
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
        found = shutil.which(name)
        if found and _runs(found):
            return found
    return None


def _runs(python: str) -> bool:
    """The candidate really starts (a Windows Store stub on the PATH does not)."""
    try:
        done = subprocess.run(
            [python, "-c", "import sys"],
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


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", checks.fold(text)) if len(w) > 2}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 20] + "\n… (kısaltıldı)"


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
        self._pkg_index = 0
        self._pkg_files: list[str] = []
        self._pkg_calls = 0  # successful read_file calls of the open package
        self._pkg_pending: set[str] = set()  # accepted, result not seen yet
        self._pkg_call_ids: list[str] = []  # their ids, for shortening the history later
        self._pkg_reprompt = 0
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
        self._fill_start: int | None = None
        self._fill_budget = 0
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
                env=command_environment(),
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
        cmd = [self.python, "-X", "utf8", str(self.script), *args]
        scratch = tempfile.mkdtemp(prefix="openhood-guide-")
        env = {**command_environment(), "TEMP": scratch, "TMP": scratch, "TMPDIR": scratch}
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
                    ["git", *safe_git_args(self.root), *args],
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
            return self._stop(
                [],
                f"{DOC} already exists and the guided update path is not implemented yet; "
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
        note = self._goto(
            "read",
            f"S0 olgular ve yapı analizi tamam ({self.type_name}, {self.plan.files} dosya) "
            f"→ S1 {len(self.plan.packages)} paket okunacak",
            type=self.type_name,
            packages=[p.id for p in self.plan.packages],
            skipped=self.plan.skipped,
        )
        return self._begin_package(0, [note])

    def _begin_package(self, index: int, notes: list[Note]) -> Move:
        """The prompt that sends the model into package `index`."""
        self._pkg_index, self._pkg_files, self._pkg_calls, self._pkg_reprompt = index, [], 0, 0
        self._pkg_pending, self._pkg_call_ids = set(), []
        pkg, total = self.plan.packages[index], len(self.plan.packages)
        notes.append(
            Note(
                "stage",
                self.texts.progress(index + 1, total, pkg.label),
                {"package": pkg.id, "index": index + 1, "total": total},
            )
        )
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
            start="; ".join(f"{f} ({why})" for f, why in pkg.start_files) or "(choose yourself)",
            outlines="".join(
                f"Outline of {f}: {' | '.join(items[:30])}\n" for f, items in pkg.outlines
            ),
            cap=MAX_READS,
            docs=docs,
            all=", ".join(p.id for p in self.plan.packages),
            language=LANGUAGE_LINE,
        )
        return self._move(notes, prompt)

    def _skip(self, reason: str) -> Move:
        self.stage = "done"
        prompt = SKIPPED.format(reason=reason, skill=render_skill(self.skill, self.root))
        note = Note("skip", f"S0 çalışmadı ({reason}); skill göreve gömüldü")
        return self._move([note], prompt, abort=True)

    def _pick_reading(self) -> list[str]:
        root = self.root
        found: list[str] = []

        def add(path: Path | None) -> None:
            if path is None or not path.is_file():
                return
            rel = path.relative_to(root).as_posix()
            if rel not in found:
                found.append(rel)

        readmes = sorted(p for p in root.glob("README*") if p.is_file())
        add(readmes[0] if readmes else None)
        if not self.agents_md_loaded:
            add(next((p for p in (root / "AGENTS.md", root / "CLAUDE.md") if p.is_file()), None))
        docs = root / "docs"
        if docs.is_dir():
            named = [
                p
                for p in sorted(docs.rglob("*.md"))
                if re.search(
                    r"plan|karar|decision|adr|mimari|architecture|tasarim|design",
                    checks.fold(p.name),
                )
                and DOC not in p.relative_to(root).as_posix()
            ]
            for p in named[:2]:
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
        if self.stage == "read" and call.name == "read_file":
            if self._pkg_calls + len(self._pkg_pending) >= MAX_READS:
                return (
                    f"[design_guide] This package's read budget ({MAX_READS} files) is used: "
                    "write the PAKET ÖZETİ block now."
                )
            self._pkg_pending.add(call.id)  # counted for real once it succeeds (see `saw`)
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
            if walk.is_symlink():
                return False
        try:
            return target.resolve() == (self.root / DOC).resolve()
        except OSError:
            return False

    def _gate_question(self, call: ToolCall) -> str | None:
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
        self._pkg_pending.discard(call.id)
        if result.is_error:
            return
        if self.stage == "read" and call.name == "read_file":
            self._pkg_calls += 1
            self._pkg_call_ids.append(call.id)
        if call.name == "read_file":
            path = _arguments(call).get("path")
            if isinstance(path, str):
                rel = self._norm(path)
                self.read_paths.add(rel)
                if self.stage == "read" and rel not in self._pkg_files:
                    self._pkg_files.append(rel)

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
        """Called before each model step: S4 gets a share of the steps left when it started. When
        it is spent the guide moves on with whatever is written (check, repair, report)."""
        self.model_calls += 1
        if self.stage != "fill":
            return None
        if self._fill_start is None:
            self._fill_start = step
            self._fill_budget = int(FILL_STEP_SHARE * max(cap - step, 0))
        if step - self._fill_start < self._fill_budget:
            return None
        try:
            note = Note("degrade", f"S4 adım bütçesi doldu ({self._fill_budget}): S5'e geçiliyor")
            self._reprompts["fill"] = REPROMPTS  # no more rounds with the model for S4
            move = await self._advance_fill()
            move.notes.insert(0, note)
            return move
        except Exception as exc:
            return self._crash(exc)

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
            if self.stage == "read":
                return await self._advance_read(final_text)
            if self.stage == "story":
                return await self._advance_story(final_text)
            if self.stage == "fold":
                return await self._advance_fill()
            if self.stage == "interview":
                return await self._leave_interview()
            if self.stage == "fill":
                return await self._advance_fill()
            if self.stage == "check":
                return await self._advance_check()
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

    async def _advance_read(self, text: str) -> Move:
        pkg = self.plan.packages[self._pkg_index]
        summary = checks.parse_package_summary(text)
        problems = checks.summary_problems(summary, len(self._pkg_files))
        if problems and self._pkg_reprompt < REPROMPTS:
            self._pkg_reprompt += 1
            note = Note(
                "reprompt",
                f"S1 paket özeti kabul edilmedi ({pkg.label}): {len(problems)} sorun",
                {"problems": problems},
            )
            return self._move(
                [note], R_REPROMPT.format(name=pkg.id, violations="; ".join(problems))
            )
        notes: list[Note] = []
        if problems:
            summary = checks.PackageSummary(package=pkg.id, found=summary.found)
            notes.append(
                Note("degrade", f"S1 {pkg.label} özetlenemedi: paket 'bilinmiyor' sayıldı")
            )
        done = PackageRead(pkg, summary, tuple(self._pkg_files))
        self.summaries.append(done)
        total = len(self.plan.packages)
        notes.append(
            Note(
                "read",
                f"Paket özeti {self._pkg_index + 1}/{total}: {pkg.label} "
                f"← {len(done.files)} dosyadan",
                {
                    "package": pkg.id,
                    "files": list(done.files),
                    "does": summary.does,
                    "concepts": list(summary.concepts),
                    "surface": summary.surface,
                    "depends": list(summary.depends),
                },
            )
        )
        ids = tuple(self._pkg_call_ids)
        if ids:
            notes.append(Note("prune", f"{pkg.label}: {len(ids)} okuma sonucu kısaltıldı"))
        note = (
            f"[package {pkg.id} summarised: {summary.does or 'unknown'} "
            f"- read: {', '.join(done.files)}]"
        )
        move = (
            self._begin_package(self._pkg_index + 1, notes)
            if self._pkg_index + 1 < total
            else self._begin_story(notes)
        )
        move.prune_ids, move.prune_note = ids, note
        return move

    def _summaries_text(self) -> str:
        blocks: list[str] = []
        for read in self.summaries:
            s = read.summary
            if not s.known:
                blocks.append(f"- {read.plan.id}: not summarised")
                continue
            blocks.append(
                f"- {read.plan.id}: {s.does} Concepts: {'; '.join(s.concepts) or '-'}. "
                f"Surface: {s.surface or '-'}. Depends on: {', '.join(s.depends) or '-'}. "
                f"Read: {', '.join(read.files) or '-'}"
            )
        return "\n".join(blocks)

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
            summaries=self._summaries_text(),
            digest=_clip(structure_digest(self.structure), MAX_FACTS_CHARS),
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
        notes.append(self._goto("fill", "S3 iskelet tamam → S4 doldurma"))
        return self._move(notes, self._fill_prompt(doc) if prompt else None)

    def _stop(self, notes: list[Note], reason: str) -> Move:
        self.stage = "done"
        notes.append(Note("skip", f"rehber durdu: {reason}"))
        return self._move(notes, STOPPED.format(reason=reason))

    def _ledger_text(self) -> str:
        lines: list[str] = []
        for number, e in enumerate(self.ledger, 1):
            if e.status == "answered":
                what = f"answered «{e.answer}» -> tag (kullanıcı #{number}, {e.day})"
            elif e.status == "unanswered":
                what = f'asked, no answer -> write "Açık soru: {e.question}"'
            else:
                what = f'not asked -> write "Açık soru: {e.question}"'
            lines.append(f"{number}. [{e.slot}] {what}")
        return "\n".join(lines) or "(no interview)"

    def _card_text(self) -> str:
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

    def _fill_prompt(self, doc: str) -> str:
        titles = [t for _, t in checks.empty_sections(doc)]
        if "(doldur)" in doc:
            titles.insert(0, "Bu doküman hakkında")
        views = ", ".join(f"{v.number} {v.title}: {v.hint}" for v in self._views) or "none"
        correction = ""
        if self.story_text:
            correction = f"User correction of the card (overrides it): «{self.story_text}»\n"
        elif self.story_status == "confirmed":
            correction = (
                "The user confirmed the card: its sentences may carry "
                f"(kullanıcı #1, {self.day}).\n"
            )
        return S4_PROMPT.format(
            doc=DOC,
            day=self.day,
            ledger=self._ledger_text(),
            correction=correction,
            card=self._card_text(),
            sections=", ".join(titles) or "every section that is still a placeholder",
            views=views,
            tags=TAG_RULES,
            language=LANGUAGE_LINE,
        )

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
                done.append("gen blokları yeniden üretildi")
        doc, users = checks.repair_user_tags(doc, self._answered_rows())
        if users:
            done.append(f"{users} karşılıksız (kullanıcı) etiketi (çıkarım) yapıldı")
        doc, docs = checks.repair_doc_tags(doc, self.root)
        if docs:
            done.append(f"{docs} olmayan (belge) etiketi (çıkarım) yapıldı")
        doc, empty = checks.fill_empty(doc)
        if empty:
            done.append(f"{empty} boş bölüme Açık soru yazıldı")
        self._write_doc(doc)
        return done

    async def _check(self) -> tuple[int, list[str]]:
        code, out = await self._run("check", DOC, ".")
        if code not in {0, 1}:
            raise ScriptFailed(f"check exit code {code}: {out[:200]}")
        errors = [ln[len("HATA:") :].strip() for ln in out.splitlines() if ln.startswith("HATA:")]
        return code, errors

    async def _advance_fill(self) -> Move:
        if not self.doc_path.is_file():
            note = Note("reprompt", "S4 doküman yok")
            return self._move([note], S4_REPROMPT.format(violations=f"{DOC} does not exist"))
        problems = self.honesty(self._read_doc())
        if problems and self._reprompts["fill"] < REPROMPTS:
            self._reprompts["fill"] += 1
            listing = "\n".join(f"- {v.render()}" for v in problems[:MAX_LISTED])
            note = Note(
                "reprompt",
                f"S4 dürüstlük denetimi: {len(problems)} ihlal",
                {"violations": [v.render() for v in problems[:MAX_LISTED]]},
            )
            return self._move([note], S4_REPROMPT.format(violations=listing))
        repairs = await self._repair()
        notes = [self._goto("check", "S4 doldurma bitti → S5 doğrulama", repairs=repairs)]
        return await self._check_round(notes)

    async def _check_round(self, notes: list[Note]) -> Move:
        code, errors = await self._check()
        doc_problems = [v.render() for v in self.honesty(self._read_doc())]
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
        self.round += 1
        listing = "\n".join(f"- {p}" for p in problems[:MAX_LISTED])
        prompt = S5_PROMPT.format(round=self.round, max=CHECK_ROUNDS, errors=listing)
        notes.append(
            Note("reprompt", f"S5 deneme {self.round}/{CHECK_ROUNDS}: {len(problems)} sorun")
        )
        return self._move(notes, prompt)

    async def _settle(self, notes: list[Note]) -> Move:
        """No more model turns: repair, check once more, warn if it still fails, report."""
        await self._repair()
        code, errors = await self._check()
        self.check_errors = errors
        self.remaining = [v.render() for v in self.honesty(self._read_doc())]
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
        return self._fold_answers()

    def _fold_answers(self) -> Move:
        """Answers into the document: the table by the harness, the sentences by the model."""
        doc = checks.set_interview_block(self._read_doc(), self._interview_rows())
        self._write_doc(doc)
        self._gen_snapshot = checks.gen_bodies(doc)
        self._reprompts["fill"] = 0
        self._fill_start = None
        self.round = 0
        note = self._goto("fold", f"{len(self._folded)} cevap dokümana işleniyor")
        prompt = S7_PROMPT.format(rows="\n".join(self._folded), doc=DOC, language=LANGUAGE_LINE)
        return self._move([note], prompt)

    # S6 -------------------------------------------------------------------------------------

    async def _finish(self, notes: list[Note], *, passed: bool) -> Move:
        self.check_status = "GEÇTİ" if passed else "KALDI"
        if passed:
            self.remaining = [v.render() for v in self.honesty(self._read_doc())]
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
                model_calls=self.model_calls,
                tokens=self.tokens,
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
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    else:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), 10)
