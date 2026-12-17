"""The document as sections: cut, mask generated blocks, merge a model's section back (modelless).

The guide fills the document one `##` section per model job. A job sees its section with every
generated block replaced by a `<<gen:name>>` line and may only change the text around them; the
harness puts the blocks back, so a model can never edit generated content.
"""

import re
from dataclasses import dataclass

from openhood.core.design_checks import asks_reason, fold, human_question

_HEAD = re.compile(r"^## (.+?)\s*$", re.MULTILINE)
_GEN = re.compile(r"<!-- gen:([\w-]+) -->.*?<!-- /gen:\1 -->", re.DOTALL)
_STRAY_GEN = re.compile(r"<!--\s*/?gen:[\w-]+\s*-->[ \t]*\n?")
_MARKER = re.compile(r"^[ \t]*<<gen:([\w-]+)>>[ \t]*$", re.MULTILINE)
_FENCED = re.compile(r"\A\s*```[\w-]*\n(.*)\n```\s*\Z", re.DOTALL)
_ARC_HEAD = re.compile(r"^(\d+)\.")
DIAGRAM_SECTIONS = ("5.", "6.")  # where a check error about an arrow or a diagram lands


@dataclass(frozen=True)
class Section:
    title: str  # the heading text without `## `
    start: int  # offset of the heading line
    end: int  # offset where the next `##` starts (or the end)


def sections(doc: str) -> list[Section]:
    heads = list(_HEAD.finditer(doc))
    return [
        Section(h.group(1), h.start(), heads[i + 1].start() if i + 1 < len(heads) else len(doc))
        for i, h in enumerate(heads)
    ]


def find(doc: str, title: str) -> Section | None:
    return next((s for s in sections(doc) if s.title == title), None)


def body_of(doc: str, section: Section) -> str:
    """The text under the heading line."""
    text = doc[section.start : section.end]
    return text.split("\n", 1)[1] if "\n" in text else ""


def mask(body: str) -> tuple[str, dict[str, str]]:
    """Generated blocks out (one `<<gen:name>>` line each), and the blocks by name."""
    blocks: dict[str, str] = {}

    def keep(match: re.Match[str]) -> str:
        blocks[match.group(1)] = match.group(0)
        return f"<<gen:{match.group(1)}>>"

    return _GEN.sub(keep, body), blocks


def clean(output: str) -> str:
    """A model's section text without a wrapping fence, a repeated heading, a leaked next
    section or generated blocks of its own."""
    text = output.strip()
    fenced = _FENCED.match(text)
    if fenced:
        text = fenced.group(1).strip()
    text = _GEN.sub("", text)
    text = _STRAY_GEN.sub("", text)  # an opening without its closing would swallow what follows
    lines = text.split("\n")
    if lines and lines[0].startswith("## "):
        lines = lines[1:]
    kept: list[str] = []
    for line in lines:
        if line.startswith("## "):  # the next section: not this job's
            break
        kept.append(line)
    return "\n".join(kept).strip("\n")


def unmask(text: str, blocks: dict[str, str]) -> str:
    """The generated blocks back in; one the model dropped goes right under the heading."""
    missing: list[str] = []
    for name, block in blocks.items():
        marker = re.compile(rf"^[ \t]*<<gen:{re.escape(name)}>>[ \t]*$", re.MULTILINE)
        if marker.search(text):
            text = marker.sub(lambda _m, b=block: b, text, count=1)
        else:
            missing.append(block)
    text = _MARKER.sub("", text)  # a marker of a block that never existed
    return "\n\n".join([*missing, text]) if missing else text


def merge(doc: str, title: str, output: str) -> str | None:
    """`doc` with the section's text replaced by the model's `output`; None when the section is
    gone or the output is empty."""
    section = find(doc, title)
    cleaned = clean(output)
    if section is None or not cleaned.strip():
        return None
    _, blocks = mask(body_of(doc, section))
    heading = doc[section.start : section.end].split("\n", 1)[0]
    new = f"{heading}\n\n{unmask(cleaned, blocks).strip(chr(10))}\n\n"
    return doc[: section.start] + new + doc[section.end :].lstrip("\n")


