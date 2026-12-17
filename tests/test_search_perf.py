"""search: no single-threaded `--sort path`, rg's path order kept, real PCRE errors, ReDoS bound."""

import os
import sys
import time
from pathlib import Path

import pytest

import openhood.tools.search as search_module
from openhood.tools.base import ToolError
from openhood.tools.paths import find_rg
from openhood.tools.search import Search, SearchParams, _Hits, _RgRun

pytestmark = pytest.mark.anyio

RG = find_rg()
needs_rg = pytest.mark.skipif(RG is None, reason="ripgrep is not installed")


def put(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@needs_rg
def test_count_and_file_calls_do_not_ask_rg_to_sort(tmp_path: Path) -> None:
    tool = Search(tmp_path, rg=RG)
    params = SearchParams(pattern="x")
    for mode in ("files_with_matches", "count"):
        assert "--sort" not in tool._rg_args(params, tmp_path, False, mode)  # pyright: ignore


@needs_rg
@pytest.mark.parametrize("batch", [1, 2, 64])
async def test_content_order_is_path_order_across_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch: int
) -> None:
    monkeypatch.setattr(search_module, "_BATCH_FILES", batch)
    for rel in ("c/z.py", "a.py", "a/b.py", "b.py"):
        put(tmp_path, rel, "hit\nmiss\n")
    tool = Search(tmp_path, rg=RG)

    out = await tool.run(SearchParams(pattern="hit"))
    counted = await tool.run(SearchParams(pattern="hit", output_mode="count"))
    paged = await tool.run(SearchParams(pattern="hit", offset=1, head_limit=2))

    order = ["a/b.py", "a.py", "b.py", "c/z.py"]
    assert [ln.split(":")[0] for ln in out.content.splitlines()] == order
    assert [ln.split(":")[0] for ln in counted.content.splitlines()[:4]] == order
    assert [ln.split(":")[0] for ln in paged.content.splitlines()[:2]] == order[1:3]


@needs_rg
async def test_context_groups_stay_separated_across_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "_BATCH_FILES", 1)
    put(tmp_path, "a.py", "one\nhit\n")
    put(tmp_path, "b.py", "hit\ntwo\n")

    out = await Search(tmp_path, rg=RG).run(SearchParams(pattern="hit", context=1))

    assert out.content.splitlines() == [
        "a.py-1- one",
        "a.py:2: hit",
        "--",
        "b.py:1: hit",
        "b.py-2- two",
    ]


@needs_rg
async def test_a_pcre2_failure_reports_the_real_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = Search(tmp_path, rg=RG)
    calls: list[list[str]] = []

    async def fake(
        rg: str, params: SearchParams, args: list[str], allowed: object, hits: object = None
    ):
        calls.append(args)
        message = (
            "regex parse error: look-around is not supported. Use --pcre2"
            if "--pcre2" not in args
            else "error: PCRE2: error matching: match limit exceeded"
        )
        return _RgRun(_Hits(cap=1), error=message)

    monkeypatch.setattr(tool, "_rg_run", fake)

    with pytest.raises(ToolError, match="match limit exceeded"):
        await tool.run(SearchParams(pattern="(?<=a)b"))
    assert len(calls) == 2


async def test_the_python_fallback_cannot_be_frozen_by_a_catastrophic_regex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "_SEARCH_SECONDS", 2)
    put(tmp_path, "a.txt", "a" * 40 + "b\n")

    started = time.monotonic()
    with pytest.raises(ToolError, match="timed out"):
        await Search(tmp_path, rg=None).run(SearchParams(pattern=r"(a+)+$"))

    assert time.monotonic() - started < 10


@needs_rg
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file names are bytes")
async def test_content_search_finds_files_whose_names_are_not_utf8(tmp_path: Path) -> None:
    bad = os.fsencode(tmp_path) + b"/caf\xe9.txt"  # Latin-1 name
    with open(bad, "wb") as handle:
        handle.write(b"needle here\n")
    put(tmp_path, "plain.txt", "needle too\n")

    out = await Search(tmp_path, rg=RG).run(SearchParams(pattern="needle"))
    listed = await Search(tmp_path, rg=RG).run(
        SearchParams(pattern="needle", output_mode="files_with_matches")
    )

    assert out.content.count("needle") == 2
    assert "caf\ufffd.txt" in out.content and "caf\ufffd.txt" in listed.content
