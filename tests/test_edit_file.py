"""edit_file: identical-text refusal, tolerant matching ladder, ambiguity and miss reports,
and the read-before-edit / stale-file protection."""

import os
from pathlib import Path

import pytest

from openhood.tools.base import ToolError
from openhood.tools.edit_file import EditFile, EditFileParams
from openhood.tools.file_state import FileTracker
from openhood.tools.read_file import ReadFile, ReadFileParams
from openhood.tools.write_file import WriteFile, WriteFileParams

pytestmark = pytest.mark.anyio


class Tools:
    """The three file tools of one root, sharing a tracker like the real registry does."""

    def __init__(self, root: Path) -> None:
        self.root = root
        tracker = FileTracker()
        self.read = ReadFile(root, tracker=tracker)
        self.edit = EditFile(root, tracker=tracker)
        self.write = WriteFile(root, tracker=tracker)

    async def read_file(self, path: str) -> None:
        await self.read.run(ReadFileParams(path=path))

    async def do_edit(self, path: str, old: str, new: str, *, all: bool = False) -> str:
        out = await self.edit.run(
            EditFileParams(path=path, old_text=old, new_text=new, replace_all=all)
        )
        return out.content


@pytest.fixture
def tools(tmp_path: Path) -> Tools:
    return Tools(tmp_path)