def section_at(doc: str, offset: int) -> str | None:
    for section in sections(doc):
        if section.start <= offset < section.end:
            return section.title
    return None


def section_of_line(doc: str, line: int) -> str | None:
    """Title of the section holding 1-based `line` (generated text keeps its line numbers)."""
    return section_at(doc, sum(len(row) + 1 for row in doc.split("\n")[: max(line - 1, 0)]))


def section_of_check_error(doc: str, error: str) -> str | None:
    """Where an `archdoc.py check` error belongs: "9. bölüm: …" names it, diagram and arrow errors
    go to the building-block and runtime sections."""
    snippet = re.search(r"`([^`]+)`", error)
    if snippet and error.lstrip().startswith("diyagram"):  # the arrow names its own place
        at = doc.find(snippet.group(1))
        if at >= 0:
            return section_at(doc, at)
    named = re.match(r"\s*(\d+)\. bölüm", error)
    prefixes = [f"{named.group(1)}."] if named else []
    if not prefixes and re.search(r"diyagram|ok\b|→|sıralama|akış|etkinlik", error, re.IGNORECASE):
        prefixes = list(DIAGRAM_SECTIONS)
    for prefix in prefixes:
        found = next((s.title for s in sections(doc) if s.title.startswith(prefix + " ")), None)
        if found:
            return found
    return None


def split_output(text: str, titles: list[str]) -> dict[str, str]:
    """A model's answer for several sections: each part starts with its own `## ` heading (matched
    by title, else by its number). One expected section may come without a heading."""
    body = text.strip()
    fenced = _FENCED.match(body)
    if fenced:
        body = fenced.group(1).strip()
    heads = list(_HEAD.finditer(body))
    if not heads:
        return {titles[0]: body} if len(titles) == 1 and body else {}
    found: dict[str, str] = {}
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(body)
        title = head.group(1)
        number = title.split(" ", 1)[0]
        match = next(
            (
                t
                for t in titles
                if t == title or (_ARC_HEAD.match(number) and t.split(" ", 1)[0] == number)
            ),
            None,
        )
        if match and match not in found:
            found[match] = body[head.start() : end]
    return found


def replace_outside_gen(doc: str, old: str, new: str) -> str:
    """`old` replaced by `new` everywhere except inside generated blocks."""
    masked, blocks = mask(doc)
    masked = masked.replace(old, new)
    for name, block in blocks.items():
        masked = masked.replace(f"<<gen:{name}>>", block, 1)
    return masked


OPEN = "Açık soru:"
DIAGRAM_GAP = "_Not: bu diyagramdaki çağrılar koddan doğrulanamadığı için çizilmedi._ (çıkarım)"
_ANY_FENCE = re.compile(r"```.*?```", re.DOTALL)
_FENCE = re.compile(r"```mermaid\n.*?```", re.DOTALL)
_OPEN_SPAN = re.compile(
    rf"{OPEN}[^|\n]*?(?=\s*\((?:çıkarım|tahmin|kullanıcı|belge)|\s*\||\s*$)", re.MULTILINE
)


def flow_diagram(steps: list[dict[str, str]]) -> str:
    """A sequence diagram of real imports, entry first: the participants are modules of the
    code, each arrow is an import that exists."""
    modules = [s["module"] for s in steps]
    lines = ["```mermaid", "sequenceDiagram"]
    lines += [f"    participant {m}" for m in modules]
    lines += [f"    {a}->>{b}: çağırır" for a, b in zip(modules, modules[1:], strict=False)]
    return "\n".join([*lines, "```"])


