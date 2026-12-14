"""`design_guide` katmanı: mimari dokümanı harness yürütür (model yalnız aşamanın işini yapar).

Açıkken mimari/tasarım dokümanı isteği `architecture-docs` skill'inin betiğiyle aşamalara
bölünür: S0 olgular (harness) → S1 hikâye kartı (model okur) → S2 görüşme (harness + model) →
S3 iskelet (harness) → S4 doldurma (model) → S5 doğrulama döngüsü (harness + model) → S6 rapor
(harness). Komutları harness çalıştırır, her aşamanın çıkışını modelsiz denetler (core/
design_checks.py), araçları aşamaya göre kısar. Bu modül model çağırmaz; `Agent` üç yerde
çağırır: görev başı (`start`/`receive`), araç çalışmadan önce (`allows`), "bitti" noktası
(`advance`). Her geçiş `HarnessIntervened(layer="design_guide")` olur.
"""

import asyncio
import json
import re
import subprocess
import sys
import time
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
    SKIP_OPTION,
    STATE_DIR,
    TAG_RATIO_MIN,
    Card,
    Gap,
    Violation,
)
from openhood.messages import ToolCall, ToolResult
from openhood.tools.ask_user import question_of
from openhood.tools.base import ToolOutput
from openhood.tools.skill import Skill, render_skill

LAYER = "design_guide"
SKILL_NAME = "architecture-docs"
Stage = Literal["facts", "story", "interview", "skeleton", "fill", "check", "render", "done"]
MAX_FACTS_CHARS = 12_000
MAX_LISTED = 20
SCRIPT_TIMEOUT = 180

_READ_TOOLS = frozenset({"read_file", "list_dir", "search", "glob"})
# Tools the model may call per stage; everything else is refused before the permission layer.
ALLOWED: dict[str, frozenset[str]] = {
    "story": _READ_TOOLS | {"skill", "update_plan"},
    "interview": _READ_TOOLS | {"ask_user", "update_plan"},
    "fill": _READ_TOOLS | {"skill", "write_file", "edit_file", "update_plan"},
    "check": _READ_TOOLS | {"skill", "write_file", "edit_file", "update_plan"},
}
STAGE_LABELS: dict[str, str] = {
    "story": "S1 hikâye",
    "interview": "S2 görüşme",
    "fill": "S4 doldurma",
    "check": "S5 doğrulama",
}

NO_ANSWER = (
    'No answer. Write "Açık soru: <the question>" into the document. Do not guess and do not '
    "use your options as the answer; a guess may only appear as: Açık soru: … (tahmin: …)."
)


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

    kind: Literal["offer", "story"]
    question: str
    options: tuple[str, ...]


@dataclass
class Move:
    """What happens next: notes to record, then a question, a prompt, or the end."""

    notes: list[Note] = field(default_factory=lambda: [])
    prompt: str | None = None  # user message to add to the history
    question: Ask | None = None
    done: bool = False  # the guided run is over (final answer given)
    abort: bool = False  # the guide steps aside; the task continues as a normal one
    declined: bool = False  # the user said no to the offer


