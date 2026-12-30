"""Which words of a changed line changed: a removed line is paired with the added line that replaced
it, and the words the two do not share are marked. A line without a similar partner gets no marks:
it is new or gone as a whole, and its colour already says so. Pure; the window only draws."""

import re
from difflib import SequenceMatcher
from functools import lru_cache

from openhood.cli.diff_view import DiffLine

Parts = tuple[tuple[str, bool], ...]  # the line in pieces, True for a changed one
Scored = tuple[float, tuple[tuple[int, int], ...]]  # how alike the pairs are in all, the pairs

SIMILAR = 0.5  # shared part of two lines (spaces left out) from which one replaced the other
MAX_LINE = 400  # a longer line (minified code) is not compared
MAX_PAIRS = 100  # removed x added lines of one block; a bigger block was rewritten
MAX_COMPARED = 1500  # pairs per diff, so a huge one costs a fraction of a second
_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")


@lru_cache(maxsize=32)
def changed_words(rows: tuple[DiffLine, ...]) -> dict[int, Parts]:
    """The pieces of the rows that have a partner, by position in `rows`."""
    found: dict[int, Parts] = {}
    left = MAX_COMPARED
    for gone, came in _blocks(rows):
        if not came or len(gone) * len(came) > min(MAX_PAIRS, left):
            continue
        left -= len(gone) * len(came)
        for old, new in _pairs(rows, gone, came):
            found[old], found[new] = _marked(rows[old].text, rows[new].text)
    return found


def _blocks(rows: tuple[DiffLine, ...]) -> list[tuple[list[int], list[int]]]:
    """Removed lines with the added ones right after them."""
    blocks: list[tuple[list[int], list[int]]] = []
    for index, row in enumerate(rows):
        if row.kind == "del":
            if not index or rows[index - 1].kind != "del":
                blocks.append(([], []))
            blocks[-1][0].append(index)
        elif row.kind == "add" and blocks:
            last = blocks[-1][1] or blocks[-1][0]
            if last[-1] == index - 1:
                blocks[-1][1].append(index)
    return blocks


def _pairs(rows: tuple[DiffLine, ...], gone: list[int], came: list[int]) -> list[tuple[int, int]]:
    """The pairing, in order, whose lines have the most in common."""
    # best[i][j]: the score and pairs of gone[i:] against came[j:]
    empty: Scored = (0.0, ())
    best: list[list[Scored]] = [[empty] * (len(came) + 1) for _ in range(len(gone) + 1)]
    for i in reversed(range(len(gone))):
        for j in reversed(range(len(came))):
            options = [best[i + 1][j], best[i][j + 1]]
            score = _similar(rows[gone[i]].text, rows[came[j]].text)
            if score >= SIMILAR:
                rest = best[i + 1][j + 1]
                options.insert(0, (score + rest[0], ((gone[i], came[j]), *rest[1])))
            best[i][j] = max(options, key=lambda option: option[0])
    return list(best[0][0][1])


def _similar(old: str, new: str) -> float:
    if max(len(old), len(new)) > MAX_LINE:
        return 0.0
    a, b = ([t for t in _TOKEN.findall(text) if not t.isspace()] for text in (old, new))
    size = sum(map(len, a)) + sum(map(len, b))
    if not size:
        return 0.0
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return 2 * sum(len(t) for m in blocks for t in a[m.a : m.a + m.size]) / size


def _marked(old: str, new: str) -> tuple[Parts, Parts]:
    a, b = _TOKEN.findall(old), _TOKEN.findall(new)
    left: list[tuple[str, bool]] = []
    right: list[tuple[str, bool]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        for parts, text in ((left, "".join(a[i1:i2])), (right, "".join(b[j1:j2]))):
            if text:
                parts.append((text, tag != "equal"))
    return _joined(left), _joined(right)


def _joined(parts: list[tuple[str, bool]]) -> Parts:
    """Changed words with only a space between them are one mark."""
    result: list[tuple[str, bool]] = []
    for index, (text, changed) in enumerate(parts):
        around = parts[index - 1 : index] + parts[index + 1 : index + 2]
        between = len(around) == 2 and all(c for _, c in around)
        mark = changed or (between and text.isspace())
        if result and result[-1][1] == mark:
            result[-1] = (result[-1][0] + text, mark)
        else:
            result.append((text, mark))
    return tuple(result)
