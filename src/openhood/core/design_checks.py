"""Model-free checks of the `design_guide` layer: pure functions over text (core/design_guide.py).

Everything here is a regex or a count: the story card parser, the gap list, the interview
gate, the answer classifier, the source-tag counter, the forbidden patterns (Y1-Y5) and the
deterministic repairs. The document is Turkish and so are its tags; identifiers are English.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# --- constants ------------------------------------------------------------------------------

DOC = "docs/architecture/README.md"
QUESTION_BUDGET = 7
CHECK_ROUNDS = 2
REPROMPTS = 1
TAG_RATIO_MIN = 0.8
MAX_FIELD_CHARS = 200
MAX_LIST = 3
MAX_QUESTION_CHARS = 300
OPEN_QUESTION = "Açık soru:"
NO_INFO = "Bu bölüm için bilgi yok:"
EMPTY_FILL = f"{OPEN_QUESTION} Bu bölüm doldurulamadı."

_TURKISH = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def fold(text: str) -> str:
    """Lower case without Turkish diacritics, for tolerant keyword matching."""
    return text.casefold().replace("\u0307", "").translate(_TURKISH)


# --- trigger --------------------------------------------------------------------------------

_TRIGGER = re.compile(
    r"\b(?:mimari\w*|architecture|arc42|uml|c4|tasarim\w*|design)\b.{0,40}"
    r"\b(?:dokuman\w*|belge\w*|diyagram\w*|diagrams?|sema\w*|docs?|documents?|documentation)\b"
    r"|\b(?:sinif\w*|siralama|sequence|class|paket\w*|package)\s+(?:diyagram\w*|diagrams?)\b"
    r"|\bproje\s+dokuman\w*"
)


def should_start(task: str) -> bool:
    return _TRIGGER.search(fold(task)) is not None


# --- tags and document structure --------------------------------------------------------------

_TAG = (
    r"\((?:kod|çıkarım(?::\s*[^)\n]+)?|kullanıcı(?: #\d+)?, \d{4}-\d{2}-\d{2}"
    r"|belge: [^)\n]+)\)"
)
TAG_END = re.compile(_TAG + r"[\s.;:*_`|]*$")
# `(kullanıcı #N, date)`: N is the interview row the user answered; the bare form has no row.
USER_TAG = re.compile(r"\(kullanıcı(?: #(\d+))?, (\d{4}-\d{2}-\d{2})\)")
DOC_TAG = re.compile(r"\(belge: ([^)\n]+)\)")
_GEN = re.compile(r"<!-- gen:([\w-]+) -->.*?<!-- /gen:\1 -->", re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_OPEN_LINE = re.compile(
    r"^[\s>*_\-\d.)]*(?:\*\*)?\s*(açık soru|bu bölüm için bilgi yok)\s*(?:\*\*)?\s*:", re.IGNORECASE
)


def _blank_keep_lines(match: re.Match[str]) -> str:
    return "\n" * match.group(0).count("\n")


def strip_generated(text: str) -> str:
    """Generated (`gen`) blocks and comments out, line count unchanged."""
    return _COMMENT.sub(_blank_keep_lines, _GEN.sub(_blank_keep_lines, text))


def is_open(text: str) -> bool:
    return _OPEN_LINE.match(text.strip()) is not None


@dataclass(frozen=True)
class Unit:
    """A claim unit: a paragraph, a list item or a table row (not header or separator)."""

    line: int
    section: str  # "1", "10", "about", "" (before the first section)
    text: str
    table: bool = False
    item: bool = False  # a list item


def _section_of(title: str) -> str:
    match = re.match(r"(\d+)\.", title)
    if match:
        return match.group(1)
    return "about" if fold(title).startswith("bu dokuman hakkinda") else "other"


def iter_units(text: str) -> list[Unit]:
    units: list[Unit] = []
    section = ""
    in_fence = False
    paragraph: list[str] = []
    start = 0
    in_table = False

    def flush() -> None:
        nonlocal paragraph
        if paragraph:
            joined = " ".join(p.strip() for p in paragraph)
            units.append(Unit(start, section, joined, item=bool(_LIST_ITEM.match(paragraph[0]))))
        paragraph = []

    for number, raw in enumerate(strip_generated(text).split("\n"), 1):
        if _FENCE.match(raw):
            flush()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(raw)
        if heading:
            flush()
            in_table = False
            if len(heading.group(1)) == 2:
                section = _section_of(heading.group(2))
            continue
        if not raw.strip():
            flush()
            in_table = False
            continue
        if raw.lstrip().startswith("|"):
            flush()
            if not in_table:  # first row of a table is its header
                in_table = True
                continue
            if not _TABLE_SEPARATOR.match(raw):
                units.append(Unit(number, section, raw.strip(), table=True))
            continue
        in_table = False
        if _LIST_ITEM.match(raw):
            flush()
            paragraph, start = [raw], number
        elif paragraph and raw.startswith((" ", "\t")):
            paragraph.append(raw)
        else:
            if paragraph and not _LIST_ITEM.match(paragraph[0]):
                paragraph.append(raw)
            else:
                flush()
                paragraph, start = [raw], number
    flush()
    return [u for u in units if u.section != ""]  # the title paragraph is template boilerplate


def unit_tagged(unit: Unit) -> bool:
    if is_open(unit.text) or TAG_END.search(unit.text):
        return True
    if unit.table:
        cells = [c.strip() for c in unit.text.strip().strip("|").split("|")]
        return any(TAG_END.search(c) or is_open(c) for c in cells)
    return False


def _plain(text: str) -> str:
    """The unit without a source tag a model may have appended to it."""
    return TAG_END.sub("", text).strip()


def boilerplate(template: str) -> set[str]:
    """Template-origin units (tag-stripped): they need no tag and are not the model's claims."""
    return {_plain(u.text) for u in iter_units(template)}