@dataclass
class LedgerEntry:
    slot: str
    question: str
    answer: str | None
    status: Literal["answered", "unanswered", "open"]
    day: str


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
    "(kullanıcı, YYYY-AA-GG) ONLY what the interview ledger shows the user said, with that date. "
    "(kod) is reserved for generated gen blocks: never write it."
)
S1_PROMPT = """[design_guide S1/6 · story] Request: {request}
A harness-driven process builds the architecture document in stages; this is the first one,
read-only. Facts from the analyzer script (code, trustworthy):
{facts}
Detected project type: {type} (signals: {signals}).
Read these files first: {must_read}. You may read more; write nothing and run no commands (no
shell is available).
Then reply with ONLY this story card and nothing else:

HİKÂYE KARTI
Amaç: <what the system is for, one sentence> (tag)
Kullanıcı: <who uses it, for whom> (tag)
Ana akış: <the path from the user to the result, one sentence, with code names> (tag)
Kısıt: <the one constraint that shapes the design most> (tag)
Tür: {type} (kod)
Kararlar:
- <decision> — neden: <reason (belge: path) | bilinmiyor>
Terimler:
- <term> — <meaning (tag) | bilinmiyor>

Tags: (belge: path) a project document states it · (çıkarım: path) you read that file and inferred \
it · (bilinmiyor) not found. Every path in a tag must exist. The first four lines are at most \
200 characters. At most 3 Kararlar and 3 Terimler. A reason ("neden") and "who for" do not come \
from code: unless a document states them write bilinmiyor. If you disagree with the type, write \
"Tür: X (çıkarım: path)".
{language}"""
S1_REPROMPT = (
    "[design_guide S1] The card was not accepted: {violations}. Rewrite only the card, in the "
    "same format."
)
S2_PROMPT = """[design_guide S2/6 · interview] The user's answer to the story card: {story}
Open topics, in this order (at most {budget} more questions): {gaps}
Ask each with the ask_user tool, one call per topic. The question starts with "[topic]"; first \
what you observed in the code or docs (a name in backticks), then the question (at most 300 \
characters); 2-4 options that are your guesses from the code. Do not add an "I don't know" \
option. Do not ask what the code or a document already answers. A [kalite] question asks for a \
measure (seconds, days, percent). If there is no answer, do not guess. When the questions are \
done, reply "GÖRÜŞME BİTTİ".
{language}"""
S4_PROMPT = """[design_guide S4/6 · fill] The skeleton is ready: {doc}. Edit only this file.
Interview ledger (use as is; write answered ones with (kullanıcı, {day}); unanswered or open \
ones as "Açık soru: …"):
{ledger}
{correction}Story card (from your reading, corrected by the ledger above):
{card}
Fill: {sections}. Type views: {views}. Tables: section 1 stakeholders \
`Rol | Beklenti | İletişim`; section 9 `Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler` \
with at least one row; section 10 a small quality tree, then `Kalite | Kaynak/Uyaran | Ortam | \
Yanıt | Ölçü`; an unknown cell is "Açık soru: …". \
Also: one-sentence responsibilities under the generated \
component blocks, the 0.2 sequence diagram, 6.1 flows, 6.2 activity diagram. Diagram rule: \
participants are class or module names from the code, every arrow a real call; if unsure read \
the code; if still unsure write an "Açık soru:" line instead of drawing.
{tags}
Where you cannot fill, one line only: "Açık soru: <question?>" (someone could answer, nobody did \
now; optionally "(tahmin: …)") or "Bu bölüm için bilgi yok: <why>" (the project has no such \
thing; not allowed in sections 1, 9, 10). Do not pad with general knowledge or filler adjectives; \
no "(doldur)" left; do not copy the template hints; do not touch gen blocks (the interview \
table included). In sections 1 and 10 a quality word needs a number and unit, else "Açık soru:". \
In sections 4 and 9 a reason ("çünkü", "amacıyla", "seçildi") needs a (kullanıcı, …) or (belge: …) \
tag; your own guess is "Açık soru: Neden …? (tahmin: …)". No commands. When done reply \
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
SKIPPED = (
    "[design_guide] The guided process could not start ({reason}). Do the task yourself, "
    "following this skill:\n{skill}"
)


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
    ) -> None:
        self.root = root.resolve()
        self.request = request
        self.skill = skill
        self.ask_tool = ask_tool
        self.agents_md_loaded = agents_md_loaded
        self.today = today or date.today()
        self.day = self.today.isoformat()
        self.python = python or sys.executable
        self.pdf = pdf
        self.script = skill.folder / "scripts" / "archdoc.py"
        self.template_path = skill.folder / "references" / "arc42-template.md"
        self.stage: Stage = "facts"
        self.facts = ""
        self.type_name = "unknown"
        self.type_info: dict[str, Any] = {"type": "unknown", "secondary": [], "signals": []}
        self.must_read: list[str] = []
        self.read_paths: set[str] = set()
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
        self.render_note = ""
        self.scope_violations: list[str] = []
        self.notes: list[Note] = []  # recorded while a tool call is checked (degrade)
        self._asking: str | None = None
        self._pending: tuple[int, checks.Asked] | None = None
        self._rejects: dict[str, int] = {}
        self._reprompts = {"story": 0, "fill": 0}
        self._git_before: set[str] | None = None
        self._gen_snapshot: dict[str, str] = {}
        self._views = checks.required_views(self.type_name)
        self._stage_started = time.perf_counter()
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

    def _answered_dates(self) -> list[str]:
        return [e.day for e in self.ledger if e.status == "answered"]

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
            "story": {"status": self.story_status, "text": self.story_text},
            "ledger": [e.__dict__ for e in self.ledger],
            "asked": self.asked_total,
            "check": {"status": self.check_status, "errors": self.check_errors},
            "remaining": self.remaining,
            "stage_seconds": {k: round(v, 3) for k, v in self._stage_seconds.items()},
            "events": self._events,
        }
        try:
            folder = self.root / STATE_DIR
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "state.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n"
            )
        except OSError:
            pass  # the state file is a measurement aid, never a reason to stop

    # --- subprocesses (the skill's stdlib script) -------------------------------------------

    def _run_sync(self, *args: str) -> tuple[int, str]:
        env_args = [self.python, "-X", "utf8", str(self.script), *args]
        try:
            done = subprocess.run(
                env_args,
                cwd=self.root,
                capture_output=True,
                timeout=SCRIPT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ScriptFailed(f"{args[0]}: {exc}") from exc
        out = (done.stdout or b"").decode("utf-8", errors="replace")
        err = (done.stderr or b"").decode("utf-8", errors="replace")
        return done.returncode, (
            out + ("\n" + err if err.strip() and done.returncode else "")
        ).strip()

    async def _run(self, *args: str) -> tuple[int, str]:
        return await asyncio.to_thread(self._run_sync, *args)

    async def _git_status(self) -> set[str] | None:
        def run() -> set[str] | None:
            try:
                done = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=self.root,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            if done.returncode != 0:
                return None
            return {ln for ln in done.stdout.decode("utf-8", "replace").splitlines() if ln}

        return await asyncio.to_thread(run)

    # --- entry: offer, S0 --------------------------------------------------------------------

    async def start(self, *, offer: bool) -> Move:
        if offer:
            self._asking = "offer"
            return Move(
                question=Ask(
                    "offer",
                    f"Mimari doküman rehberini başlatayım mı? En çok 7 soru sorar, `{DOC}` yazar.",
                    ("Evet", "Hayır, normal devam"),
                )
            )
        return await self.open()

    async def open(self) -> Move:
        """S0: facts and type by the harness, then the S1 prompt."""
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
        self.must_read = self._pick_reading()
        self._git_before = await self._git_status()
        folder = self.root / STATE_DIR
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "facts.txt").write_text(facts, encoding="utf-8", newline="\n")
            (folder / "type.json").write_text(
                json.dumps(self.type_info, ensure_ascii=False), encoding="utf-8", newline="\n"
            )
        except OSError:
            pass
        empty = "Python modülü bulunamadı" in facts
        note = self._goto(
            "story",
            f"S0 olgular tamam ({self.type_name}) → S1 hikâye",
            type=self.type_name,
            facts_empty=empty,
            must_read=self.must_read,
        )
        prompt = S1_PROMPT.format(
            request=self.request,
            facts=_clip(facts, MAX_FACTS_CHARS),
            type=self.type_name,
            signals=", ".join(str(s) for s in self.type_info.get("signals", [])) or "none",
            must_read=", ".join(self.must_read) or "(none found)",
            language=LANGUAGE_LINE,
        )
        return self._move([note], prompt)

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
        for name in ("pyproject.toml", "package.json", "pom.xml", "Cargo.toml", "go.mod"):
            if (root / name).is_file():
                add(root / name)
                break
        return found[:6]

    def _entry_file(self) -> Path | None:
        main = re.search(r"^- __main__: (\S+)", self.facts, re.MULTILINE)
        if main and (self.root / main.group(1)).is_file():
            return self.root / main.group(1)
        alias = re.search(r"^- \S+ → ([\w.]+):\w+", self.facts, re.MULTILINE)
        if alias:
            module = alias.group(1).replace(".", "/")
            for base in ("src/", ""):
                for tail in (".py", "/__init__.py"):
                    candidate = self.root / f"{base}{module}{tail}"
                    if candidate.is_file():
                        return candidate
        return None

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
                f"[design_guide] The skill body is already part of the instructions; only a "
                f"supporting file of {SKILL_NAME} may be read (file=...)."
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

    def _reject(self, slot: str, problems: list[str], *, count: bool = True) -> str:
        if count:
            self._rejects[slot] = self._rejects.get(slot, 0) + 1
            if self._rejects[slot] >= 2 and any(g.slot == slot for g in self.queue):
                self._degrade(slot)
        return (
            "[design_guide] Question rejected (it does not use the question budget): "
            + "; ".join(problems)
            + ". Ask again in the form: [topic] observation in `backticks` + question; "
            "2-4 options."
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
        return (*kept, SKIP_OPTION)

    def answer(self, question: str, reply: str | None) -> ToolOutput:
        """Result of an `ask_user` call that the gate accepted."""
        assert self._pending is not None
        index, asked = self._pending
        self._pending = None
        gap = self.queue[index]
        for skipped in self.queue[:index]:  # the model went past these topics
            self.ledger.append(LedgerEntry(skipped.slot, skipped.question, None, "open", self.day))
        self.queue = self.queue[index + 1 :]
        stop = checks.wants_stop(reply)
        answer = checks.classify_answer(reply)
        self.asked_total += 1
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
                f"meaning and end the sentence with (kullanıcı, {self.day})."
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
        if kind == "offer":
            if reply is not None and checks.fold(reply).strip().startswith(("hayir", "no")):
                note = Note("skip", "kullanıcı rehberi reddetti; normal devam")
                return Move(notes=[note], abort=True, declined=True)
            return await self.open()
        return await self._story_received(reply)

    async def advance(self, final_text: str) -> Move:
        """The model stopped calling tools: judge the stage, move on, or ask once more."""
        try:
            if self.stage == "story":
                return await self._advance_story(final_text)
            if self.stage == "interview":
                return await self._leave_interview()
            if self.stage == "fill":
                return await self._advance_fill()
            if self.stage == "check":
                return await self._advance_check()
            self._save()
            return Move(
                notes=[Note("done", "rehber bitti", {"check": self.check_status})], done=True
            )
        except Exception as exc:  # the guide must never take the task down with it
            return self._crash(exc)

    def _crash(self, exc: Exception) -> Move:
        self.stage = "done"
        report = f"Rehber beklenmedik bir hatayla durdu: {type(exc).__name__}: {exc}"
        note = Note("skip", f"rehber durdu: {type(exc).__name__}: {exc}")
        return self._move([note], CLOSING.format(report=report))

    # S1 -------------------------------------------------------------------------------------

    async def _advance_story(self, text: str) -> Move:
        card = checks.parse_card(text)
        problems = checks.card_problems(card, self.root)
        unread = [p for p in self.must_read if p not in self.read_paths]
        if unread:
            problems.append(f"you did not read: {', '.join(unread)}")
        if problems and self._reprompts["story"] < REPROMPTS:
            self._reprompts["story"] += 1
            note = Note(
                "reprompt", f"S1 kart kabul edilmedi: {len(problems)} sorun", {"problems": problems}
            )
            return self._move([note], S1_REPROMPT.format(violations="; ".join(problems)))
        notes: list[Note] = []
        if problems:
            notes.append(Note("degrade", "S1 kartın bozuk alanları (bilinmiyor) sayıldı"))
        self.card = checks.sanitize_card(card, self.root)
        if not self.ask_tool:
            self._open_all(self.card)
            return await self._build_skeleton(notes)
        self._asking = "story"
        notes.append(self._goto("interview", "S1 kart tamam → S2 görüşme (hikâye onayı)"))
        return Move(notes=notes, question=self._story_ask())

    def _story_ask(self) -> Ask:
        card = self.card

        def show(tagged: checks.Tagged) -> str:
            return tagged.text if tagged.kind not in {"bilinmiyor", ""} else "bilinmiyor"

        lines = [
            "Projeyi şöyle anladım:",
            f"• Amaç: {show(card.purpose)}",
            f"• Kullanıcı: {show(card.user)}",
            f"• Ana akış: {show(card.flow)}",
            f"• En önemli kısıt: {show(card.constraint)}",
            f"• Tür: {self.type_name}",
        ]
        said = card.type.text
        if card.type.kind not in {"kod", "bilinmiyor"} and said and said != self.type_name:
            lines.append(f'  (Betik "{self.type_name}" dedi; model "{said}" önerdi.)')
        lines.append("Doğru mu?")
        return Ask(
            "story", "\n".join(lines), ("Doğru", "Kısmen: düzelteceğim", "Yanlış: anlatayım")
        )

    def _open_all(self, card: Card) -> None:
        """No interview (no ask tool): every gap is an open question."""
        for gap in checks.compute_gaps(card, confirmed=False):
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))

    # S2 -------------------------------------------------------------------------------------

    async def _story_received(self, reply: str | None) -> Move:
        verdict, text = checks.story_verdict(reply)
        self.story_status, self.story_text = verdict, text
        self.asked_total = 1
        story_q = "Hikâye kartı doğru mu?"
        if verdict == "unanswered":
            self.ledger.append(LedgerEntry("hikâye", story_q, None, "unanswered", self.day))
        else:
            shown = "Doğru" if verdict == "confirmed" else (text or "Kart kısmen doğru değil")
            self.ledger.append(LedgerEntry("hikâye", story_q, shown, "answered", self.day))
        confirmed = verdict == "confirmed"
        if confirmed:
            for slot, tagged, question in (
                ("amaç", self.card.purpose, "Sistemin amacı nedir?"),
                ("paydaş", self.card.user, "Sistemi kimler kullanıyor?"),
            ):
                if tagged.kind != "belge":
                    self.ledger.append(
                        LedgerEntry(
                            slot, question, f"{tagged.text} (kart onaylandı)", "answered", self.day
                        )
                    )
        gaps = checks.compute_gaps(self.card, confirmed=confirmed)
        room = max(QUESTION_BUDGET - self.asked_total, 0)
        self.queue, cut = gaps[:room], gaps[room:]
        for gap in cut:
            self.ledger.append(LedgerEntry(gap.slot, gap.question, None, "open", self.day))
        listing = "; ".join(
            f"[{g.slot}]" + (f" {g.subject}" if g.subject else "") for g in self.queue
        )
        story = {
            "confirmed": "confirmed: the card is right.",
            "corrected": f"corrected (overrides the card): «{text}»"
            if text
            else "the card is partly or wholly wrong; no details were given.",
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

    async def _build_skeleton(self, notes: list[Note]) -> Move:
        notes.append(self._goto("skeleton", "S2 görüşme bitti → S3 iskelet"))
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
        prompt = self._fill_prompt(doc)
        return self._move(notes, prompt)

    def _stop(self, notes: list[Note], reason: str) -> Move:
        self.stage = "done"
        notes.append(Note("skip", f"rehber durdu: {reason}"))
        return self._move(notes, CLOSING.format(report=f"Rehber durdu: {reason}"))

    def _ledger_text(self) -> str:
        lines: list[str] = []
        for number, e in enumerate(self.ledger, 1):
            if e.status == "answered":
                what = f"answered «{e.answer}» ({e.day})"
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
            doc, self._answered_dates(), self._unanswered(), self.template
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
        doc, users = checks.repair_user_tags(doc, self._answered_dates())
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
            await self._repair()
            code, errors = await self._check()
            self.check_errors = errors
            self.remaining = [v.render() for v in self.honesty(self._read_doc())]
            if code != 0:
                self._write_doc(checks.set_warning(self._read_doc(), len(errors), self.day))
            return await self._finish(notes, passed=code == 0)
        self.round += 1
        listing = "\n".join(f"- {p}" for p in problems[:MAX_LISTED])
        prompt = S5_PROMPT.format(round=self.round, max=CHECK_ROUNDS, errors=listing)
        notes.append(Note("reprompt", f"S5 tur {self.round}/{CHECK_ROUNDS}: {len(problems)} sorun"))
        return self._move(notes, prompt)

    async def _advance_check(self) -> Move:
        return await self._check_round([])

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
            self.render_note = html.relative_to(self.root).as_posix()
        else:
            self.render_note = (
                f"üretilemedi ({out.strip().splitlines()[-1][:120] if out.strip() else code})"
            )
        after = await self._git_status()
        if self._git_before is not None and after is not None:
            self.scope_violations = _outside(after - self._git_before)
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
        first = checks.open_questions(doc, self.template)
        lines = [
            f"Mimari doküman: {DOC}",
            f"Doğrulama (archdoc check): {self.check_status}"
            + (f" · {len(self.check_errors)} hata" if self.check_errors else ""),
            f"Kaynak etiketi oranı: %{round(stats.ratio * 100)} · Açık soru: "
            f"{checks.open_question_count(doc, self.template)} · (kullanıcı) etiketi: "
            f"{len(checks.USER_TAG.findall(checks.strip_generated(doc)))}",
            f"Görüşme: {len(asked)} soru sorulandı, {len(answered)} cevaplandı.",
        ]
        if first:
            lines.append("Açık sorular: " + " · ".join(f"{i}. {q}" for i, q in enumerate(first, 1)))
        lines.append(f"Rapor: {self.render_note}")
        lines.append(
            "Dürüstlük uyarıları: " + (" | ".join(self.remaining[:5]) if self.remaining else "yok")
        )
        lines.append(
            "Kapsam ihlali: "
            + (", ".join(self.scope_violations[:5]) if self.scope_violations else "yok")
        )
        return "\n".join(lines)


def _arguments(call: ToolCall) -> dict[str, Any]:
    try:
        data = json.loads(call.arguments)
    except ValueError:
        return {}
    return cast(dict[str, Any], data) if isinstance(data, dict) else {}


def _outside(lines: set[str]) -> list[str]:
    """`git status --porcelain` entries outside the document folder and the harness state."""
    found: list[str] = []
    for line in sorted(lines):
        path = line[3:].strip().strip('"').replace("\\", "/")
        if path.startswith(("docs/architecture/", ".openhood/")) or path in {
            "docs/architecture",
            "docs/",
            "docs",
            ".openhood",
        }:
            continue
        found.append(path)
    return found
