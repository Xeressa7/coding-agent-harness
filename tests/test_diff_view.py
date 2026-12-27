"""Edit diffs: line numbers, context, the tool's pre-run file state, theme-colored markup."""

import json
from collections.abc import Callable
from pathlib import Path

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.diff_view import (
    diff_block,
    diff_content,
    diff_lines,
    diff_stat,
    edit_diff,
    stat_text,
)
from openhood.cli.tool_rows import output_excerpt
from openhood.messages import ToolCall

OLD = "".join(f"satır {i}\n" for i in range(1, 21))


def call(name: str, **args: object) -> ToolCall:
    return ToolCall(id="c", name=name, arguments=json.dumps(args))


def test_diff_has_new_line_numbers_context_and_gaps() -> None:
    new = OLD.replace("satır 3\n", "ÜÇ\n").replace("satır 18\n", "")
    rows = diff_lines(OLD, new)
    kinds = [r.kind for r in rows]
    assert diff_stat(rows) == (1, 2) and "gap" in kinds
    deleted = [(r.number, r.text) for r in rows if r.kind == "del"]
    added = [(r.number, r.text) for r in rows if r.kind == "add"]
    assert deleted == [(3, "satır 3"), (18, "satır 18")] and added == [(3, "ÜÇ")]
    assert [r.number for r in rows if r.kind == "ctx"][:3] == [1, 2, 4]  # context keeps new numbers


def test_edit_file_diff_reads_the_file_and_uses_real_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text(OLD, encoding="utf-8")
    rows = edit_diff(
        call("edit_file", path="a.txt", old_text="satır 12\n", new_text="on iki\n"), tmp_path
    )
    assert rows is not None
    assert [(r.kind, r.number, r.text) for r in rows if r.kind in {"add", "del"}] == [
        ("del", 12, "satır 12"),
        ("add", 12, "on iki"),
    ]
    # text not in the file: the bare change, no crash; other tools: no diff
    bare = edit_diff(call("edit_file", path="yok.txt", old_text="a", new_text="b"), tmp_path)
    assert bare is not None and diff_stat(bare) == (1, 1)
    assert edit_diff(call("read_file", path="a.txt"), tmp_path) is None
    assert edit_diff(ToolCall(id="c", name="edit_file", arguments="bozuk"), tmp_path) is None


def test_write_file_diff_is_all_added_for_a_new_file(tmp_path: Path) -> None:
    rows = edit_diff(call("write_file", path="yeni.py", content="a\nb\n"), tmp_path)
    assert rows is not None and diff_stat(rows) == (2, 0) and stat_text(rows) == "+2 −0"


def test_content_uses_theme_variables_and_shows_code_as_written() -> None:
    rows = diff_lines("x = [1]\n", "x = [2]\n")
    styles = {span.style for span in diff_content(rows).spans}
    assert any("$success" in str(style) for style in styles)
    assert any("$error" in str(style) for style in styles)
    assert "#" not in "".join(str(style) for style in styles)
    for code in ("a = [b] + [/] [bold]x", "[/usr", "x = [red", "\\[", "tab\tstop"):
        assert code in diff_content(diff_lines("", f"{code}\n")).plain  # code is never markup
    assert copy.more_lines(2) in diff_content(diff_lines("", "a\nb\nc\n"), limit=1).plain
    gapped = diff_content(diff_lines(OLD, OLD.replace("satır 2\n", "").replace("satır 19\n", "")))
    assert g.GAP in gapped.plain
    assert diff_block(rows).plain.startswith(stat_text(rows))


def test_output_excerpt_cuts_long_results() -> None:
    long = "\n".join(f"satır {i}" for i in range(40))
    shown = output_excerpt(long)
    assert shown.endswith(copy.more_lines(28)) and shown.count("\n") == 12
    assert output_excerpt("") == copy.OUTPUT_EMPTY
    assert output_excerpt("/work/x/a.py: hata", Path("/work/x")) == "a.py: hata"