def drop_diagrams(
    doc: str, errors: list[str], replacements: list[str] | None = None
) -> tuple[str, int]:
    """Mermaid blocks holding an arrow the check refused go: a diagram the code does not back
    must not stay. They are replaced by the next of `replacements` (diagrams made from the real
    import chain), else by a note."""
    arrows = [
        m.group(1) for e in errors if e.startswith("diyagram") and (m := re.search(r"`([^`]+)`", e))
    ]
    pool = list(replacements or [])
    dropped = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal dropped
        if any(a in match.group(0) for a in arrows):
            dropped += 1
            return pool[(dropped - 1) % len(pool)] if pool else DIAGRAM_GAP
        return match.group(0)

    return _FENCE.sub(swap, doc), dropped


def ensure_flow(doc: str, diagram: str) -> tuple[str, bool]:
    """The `### 0.2` main-flow subsection always has a sequence diagram: one made from the real
    imports goes in when it has none (whatever the model wrote there instead stays under it)."""
    found = re.search(r"^### 0\.2 [^\n]*\n", doc, re.MULTILINE)
    if found is None:
        return doc, False
    nxt = re.search(r"^#{1,3} ", doc[found.end() :], re.MULTILINE)
    end = found.end() + nxt.start() if nxt else len(doc)
    if "sequenceDiagram" in doc[found.end() : end]:
        return doc, False
    note = "Ana akış, koddaki gerçek import zincirinden üretildi. (çıkarım)"
    return doc[: found.end()] + f"\n{diagram}\n\n{note}\n" + doc[found.end() :], True


def _key(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", fold(text)) if len(w) > 2}


def _same(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) >= 0.7 * min(len(a), len(b))


def _question(text: str) -> str:
    return re.split(r"\(tahmin:|\(çıkarım|\(kullanıcı|\|", text.split(OPEN, 1)[1])[0].strip()


def trim_open(
    doc: str, protect: list[set[str]], per_section: int = 3, cap: int = 16
) -> tuple[str, int]:
    """The document's open questions, cleaned: a question no person can answer (the code, git
    or the document's own making does) goes, a reason is asked only in section 9, one that
    repeats goes (the whole document is compared), each section keeps `per_section` lines and the
    document `cap` questions. A line is deleted, a question in a table cell or a sentence becomes
    "—". A question a ledger row owns (`protect`: its word sets) stays unless it repeats."""
    masked, blocks = mask(doc)
    fences = [(m.start(), m.end()) for m in _ANY_FENCE.finditer(masked)]
    heads = [(m.start(), m.group(1)) for m in _HEAD.finditer(masked)]
    spans = [
        m for m in _OPEN_SPAN.finditer(masked) if not any(a <= m.start() < b for a, b in fences)
    ]
    seen: list[set[str]] = []
    kept = 0
    per: dict[str, int] = {}
    drop: list[re.Match[str]] = []
    for span in spans:
        question = _question(span.group(0))
        key = _key(question)
        title = next((h for pos, h in reversed(heads) if pos <= span.start()), "")
        line_start = masked.rfind("\n", 0, span.start()) + 1
        standalone = bool(re.fullmatch(r"[\s>*\-\d.)]*", masked[line_start : span.start()]))
        owned = any(_same(key, p) for p in protect)
        remove = any(_same(key, s) for s in seen)
        if not remove and not owned:
            remove = (
                not human_question(question)
                or (asks_reason(question) and not title.startswith("9."))
                or (standalone and per.get(title, 0) >= per_section)
                or kept >= cap
            )
        if remove:
            drop.append(span)
            continue
        seen.append(key)
        kept += 1
        if standalone:
            per[title] = per.get(title, 0) + 1
    text = masked
    for span in reversed(drop):
        line_start = text.rfind("\n", 0, span.start()) + 1
        line_end = text.find("\n", span.end())
        line_end = len(text) if line_end < 0 else line_end
        if re.fullmatch(r"[\s>*\-\d.)]*", text[line_start : span.start()]):
            text = text[:line_start] + text[min(line_end + 1, len(text)) :]
        else:
            text = text[: span.start()] + "—" + text[span.end() :]
    for name, block in blocks.items():
        text = text.replace(f"<<gen:{name}>>", block, 1)
    return text, len(drop)
