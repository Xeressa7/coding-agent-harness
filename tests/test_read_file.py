"""read_file: one honest budget, and clear answers for directories, EOF and empty files."""

from pathlib import Path

import pytest

from openhood.core.context import OUTPUT_LIMIT_CHARS, limit_output
from openhood.tools.base import ToolError
from openhood.tools.read_file import MAX_CHARS, MAX_LINE_CHARS, MAX_LINES, ReadFile, ReadFileParams

pytestmark = pytest.mark.anyio


def put(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


async def test_the_description_states_the_real_budget(tmp_path: Path) -> None:
    description = ReadFile(tmp_path).description

    assert f"{MAX_LINES} lines" in description and f"{MAX_CHARS:,} characters" in description
    assert f"{MAX_LINE_CHARS} characters are shortened" in description


async def test_a_file_over_the_line_budget_is_cut_exactly_where_the_description_says(
    tmp_path: Path,
) -> None:
    put(tmp_path, "long.txt", "\n".join("x" for _ in range(MAX_LINES + 500)))

    out = await ReadFile(tmp_path).run(ReadFileParams(path="long.txt"))

    assert out.details["end"] == MAX_LINES and out.details["cut"] is True
    total = MAX_LINES + 500
    assert out.content.endswith(
        f"[showing lines 1-{MAX_LINES} of {total}; continue with start_line={MAX_LINES + 1}]"
    )


async def test_a_wide_file_is_cut_by_the_character_budget_and_says_so(tmp_path: Path) -> None:
    put(tmp_path, "wide.txt", "\n".join("z" * 900 for _ in range(100)))

    out = await ReadFile(tmp_path).run(ReadFileParams(path="wide.txt"))

    last = out.details["end"]
    assert 20 < last < 40 and len(out.content) < MAX_CHARS + 200
    assert f"[showing lines 1-{last} of 100; continue with start_line={last + 1}]" in out.content


async def test_the_read_budget_stays_under_the_output_limit(tmp_path: Path) -> None:
    assert MAX_CHARS < OUTPUT_LIMIT_CHARS
    put(tmp_path, "wide.txt", "\n".join("z" * 900 for _ in range(100)))

    out = await ReadFile(tmp_path).run(ReadFileParams(path="wide.txt"))

    assert limit_output(out.content) is None  # never cut in the middle by output_limit


async def test_continuing_from_the_named_line_reads_the_rest(tmp_path: Path) -> None:
    put(tmp_path, "wide.txt", "\n".join(f"{n:03}" + "z" * 900 for n in range(100)))
    tool = ReadFile(tmp_path)
    first = await tool.run(ReadFileParams(path="wide.txt"))

    rest = await tool.run(ReadFileParams(path="wide.txt", start_line=first.details["end"] + 1))

    assert rest.details["start"] == first.details["end"] + 1
    assert rest.details["total_lines"] == 100


async def test_a_directory_points_to_list_dir(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()

    with pytest.raises(ToolError) as error:
        await ReadFile(tmp_path).run(ReadFileParams(path="pkg"))

    assert str(error.value) == "pkg: is a directory; use list_dir to see its contents."


async def test_an_offset_past_the_end_says_how_long_the_file_is(tmp_path: Path) -> None:
    put(tmp_path, "a.txt", "one\ntwo\nthree\n")

    with pytest.raises(ToolError) as error:
        await ReadFile(tmp_path).run(ReadFileParams(path="a.txt", start_line=9000))

    assert str(error.value) == "a.txt: start_line 9000 is past the end; the file has 3 lines."


async def test_an_inverted_range_is_an_error(tmp_path: Path) -> None:
    put(tmp_path, "a.txt", "one\ntwo\nthree\n")

    with pytest.raises(ToolError, match="end_line 1 is before start_line 3"):
        await ReadFile(tmp_path).run(ReadFileParams(path="a.txt", start_line=3, end_line=1))


async def test_an_empty_file_is_reported_not_returned_as_nothing(tmp_path: Path) -> None:
    put(tmp_path, "empty.txt", "")

    out = await ReadFile(tmp_path).run(ReadFileParams(path="empty.txt"))

    assert out.content == "(file is empty)"


async def test_a_long_line_is_shortened_with_a_count(tmp_path: Path) -> None:
    put(tmp_path, "min.js", "a" * (MAX_LINE_CHARS + 50) + "\nshort\n")

    out = await ReadFile(tmp_path).run(ReadFileParams(path="min.js"))

    first, second = out.content.splitlines()
    assert first.endswith("… [50 chars truncated]") and second.endswith("short")


async def test_a_binary_file_says_so(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00\x01")

    with pytest.raises(ToolError, match="not a UTF-8 text file"):
        await ReadFile(tmp_path).run(ReadFileParams(path="blob.bin"))


async def test_a_huge_file_is_not_scanned_to_the_end_for_its_line_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openhood.tools.read_file as read_file_module

    monkeypatch.setattr(read_file_module, "_COUNT_CHUNK", 100)
    monkeypatch.setattr(read_file_module, "_COUNT_LIMIT", 1000)
    put(tmp_path, "big.log", "x\n" * 5000)

    out = await ReadFile(tmp_path).run(ReadFileParams(path="big.log", end_line=5))
    small = await ReadFile(tmp_path).run(ReadFileParams(path="big.log", start_line=4990))

    assert out.details["total_exact"] is False
    assert out.details["total_lines"] < 5000
    assert out.summary.startswith("5 satır / ") and out.summary.endswith("+")
    assert small.details["total_lines"] == 5000 and small.details["total_exact"] is True
