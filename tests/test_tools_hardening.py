"""Tool hardening from the 2026-12-07 review: parameter strictness, file safety, bounded work."""

import gzip
import json
import os
import socket
import sys
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from openhood.core.anatomy import get_preset
from openhood.core.context import SPILL_KEEP_CHARS, spill_output
from openhood.environments.local import LocalEnvironment, find_bash
from openhood.messages import ToolCall
from openhood.tools import fetch_url as fetch_url_module
from openhood.tools.ask_user import AskUser
from openhood.tools.base import (
    OUTSIDE_ROOT_ALLOWED,
    StrictParams,
    ToolError,
    ToolRegistry,
    split_lines,
)
from openhood.tools.bash import Bash, BashParams
from openhood.tools.delete_file import DeleteFile, DeleteFileParams
from openhood.tools.edit_file import EditFile, EditFileParams
from openhood.tools.fetch_url import FetchUrl, FetchUrlParams, html_to_text
from openhood.tools.file_state import FileTracker
from openhood.tools.glob import Glob, GlobParams
from openhood.tools.hints import closest_line
from openhood.tools.list_dir import ListDir, ListDirParams
from openhood.tools.paths import clean_path, find_rg
from openhood.tools.read_file import ReadFile, ReadFileParams
from openhood.tools.search import Search, SearchParams
from openhood.tools.write_file import WriteFile, WriteFileParams

pytestmark = pytest.mark.anyio

RG = find_rg()


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id="c", name=name, arguments=json.dumps(arguments))


