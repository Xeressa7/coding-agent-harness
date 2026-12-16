"""search: finds text in files (grep). ripgrep does the work when it is on PATH.

Without ripgrep a Python fallback runs: same skip list, root .gitignore, globs and output
modes, but it matches Python regex syntax, ignores nested .gitignore files, does not follow
symlinks, skips binary and over-large files and is slower on big trees. Results are capped; the
result says how many were left out and how to page (`offset`).
"""

import asyncio
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Literal, NamedTuple

from pydantic import AliasChoices, Field

from openhood.tools.base import (
    StrictParams,
    Tool,
    ToolError,
    ToolOutput,
    resolve_inside,
    short,
    split_lines,
)
from openhood.tools.paths import (
    EMPTY_HINT,
    GlobMatcher,
    clean_path,
    display_arg,
    find_rg,
    inside_skipped,
    list_files,
    rg_allowed,
    rg_base_args,
    rg_glob,
    rg_process,
    sort_newest_first,
    walk_files,
)

_MAX_LINE_CHARS = 300
_SCAN_EXTRA = 2000  # matches counted past the page; beyond this the remainder reads "N+"
_MAX_PATHS = 100
_SEARCH_SECONDS = 60
_BATCH_FILES = 64  # files per content-search call
_PY_MAX_FILE_BYTES = 10_000_000  # the Python fallback skips bigger files

OutputMode = Literal["content", "files_with_matches", "count"]


class SearchParams(StrictParams):
    unknown_hints: ClassVar[dict[str, str]] = {
        "-A": "use `after`",
        "-B": "use `before`",
        "-C": "use `context`",
        "-i": "use `case_insensitive`",
        "-n": "line numbers are always shown",
        "multiline": "patterns match one line at a time; search the first line, then read_file",
        "type": "use `glob` (for example *.py)",
        "include": "use `glob` (for example *.py)",
        "max_results": "use `head_limit`",
        "-m": "use `head_limit`",
        "lines_after": "use `after`",
        "lines_before": "use `before`",
    }

    pattern: str | None = Field(
        default=None,
        description="Regex matched against one line at a time (common syntax: \\d \\w \\b, "
        "[a-z], (?i), |; no multi-line patterns); empty: list file paths only",
    )
    path: str = Field(
        default=".", description="Folder or file to search in, relative to the working directory"
    )
    glob: str = Field(
        default="*",
        description="Which files: without '/' it matches the file name at any depth "
        "(*.py, *.{ts,tsx}), with '/' the path from the root (src/**/*.py)",
    )
    output_mode: OutputMode = Field(
        default="content",
        description="content: matching lines; files_with_matches: paths only (newest first); "
        "count: matches per file",
    )
    before: int = Field(default=0, ge=0, le=20, description="Context lines before each match")
    after: int = Field(default=0, ge=0, le=20, description="Context lines after each match")
    context: int = Field(default=0, ge=0, le=20, description="Context lines before and after")
    case_insensitive: bool = Field(
        default=False,
        validation_alias=AliasChoices("case_insensitive", "ignore_case"),
        description="Ignore case",
    )
    literal: bool = Field(default=False, description="Treat pattern as plain text, not a regex")
    head_limit: int = Field(
        default=100, ge=1, le=1000, description="Maximum matches (or files) to return"
    )
    offset: int = Field(default=0, ge=0, description="Skip this many matches (or files) first")


@dataclass
class _RgRun:
    hits: "_Hits"
    files: list[str] = field(default_factory=lambda: [])
    counts: list[tuple[str, int]] = field(default_factory=lambda: [])
    error: str = ""


class _Hit(NamedTuple):
    path: str  # "" marks a group separator
    line: int
    is_match: bool
    text: str


@dataclass
class _Hits:
    """Match lines (and their context) in output order; stops collecting at `cap` matches."""

    cap: int
    entries: list[_Hit] = field(default_factory=lambda: [])
    positions: list[int] = field(default_factory=lambda: [])

    @property
    def full(self) -> bool:
        return len(self.positions) >= self.cap

    def add(self, path: str, line: int, text: str, *, is_match: bool) -> None:
        if is_match:
            self.positions.append(len(self.entries))
        self.entries.append(_Hit(path, line, is_match, _clip(text)))

    def separator(self) -> None:
        if self.entries:
            self.entries.append(_Hit("", 0, False, ""))


def _clip(text: str) -> str:
    text = text.rstrip("\r\n")
    return text if len(text) <= _MAX_LINE_CHARS else text[:_MAX_LINE_CHARS] + "…"


