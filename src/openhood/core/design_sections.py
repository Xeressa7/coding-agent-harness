"""The document as sections: cut, mask generated blocks, merge a model's section back (modelless).

The guide fills the document one `##` section per model job. A job sees its section with every
generated block replaced by a `<<gen:name>>` line and may only change the text around them; the
harness puts the blocks back, so a model can never edit generated content.
"""

import re
from dataclasses import dataclass

from openhood.core.design_checks import fold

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
DIAGRAM_GAP = (
    f"{OPEN} Bu diyagramdaki çağrılar koddan doğrulanamadı; hangi bileşenin hangisini "
    "çağırdığı yazılmadı. (çıkarım)"
)
_FENCE = re.compile(r"```mermaid\n.*?```", re.DOTALL)


def drop_diagrams(doc: str, errors: list[str]) -> tuple[str, int]:
    """Mermaid blocks holding an arrow the check refused become an open question: a diagram the
    code does not back must not stay in the document."""
    arrows = [
        m.group(1) for e in errors if e.startswith("diyagram") and (m := re.search(r"`([^`]+)`", e))
    ]
    dropped = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal dropped
        if any(a in match.group(0) for a in arrows):
            dropped += 1
            return DIAGRAM_GAP
        return match.group(0)

    return _FENCE.sub(swap, doc), dropped


def _key(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", fold(text)) if len(w) > 2}


def _same(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) >= 0.7 * min(len(a), len(b))


def _question(text: str) -> str:
    return re.split(r"\(tahmin:|\(çıkarım|\(kullanıcı|\|", text.split(OPEN, 1)[1])[0].strip()


def trim_open(
    doc: str, protect: list[set[str]], per_section: int = 3, total: int = 14, cap: int = 16
) -> tuple[str, int]:
    """Open questions that repeat are dropped (a table cell becomes "—", a line goes) and each
    section keeps at most `per_section` standalone ones, `total` in all. A question a ledger row
    owns (`protect`: its word sets) is never dropped as too many, only as a repeat."""
    masked, blocks = mask(doc)
    seen: list[set[str]] = []
    out: list[str] = []
    in_fence = False
    count = used = removed = 0
    for line in masked.split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        if in_fence or line.startswith("```"):
            out.append(line)
            continue
        if line.startswith("## "):
            count = 0
        bare = re.sub(r"^[\s>*\-\d.)]*", "", line).lstrip("*_ ")
        if bare.startswith(OPEN):
            key = _key(_question(bare))
            keep = not any(_same(key, s) for s in seen)
            owned = any(_same(key, p) for p in protect)
            if keep and not owned and (count >= per_section or used >= total):
                keep = False
            if not keep:
                removed += 1
                continue
            seen.append(key)
            count += 1
            used += 1
        elif line.lstrip().startswith("|") and OPEN in line:
            cells = line.split("|")
            for index, cell in enumerate(cells):
                if cell.strip().startswith(OPEN):
                    key = _key(_question(cell.strip()))
                    if any(_same(key, s) for s in seen):
                        cells[index] = " — "
                        removed += 1
                    else:
                        seen.append(key)
            line = "|".join(cells)
        out.append(line)
    text, more = _cap_open(
        "\n".join(out),
        protect,
        cap,
    )
    for name, block in blocks.items():
        text = text.replace(f"<<gen:{name}>>", block, 1)
    return text, removed + more


_ANY_FENCE = re.compile(r"```.*?```", re.DOTALL)
_OPEN_SPAN = re.compile(
    rf"{OPEN}[^|\n]*?(?=\s*\((?:çıkarım|tahmin|kullanıcı|belge)|\s*\||\s*$)", re.MULTILINE
)


def _cap_open(text: str, protect: list[set[str]], cap: int) -> tuple[str, int]:
    """Past `cap` open questions in all, the last ones that no ledger row owns go: a line is
    deleted, a question inside a sentence or table cell becomes "—"."""
    fences = [(m.start(), m.end()) for m in _ANY_FENCE.finditer(text)]
    spans = [m for m in _OPEN_SPAN.finditer(text) if not any(a <= m.start() < b for a, b in fences)]
    excess = len(spans) - cap
    removed = 0
    for match in reversed(spans):
        if excess <= 0:
            break
        key = _key(match.group(0))
        if any(_same(key, p) for p in protect):
            continue
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        line_end = len(text) if line_end < 0 else line_end
        lead = text[line_start : match.start()]
        if re.fullmatch(r"[\s>*\-\d.)]*", lead) and not text[match.end() : line_end].strip(" *_"):
            text = text[:line_start] + text[min(line_end + 1, len(text)) :]
        else:
            text = text[: match.start()] + "—" + text[match.end() :]
        excess -= 1
        removed += 1
    return text, removed