def put(root: Path, name: str, data: str | bytes) -> Path:
    path = root / name
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def bump_mtime(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


# --- old == new -------------------------------------------------------------------------------


async def test_identical_old_and_new_text_is_refused(tools: Tools, tmp_path: Path) -> None:
    put(tmp_path, "a.py", "x = 1\n")
    await tools.read_file("a.py")

    with pytest.raises(ToolError, match="identical"):
        await tools.do_edit("a.py", "x = 1", "x = 1")


# --- tolerant matching ladder ---------------------------------------------------------------------


async def test_trailing_whitespace_difference_is_matched_and_reported(
    tools: Tools, tmp_path: Path
) -> None:
    path = put(tmp_path, "a.py", "def f():  \n    return 1\t\n")
    await tools.read_file("a.py")

    result = await tools.do_edit("a.py", "def f():\n    return 1", "def f():\n    return 2")

    assert "ignoring trailing whitespace" in result
    assert path.read_text(encoding="utf-8") == "def f():  \n    return 2\n"  # untouched line kept


async def test_typographic_quotes_in_the_file_are_matched(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.md", "Say \u201chello\u201d to it\u2019s owner\n")
    await tools.read_file("a.md")

    result = await tools.do_edit("a.md", 'Say "hello" to it\'s owner', "Say hi")

    assert "typographic quotes" in result
    assert path.read_text(encoding="utf-8") == "Say hi\n"


async def test_common_indentation_difference_is_matched_and_the_new_text_follows_it(
    tools: Tools, tmp_path: Path
) -> None:
    path = put(tmp_path, "a.py", "class A:\n    def f(self):\n        return 1\n")
    await tools.read_file("a.py")

    # the model dropped the 4-space class indentation
    result = await tools.do_edit("a.py", "def f(self):\n    return 1", "def f(self):\n    return 2")

    assert "indentation" in result
    assert path.read_text(encoding="utf-8") == "class A:\n    def f(self):\n        return 2\n"


async def test_fuzzy_match_keeps_windows_line_endings(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.txt", b"one  \r\ntwo\r\nthree\r\n")
    await tools.read_file("a.txt")

    await tools.do_edit("a.txt", "one\ntwo", "1\n2")

    assert path.read_bytes() == b"1\r\n2\r\nthree\r\n"


async def test_fuzzy_match_that_is_not_unique_reports_the_lines_and_changes_nothing(
    tools: Tools, tmp_path: Path
) -> None:
    path = put(tmp_path, "a.py", "x = 1  \nmid\nx = 1   \n")
    await tools.read_file("a.py")

    with pytest.raises(ToolError, match=r"matches 2 places \(lines 1, 3\)"):
        await tools.do_edit("a.py", "x = 1", "x = 2")

    assert path.read_text(encoding="utf-8") == "x = 1  \nmid\nx = 1   \n"


async def test_exact_match_wins_over_a_tolerant_one(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.py", "x = 1\nx = 1  \n")
    await tools.read_file("a.py")

    result = await tools.do_edit("a.py", "x = 1\n", "x = 2\n")  # exact: only the first line

    assert "ignoring" not in result
    assert path.read_text(encoding="utf-8") == "x = 2\nx = 1  \n"


# --- ambiguity and misses -----------------------------------------------------------------------


async def test_several_exact_matches_name_their_lines(tools: Tools, tmp_path: Path) -> None:
    put(tmp_path, "a.py", "a = 1\nb\na = 1\nc\na = 1\n")
    await tools.read_file("a.py")

    with pytest.raises(ToolError) as error:
        await tools.do_edit("a.py", "a = 1", "a = 2")

    assert "matches 3 places (lines 1, 3, 5)" in str(error.value)
    assert "replace_all" in str(error.value)


async def test_replace_all_still_replaces_every_occurrence(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.py", "old = 1\nprint(old)\n")
    await tools.read_file("a.py")

    result = await tools.do_edit("a.py", "old", "new", all=True)

    assert result == "a.py: replaced text at 2 places."
    assert path.read_text(encoding="utf-8") == "new = 1\nprint(new)\n"


async def test_a_miss_shows_the_nearest_region_with_line_numbers(
    tools: Tools, tmp_path: Path
) -> None:
    put(tmp_path, "a.py", "import os\n\ndef compute(a, b):\n    total = a + b\n    return total\n")
    await tools.read_file("a.py")

    with pytest.raises(ToolError) as error:
        await tools.do_edit("a.py", "def compute(a, b, c):\n    total = a + b + c", "x")

    message = str(error.value)
    assert "old_text not found" in message
    assert "Nearest match at lines 3-4" in message
    assert "3\tdef compute(a, b):" in message and "4\t    total = a + b" in message


async def test_a_miss_with_nothing_similar_gives_no_region(tools: Tools, tmp_path: Path) -> None:
    put(tmp_path, "a.py", "alpha\nbeta\n")
    await tools.read_file("a.py")

    with pytest.raises(ToolError) as error:
        await tools.do_edit("a.py", "zzzzzzzzzzzz", "x")

    assert "Nearest match" not in str(error.value)


# --- read-before-edit and stale files ----------------------------------------------------------


async def test_a_file_that_was_never_read_is_refused(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.py", "x = 1\n")

    with pytest.raises(ToolError, match="read it with read_file before editing"):
        await tools.do_edit("a.py", "x = 1", "x = 2")

    assert path.read_text(encoding="utf-8") == "x = 1\n"


async def test_a_file_changed_after_the_read_is_refused_until_read_again(
    tools: Tools, tmp_path: Path
) -> None:
    path = put(tmp_path, "a.py", "x = 1\n")
    await tools.read_file("a.py")
    put(tmp_path, "a.py", "x = 1\ny = 2\n")  # changed by something else (bash, the user)
    bump_mtime(path)

    with pytest.raises(ToolError, match="changed on disk since you last read it"):
        await tools.do_edit("a.py", "x = 1", "x = 2")

    await tools.read_file("a.py")
    await tools.do_edit("a.py", "x = 1", "x = 2")
    assert path.read_text(encoding="utf-8") == "x = 2\ny = 2\n"


async def test_consecutive_edits_do_not_need_a_new_read(tools: Tools, tmp_path: Path) -> None:
    path = put(tmp_path, "a.py", "a = 1\nb = 2\n")
    await tools.read_file("a.py")

    await tools.do_edit("a.py", "a = 1", "a = 10")
    await tools.do_edit("a.py", "b = 2", "b = 20")

    assert path.read_text(encoding="utf-8") == "a = 10\nb = 20\n"


async def test_a_file_the_model_just_wrote_can_be_edited(tools: Tools, tmp_path: Path) -> None:
    await tools.write.run(WriteFileParams(path="new.py", content="x = 1\n"))

    await tools.do_edit("new.py", "x = 1", "x = 2")

    assert (tmp_path / "new.py").read_text(encoding="utf-8") == "x = 2\n"


async def test_a_partial_read_counts_as_a_read(tools: Tools, tmp_path: Path) -> None:
    put(tmp_path, "a.py", "a\nb\nc\n")
    await tools.read.run(ReadFileParams(path="a.py", start_line=2, end_line=2))

    await tools.do_edit("a.py", "b", "B")

    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "a\nB\nc\n"


async def test_trackers_are_shared_per_root_by_default(tmp_path: Path) -> None:
    put(tmp_path, "a.py", "x = 1\n")
    reader, editor = ReadFile(tmp_path), EditFile(tmp_path)  # built separately, like the registry
    await reader.run(ReadFileParams(path="a.py"))

    await editor.run(EditFileParams(path="a.py", old_text="x = 1", new_text="x = 2"))

    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 2\n"


async def test_editing_a_directory_or_a_missing_file_is_a_clear_error(
    tools: Tools, tmp_path: Path
) -> None:
    (tmp_path / "pkg").mkdir()

    with pytest.raises(ToolError, match="is a directory"):
        await tools.do_edit("pkg", "a", "b")
    with pytest.raises(ToolError, match="no such file"):
        await tools.do_edit("nope.py", "a", "b")


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
async def test_rewrites_keep_the_mode_and_leave_no_temp_files(tools: Tools) -> None:
    path = put(tools.root, "a.py", "x = 1\n")
    path.chmod(0o640)
    await tools.read_file("a.py")

    await tools.do_edit("a.py", "x = 1", "x = 2")
    await tools.write.run(WriteFileParams(path="a.py", content="y = 3\n"))

    assert path.read_text(encoding="utf-8") == "y = 3\n"
    assert path.stat().st_mode & 0o777 == 0o640  # atomic replace keeps the mode
    assert sorted(p.name for p in tools.root.iterdir()) == ["a.py"]  # no .tmp left behind
