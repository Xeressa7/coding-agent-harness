"""search (ripgrep or Python walk) and glob: modes, paging, .gitignore, skip list, brace globs.

Every search test runs on both backends; the ripgrep one is skipped when `rg` is not on PATH.
"""

import os
from pathlib import Path

import pytest

from openhood.tools.base import ToolError
from openhood.tools.glob import Glob, GlobParams
from openhood.tools.paths import GitIgnore, GlobMatcher, expand_braces, find_rg, skipped_dir
from openhood.tools.search import Search, SearchParams

pytestmark = pytest.mark.anyio

RG = find_rg()
BACKENDS = [
    pytest.param("python", id="python"),
    pytest.param(
        "rg", id="rg", marks=pytest.mark.skipif(RG is None, reason="ripgrep is not installed")
    ),
]


def make_search(root: Path, backend: str) -> Search:
    return Search(root, rg=RG if backend == "rg" else None)


def make_glob(root: Path, backend: str) -> Glob:
    return Glob(root, rg=RG if backend == "rg" else None)


def write(root: Path, rel: str, text: str = "x\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def test_crlf_bytes_dollar_matches_and_cr_patterns_still_work(
    tmp_path: Path, backend: str
) -> None:
    (tmp_path / "w.txt").write_bytes(b"foo\r\nbar\r\n")
    search = make_search(tmp_path, backend)

    dollar = await search.run(SearchParams(pattern=r"foo$"))
    cr = await search.run(SearchParams(pattern=r"foo\r$"))

    assert "w.txt:1:" in dollar.content
    assert "nvalid" not in cr.content and "not allowed" not in cr.content  # a regex, not an error


def touch(path: Path, mtime: float) -> None:
    os.utime(path, (mtime, mtime))


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest) -> str:
    return str(request.param)


# --- paths: the pieces both backends share ----------------------------------------------------


def test_expand_braces() -> None:
    assert expand_braces("*.{py,md}") == ["*.py", "*.md"]
    assert expand_braces("src/{a,b}/*.{ts,tsx}") == [
        "src/a/*.ts",
        "src/a/*.tsx",
        "src/b/*.ts",
        "src/b/*.tsx",
    ]
    assert expand_braces("{a,{b,c}}.txt") == ["a.txt", "b.txt", "c.txt"]
    assert expand_braces("{solo}.txt") == ["{solo}.txt"]  # no comma: literal
    assert expand_braces("*.{py") == ["*.{py"]  # unbalanced: literal


def test_glob_matcher_follows_gitignore_style_rules() -> None:
    assert GlobMatcher("*.py").match("a/b/c.py")  # no slash: file name at any depth
    assert not GlobMatcher("*.py").match("a/b/c.pyc")
    assert GlobMatcher("src/**/*.py").match("src/x.py")  # ** also matches zero folders
    assert GlobMatcher("src/**/*.py").match("src/a/b/x.py")
    assert not GlobMatcher("src/*.py").match("src/a/x.py")  # * stays inside a folder
    assert GlobMatcher("*.{ts,tsx}").match("web/app.tsx")
    assert GlobMatcher("/setup.py").match("setup.py")  # leading slash: anchored
    assert not GlobMatcher("/setup.py").match("pkg/setup.py")
    assert GlobMatcher("test_?.py").match("t/test_a.py")
    assert GlobMatcher("[ab].txt").match("b.txt") and not GlobMatcher("[ab].txt").match("c.txt")


def test_one_skip_list_for_every_tool() -> None:
    for name in (
        "dist",
        "build",
        "target",
        ".next",
        "node_modules",
        ".venv",
        "__pycache__",
        ".git",
    ):
        assert skipped_dir(name) and skipped_dir(f"pkg/{name}")
    assert skipped_dir(".import_linter_cache") and skipped_dir("backend/.import_linter_cache")
    assert skipped_dir(".claude/worktrees") and not skipped_dir(".claude")
    assert not skipped_dir("src") and not skipped_dir(".memory")