@dataclass(frozen=True)
class TagStats:
    tagged: int
    total: int
    untagged: tuple[Unit, ...]

    @property
    def ratio(self) -> float:
        return self.tagged / self.total if self.total else 1.0


def tag_stats(doc: str, template: str) -> TagStats:
    stock = boilerplate(template)
    units = [u for u in iter_units(doc) if _plain(u.text) not in stock]
    untagged = tuple(u for u in units if not unit_tagged(u))
    return TagStats(len(units) - len(untagged), len(units), untagged)


def open_question_count(doc: str, template: str) -> int:
    stock = boilerplate(template)
    return sum(u.text.count(OPEN_QUESTION) for u in iter_units(doc) if _plain(u.text) not in stock)


# What the code, git, the harness or the document's own making can answer is no question for a
# person: files, tests, commands, versions, diagrams, modules, methods, protocols, directions.
_NOT_HUMAN = re.compile(
    r"\b(?:kod\w*|test\w*|dosya\w*|diyagram\w*|commit\w*|surum\w*|modul\w*|metot\w*|"
    r"klasor\w*|dizin\w*|sinif\w*|fonksiyon\w*|komut\w*|import\w*|yol(?:lar\w*)?|"
    r"protokol\w*|bicim\w*)\b|algilanamad|dogrulanamad|uretildigi|^yon\??$"
)
_REASON = re.compile(r"\b(?:neden\w*|gerekce\w*)\b")


def human_question(question: str) -> bool:
    """A question only a person (product owner, team) can answer."""
    return _NOT_HUMAN.search(fold(question)) is None


def asks_reason(question: str) -> bool:
    return _REASON.search(fold(question)) is not None


def open_questions(doc: str, template: str, limit: int = 3) -> list[str]:
    """The questions the document asks, as clean text: only those a person can answer, tags and
    guesses cut off."""
    stock = boilerplate(template)
    found: list[str] = []
    for unit in iter_units(doc):
        if _plain(unit.text) in stock:
            continue
        for part in unit.text.split(OPEN_QUESTION)[1:]:
            question = re.split(r"\(tahmin:|\(çıkarım|\(kullanıcı|\(belge", part)[0]
            question = question.split("|")[0].strip(" |*_`").strip()
            if question and human_question(question):
                found.append(question)
    return found[:limit]