def test_a_huge_rewrite_is_diffed_fast_and_shown_in_a_bounded_block() -> None:
    import time

    old = "\n".join(f"old {i}" for i in range(20_000))
    new = "\n".join(f"new {i}" for i in range(20_000))

    started = time.perf_counter()
    rows = diff_lines(old, new)
    block = diff_block(rows)
    took = time.perf_counter() - started

    assert took < 0.5
    assert diff_stat(rows) == (20_000, 20_000)
    assert block.plain.count("\n") <= 202


def test_diff_lines_number_lines_like_the_tools_do() -> None:
    rows = diff_lines("a\x0cb\nc\n", "a\x0cb\nd\n")  # form feed is not a line break

    assert [(r.kind, r.number) for r in rows] == [("ctx", 1), ("del", 2), ("add", 2)]


def test_a_file_that_cannot_be_read_is_not_shown_as_missing(tmp_path: Path) -> None:
    (tmp_path / "bin.dat").write_bytes(b"\xff\xfe\x00binary")
    call = ToolCall(
        id="1", name="write_file", arguments=json.dumps({"path": "bin.dat", "content": "new\n"})
    )

    rows = edit_diff(call, tmp_path)

    assert rows is not None and rows[0].kind == "note"
    assert rows[0].text == copy.diff_replaced_file(9)
    assert [r.kind for r in rows[1:]] == ["add"]


def test_a_far_apart_change_in_a_big_file_stays_a_small_diff() -> None:
    lines = [f"line {i}" for i in range(9200)]
    edited = list(lines)
    edited[10], edited[9190] = "X", "Y"

    rows = diff_lines("\n".join(lines), "\n".join(edited))

    assert diff_stat(rows) == (2, 2)
    assert [r.number for r in rows if r.kind == "add"] == [11, 9191]


def test_a_big_file_with_many_scattered_changes_is_diffed_fast_and_correctly() -> None:
    import time

    lines = [f"line {i}" for i in range(9200)]
    edited = [f"chg {i}" if i % 5 == 0 else line for i, line in enumerate(lines)]

    started = time.perf_counter()
    rows = diff_lines("\n".join(lines), "\n".join(edited))

    assert time.perf_counter() - started < 1
    assert diff_stat(rows) == (1840, 1840)


def test_preview_never_reads_outside_the_root_or_follows_a_link_out(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    secret = tmp_path / "gizli.txt"
    secret.write_text("GİZLİ İÇERİK\n", encoding="utf-8")
    link = root / "link.txt"
    symlink(secret, link)

    for path in (str(secret), "../gizli.txt", "link.txt"):
        rows = edit_diff(call("write_file", path=path, content="yeni\n"), root)
        assert rows is None, path


def test_preview_stays_inside_the_root_even_when_outside_is_allowed(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.tools.base import OUTSIDE_ROOT_ALLOWED

    root = tmp_path / "proje"
    root.mkdir()
    secret = tmp_path / "gizli.txt"
    secret.write_text("GİZLİ İÇERİK\n", encoding="utf-8")
    link = root / "link.txt"
    symlink(secret, link)

    token = OUTSIDE_ROOT_ALLOWED.set(True)
    try:
        for path in (str(secret), "../gizli.txt", "link.txt"):
            rows = edit_diff(call("write_file", path=path, content="yeni\n"), root)
            assert rows is None, path
        inside = edit_diff(call("write_file", path="iyi.txt", content="yeni\n"), root)
        assert inside is not None
    finally:
        OUTSIDE_ROOT_ALLOWED.reset(token)


def test_preview_of_a_fifo_returns_instead_of_blocking(tmp_path: Path) -> None:
    import os
    import signal

    if not hasattr(os, "mkfifo"):
        return
    fifo = tmp_path / "boru"
    os.mkfifo(fifo)

    def timeout(signum: int, frame: object) -> None:
        raise TimeoutError("FIFO okuması bloklandı")

    old = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(2)
    try:
        rows = edit_diff(call("write_file", path="boru", content="x\n"), tmp_path)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert rows is None