class Search(Tool[SearchParams]):
    name = "search"
    description = (
        "Searches file contents with a regex (grep). Returns 'path:line: text' lines "
        "(context lines as 'path-line- text'), the matching file paths or per-file counts "
        "(output_mode). Respects .gitignore and skips dependency and build folders. Narrow "
        "with glob and path; page with head_limit and offset. Without a pattern it lists file "
        "paths."
    )
    params_model = SearchParams
    category = "search"

    def __init__(
        self,
        root: Path,
        *,
        rg: str | None | Literal["auto"] = "auto",
        has_glob: bool = False,
    ) -> None:
        """rg: path of the ripgrep binary; None forces the Python walk (default: look on PATH).

        has_glob: the `glob` tool is registered too, so the description may point to it."""
        self._root = root.resolve()
        if has_glob:
            self.description = (
                f"{Search.description} To find files by name use the glob tool instead."
            )
        self._rg: str | None = find_rg() if rg == "auto" else rg

    def describe(self, params: SearchParams) -> str:
        where = "" if params.glob == "*" else f" · {params.glob}"
        if params.pattern is None:
            return f"dosya listesi{where}"
        return f"“{short(params.pattern, 40)}”{where}"

    async def run(self, params: SearchParams) -> ToolOutput:
        base = resolve_inside(self._root, params.path)
        if not base.exists():
            raise ToolError(f"{params.path}: no such file or folder.")
        if params.pattern is None:
            output = await self._list(params, base)
        else:
            output = await self._search(params, base)
        if (
            base.is_dir()
            and not inside_skipped(_rel(self._root, base))
            and output.content in ("No matches found.", "No files found.")
        ):
            return ToolOutput(output.content + EMPTY_HINT, output.summary, output.details)
        return output

    async def _search(self, params: SearchParams, base: Path) -> ToolOutput:
        assert params.pattern is not None
        if "\n" in params.pattern or (not params.literal and "\\n" in params.pattern):
            raise ToolError(
                "Invalid regex: multi-line patterns are not supported; a pattern matches one "
                "line. Search for one line of it, then read_file around the result."
            )
        if self._rg is None:
            regex = _compile(params)
            try:
                if getattr(sys, "frozen", False):  # no interpreter to spawn in a bundle
                    return await asyncio.to_thread(self._python, params, base, regex)
                return await self._python_isolated(params, base)
            except TimeoutError as e:
                raise ToolError(
                    f"search timed out after {_SEARCH_SECONDS}s; narrow it with path or glob."
                ) from e
        try:
            async with asyncio.timeout(_SEARCH_SECONDS):
                return await self._ripgrep(params, base)
        except TimeoutError as e:
            raise ToolError(
                f"search timed out after {_SEARCH_SECONDS}s; narrow it with path or glob."
            ) from e

    # -------------------------------------------------------------------------- file list

    async def _list(self, params: SearchParams, base: Path) -> ToolOutput:
        files = await list_files(self._root, base, params.glob, self._rg)
        return _files_result(files, params, "No files found.")

    # --------------------------------------------------------------------------- ripgrep

    async def _ripgrep(self, params: SearchParams, base: Path) -> ToolOutput:
        assert self._rg is not None
        allowed = await rg_allowed(self._rg, self._root, base) if params.glob != "*" else None
        # `--sort path` would make rg single-threaded; sort here instead
        mode = "files_with_matches" if params.output_mode == "content" else params.output_mode
        pcre = False
        run = await self._rg_run(self._rg, params, self._rg_args(params, base, pcre, mode), allowed)
        if run.error and "--pcre2" in run.error:
            # look-around or backreferences: retry once with the PCRE2 engine
            retry = await self._rg_run(
                self._rg, params, self._rg_args(params, base, True, mode), allowed
            )
            if not retry.error:
                run, pcre = retry, True
            elif "not available" not in retry.error:
                run = retry  # the real failure (e.g. match limit), not "look-around unsupported"
        if run.error:
            raise ToolError(_regex_error(run.error))
        if params.output_mode == "content":
            return await self._rg_content(params, base, pcre, run.files, allowed)
        run.counts.sort(key=lambda item: _path_key(item[0]))
        files = [_shown(f) for f in sort_newest_first(self._root, run.files)]
        return _result(params, run.hits, files, run.counts)

    async def _rg_content(
        self,
        params: SearchParams,
        base: Path,
        pcre: bool,
        found: list[str],
        allowed: set[str] | None,
    ) -> ToolOutput:
        """Content search over the matching files in path order, a batch at a time."""
        assert self._rg is not None
        hits = _Hits(cap=params.offset + params.head_limit + _SCAN_EXTRA)
        ordered = sorted(found, key=_path_key)
        for start in range(0, len(ordered), _BATCH_FILES):
            if hits.full:
                break
            if start and (params.context or params.before or params.after):
                hits.separator()
            args = self._rg_args(
                params, base, pcre, "content", ordered[start : start + _BATCH_FILES]
            )
            await self._rg_run(self._rg, params, args, allowed, hits)  # regex already checked
        return _result(params, hits, [], [])

    def _rg_args(
        self,
        params: SearchParams,
        base: Path,
        pcre: bool,
        mode: str,
        targets: list[str] | None = None,
    ) -> list[str]:
        assert params.pattern is not None
        args = rg_base_args(filtered=not inside_skipped(_rel(self._root, base)), base=base)
        if "\r" not in params.pattern and "\\r" not in params.pattern:
            args.append("--crlf")  # `$` matches before \r\n like the Python walk
        if params.case_insensitive:
            args.append("-i")
        if params.literal:
            args.append("-F")
        if pcre:
            args.append("--pcre2")
        if params.glob != "*":
            args += ["--glob", rg_glob(params.glob)]
        if mode == "files_with_matches":
            args.append("--files-with-matches")
        elif mode == "count":
            args += ["--count", "--with-filename", "--null"]
        else:
            args += [
                "--no-heading",
                "--with-filename",
                "--line-number",
                "--null",
                "--sort",  # a few explicit files: cheap, and keeps their order
                "path",
                "--max-columns",
                "1000",
                "--max-columns-preview",
            ]
            before, after = _context(params)
            if before:
                args += ["-B", str(before)]
            if after:
                args += ["-A", str(after)]
        args += ["-e", params.pattern, "--", *(targets or [display_arg(self._root, base)])]
        return args

    async def _rg_run(
        self,
        rg: str,
        params: SearchParams,
        args: list[str],
        allowed: set[str] | None,
        hits: "_Hits | None" = None,
    ) -> "_RgRun":
        run = _RgRun(hits or _Hits(cap=params.offset + params.head_limit + _SCAN_EXTRA))
        content = "--files-with-matches" not in args and "--count" not in args
        counting = "--count" in args
        async with rg_process(rg, args, self._root) as (proc, stderr_task):
            assert proc.stdout is not None
            async for raw in proc.stdout:
                # file names that are not UTF-8 survive as surrogates for the second pass
                errors = "replace" if content or counting else "surrogateescape"
                line = raw.decode("utf-8", errors=errors).rstrip("\r\n")
                if content:
                    _parse_content(line, run.hits, allowed)
                    if run.hits.full:
                        break
                elif "--files-with-matches" in args:
                    if allowed is None or _shown(clean_path(line)) in allowed:
                        run.files.append(clean_path(line))
                else:
                    path, _, number = line.partition("\0")
                    if number.isdigit() and (allowed is None or clean_path(path) in allowed):
                        run.counts.append((clean_path(path), int(number)))
            if not run.hits.full:
                await proc.wait()
                # exit 2 = bad regex; partial read errors still leave usable output
                found = bool(run.hits.entries or run.files or run.counts)
                if proc.returncode == 2 and not found:
                    run.error = (await stderr_task).decode("utf-8", errors="replace").strip()
        return run

    # ---------------------------------------------------------------------- python fallback

    async def _python_isolated(self, params: SearchParams, base: Path) -> ToolOutput:
        """The Python walk in a child process: a catastrophic regex cannot freeze this one.

        `re` holds the GIL while matching, so only killing a process enforces the time limit."""
        request = json.dumps(
            {"root": str(self._root), "base": str(base), "params": params.model_dump()}
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            "from openhood.tools.search import _worker; _worker()",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(_SEARCH_SECONDS):
                stdout, _ = await proc.communicate(request.encode())
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
        try:
            reply = json.loads(stdout)
        except ValueError as e:
            raise ToolError("search failed: the fallback worker stopped unexpectedly.") from e
        if reply.get("timeout"):
            raise TimeoutError
        return ToolOutput(reply["content"], reply["summary"], reply["details"])

    def _python(self, params: SearchParams, base: Path, regex: "re.Pattern[str]") -> ToolOutput:
        matcher = GlobMatcher(params.glob) if params.glob != "*" else None
        filtered = not inside_skipped(_rel(self._root, base))
        hits = _Hits(cap=params.offset + params.head_limit + _SCAN_EXTRA)
        files: list[str] = []
        counts: list[tuple[str, int]] = []
        before, after = _context(params)
        deadline = time.monotonic() + _SEARCH_SECONDS
        for rel in walk_files(self._root, base, matcher, filtered=filtered):
            if time.monotonic() > deadline:
                raise TimeoutError
            lines = _read_lines(self._root / rel)
            if lines is None:
                continue  # binary, too big or unreadable: not searched
            found = [i for i, line in enumerate(lines) if regex.search(line)]
            if not found:
                continue
            if params.output_mode == "files_with_matches":
                files.append(rel)
            elif params.output_mode == "count":
                counts.append((rel, len(found)))
            else:
                _python_content(rel, lines, found, before, after, hits)
                if hits.full:
                    break
        if params.output_mode == "files_with_matches":
            files = sort_newest_first(self._root, files)
        return _result(params, hits, files, counts)


# ------------------------------------------------------------------------------ helpers


def _shown(path: str) -> str:
    """A path as the model sees it: bytes that are not UTF-8 become U+FFFD."""
    return path.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")


def _path_key(path: str) -> tuple[str, ...]:
    """rg's `--sort path` order: component by component."""
    return tuple(path.split("/"))


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _context(params: SearchParams) -> tuple[int, int]:
    return max(params.before, params.context), max(params.after, params.context)


def _read_lines(path: Path) -> list[str] | None:
    """The file's lines for the Python fallback; None for binary (NUL), huge or unreadable files.

    Bytes that are not UTF-8 become U+FFFD (ripgrep searches the raw bytes)."""
    try:
        if path.stat().st_size > _PY_MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    return split_lines(data.decode("utf-8", errors="replace"))


_POSIX_CLASSES = {
    "alpha": "a-zA-Z",
    "digit": "0-9",
    "alnum": "a-zA-Z0-9",
    "upper": "A-Z",
    "lower": "a-z",
    "space": r"\s",
    "blank": r" \t",
    "punct": r"!-/:-@\[-`{-~",
    "xdigit": "0-9a-fA-F",
    "word": r"\w",
}


def _posix_classes(pattern: str) -> str:
    """`[[:alpha:]]` -> `[a-zA-Z]`: ripgrep syntax that Python's re lacks."""
    return re.sub(r"\[:(\w+):\]", lambda m: _POSIX_CLASSES.get(m[1], m[0]), pattern)


def _compile(params: SearchParams) -> "re.Pattern[str]":
    assert params.pattern is not None
    source = re.escape(params.pattern) if params.literal else _posix_classes(params.pattern)
    try:
        return re.compile(source, re.IGNORECASE if params.case_insensitive else 0)
    except re.error as e:
        raise ToolError(
            f"Invalid regex: {e} (ripgrep is not installed; the fallback uses Python regex "
            "syntax). Use literal=true for plain text, or omit pattern to list files."
        ) from e


_LINE = re.compile(r"(\d+)([:-])(.*)", re.DOTALL)


def _parse_content(line: str, hits: _Hits, allowed: set[str] | None) -> None:
    """One rg output line: `path\\0N:text` (match), `path\\0N-text` (context) or `--`."""
    if "\0" not in line:
        if line == "--":
            hits.separator()
        return
    path, _, rest = line.partition("\0")
    parsed = _LINE.match(rest)
    path = clean_path(path)
    if parsed and (allowed is None or path in allowed):
        hits.add(path, int(parsed[1]), parsed[3], is_match=parsed[2] == ":")


def _python_content(
    rel: str, lines: list[str], found: list[int], before: int, after: int, hits: _Hits
) -> None:
    wanted = set(found)
    marked: set[int] = set()
    for i in found:
        marked.update(range(max(0, i - before), min(len(lines), i + after + 1)))
    previous: int | None = None
    for i in sorted(marked):
        if (before or after) and (previous is None or i != previous + 1):
            hits.separator()  # like rg: `--` between groups and between files
        previous = i
        hits.add(rel, i + 1, lines[i], is_match=i in wanted)
        if hits.full:
            return


def _regex_error(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    detail = next(
        (ln for ln in reversed(lines) if ln.startswith("error:")), lines[0] if lines else ""
    )
    detail = detail.removeprefix("error:").removeprefix("rg:").strip()
    return (
        f"Invalid regex: {detail}. Use literal=true for plain text, or omit pattern to list files."
    )


def _format_hit(hit: _Hit) -> str:
    if not hit.path:
        return "--"
    mark = ":" if hit.is_match else "-"
    return f"{hit.path}{mark}{hit.line}{mark} {hit.text}"


def _result(
    params: SearchParams, hits: _Hits, files: list[str], counts: list[tuple[str, int]]
) -> ToolOutput:
    if params.output_mode == "files_with_matches":
        return _files_result(files, params, "No matches found.")
    if params.output_mode == "count":
        return _count_result(counts, params)
    return _content_result(hits, params)


def _more(remaining: int, capped: bool, next_offset: int, noun: str) -> str:
    left = f"{remaining}+" if capped else str(remaining)
    return f"… (+{left} more {noun}; use offset={next_offset} or narrow the search)"


def _content_result(hits: _Hits, params: SearchParams) -> ToolOutput:
    total = len(hits.positions)
    offset, limit = params.offset, params.head_limit
    if total == 0:
        return ToolOutput(
            "No matches found.", summary="eşleşme yok", details=_details(0, [], False)
        )
    if offset >= total:
        return ToolOutput(
            f"No matches at offset {offset}; only {total} found.",
            summary="eşleşme yok",
            details=_details(total, [], False),
        )
    last = min(offset + limit, total) - 1
    first_i, last_i = hits.positions[offset], hits.positions[last]
    while first_i > 0 and _is_context(hits.entries[first_i - 1]):
        first_i -= 1
    while last_i + 1 < len(hits.entries) and _is_context(hits.entries[last_i + 1]):
        last_i += 1
    window = hits.entries[first_i : last_i + 1]
    lines = [_format_hit(h) for h in window]
    shown = last - offset + 1
    remaining = total - (last + 1)
    if remaining:
        lines.append(_more(remaining, hits.full, last + 1, "matches"))
    paths = sorted({h.path for h in window if h.is_match})
    files = len(paths)
    return ToolOutput(
        "\n".join(lines),
        summary=f"{shown} eşleşme · {files} dosya",
        details=_details(total, paths, remaining > 0),
    )


def _is_context(hit: _Hit) -> bool:
    return bool(hit.path) and not hit.is_match


def _details(matches: int, paths: list[str], truncated: bool) -> dict[str, object]:
    return {
        "matches": matches,
        "files": len(paths),
        "truncated": truncated,
        "paths": paths[:_MAX_PATHS],  # map: which files the search opened
    }


def _files_result(files: list[str], params: SearchParams, empty: str) -> ToolOutput:
    total = len(files)
    page = files[params.offset : params.offset + params.head_limit]
    if not page:
        note = empty if total == 0 else f"No results at offset {params.offset}; only {total} found."
        return ToolOutput(note, summary="eşleşme yok", details=_details(0, [], False))
    lines = list(page)
    remaining = total - params.offset - len(page)
    if remaining > 0:
        lines.append(_more(remaining, False, params.offset + len(page), "files"))
    return ToolOutput(
        "\n".join(lines),
        summary=f"{len(page)} dosya",
        details=_details(total, page, remaining > 0),
    )


def _count_result(counts: list[tuple[str, int]], params: SearchParams) -> ToolOutput:
    total_files = len(counts)
    if not total_files:
        return ToolOutput(
            "No matches found.", summary="eşleşme yok", details=_details(0, [], False)
        )
    page = counts[params.offset : params.offset + params.head_limit]
    if not page:
        return ToolOutput(
            f"No results at offset {params.offset}; only {total_files} files.",
            summary="eşleşme yok",
            details=_details(0, [], False),
        )
    lines = [f"{path}:{number}" for path, number in page]
    remaining = total_files - params.offset - len(page)
    if remaining > 0:
        lines.append(_more(remaining, False, params.offset + len(page), "files"))
    total = sum(n for _, n in counts)
    lines.append(f"{total} matches in {total_files} files")
    return ToolOutput(
        "\n".join(lines),
        summary=f"{total} eşleşme · {total_files} dosya",
        details=_details(total, [p for p, _ in page], remaining > 0),
    )


def _worker() -> None:
    """Child-process entry of the Python fallback: JSON request on stdin, JSON reply on stdout."""
    request = json.loads(sys.stdin.read())
    params = SearchParams.model_validate(request["params"])
    tool = Search(Path(request["root"]), rg=None)
    try:
        out = tool._python(params, Path(request["base"]), _compile(params))  # pyright: ignore[reportPrivateUsage]
        reply: dict[str, object] = {
            "content": out.content,
            "summary": out.summary,
            "details": out.details,
        }
    except TimeoutError:
        reply = {"timeout": True}
    sys.stdout.write(json.dumps(reply))