# --- violations -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Violation:
    code: str  # Y1..Y5, tags, ledger, view, blocks, headings
    line: int
    text: str
    hint: str

    def render(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        quote = f" -> {self.text[:90]}" if self.text else ""
        return f"[{self.code}] {where}{self.hint}{quote}"


_QUALITY_WORD = re.compile(
    r"performans|güvenilir|ölçeklen|güvenli|kullanılabilir|hızlı|sağlam|esnek"
    r"|bakım(?:ı)?\s+(?:kolay|süre|maliyet)",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:%|(?:sn|saniye|ms|milisaniye|dk|dakika|saat|gün|hafta|ay|yıl|mb|gb|kb|tb"
    r"|req|rps|istek|kullanıcı|kişi|adet|kat|satır|byte|kez|defa|kayıt|hata|ihlal|olay|s|m|h|d)\b)",
    re.IGNORECASE,
)
_CAUSAL = re.compile(r"çünkü|nedeniyle|amacıyla|tercih edil|seçil", re.IGNORECASE)
_SOURCED = re.compile(r"\(kullanıcı(?: #\d+)?,|\(belge: ")
_PLACEHOLDER = re.compile(r"\(doldur\)|\bTBD\b|^[\s>*_\-\d.)]*(?:\*\*)?TODO\b")


def hint_lines(template: str) -> set[str]:
    """Sentences of the template's hint comments: copying them into the body is an echo (Y4)."""
    found: set[str] = set()
    for comment in _COMMENT.findall(_GEN.sub("", template)):
        inner = re.sub(r"^<!--\s*(?:kaynak:[^.\n]*\.\s*)?|\s*-->$", "", comment)
        for line in inner.split("\n"):
            if len(line.strip()) >= 30 and not line.strip().startswith("|"):  # tables are skeletons
                found.add(line.strip())
    return found


def doc_paths(tag: str) -> list[str]:
    """Paths named inside a `(belge: …)` tag."""
    paths: list[str] = []
    for part in re.split(r"[,;]", tag):
        path = re.sub(r":\d+(?:-\d+)?$|#.*$", "", part.strip().strip("`"))
        if path and not path.startswith(("http://", "https://")):
            paths.append(path)
    return paths


def missing_doc_paths(line: str, root: Path) -> list[str]:
    return [p for tag in DOC_TAG.findall(line) for p in doc_paths(tag) if _gone(root, p)]


def _gone(root: Path, path: str) -> bool:
    """A path the tag names that is not on disk; the template's own "yol" is no claim."""
    return path != "yol" and not (root / path).exists()


def _bare(text: str) -> bool:
    """A short bare name (no sentence): it makes no claim."""
    plain = TAG_END.sub("", text.lstrip("-*+ 0123456789.)")).strip()
    return len(plain.split()) <= 3 and not re.search(r"[.:;!?\d]", plain)


def _unmeasured(unit: Unit) -> bool:
    """A quality word without its own measure or open question. In a table row every cell
    stands alone: a name cell may be bare, a claim cell needs its own number or `Açık soru`."""
    if unit.table:
        cells = [c.strip() for c in unit.text.strip().strip("|").split("|")]
        return any(
            _QUALITY_WORD.search(c)
            and not (_MEASURE.search(c) or OPEN_QUESTION in c)
            and not (i == 0 and _bare(c))  # only the name column may be a bare name
            for i, c in enumerate(cells)
        )
    if not _QUALITY_WORD.search(unit.text):
        return False
    return not (_MEASURE.search(unit.text) or OPEN_QUESTION in unit.text)


def _tree_item(unit: Unit) -> bool:
    """A short bare item of the quality tree in section 10 makes no claim."""
    bare = TAG_END.sub("", unit.text.lstrip("-*+ 0123456789.)")).strip()
    return (
        unit.item
        and unit.section == "10"
        and len(bare.split()) <= 3
        and not re.search(r"[.:;!?\d]", bare)
    )


def scan_forbidden(doc: str, root: Path, template: str) -> list[Violation]:
    """Y1-Y5 over the document (generated blocks, comments and code fences are out)."""
    stock = boilerplate(template)
    echoes = hint_lines(template)
    found: list[Violation] = []
    for unit in iter_units(doc):
        if _plain(unit.text) in stock:
            continue
        if unit.section in {"1", "10"}:
            text = unit.text
            if _unmeasured(unit) and not _tree_item(unit):
                found.append(
                    Violation(
                        "Y1",
                        unit.line,
                        text,
                        "quality goal without a number and unit: add one the user gave, or "
                        f'write "{OPEN_QUESTION} <what is the target?>"',
                    )
                )
        if unit.section in {"4", "9"}:
            text = unit.text
            if _CAUSAL.search(text) and not is_open(text) and not _SOURCED.search(text):
                found.append(
                    Violation(
                        "Y3",
                        unit.line,
                        text,
                        "a reason without a (kullanıcı, …) or (belge: …) source: write "
                        f'"{OPEN_QUESTION} Why …? (tahmin: …)"',
                    )
                )
    in_fence = False
    for number, line in enumerate(strip_generated(doc).split("\n"), 1):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.strip():
            continue
        if _PLACEHOLDER.search(line) or line.strip() in echoes:
            found.append(
                Violation("Y4", number, line.strip(), "placeholder or template echo left in text")
            )
        for path in missing_doc_paths(line, root):
            found.append(
                Violation("Y5", number, line.strip(), f"(belge: {path}) does not exist on disk")
            )
    return found


def user_tag_ok(match: re.Match[str], rows: Mapping[int, str]) -> bool:
    """A `(kullanıcı #N, date)` tag needs answered ledger row N with that date."""
    number = match.group(1)
    return number is not None and rows.get(int(number)) == match.group(2)


def _stems(text: str) -> set[str]:
    """Content words by their first five letters (Turkish suffixes vary): for overlap tests."""
    plain = re.sub(r"\([^)\n]*\)", " ", text)  # tags and parentheses carry no claim
    return {w[:5] for w in re.findall(r"\w+", fold(plain)) if len(w) > 3}


def _claim_text(text: str) -> str:
    """The words of a claim: no tags, no paths in parentheses, no list number at the start."""
    body = re.sub(r"\([^)\n]*\)", " ", text)
    return re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", body)


def unbacked_user_tags(
    doc: str, refs: Mapping[int, str], threshold: float = 0.75
) -> list[tuple[int, str, int]]:
    """(line, text, row) of claims tagged `(kullanıcı #N, …)` whose words are mostly not in what
    the user actually said or confirmed in row N (`refs`: row -> the answer, or for a confirmed
    card the card). A technical sentence derived from the card is the model's inference."""
    found: list[tuple[int, str, int]] = []
    for unit in iter_units(doc):
        for match in USER_TAG.finditer(unit.text):
            if match.group(1) is None or int(match.group(1)) not in refs:
                continue  # an unbacked row is the other check's business
            claim = _stems(USER_TAG.sub(" ", unit.text))
            if not claim:
                continue
            ref = refs[int(match.group(1))]
            shared = len(claim & _stems(ref)) / len(claim)
            invented = set(re.findall(r"\d+", _claim_text(unit.text))) - set(
                re.findall(r"\d+", _claim_text(ref))
            )  # a figure the user never gave
            if shared < threshold or invented:
                found.append((unit.line, unit.text, int(match.group(1))))
                break
    return found


def repair_unbacked_user_tags(doc: str, refs: Mapping[int, str]) -> tuple[str, int]:
    """Those tags become `(çıkarım)`: the sentence stays, it no longer claims the user said it."""
    lines = doc.split("\n")
    changed = 0
    for line, _text, row in unbacked_user_tags(doc, refs):
        pattern = re.compile(rf"\(kullanıcı #{row}, \d{{4}}-\d{{2}}-\d{{2}}\)")
        for index in range(line - 1, len(lines)):
            if pattern.search(lines[index]):
                lines[index] = pattern.sub("(çıkarım)", lines[index])
                changed += 1
                break
            if index > line - 1 and not lines[index].strip():
                break
    return "\n".join(lines), changed


def ledger_violations(
    doc: str, rows: Mapping[int, str], unanswered: int, template: str
) -> list[Violation]:
    """Y2 and the question ledger. rows: answered row number -> its date."""
    outside = strip_generated(doc)
    found: list[Violation] = []
    for match in USER_TAG.finditer(outside):
        if not user_tag_ok(match, rows):
            line = outside.count("\n", 0, match.start()) + 1
            found.append(
                Violation(
                    "Y2",
                    line,
                    match.group(0),
                    "no answered interview row backs this tag: use (kullanıcı #N, date) with the "
                    "row number and date from the ledger, or (çıkarım)",
                )
            )
    asked_open = open_question_count(doc, template)
    if asked_open < unanswered:
        found.append(
            Violation(
                "ledger",
                0,
                "",
                f"{unanswered} question(s) went unanswered but the document has "
                f'{asked_open} "{OPEN_QUESTION}" line(s): write one per unanswered question',
            )
        )
    return found


# --- views, headings, gen blocks --------------------------------------------------------------


@dataclass(frozen=True)
class View:
    number: str
    title: str
    hint: str


VIEWS: dict[str, View] = {
    "containers": View("5.4", "Konteynerler (C4 Seviye 2)", "`flowchart`: one box per process."),
    "surface": View(
        "5.5",
        "Dış yüzey",
        "Table `Ad | Tür | İşleyen dosya | Yetki | Not` of API endpoints, "
        "commands or exported symbols.",
    ),
    "data-model": View("5.6", "Veri modeli", "`erDiagram` plus a table or file catalogue."),
    "ui-map": View("5.7", "Arayüz haritası", "Route, page, component table; state stores."),
    "state-machine": View(
        "6.3", "Durum makinesi", "`stateDiagram-v2`; state names are the code's Enum members."
    ),
    "pipeline": View(
        "6.3", "Veri hattı", "`flowchart LR` plus a table `Girdi | Dönüşüm | Çıktı | Biçim`."
    ),
    "hw-interfaces": View(
        "3.1", "Donanım arayüzleri", "Table `Arayüz | Aygıt/yol | Protokol | Yetki`."
    ),
    "deployment": View(
        "7.1", "Dağıtım düğümleri", "Table `Yapı taşı | Düğüm | Not` plus a node `flowchart`."
    ),
    "trust-boundary": View(
        "8.1", "Güven sınırları", "Table of process, user and network boundaries."
    ),
}
REQUIRED_VIEWS: dict[str, tuple[str, ...]] = {
    "web-service": ("surface", "deployment"),
    "web-frontend": ("ui-map",),
    "full-stack": ("containers", "surface", "ui-map", "deployment"),
    "cli-tool": ("surface",),
    "library": ("surface",),
    "data-ml": ("pipeline", "data-model"),
    "device-agent": ("hw-interfaces", "state-machine", "deployment", "trust-boundary"),
    "game-tooling": ("pipeline", "surface"),
}


def required_views(project_type: str) -> list[View]:
    return [VIEWS[v] for v in REQUIRED_VIEWS.get(project_type, ())]


def _view_heading(view: View) -> str:
    return f"### {view.number} {view.title}"


def _section_end(text: str, number: str) -> int:
    """Offset where `## <number>.` ends (start of the next `## ` heading or the end)."""
    start = re.search(rf"^## {re.escape(number)}\. ", text, re.MULTILINE)
    if start is None:
        return len(text)
    nxt = re.search(r"^## ", text[start.end() :], re.MULTILINE)
    return start.end() + nxt.start() if nxt else len(text)


def add_view_headings(doc: str, views: Sequence[View]) -> str:
    for view in views:
        if re.search(rf"^###\s+{re.escape(view.number)}\s", doc, re.MULTILINE):
            continue
        end = _section_end(doc, view.number.split(".")[0])
        block = f"\n{_view_heading(view)}\n\n<!-- kaynak: çıkarım. {view.hint} -->\n\n"
        head = doc[:end].rstrip("\n")
        doc = head + "\n" + block + doc[end:].lstrip("\n")
    return doc


def _block(rows: Sequence[Sequence[str]]) -> str:
    head = "| # | Konu | Soru | Cevap | Tarih |\n|---|---|---|---|---|"

    def cell(value: str) -> str:
        return " ".join(value.split()).replace("|", "\\|")

    body = "\n".join("| " + " | ".join(cell(c) for c in row) + " |" for row in rows)
    return f"<!-- gen:interview -->\n{head}\n{body}\n<!-- /gen:interview -->"


def set_interview_block(doc: str, rows: Sequence[Sequence[str]]) -> str:
    """Interview table into the doc: replaces the block, else goes into the about-section (or
    right after the header block when the template has none)."""
    block = _block(rows)
    pattern = re.compile(r"<!-- gen:interview -->.*?<!-- /gen:interview -->", re.DOTALL)
    if pattern.search(doc):
        return pattern.sub(lambda _: block, doc)
    about = re.search(r"^## Bu doküman hakkında[^\n]*\n", doc, re.MULTILINE)
    if about:
        nxt = re.search(r"^## ", doc[about.end() :], re.MULTILINE)
        end = about.end() + nxt.start() if nxt else len(doc)
        return doc[:end].rstrip("\n") + f"\n\n### Görüşme kaydı\n\n{block}\n\n" + doc[end:]
    first = re.search(r"^## ", doc, re.MULTILINE)
    at = first.start() if first else len(doc)
    return doc[:at] + f"### Görüşme kaydı\n\n{block}\n\n" + doc[at:]


def gen_bodies(doc: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2).strip()
        for m in re.finditer(r"<!-- gen:([\w-]+) -->\n?(.*?)<!-- /gen:\1 -->", doc, re.DOTALL)
    }


def changed_blocks(before: dict[str, str], doc: str) -> list[str]:
    now = gen_bodies(doc)
    return [name for name, body in before.items() if name != "header" and now.get(name) != body]


def doc_headings(text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^## (.+)$", text, re.MULTILINE)]


def missing_headings(doc: str, template: str) -> list[str]:
    """Template `## ` headings that are gone from the document, or "order" if they moved."""
    have = doc_headings(doc)
    wanted = doc_headings(template)
    gone = [h for h in wanted if h not in have]
    if gone:
        return gone
    kept = [h for h in have if h in wanted]
    return [] if kept == [h for h in wanted if h in kept] else ["(heading order changed)"]


def _subtree_content(doc: str, start: int, end: int) -> str:
    body = _COMMENT.sub("", doc[start:end])
    return re.sub(r"^#{3,} .*$", "", body, flags=re.MULTILINE).strip()


def view_violations(doc: str, views: Sequence[View]) -> list[Violation]:
    found: list[Violation] = []
    for view in views:
        match = re.search(rf"^### {re.escape(view.number)}\s[^\n]*\n", doc, re.MULTILINE)
        if match is None:
            found.append(Violation("view", 0, "", f"heading {view.number} {view.title} is gone"))
            continue
        nxt = re.search(r"^#{1,3} ", doc[match.end() :], re.MULTILINE)
        end = match.end() + nxt.start() if nxt else len(doc)
        if not _subtree_content(doc, match.end(), end):
            found.append(
                Violation(
                    "view",
                    doc[: match.start()].count("\n") + 1,
                    view.title,
                    f'{view.number} is empty: fill it or write "{OPEN_QUESTION} …" / "{NO_INFO} …"',
                )
            )
    return found


def empty_sections(doc: str) -> list[tuple[int, str]]:
    """(offset where a line can go, title) of `##` and view `###` sections with no content."""
    found: list[tuple[int, str]] = []
    heads = list(re.finditer(r"^(##|###) (.+)$", doc, re.MULTILINE))
    for index, head in enumerate(heads):
        level, title = head.group(1), head.group(2)
        if level == "##" and not re.match(r"\d+\. ", title):
            continue
        if level == "###" and not re.match(r"\d+\.\d+ ", title):
            continue
        end = len(doc)
        for later in heads[index + 1 :]:
            if later.group(1) == "##" or level == "###":
                end = later.start()
                break
        body = doc[head.end() : end]
        if level == "##" and _GEN.search(body):
            continue  # a section with generated content is filled
        if level == "###" and _GEN.search(body):
            continue
        if not _subtree_content(doc, head.end(), end):
            found.append((head.end() + len(doc[head.end() : end].rstrip()), title))
    return found


# --- deterministic repairs -----------------------------------------------------------------------


def repair_user_tags(doc: str, rows: Mapping[int, str]) -> tuple[str, int]:
    """Demote `(kullanıcı …)` no answered row backs to `(çıkarım)`; the table is left alone."""
    demoted = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal demoted
        if user_tag_ok(match, rows):
            return match.group(0)
        demoted += 1
        return "(çıkarım)"

    parts = re.split(r"(<!-- gen:interview -->.*?<!-- /gen:interview -->)", doc, flags=re.DOTALL)
    out = [p if p.startswith("<!-- gen:interview") else USER_TAG.sub(swap, p) for p in parts]
    return "".join(out), demoted


def repair_doc_tags(doc: str, root: Path) -> tuple[str, int]:
    """Demote `(belge: path)` whose path is gone, and a bare `(belge)` that names none."""
    demoted = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal demoted
        if not any(_gone(root, p) for p in doc_paths(match.group(1))):
            return match.group(0)
        demoted += 1
        return "(çıkarım)"

    fixed = DOC_TAG.sub(swap, doc)
    fixed, bare = re.subn(r"\(belge\)", "(çıkarım)", fixed)
    return fixed, demoted + bare


def fill_empty(doc: str) -> tuple[str, int]:
    """Visible gap for empty sections; never a claim."""
    filled = 0
    for offset, _title in reversed(empty_sections(doc)):
        doc = doc[:offset] + f"\n\n{EMPTY_FILL}" + doc[offset:]
        filled += 1
    return doc, filled


WARNING_LINE = re.compile(r"^> Uyarı: doğrulama KALDI.*\n?", re.MULTILINE)


def set_warning(doc: str, errors: int, day: str) -> str:
    doc = WARNING_LINE.sub("", doc)
    line = (
        f"> Uyarı: doğrulama KALDI ({errors} hata, {day}). "
        "Aşağıdaki diyagramlardan bazıları kodla uyuşmuyor."
    )
    marker = "<!-- /gen:header -->"
    at = doc.find(marker)
    if at < 0:
        first = doc.find("\n")
        at = first + 1 if first >= 0 else len(doc)
        return doc[:at] + f"\n{line}\n" + doc[at:]
    at += len(marker)
    return doc[:at] + f"\n\n{line}" + doc[at:]


# --- package summary ------------------------------------------------------------------------------

MAX_SUMMARY_CHARS = 700
_SUMMARY_FIELDS = (
    ("does", "Ne yapar"),
    ("concepts", "Kavramlar"),
    ("surface", "Arayüz"),
    ("depends", "Bağımlılık"),
    ("read", "Okunan"),
)


@dataclass(frozen=True)
class PackageSummary:
    package: str = ""
    does: str = ""
    concepts: tuple[str, ...] = ()
    surface: str = ""
    depends: tuple[str, ...] = ()
    read: tuple[str, ...] = ()  # what the model says it read (the harness keeps its own list)
    found: bool = False

    @property
    def known(self) -> bool:
        return bool(self.does) and fold(self.does).strip(" .") != "bilinmiyor"


def _items(raw: str) -> tuple[str, ...]:
    parts = re.split(r"\s*[;,]\s*", raw.strip())
    return tuple(p.strip(" `.") for p in parts if p.strip(" `.") and fold(p) != "yok")


def parse_package_summary(text: str) -> PackageSummary:
    """The `PAKET ÖZETİ` block of a reply; no block gives `PackageSummary(found=False)`."""
    lines = [ln.rstrip() for ln in text.replace("```", "").split("\n")]
    start = next((i for i, ln in enumerate(lines) if fold(ln).strip(" *#") == "paket ozeti"), None)
    if start is None:
        return PackageSummary()
    values: dict[str, str] = {}
    package = ""
    for line in lines[start + 1 :]:
        head, sep, rest = line.partition(":")
        if not sep:
            continue
        label = fold(head.strip().strip("*-• "))
        if label == "paket":
            package = rest.strip(" `*")
        for key, name in _SUMMARY_FIELDS:
            if label == fold(name):
                values[key] = rest.strip()
    return PackageSummary(
        package=package,
        does=values.get("does", "").strip("* ")[:MAX_SUMMARY_CHARS],  # clipped, never refused
        concepts=_items(values.get("concepts", "")),
        surface=values.get("surface", ""),
        depends=_items(values.get("depends", "")),
        read=_items(values.get("read", "")),
        found=True,
    )


def summary_problems(summary: PackageSummary, read_count: int) -> list[str]:
    """Why a package summary is not acceptable (empty list: accepted)."""
    if not summary.found:
        return ["no summary: reply with the block starting at the line 'PAKET ÖZETİ'"]
    problems: list[str] = []
    if not summary.does:
        problems.append("Ne yapar: missing")
    if read_count == 0:
        problems.append("you read no file of this package: read its start files first")
    return problems


# --- story card --------------------------------------------------------------------------------

UNKNOWN = "(bilinmiyor)"
_CARD_TAG = re.compile(
    r"\((belge|çıkarım|cikarim|bilinmiyor|kod)(?::\s*([^)]*))?\)[\s.]*$", re.IGNORECASE
)
_CARD_FIELDS = (
    ("purpose", "Amaç"),
    ("user", "Kullanıcı"),
    ("flow", "Ana akış"),
    ("constraint", "Kısıt"),
    ("type", "Tür"),
)
_PRODUCT_FIELDS = frozenset({"purpose", "user", "flow", "constraint"})  # the user reads these


@dataclass(frozen=True)
class Tagged:
    text: str
    kind: str  # belge | çıkarım | bilinmiyor | kod | "" (no tag)
    paths: tuple[str, ...] = ()

    def render(self) -> str:
        tag = f"({self.kind}{': ' + ', '.join(self.paths) if self.paths else ''})"
        return f"{self.text} {tag}" if self.kind else self.text


NOT_FOUND = Tagged("bilinmiyor", "bilinmiyor")


def parse_tagged(raw: str) -> Tagged:
    value = raw.strip()
    match = _CARD_TAG.search(value)
    if match is None:
        if fold(value.strip("() .")) == "bilinmiyor":
            return NOT_FOUND
        return Tagged(value, "")
    kind = fold(match.group(1))
    kind = "çıkarım" if kind == "cikarim" else kind
    paths = tuple(doc_paths(match.group(2) or ""))
    return Tagged(value[: match.start()].strip(" —-"), kind, paths)


@dataclass(frozen=True)
class Decision:
    text: str
    why: Tagged


@dataclass(frozen=True)
class Term:
    name: str
    meaning: Tagged


@dataclass(frozen=True)
class Card:
    purpose: Tagged = NOT_FOUND
    user: Tagged = NOT_FOUND
    flow: Tagged = NOT_FOUND
    constraint: Tagged = NOT_FOUND
    type: Tagged = NOT_FOUND
    conflict: Tagged = NOT_FOUND  # where a document contradicts the code, when it does
    decisions: tuple[Decision, ...] = ()
    terms: tuple[Term, ...] = ()
    present: frozenset[str] = frozenset()  # field keys the reply had
    found: bool = False


_DECISION_SPLIT = re.compile(r"\s+[—–-]+\s+neden\s*:\s*", re.IGNORECASE)
_TERM_SPLIT = re.compile(r"\s+[—–]\s+|\s+-\s+")


def _label(line: str) -> tuple[str, str] | None:
    head, sep, rest = line.partition(":")
    if not sep:
        return None
    return fold(head.strip().strip("*-• ")), rest.strip()


def parse_card(text: str) -> Card:
    """The card out of a reply; no card line gives `Card(found=False)`."""
    lines = [ln.rstrip() for ln in text.replace("```", "").split("\n")]
    start = next((i for i, ln in enumerate(lines) if fold(ln).strip(" *#") == "hikaye karti"), None)
    if start is None:
        return Card()
    values: dict[str, Tagged] = {}
    decisions: list[Decision] = []
    terms: list[Term] = []
    section = ""
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        item = re.match(r"^\s*[-*•]\s+(.*)$", line)
        if item:
            body = item.group(1).strip()
            if section == "decisions":
                parts = _DECISION_SPLIT.split(body, maxsplit=1)
                why = parse_tagged(parts[1]) if len(parts) == 2 else NOT_FOUND
                decisions.append(Decision(parse_tagged(parts[0]).text, why))
            elif section == "terms":
                parts = _TERM_SPLIT.split(body, maxsplit=1)
                meaning = parse_tagged(parts[1]) if len(parts) == 2 else NOT_FOUND
                terms.append(Term(parts[0].strip(" `*"), meaning))
            continue
        parsed = _label(line)
        if parsed is None:
            continue
        label, rest = parsed
        for key, name in _CARD_FIELDS:
            if label == fold(name):
                values[key] = parse_tagged(rest)
                section = ""
                break
        else:
            if label == "celiski":
                values["conflict"] = parse_tagged(rest)
            elif label == "kararlar":
                section = "decisions"
            elif label == "terimler":
                section = "terms"
    return Card(
        **values,
        decisions=tuple(decisions),
        terms=tuple(terms),
        present=frozenset(values),
        found=True,
    )


def _tag_problem(
    name: str, value: Tagged, root: Path, *, allow_code: bool = False, product: bool = False
) -> str | None:
    if product and (names := code_names(value.text)):
        return f"{name}: product language only, no code names ({', '.join(names[:3])})"
    if value.kind == "":
        return f"{name}: ends without a tag; use (belge: path), (çıkarım: path) or (bilinmiyor)"
    if value.kind == "kod" and not allow_code:
        return f"{name}: (kod) is only for the Tür line"
    if value.kind in {"belge", "çıkarım"} and not value.paths:
        return f"{name}: ({value.kind}) needs a path"
    if len(value.text) > MAX_FIELD_CHARS:
        return f"{name}: longer than {MAX_FIELD_CHARS} characters"
    missing = [p for p in value.paths if not (root / p).exists()]
    if missing:
        return f"{name}: paths not on disk: {', '.join(missing)}"
    return None


def card_problems(card: Card, root: Path) -> list[str]:
    """Why the card is not acceptable (empty list: accepted); the model sees these."""
    if not card.found:
        return ["no card: reply with the story card starting at the line 'HİKÂYE KARTI'"]
    problems = [f"{name}: missing" for key, name in _CARD_FIELDS if key not in card.present]
    for key, name in _CARD_FIELDS:
        if key in card.present:
            problem = _tag_problem(
                name,
                getattr(card, key),
                root,
                allow_code=key == "type",
                product=key in _PRODUCT_FIELDS,
            )
            if problem:
                problems.append(problem)
    if len(card.decisions) > MAX_LIST:
        problems.append(f"Kararlar: at most {MAX_LIST}")
    if len(card.terms) > MAX_LIST:
        problems.append(f"Terimler: at most {MAX_LIST}")
    for decision in card.decisions:
        if code_names(decision.text) or code_names(decision.why.text):
            problems.append(f"karar '{decision.text[:30]}': product language only, no code names")
        problem = _tag_problem(f"karar '{decision.text[:30]}' neden", decision.why, root)
        if problem and decision.why.kind != "":
            problems.append(problem)
        elif decision.why.kind == "":
            problems.append(f"karar '{decision.text[:30]}': 'neden:' needs a tag or bilinmiyor")
    for term in card.terms:
        if code_names(term.name) or code_names(term.meaning.text):
            problems.append(f"terim '{term.name}': product language only, no code names")
        problem = _tag_problem(f"terim '{term.name}'", term.meaning, root)
        if problem:
            problems.append(problem)
    return problems


def sanitize_card(card: Card, root: Path) -> Card:
    """Fields that fail validation become (bilinmiyor): the model's claim is dropped, not fixed."""

    def clean(name: str, value: Tagged, allow_code: bool = False, product: bool = False) -> Tagged:
        problem = _tag_problem(name, value, root, allow_code=allow_code, product=product)
        return NOT_FOUND if problem else value

    return Card(
        purpose=clean("Amaç", card.purpose, product=True),
        user=clean("Kullanıcı", card.user, product=True),
        flow=clean("Ana akış", card.flow, product=True),
        constraint=clean("Kısıt", card.constraint, product=True),
        type=clean("Tür", card.type, allow_code=True),
        conflict=clean("Çelişki", card.conflict),
        decisions=tuple(
            Decision(d.text, clean("neden", d.why))
            for d in card.decisions[:MAX_LIST]
            if not (code_names(d.text) or code_names(d.why.text))
        ),
        terms=tuple(
            Term(x.name, clean("terim", x.meaning))
            for x in card.terms[:MAX_LIST]
            if not (code_names(x.name) or code_names(x.meaning.text))
        ),
        present=card.present,
        found=card.found,
    )


# --- interview -----------------------------------------------------------------------------------

SLOTS = {
    "hikaye": "hikâye",
    "amac": "amaç",
    "paydas": "paydaş",
    "kalite": "kalite",
    "kisit": "kısıt",
    "karar": "karar",
    "terim": "terim",
}
SLOT_ORDER = {"hikâye": 0, "amaç": 1, "paydaş": 2, "kalite": 3, "kısıt": 4, "karar": 5, "terim": 6}


@dataclass(frozen=True)
class Gap:
    slot: str
    subject: str  # what the card says (the model's hint), may be empty
    question: str  # the open question written into the document when nobody answers
    ask: bool = True  # False: the same source was asked already; it goes to the ledger as open


def _names(text: str) -> set[str]:
    return set(re.findall(r"`([^`\n]+)`", text))


def _sources(tagged: Tagged) -> set[str]:
    return set(tagged.paths) | _names(tagged.text)


def compute_gaps(card: Card, *, confirmed: bool) -> list[Gap]:
    """Card fields that are empty or only guessed, in question order (modelless)."""
    gaps: list[Gap] = []
    if not confirmed and card.purpose.kind != "belge":
        gaps.append(Gap("amaç", card.purpose.text, "Sistemin amacı nedir?"))
    if not confirmed and card.user.kind != "belge":
        gaps.append(
            Gap(
                "paydaş",
                card.user.text,
                "Sistemi ve bu dokümanı kimler kullanıyor, ne bekliyorlar?",
            )
        )
    gaps.append(
        Gap(
            "kalite", "", "Hangi kalite hedefi hangi ölçüyle önemli (ör. süre, kesintisiz çalışma)?"
        )
    )
    if card.constraint.kind != "belge":
        gaps.append(
            Gap(
                "kısıt",
                card.constraint.text,
                "Tasarımı sınırlayan organizasyon kısıtı var mı (süre, ekip, lisans, platform)?",
            )
        )
    seen = _sources(card.constraint) if card.constraint.kind != "belge" else set()
    for d in card.decisions:  # one question per source: the constraint's own file is asked once
        if d.why.kind == "belge":
            continue
        keys = _sources(d.why) | _names(d.text)
        question = f"{d.text} kararının nedeni nedir?"
        if keys & seen and seen:
            gaps.append(Gap("karar", d.text, question, ask=False))
            continue
        seen |= keys
        gaps.append(Gap("karar", d.text, question))
    gaps += [
        Gap("terim", t.name, f"{t.name} terimi ne anlama geliyor?")
        for t in card.terms
        if t.meaning.kind in {"bilinmiyor", ""}
    ]
    return gaps


_UNANSWERED = re.compile(
    r"^(bilmiyorum(\s*/\s*atla)?|bilmem|emin degilim|fikrim yok|atla|gec|pas|skip|sonra|-|\?"
    r"|i don'?t know(\s*/\s*skip)?|dont know|no idea)$"
)
# The whole answer must be a stop request ("Yeterli hız: 2 saniye" is an answer).
_STOP = re.compile(
    r"^(?:(?:yeter|sorma|bu kadar|artik|daha fazla sorma|that'?s enough|stop)[\s,.!]*)+$"
)
# One loose word ("yeterli" can be an answer) ends the interview only for a yes/no question.
_WEAK_STOP = re.compile(r"^(?:yeterli|tamam yeter|enough)[\s,.!]*$")
_YES_NO = {"evet", "hayir", "yes", "no", "var", "yok"}
_CONFIRM = re.compile(
    r"^(dogru|evet|tamam|onay|onayliyorum|aynen|tabi|yes|yep|ok|okay|correct|right)$"
)


def classify_answer(reply: str | None) -> str | None:
    """The user's answer, or None when it is no answer (empty, "bilmiyorum", "atla", …)."""
    if reply is None or not reply.strip():
        return None
    plain = re.sub(r"[.!\s]+$", "", fold(reply).strip())
    if _UNANSWERED.match(plain) or _STOP.match(plain):
        return None
    return reply.strip()


def is_yes_no(options: Sequence[str]) -> bool:
    return bool(options) and {fold(o).strip(" .!?") for o in options} <= _YES_NO


def wants_stop(reply: str | None, *, yes_no: bool = False) -> bool:
    if reply is None:
        return False
    plain = fold(reply).strip()
    return _STOP.match(plain) is not None or (yes_no and _WEAK_STOP.match(plain) is not None)


def story_verdict(reply: str | None, partial_labels: Sequence[str] = ()) -> tuple[str, str | None]:
    """("confirmed" | "corrected" | "unanswered", the user's correction text or None).

    Only a bare confirmation confirms; "Evet ama …" is a correction and keeps its text. A picked
    "partly / wrong" option without any text gives ("corrected", None): ask for the details."""
    answer = classify_answer(reply)
    if answer is None:
        return "unanswered", None
    plain = re.sub(r"[.!\s]+$", "", fold(answer).strip())
    if _CONFIRM.match(plain):
        return "confirmed", None
    if plain in {re.sub(r"[.!\s]+$", "", fold(label)) for label in partial_labels}:
        return "corrected", None
    return "corrected", answer


@dataclass(frozen=True)
class Asked:
    slot: str  # canonical slot name, "" when the question has no valid prefix
    body: str
    options: tuple[str, ...]  # the model's options without any "I don't know" entry
    problems: tuple[str, ...]


_CODE_NAME = re.compile(
    r"`[^`\n]+`"
    r"|\b[\w/-]+\.(?:py|pyi|ts|tsx|js|jsx|rs|go|java|kt|rb|php|cs|cpp|toml|ya?ml|json|md|sh)\b"
    r"|\b\w+\(\)"
    r"|\b[a-z0-9]+_[a-z0-9_]+\b"  # snake_case
    r"|\b[A-Z0-9]+_[A-Z0-9_]+\b"  # CONSTANT_NAME
    r"|\b[A-Za-z_]\w*\.[a-z_]\w+\b"  # dotted names: Service.open, app.belge.common
    r"|\b[a-z]+(?:[A-Z][a-z0-9]+)+\b"  # camelCase
    r"|\b(?:[A-Z][a-z0-9]+){2,}\b"  # PascalCase with two or more humps
    r"|[\w.-]+(?:/[\w.-]+){2,}"  # a path of three or more parts
)
# Product, brand, domain and mail names that look like code but are plain words for a product
# owner (checked first, their text is removed before the code patterns run).
_NOT_CODE = re.compile(
    r"\b(?:node|vue|next|nuxt|react|express|d3|three|chart|alpine|angular|ember|backbone|socket"
    r"|knockout|svelte)\.js\b|\breadme\.md\b|\.net\b"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:gov|com|org|net|edu|io|dev|co|biz|info)(?:\.[a-z]{2})?\b"
    r"|\b(?:YouTube|GitHub|GitLab|JavaScript|TypeScript|LinkedIn|WhatsApp|OpenAI|WordPress"
    r"|PowerPoint|SharePoint|OneDrive|PayPal|iPhone|iPad|eBay|PostgreSQL|MySQL|MongoDB|DevOps"
    r"|AutoCAD|ArcGIS|OpenStreetMap|FaceTime|LibreOffice|OpenOffice|TeamViewer|AnyDesk)\b",
    re.IGNORECASE,
)


def code_names(text: str) -> list[str]:
    """Code-looking names in text meant for a product owner: backticks, files, snake_case,
    camelCase, PascalCase, constants, dotted names and paths."""
    return [m.group(0) for m in _CODE_NAME.finditer(_NOT_CODE.sub(" ", text))]


_PREFIX = re.compile(r"^\s*\[([^\]]+)\]\s*(.*)$", re.DOTALL)


def parse_question(question: str, options: Sequence[str]) -> Asked:
    """Format of a model-asked interview question (prefix, length, options, product language)."""
    match = _PREFIX.match(question)
    slot = SLOTS.get(fold(match.group(1)).strip(), "") if match else ""
    body = match.group(2).strip() if match else question.strip()
    kept = tuple(o for o in options if classify_answer(o) is not None)
    problems: list[str] = []
    if not slot:
        known = ", ".join(f"[{s}]" for s in list(SLOTS.values())[1:])
        problems.append(f"the question must start with a topic prefix: {known}")
    if len(question) > MAX_QUESTION_CHARS:
        problems.append(f"longer than {MAX_QUESTION_CHARS} characters")
    if not 2 <= len(kept) <= 4:
        problems.append("give 2-4 options that are your guesses from the code (no 'I don't know')")
    if code_names(question + "\n" + "\n".join(options)):
        problems.append(
            "rewrite in product language: no backticked names, file names or function calls; "
            "the user is a product owner, not the developer"
        )
    if slot == "kalite" and not re.search(r"\d", question + " ".join(kept)):
        problems.append("a [kalite] question asks for a measure: put numbers and units in options")
    return Asked(slot, body, kept, tuple(problems))