def test_gitignore_rules(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(
        "# comment\n*.log\n/secret.txt\nout/\n!keep.log\n", encoding="utf-8"
    )
    ignore = GitIgnore(tmp_path)

    assert ignore.ignored("a/b.log", is_dir=False)
    assert not ignore.ignored("keep.log", is_dir=False)  # negation
    assert ignore.ignored("secret.txt", is_dir=False)
    assert not ignore.ignored("sub/secret.txt", is_dir=False)  # anchored
    assert ignore.ignored("out", is_dir=True) and not ignore.ignored("out", is_dir=False)


# --- search -----------------------------------------------------------------------------------


async def test_brace_glob_finds_files_instead_of_returning_nothing(
    tmp_path: Path, backend: str
) -> None:
    write(tmp_path, "a.py", "needle\n")
    write(tmp_path, "docs/b.md", "needle\n")
    write(tmp_path, "c.txt", "needle\n")

    out = await make_search(tmp_path, backend).run(SearchParams(pattern="needle", glob="*.{py,md}"))

    assert out.content.splitlines() == ["a.py:1: needle", "docs/b.md:1: needle"]


async def test_content_mode_with_context_lines_and_group_separators(
    tmp_path: Path, backend: str
) -> None:
    body = "\n".join(f"line {n}" for n in range(1, 21)) + "\n"
    write(tmp_path, "f.txt", body)

    out = await make_search(tmp_path, backend).run(SearchParams(pattern=r"line (5|15)$", context=1))

    assert out.content.splitlines() == [
        "f.txt-4- line 4",
        "f.txt:5: line 5",
        "f.txt-6- line 6",
        "--",
        "f.txt-14- line 14",
        "f.txt:15: line 15",
        "f.txt-16- line 16",
    ]
    assert out.details["matches"] == 2


async def test_before_and_after_are_independent(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "f.txt", "a\nb\nc\nd\ne\n")

    out = await make_search(tmp_path, backend).run(SearchParams(pattern="c", before=2, after=0))

    assert out.content.splitlines() == ["f.txt-1- a", "f.txt-2- b", "f.txt:3: c"]


async def test_files_with_matches_lists_newest_files_first(tmp_path: Path, backend: str) -> None:
    for name, age in (("old.py", 1_000_000), ("new.py", 3_000_000), ("mid.py", 2_000_000)):
        touch(write(tmp_path, name, "hit\n"), age)
    write(tmp_path, "none.py", "miss\n")

    out = await make_search(tmp_path, backend).run(
        SearchParams(pattern="hit", output_mode="files_with_matches")
    )

    assert out.content.splitlines() == ["new.py", "mid.py", "old.py"]


async def test_count_mode_gives_matches_per_file_and_a_total(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "a.txt", "x\nx\nx\n")
    write(tmp_path, "b.txt", "x\ny\n")

    out = await make_search(tmp_path, backend).run(SearchParams(pattern="x", output_mode="count"))

    assert out.content.splitlines() == ["a.txt:3", "b.txt:1", "4 matches in 2 files"]


async def test_case_insensitive_flag_and_its_old_name(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "a.txt", "Hello World\n")
    search = make_search(tmp_path, backend)

    sensitive = await search.run(SearchParams(pattern="hello"))
    insensitive = await search.run(SearchParams(pattern="hello", case_insensitive=True))
    legacy = await search.run(
        SearchParams.model_validate({"pattern": "hello", "ignore_case": True})
    )

    assert sensitive.content.startswith("No matches found.")
    assert insensitive.content == legacy.content == "a.txt:1: Hello World"


async def test_literal_treats_the_pattern_as_text(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "a.txt", "call f(x) now\n")
    search = make_search(tmp_path, backend)

    with pytest.raises(ToolError, match="Invalid regex"):
        await search.run(SearchParams(pattern="f("))
    out = await search.run(SearchParams(pattern="f(x)", literal=True))

    assert out.content == "a.txt:1: call f(x) now"


async def test_head_limit_and_offset_page_through_matches_and_report_the_rest(
    tmp_path: Path, backend: str
) -> None:
    write(tmp_path, "log.txt", "".join(f"hit {n}\n" for n in range(1, 8)))
    search = make_search(tmp_path, backend)

    first = await search.run(SearchParams(pattern="hit", head_limit=3))
    second = await search.run(SearchParams(pattern="hit", head_limit=3, offset=3))
    last = await search.run(SearchParams(pattern="hit", head_limit=3, offset=6))
    beyond = await search.run(SearchParams(pattern="hit", head_limit=3, offset=50))

    assert first.content.splitlines() == [
        "log.txt:1: hit 1",
        "log.txt:2: hit 2",
        "log.txt:3: hit 3",
        "… (+4 more matches; use offset=3 or narrow the search)",
    ]
    assert second.content.splitlines()[0] == "log.txt:4: hit 4"
    assert second.content.splitlines()[-1].startswith("… (+1 more matches; use offset=6")
    assert last.content == "log.txt:7: hit 7"
    assert beyond.content == "No matches at offset 50; only 7 found."


async def test_gitignore_and_the_skip_list_are_honoured(tmp_path: Path, backend: str) -> None:
    write(tmp_path, ".gitignore", "generated.py\nlogs/\n")
    write(tmp_path, "src/app.py", "token\n")
    write(tmp_path, "generated.py", "token\n")
    write(tmp_path, "logs/run.txt", "token\n")
    for skipped in ("dist", "build", "target", ".next", "node_modules", ".venv", ".git"):
        write(tmp_path, f"{skipped}/x.js", "token\n")
    write(tmp_path, "backend/.import_linter_cache/h.json", "token\n")
    write(tmp_path, ".claude/worktrees/agent-1/f.py", "token\n")
    write(tmp_path, ".memory/note.md", "token\n")  # hidden but deliberately searched

    out = await make_search(tmp_path, backend).run(
        SearchParams(pattern="token", output_mode="files_with_matches")
    )

    assert sorted(out.content.splitlines()) == [".memory/note.md", "src/app.py"]


async def test_searching_inside_a_skipped_folder_on_purpose_works(
    tmp_path: Path, backend: str
) -> None:
    write(tmp_path, "node_modules/lib/index.js", "needle\n")
    search = make_search(tmp_path, backend)

    plain = await search.run(SearchParams(pattern="needle"))
    explicit = await search.run(SearchParams(pattern="needle", path="node_modules/lib"))

    assert plain.content.startswith("No matches found.")
    assert explicit.content == "node_modules/lib/index.js:1: needle"


async def test_path_can_be_a_single_file(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "a.py", "needle\n")
    write(tmp_path, "b.py", "needle\n")

    out = await make_search(tmp_path, backend).run(SearchParams(pattern="needle", path="b.py"))

    assert out.content == "b.py:1: needle"


async def test_a_giant_line_is_clipped(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "min.json", "key:" + "x" * 5000 + "\n")

    out = await make_search(tmp_path, backend).run(SearchParams(pattern="key"))

    assert len(out.content) < 600 and out.content.startswith("min.json:1: key:xxx")


async def test_without_a_pattern_search_lists_files(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "src/gemi.py")
    write(tmp_path, "notlar.md")

    out = await make_search(tmp_path, backend).run(SearchParams(glob="*.py"))

    assert out.content == "src/gemi.py"


async def test_search_in_a_missing_folder_is_a_clear_error(tmp_path: Path, backend: str) -> None:
    with pytest.raises(ToolError, match="no such file or folder"):
        await make_search(tmp_path, backend).run(SearchParams(pattern="x", path="nope"))


@pytest.mark.skipif(RG is None, reason="ripgrep is not installed")
async def test_lookaround_retries_with_pcre2_when_rg_can_do_it(tmp_path: Path) -> None:
    write(tmp_path, "a.py", "def run():\n")

    try:
        out = await make_search(tmp_path, "rg").run(SearchParams(pattern=r"(?<=def )run"))
    except ToolError as error:  # rg built without PCRE2
        assert "look-around" in str(error)
    else:
        assert out.content == "a.py:1: def run():"


def test_search_falls_back_to_python_without_ripgrep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.tools.search.find_rg", lambda: None)
    monkeypatch.setattr("openhood.tools.glob.find_rg", lambda: None)

    assert Search(tmp_path)._rg is None  # pyright: ignore[reportPrivateUsage]
    assert Glob(tmp_path)._rg is None  # pyright: ignore[reportPrivateUsage]


def same_path(found: str | None, expected: Path) -> bool:
    """`which` may return the PATHEXT spelling (`rg.EXE`); Windows paths compare case-blind."""
    return found is not None and os.path.normcase(found) == os.path.normcase(str(expected))


def test_find_rg_prefers_path_then_bundled_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "rg.exe" if os.name == "nt" else "rg"
    bundled = tmp_path / "scripts"
    bundled.mkdir()
    (bundled / name).write_text("")
    (bundled / name).chmod(0o755)
    other = tmp_path / "onpath"
    other.mkdir()
    monkeypatch.setattr("sysconfig.get_path", lambda key: str(bundled))

    # Windows' PATHEXT lookup in shutil.which can return the extension in its own
    # casing (rg.EXE) rather than the file's actual name (rg.exe) — same binary,
    # so the comparison is case-insensitive there.
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert same_path(find_rg(), bundled / name)  # bundled wheel script

    (other / name).write_text("")
    (other / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(other))
    assert same_path(find_rg(), other / name)  # PATH wins

    (bundled / name).unlink()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert find_rg() is None  # neither: Python walk


# --- glob -------------------------------------------------------------------------------------


async def test_glob_lists_newest_first_and_respects_ignores(tmp_path: Path, backend: str) -> None:
    write(tmp_path, ".gitignore", "ignored.py\n")
    touch(write(tmp_path, "a.py"), 1_000_000)
    touch(write(tmp_path, "pkg/b.py"), 3_000_000)
    touch(write(tmp_path, "pkg/c.py"), 2_000_000)
    write(tmp_path, "ignored.py")
    write(tmp_path, "node_modules/x.py")
    write(tmp_path, "notes.md")

    out = await make_glob(tmp_path, backend).run(GlobParams(pattern="**/*.py"))

    assert out.content.splitlines() == ["pkg/b.py", "pkg/c.py", "a.py"]


async def test_glob_brace_patterns_and_path_scope(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "web/app.ts")
    write(tmp_path, "web/app.tsx")
    write(tmp_path, "web/style.css")
    write(tmp_path, "api/main.ts")
    glob = make_glob(tmp_path, backend)

    everywhere = await glob.run(GlobParams(pattern="*.{ts,tsx}"))
    scoped = await glob.run(GlobParams(pattern="*.{ts,tsx}", path="web"))
    anchored = await glob.run(GlobParams(pattern="api/*.ts"))

    assert sorted(everywhere.content.splitlines()) == ["api/main.ts", "web/app.ts", "web/app.tsx"]
    assert sorted(scoped.content.splitlines()) == ["web/app.ts", "web/app.tsx"]
    assert anchored.content == "api/main.ts"


async def test_glob_is_bounded_and_says_how_many_are_left(tmp_path: Path, backend: str) -> None:
    for n in range(12):
        write(tmp_path, f"f{n:02}.txt")
    glob = make_glob(tmp_path, backend)

    first = await glob.run(GlobParams(pattern="*.txt", head_limit=5))
    rest = await glob.run(GlobParams(pattern="*.txt", head_limit=5, offset=10))

    assert len(first.content.splitlines()) == 6
    assert first.content.splitlines()[-1] == (
        "… (+7 more files; use offset=5 or a narrower pattern)"
    )
    assert len(rest.content.splitlines()) == 2
    assert first.details["truncated"] is True and rest.details["truncated"] is False


async def test_glob_with_no_match_and_a_bad_folder(tmp_path: Path, backend: str) -> None:
    write(tmp_path, "a.txt")
    glob = make_glob(tmp_path, backend)

    assert (await glob.run(GlobParams(pattern="*.rs"))).content.startswith("No files matched.")
    with pytest.raises(ToolError, match="not a folder"):
        await glob.run(GlobParams(pattern="*", path="a.txt"))


def test_search_points_to_glob_only_when_glob_is_registered(tmp_path: Path) -> None:
    assert "glob tool" not in Search(tmp_path).description
    assert "use the glob tool" in Search(tmp_path, has_glob=True).description


def test_glob_is_a_search_tool_for_permissions(tmp_path: Path) -> None:
    glob = Glob(tmp_path)

    assert glob.category == "search" and glob.name == "glob"
    assert glob.describe(GlobParams(pattern="*.py")) == "*.py"