def put(root: Path, rel: str, data: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


class Files:
    """The file tools of one root sharing a tracker, like the real registry."""

    def __init__(self, root: Path) -> None:
        tracker = FileTracker()
        self.read = ReadFile(root, tracker=tracker)
        self.edit = EditFile(root, tracker=tracker)
        self.write = WriteFile(root, tracker=tracker)

    async def see(self, path: str) -> str:
        return (await self.read.run(ReadFileParams(path=path))).content

    async def change(self, path: str, old: str, new: str) -> str:
        return (await self.edit.run(EditFileParams(path=path, old_text=old, new_text=new))).content


# ------------------------------------------------------------------ unknown parameters


async def test_unknown_parameters_are_rejected_with_the_right_name(tmp_path: Path) -> None:
    put(tmp_path, "f.txt", "a\nb\nc\n")
    registry = get_preset("files").tool_registry(tmp_path)

    read = await registry.call(call("read_file", path="f.txt", offset=2, limit=1))
    search = await registry.call(call("search", pattern="a", **{"-C": 2}))
    typo = await registry.call(call("read_file", path="f.txt", start_lines=2))

    assert read.is_error
    assert "`offset`: unknown parameter; use `start_line`" in read.content
    assert "`limit`: unknown parameter; use `end_line`" in read.content
    assert "Valid parameters: end_line, path, start_line" in read.content
    assert "`-C`: unknown parameter; use `context`" in search.content
    assert "did you mean `start_line`?" in typo.content


async def test_the_search_ignore_case_alias_still_works(tmp_path: Path) -> None:
    put(tmp_path, "f.txt", "Hello\n")
    registry = get_preset("files").tool_registry(tmp_path)

    found = await registry.call(call("search", pattern="hello", ignore_case=True))

    assert not found.is_error and "f.txt:1: Hello" in found.content


async def test_every_tool_rejects_unknown_parameters(tmp_path: Path) -> None:
    registry = get_preset("full").tool_registry(tmp_path)
    lax: list[str] = []

    for spec in registry.specs():
        tool = registry.get(spec.name)
        assert tool is not None
        if not issubclass(tool.params_model, StrictParams):
            lax.append(spec.name)  # covered by the registry's own check, tested below
            continue
        outcome = await registry.call(call(spec.name, definitely_not_a_parameter=1))
        assert outcome.is_error and "definitely_not_a_parameter" in outcome.content, spec.name

    assert lax in ([], ["ask_user"])  # ask_user.py is owned by another change


# ------------------------------------------------------------------------------- bash


@pytest.mark.skipif(find_bash() is None, reason="needs bash")
async def test_the_working_folder_survives_a_user_exit_trap(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    bash = Bash(LocalEnvironment(tmp_path), root=tmp_path)

    out = await bash.run(BashParams(command="trap 'echo bye' EXIT; cd sub; pwd"))

    assert "bye" in out.content and bash.cwd == "sub"
    assert "__harness_cwd" not in out.content
    again = await bash.run(BashParams(command="exit 3"))
    assert again.details["exit_code"] == 3 and bash.cwd == "sub"


@pytest.mark.skipif(find_bash() is None, reason="needs bash")
async def test_exit_inside_a_subshell_does_not_leak_the_marker(tmp_path: Path) -> None:
    bash = Bash(LocalEnvironment(tmp_path), root=tmp_path)

    out = await bash.run(BashParams(command="x=$( (echo inner; exit 2) ); echo got:$x"))

    assert "got:inner" in out.content and "__harness_cwd" not in out.content


@pytest.mark.skipif(find_bash() is None, reason="needs bash")
async def test_ansi_escapes_are_stripped_from_command_output(tmp_path: Path) -> None:
    bash = Bash(LocalEnvironment(tmp_path), root=tmp_path)

    out = await bash.run(
        BashParams(command="printf '\\033[31mred\\033[0m \\033]0;title\\007ok\\n'")
    )

    assert "red ok" in out.content and "\x1b" not in out.content


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file names")
def test_clean_path_keeps_a_backslash_in_a_posix_file_name() -> None:
    assert clean_path("./dir/we\\ird.txt") == "dir/we\\ird.txt"


# ---------------------------------------------------------------------- credentials


async def test_file_tools_refuse_the_credential_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".openhood").mkdir(parents=True)
    for name in ("auth.json", "chatgpt.json"):
        (home / ".openhood" / name).write_text('{"key": "secret"}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))  # the fallback's child process resolves home itself
    monkeypatch.setenv("USERPROFILE", str(home))
    root = tmp_path / "project"
    root.mkdir()
    token = OUTSIDE_ROOT_ALLOWED.set(True)  # bypass mode may leave the root
    try:
        for name in ("auth.json", "chatgpt.json"):
            with pytest.raises(ToolError, match="credentials file"):
                await ReadFile(root).run(ReadFileParams(path=str(home / ".openhood" / name)))
            with pytest.raises(ToolError, match="credentials file"):
                await Search(root, rg=RG).run(
                    SearchParams(pattern="secret", path=str(home / ".openhood" / name))
                )
        found = await Search(root, rg=RG).run(SearchParams(pattern="secret", path=str(home)))
        found_py = await Search(root, rg=None).run(SearchParams(pattern="secret", path=str(home)))
    finally:
        OUTSIDE_ROOT_ALLOWED.reset(token)

    assert found.content.startswith("No matches found.")
    assert found_py.content.startswith("No matches found.")


# ---------------------------------------------------------------- write_file / delete_file


async def test_write_file_refuses_an_unread_or_changed_existing_file(tmp_path: Path) -> None:
    files = Files(tmp_path)
    put(tmp_path, "a.txt", "keep me\n")

    with pytest.raises(ToolError, match="read it with read_file before overwriting"):
        await files.write.run(WriteFileParams(path="a.txt", content="clobber\n"))
    await files.see("a.txt")
    put(tmp_path, "a.txt", "changed elsewhere\n")
    os.utime(tmp_path / "a.txt", ns=(1, 1))
    with pytest.raises(ToolError, match="changed on disk since you last read it"):
        await files.write.run(WriteFileParams(path="a.txt", content="clobber\n"))
    await files.see("a.txt")
    await files.write.run(WriteFileParams(path="a.txt", content="ok\n"))

    assert (tmp_path / "a.txt").read_text() == "ok\n"


async def test_two_registries_for_the_same_root_have_independent_read_state(
    tmp_path: Path,
) -> None:
    put(tmp_path, "a.txt", "x = 1\n")
    first = get_preset("files").tool_registry(tmp_path)
    second = get_preset("files").tool_registry(tmp_path)

    read = await first.call(call("read_file", path="a.txt"))
    blocked = await second.call(call("edit_file", path="a.txt", old_text="x = 1", new_text="x = 2"))
    allowed = await first.call(call("edit_file", path="a.txt", old_text="x = 1", new_text="x = 2"))

    assert not read.is_error
    assert blocked.is_error and "read it with read_file before editing" in blocked.content
    assert not allowed.is_error


async def test_direct_read_file_records_do_not_leak_into_session_registries(
    tmp_path: Path,
) -> None:
    put(tmp_path, "a.txt", "x = 1\n")
    await ReadFile(tmp_path).run(ReadFileParams(path="a.txt"))
    FileTracker.for_root(tmp_path).record((tmp_path / "a.txt").resolve())

    registry = get_preset("files").tool_registry(tmp_path)
    blocked = await registry.call(
        call("edit_file", path="a.txt", old_text="x = 1", new_text="x = 2")
    )

    assert blocked.is_error and "read it with read_file before editing" in blocked.content


def test_for_session_trackers_only_see_their_own_files(tmp_path: Path) -> None:
    path = put(tmp_path, "a.txt", "x = 1\n").resolve()
    FileTracker.for_root(tmp_path).record(path)
    first = FileTracker.for_session(tmp_path)
    second = FileTracker.for_session(tmp_path)

    with pytest.raises(ToolError, match="read it with read_file"):
        first.check_fresh(path, "a.txt")
    first.record(path)
    first.check_fresh(path, "a.txt")
    with pytest.raises(ToolError, match="read it with read_file"):
        second.check_fresh(path, "a.txt")


async def test_write_file_creates_new_and_fills_empty_files_without_a_read(tmp_path: Path) -> None:
    files = Files(tmp_path)
    put(tmp_path, "empty.txt", "")

    await files.write.run(WriteFileParams(path="new/dir/n.txt", content="n\n"))
    await files.write.run(WriteFileParams(path="empty.txt", content="filled\n"))

    assert (tmp_path / "new/dir/n.txt").read_text() == "n\n"
    assert (tmp_path / "empty.txt").read_text() == "filled\n"


async def test_a_rewrite_keeps_the_byte_order_mark_read_file_hides(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "b.txt", "\ufeffone\n")

    assert (await files.see("b.txt")).endswith("one")  # the BOM is not in what the model sees
    await files.write.run(WriteFileParams(path="b.txt", content="two\n"))

    assert path.read_bytes() == b"\xef\xbb\xbftwo\n"


async def test_delete_file_removes_a_symlink_not_its_target(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    put(tmp_path, "real.txt", "data\n")
    symlink("real.txt", tmp_path / "link.txt")
    symlink("nowhere", tmp_path / "dangling")

    first = await DeleteFile(tmp_path).run(DeleteFileParams(path="link.txt"))
    await DeleteFile(tmp_path).run(DeleteFileParams(path="dangling"))

    assert "symbolic link deleted" in first.content
    assert (tmp_path / "real.txt").exists()
    assert not os.path.lexists(tmp_path / "link.txt") and not os.path.lexists(tmp_path / "dangling")


async def test_delete_file_does_not_remove_through_a_link_to_outside(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = put(tmp_path, "outside.txt", "o\n")
    symlink(outside, root / "out.txt")

    await DeleteFile(root).run(DeleteFileParams(path="out.txt"))

    assert outside.exists() and not os.path.lexists(root / "out.txt")


# ---------------------------------------------------------------------------- edit_file


async def test_crlf_file_gets_crlf_in_a_multi_line_new_text(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "c.txt", b"a = 1\r\nb = 2\r\nc = 3\r\n")
    await files.see("c.txt")

    await files.change("c.txt", "b = 2", "b = 2\nb2 = 3")

    assert path.read_bytes() == b"a = 1\r\nb = 2\r\nb2 = 3\r\nc = 3\r\n"


async def test_lf_file_stays_lf(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "l.txt", b"a\nb\n")
    await files.see("l.txt")

    await files.change("l.txt", "a", "a\nx")

    assert path.read_bytes() == b"a\nx\nb\n"


async def test_a_tolerant_edit_leaves_the_lines_it_does_not_change_alone(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "m.md", "“Hello” – world\nsecond   \nthird\n")
    await files.see("m.md")

    out = await files.change("m.md", '"Hello" - world\nsecond\n', '"Hello" - there\nsecond\n')

    assert "typographic quotes" in out
    assert path.read_text() == '"Hello" - there\nsecond   \nthird\n'


async def test_a_tolerant_edit_keeps_untouched_lines_when_lines_are_added_and_removed(
    tmp_path: Path,
) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "k.py", "def f():  \n    a = ‘x’\n    b = 2\n    return a\n")
    await files.see("k.py")

    await files.change(
        "k.py",
        "def f():\n    a = 'x'\n    b = 2\n    return a\n",
        "def f():\n    a = 'x'\n    c = 3\n    return a\n",
    )

    assert path.read_text(encoding="utf-8") == "def f():  \n    a = ‘x’\n    c = 3\n    return a\n"


async def test_a_tolerant_edit_reindents_only_the_changed_lines(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "t.py", "class A:\n    def m(self):\n        x = 1\n        return x\n")
    await files.see("t.py")

    out = await files.change("t.py", "x = 1\nreturn x\n", "x = 2\nreturn x\n")

    assert "indentation" in out
    assert path.read_text() == "class A:\n    def m(self):\n        x = 2\n        return x\n"


async def test_line_numbers_ignore_form_feeds_and_unicode_separators(tmp_path: Path) -> None:
    files = Files(tmp_path)
    put(tmp_path, "ff.py", "a=1\n\x0c\nb=2\u2028still b\nc=3\n")

    shown = await files.see("ff.py")
    out = await files.change("ff.py", "c=3", "c=4")

    assert shown.splitlines()[-1].endswith("c=3") and shown.splitlines()[-1].lstrip().startswith(
        "4"
    )
    assert "line 4" in out
    assert split_lines("a\x0cb\x85c\u2028d\r\ne\n") == ["a\x0cb\x85c\u2028d", "e"]


async def test_a_bom_file_edits_across_the_first_line_and_keeps_its_bom(tmp_path: Path) -> None:
    files = Files(tmp_path)
    path = put(tmp_path, "bom.txt", "\ufeffline1  \nline2\n")
    await files.see("bom.txt")

    await files.change("bom.txt", "line1\nline2\n", "L1\nL2\n")

    assert path.read_bytes() == b"\xef\xbb\xbfL1\nL2\n"


async def test_edit_file_on_an_empty_or_missing_file_points_at_write_file(tmp_path: Path) -> None:
    files = Files(tmp_path)
    put(tmp_path, "e.txt", "")

    with pytest.raises(ToolError, match="empty.*use write_file"):
        await files.change("e.txt", "x", "y")
    with pytest.raises(ToolError, match="no such file.*use write_file"):
        await files.change("nope.txt", "x", "y")


async def test_edit_file_refuses_a_binary_file(tmp_path: Path) -> None:
    put(tmp_path, "b.bin", b"abc\x00def\n")
    tracker = FileTracker()
    tracker.record((tmp_path / "b.bin").resolve())
    edit = EditFile(tmp_path, tracker=tracker)

    with pytest.raises(ToolError, match="NUL"):
        await edit.run(EditFileParams(path="b.bin", old_text="abc", new_text="x"))


async def test_a_failed_edit_hint_is_bounded_in_time(tmp_path: Path) -> None:
    text = "".join(
        f"2026-12-07 INFO request {i} handled path=/api/items/{i}\n" for i in range(100_000)
    )
    started = time.monotonic()

    hint = closest_line(text, "2026-12-07 INFO request handled path=/api/itemz/5")

    assert time.monotonic() - started < 4
    assert hint is None or hint.startswith("Closest line")


# ---------------------------------------------------------------------------- read_file


async def test_read_file_streams_a_range_of_a_big_file(tmp_path: Path) -> None:
    path = tmp_path / "big.txt"
    with path.open("w") as f:
        for i in range(1, 200_001):
            f.write(f"line {i}\n")
    read = ReadFile(tmp_path)

    out = await read.run(ReadFileParams(path="big.txt", start_line=150_000, end_line=150_002))
    tail = await read.run(ReadFileParams(path="big.txt", start_line=200_000))
    head = await read.run(ReadFileParams(path="big.txt"))

    assert out.content.splitlines() == [
        "150000  line 150000",
        "150001  line 150001",
        "150002  line 150002",
    ]
    assert out.details["total_lines"] == 200_000
    assert tail.content.endswith("line 200000")
    assert "of 200000; continue with start_line=" in head.content
    assert head.details["total_lines"] == 200_000
    with pytest.raises(ToolError, match="start_line 200001 is past the end; the file has 200000"):
        await read.run(ReadFileParams(path="big.txt", start_line=200_001))


async def test_read_file_treats_a_nul_file_as_binary_and_strips_a_bom(tmp_path: Path) -> None:
    put(tmp_path, "nul.bin", b"abc\x00def\x00\n")
    put(tmp_path, "bom.txt", "\ufeffhello\r\nworld")
    read = ReadFile(tmp_path)

    with pytest.raises(ToolError, match="not a UTF-8 text file"):
        await read.run(ReadFileParams(path="nul.bin"))
    out = await read.run(ReadFileParams(path="bom.txt"))

    assert out.content.splitlines() == ["1  hello", "2  world"]


async def test_read_file_shortens_a_giant_line(tmp_path: Path) -> None:
    put(tmp_path, "min.js", "x" * 3_000_000 + "\nnext\n")

    out = await ReadFile(tmp_path).run(ReadFileParams(path="min.js"))

    assert "chars truncated]" in out.content and out.content.endswith("2  next")


# ----------------------------------------------------------------------------- list_dir


async def test_list_dir_shows_every_sibling_and_counts_what_it_cuts(tmp_path: Path) -> None:
    for i in range(400):
        put(tmp_path, f"a_big/f{i:03}.txt", "x")
    put(tmp_path, "b_other/important.py", "x")
    put(tmp_path, "b_other/deep/inner/x.py", "x")
    put(tmp_path, "README.md", "x")

    out = await ListDir(tmp_path).run(ListDirParams(depth=2))

    lines = out.content.splitlines()
    assert len(lines) <= 301
    assert "b_other/" in lines and "README.md  (1 B)" in lines
    assert any(line.startswith("  … (+") and "more entries" in line for line in lines)
    assert "  deep/  (1 entries)" in lines  # not opened by the depth limit: says what it holds
    assert out.details["truncated"] is True


async def test_list_dir_on_a_file_says_so(tmp_path: Path) -> None:
    put(tmp_path, "README.md", "x")

    with pytest.raises(ToolError, match="is a file; use read_file"):
        await ListDir(tmp_path).run(ListDirParams(path="README.md"))


async def test_list_dir_does_not_follow_a_symlink_loop(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    (tmp_path / "d").mkdir()
    symlink(tmp_path, tmp_path / "d" / "loop")

    out = await ListDir(tmp_path).run(ListDirParams(depth=5))

    assert out.content.count("loop/") == 1


# ----------------------------------------------------------------------------- fetch_url


def _transport(body: bytes, content_type: str, status: int = 200) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda request: httpx.Response(status, content=body, headers={"content-type": content_type})
    )


async def test_fetch_url_stops_reading_a_huge_body() -> None:
    body = b"line of text for the model\n" * 400_000  # ~10 MB

    out = await FetchUrl(_transport(body, "text/plain")).run(
        FetchUrlParams(url="https://x.dev/big.txt", max_chars=500)
    )

    assert out.details["bytes"] == 2_000_000 and out.details["truncated"] is True
    assert "download stopped after 2,000,000 bytes" in out.content


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _encoded_transport(body: bytes, encoding: str) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            stream=_Chunks(body),
            headers={"content-type": "text/plain", "content-encoding": encoding},
        )
    )


async def test_fetch_url_bounds_a_gzip_bomb_after_decompression() -> None:
    bomb = gzip.compress(b"A" * 20_000_000, compresslevel=9)  # small compressed, tens of MB open
    transport = _encoded_transport(bomb, "gzip")

    tracemalloc.start()
    try:
        got = await FetchUrl(transport).download("https://x.dev/bomb.txt", max_bytes=50_000)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert got.clipped is True and len(got.body) == 50_000 and got.size == 50_000
    assert peak < 4_000_000  # never materialized the 20 MB decoded body


async def test_fetch_url_decodes_gzip_text() -> None:
    body = gzip.compress("Merhaba dünya\n".encode())
    transport = _encoded_transport(body, "gzip")

    out = await FetchUrl(transport).run(FetchUrlParams(url="https://x.dev/a.txt"))

    assert "Merhaba dünya" in out.content
    assert out.details["bytes"] == len("Merhaba dünya\n".encode())


async def test_fetch_url_rejects_a_truncated_gzip_body() -> None:
    body = gzip.compress(b"Merhaba dunya\n")[:-6]
    transport = _encoded_transport(body, "gzip")

    with pytest.raises(ToolError, match="could not decode the gzip body"):
        await FetchUrl(transport).download("https://x.dev/cut.txt")


async def test_fetch_url_decodes_concatenated_gzip_members_with_one_limit() -> None:
    body = gzip.compress(b"bir ") + gzip.compress(b"iki\n")
    transport = _encoded_transport(body, "gzip")

    out = await FetchUrl(transport).run(FetchUrlParams(url="https://x.dev/two.txt"))

    assert "bir iki" in out.content
    assert out.details["bytes"] == len(b"bir iki\n")

    big = gzip.compress(b"A" * 40_000) + gzip.compress(b"B" * 40_000)
    got = await FetchUrl(_encoded_transport(big, "gzip")).download(
        "https://x.dev/big.txt", max_bytes=50_000
    )
    assert got.clipped is True and len(got.body) == 50_000


async def test_fetch_url_rejects_an_unsupported_content_encoding() -> None:
    transport = _encoded_transport(b"data", "br")

    with pytest.raises(ToolError, match="content encoding"):
        await FetchUrl(transport).run(FetchUrlParams(url="https://x.dev/a.txt"))


@pytest.mark.parametrize("kind", ["image/png", "application/octet-stream", "application/pdf"])
async def test_fetch_url_names_a_non_text_content_type(kind: str) -> None:
    with pytest.raises(ToolError, match=f"{kind} is not text"):
        await FetchUrl(_transport(b"\x89PNG\r\n\x1a\n\x00", kind)).run(
            FetchUrlParams(url="https://x.dev/f")
        )


async def test_fetch_url_without_a_content_type_rejects_nul_bytes() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"a\x00b"))

    with pytest.raises(ToolError, match="binary"):
        await FetchUrl(transport).run(FetchUrlParams(url="https://x.dev/f"))


async def test_fetch_url_reads_json() -> None:
    out = await FetchUrl(_transport(b'{"a": 1}', "application/json")).run(
        FetchUrlParams(url="https://x.dev/a.json")
    )

    assert '{"a": 1}' in out.content


async def test_fetch_url_follows_redirects_by_hand_and_reports_the_final_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return httpx.Response(200, content=b"hello", headers={"content-type": "text/plain"})

    out = await FetchUrl(httpx.MockTransport(handler)).run(FetchUrlParams(url="https://x.dev/old"))

    assert "hello" in out.content and "URL: https://x.dev/new" in out.content


async def test_fetch_url_gives_up_after_too_many_redirects() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(302, headers={"location": "/loop"})
    )

    with pytest.raises(ToolError, match="redirects"):
        await FetchUrl(transport).run(FetchUrlParams(url="https://x.dev/loop"))


def _resolves_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> list[str]:
    """Fakes DNS: every lookup answers `addresses`; returns the list of looked-up hosts."""
    asked: list[str] = []

    def fake(host: str, port: int, **kwargs: object) -> list[tuple[int, int, int, str, tuple]]:
        asked.append(host)
        return [(2, 1, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr(fetch_url_module.socket, "getaddrinfo", fake)
    return asked


@pytest.mark.parametrize(
    "address", ["10.0.0.5", "100.64.0.1", "169.254.169.254", "::ffff:127.0.0.1"]
)
async def test_fetch_url_refuses_a_host_resolving_to_a_non_public_address(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolves_to(monkeypatch, address)

    with pytest.raises(ToolError, match="non-public"):
        await FetchUrl().run(FetchUrlParams(url="http://internal.example/admin"))


async def test_fetch_url_refuses_when_any_resolved_address_is_non_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")

    with pytest.raises(ToolError, match="non-public"):
        await FetchUrl().run(FetchUrlParams(url="http://mixed.example/"))


async def test_fetch_url_treats_a_dns_failure_as_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> list[object]:
        raise socket.gaierror("no such host")

    monkeypatch.setattr(fetch_url_module.socket, "getaddrinfo", fail)

    with pytest.raises(ToolError, match="could not be resolved"):
        await FetchUrl().run(FetchUrlParams(url="http://nope.example/"))


async def test_fetch_url_connects_to_the_checked_address_and_keeps_host_and_sni(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _resolves_to(monkeypatch, "93.184.216.34")

    target, headers, extensions = await FetchUrl()._pinned_request(
        "https://docs.example:8443/a?b=1"
    )

    assert target == "https://93.184.216.34:8443/a?b=1"
    assert headers == {"Host": "docs.example:8443"}
    assert extensions == {"sni_hostname": "docs.example"}
    assert asked == ["docs.example"]  # resolved once; the connection reuses that answer


async def test_fetch_url_ignores_proxy_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}
    real = httpx.AsyncClient

    def spy(*args: object, **kwargs: object) -> httpx.AsyncClient:
        seen.update(kwargs)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fetch_url_module.httpx, "AsyncClient", spy)
    await FetchUrl(_transport(b"ok", "text/plain")).run(FetchUrlParams(url="https://x.dev/"))

    assert seen["trust_env"] is False


async def test_fetch_url_refuses_loopback_without_a_test_transport() -> None:
    with pytest.raises(ToolError, match="non-public"):
        await FetchUrl().run(FetchUrlParams(url="http://localhost:8080/"))


def test_html_pre_keeps_its_indentation_and_line_breaks() -> None:
    html = (
        "<html><body><p>intro  text</p><pre><code>def f():\n    if x:\n        return 1\n\n"
        "    return 2\n</code></pre><p>after</p></body></html>"
    )

    assert html_to_text(html) == (
        "intro text\ndef f():\n    if x:\n        return 1\n\n    return 2\nafter"
    )


def test_an_unclosed_head_does_not_swallow_the_page() -> None:
    assert html_to_text("<html><head><title>T</title><body><p>Hello docs</p></body></html>") == (
        "Hello docs"
    )
    assert html_to_text("<head><title>T</title><meta charset=utf-8><p>text</p>") == "text"


# ------------------------------------------------------------------------ search and glob


@pytest.fixture(params=[pytest.param("python"), pytest.param("rg")])
def backend(request: pytest.FixtureRequest) -> str:
    if request.param == "rg" and RG is None:
        pytest.skip("ripgrep is not installed")
    return request.param


def search_for(root: Path, backend: str) -> Search:
    return Search(root, rg=RG if backend == "rg" else None)


async def test_search_never_looks_into_spilled_tool_output(tmp_path: Path, backend: str) -> None:
    put(tmp_path, ".openhood/tool-output/c1.txt", "NEEDLE spill\n")
    put(tmp_path, ".openhood/skills/s.md", "NEEDLE skill\n")
    put(tmp_path, "src/a.py", "NEEDLE code\n")

    out = await search_for(tmp_path, backend).run(SearchParams(pattern="NEEDLE"))
    explicit = await search_for(tmp_path, backend).run(
        SearchParams(pattern="NEEDLE", path=".openhood/tool-output")
    )

    assert sorted(line.split(":")[0] for line in out.content.splitlines()) == [
        ".openhood/skills/s.md",
        "src/a.py",
    ]
    assert explicit.content == ".openhood/tool-output/c1.txt:1: NEEDLE spill"


async def test_search_skips_binary_files_and_does_not_follow_symlinks(
    tmp_path: Path, backend: str, symlink: Callable[[str | Path, Path], None]
) -> None:
    put(tmp_path, "src/a.py", "TODO one\n")
    put(tmp_path, "bin.dat", b"\x00\x01TODO bin\x00\n")
    symlink("src/a.py", tmp_path / "linkfile.py")
    symlink("src", tmp_path / "linkdir")

    out = await search_for(tmp_path, backend).run(SearchParams(pattern="TODO"))

    assert out.content == "src/a.py:1: TODO one"


async def test_search_numbers_lines_by_newline_only(tmp_path: Path, backend: str) -> None:
    put(tmp_path, "ff.txt", "a\n\x0c\nb\u2028c\nTODO\n")

    out = await search_for(tmp_path, backend).run(SearchParams(pattern="TODO"))

    assert out.content == "ff.txt:4: TODO"


async def test_a_multi_line_pattern_is_an_explicit_error(tmp_path: Path, backend: str) -> None:
    put(tmp_path, "a.txt", "a\nb\n")

    for pattern in ("a\nb", "a\\nb"):
        with pytest.raises(ToolError, match="multi-line patterns are not supported"):
            await search_for(tmp_path, backend).run(SearchParams(pattern=pattern))


async def test_the_python_fallback_understands_posix_classes_and_names_bad_regexes(
    tmp_path: Path,
) -> None:
    put(tmp_path, "a.txt", "TODO one\nlower\n")
    python = Search(tmp_path, rg=None)

    out = await python.run(SearchParams(pattern=r"[[:upper:]]{4}\b"))

    assert out.content == "a.txt:1: TODO one"
    with pytest.raises(ToolError, match="Python regex syntax"):
        await python.run(SearchParams(pattern="(unclosed"))


async def test_the_python_fallback_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openhood.tools.search as search_module

    monkeypatch.setattr(search_module, "_SEARCH_SECONDS", -1)
    put(tmp_path, "a.txt", "x\n")

    with pytest.raises(ToolError, match="timed out"):
        await Search(tmp_path, rg=None).run(SearchParams(pattern="x"))


async def test_a_dot_slash_glob_matches_like_the_python_walk(tmp_path: Path, backend: str) -> None:
    put(tmp_path, "src/b.py", "x\n")
    put(tmp_path, "src/sub/c.py", "x\n")
    put(tmp_path, "a.py", "x\n")
    glob = Glob(tmp_path, rg=RG if backend == "rg" else None)

    out = await glob.run(GlobParams(pattern="./src/*.py"))
    found = await search_for(tmp_path, backend).run(SearchParams(pattern="x", glob="./src/*.py"))

    assert out.content == "src/b.py"
    assert found.content == "src/b.py:1: x"


async def test_an_empty_result_says_ignored_folders_are_not_searched(
    tmp_path: Path, backend: str
) -> None:
    put(tmp_path, ".gitignore", "logs/\n")
    put(tmp_path, "logs/a.txt", "NEEDLE\n")
    glob = Glob(tmp_path, rg=RG if backend == "rg" else None)

    search = await search_for(tmp_path, backend).run(SearchParams(pattern="NEEDLE"))
    listed = await glob.run(GlobParams(pattern="*.txt"))
    inside = await search_for(tmp_path, backend).run(SearchParams(pattern="NEEDLE", path="logs"))

    for output in (search, listed):
        assert "pass `path` to search inside one" in output.content
    assert inside.content == "logs/a.txt:1: NEEDLE"


# ------------------------------------------------------------------------------- spill


def test_spill_cuts_head_and_tail_on_line_boundaries(tmp_path: Path) -> None:
    text = "".join(f"row {i:05} some text here\n" for i in range(3000))

    shown = spill_output(text, tmp_path, "c1")

    assert shown is not None
    head, _, rest = shown.partition("\n\n[harness:")
    _, _, tail = rest.partition("]\n\n")
    assert head.endswith("some text here\n") and tail.startswith("row ")
    assert tail.endswith("some text here\n") and len(head) <= SPILL_KEEP_CHARS
    assert all(line.startswith("row ") for line in head.splitlines())
    assert all(line.startswith("row ") for line in tail.splitlines())
    assert (tmp_path / ".openhood/tool-output/c1.txt").read_text() == text


def test_spill_of_one_giant_line_still_cuts(tmp_path: Path) -> None:
    shown = spill_output("x" * 100_000, tmp_path, "c2")

    assert shown is not None and len(shown) < 14_000


# ------------------------------------------------------------------------ update_plan


def test_the_update_plan_schema_has_no_refs(tmp_path: Path) -> None:
    schema = get_preset("files").tool_registry(tmp_path).get("update_plan")
    assert schema is not None

    text = json.dumps(schema.spec().parameters)

    assert "$ref" not in text and "$defs" not in text and "additionalProperties" not in text


async def test_registry_rejects_unknown_parameters_of_a_model_that_does_not_forbid_them() -> None:
    registry = ToolRegistry([AskUser()])

    out = await registry.call(call("ask_user", question="why?", qustion="typo"))

    assert out.is_error and "`qustion`: unknown parameter" in out.content
