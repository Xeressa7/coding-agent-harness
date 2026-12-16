"""Shared file discovery for search, glob, list_dir and the path hints.

One skip list, one glob dialect, one `.gitignore` reader, one ripgrep lookup. ripgrep does
the work when it is on PATH; the Python walk below is the fallback. It follows the same skip
list and root `.gitignore`, does not follow symlinks and skips binary files, but it is an
approximation: nested `.gitignore` files, `.git/info/exclude` and global ignores are only
honoured by ripgrep.
"""

import asyncio
import os
import re
import shutil
import sys
import sysconfig
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from openhood.environments.local import command_environment
from openhood.tools.base import credential_dirs, credential_files

# Folder names skipped at any depth: environments, dependencies, build output, caches.
SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
        "target",
        ".next",
        ".tox",
        ".gradle",
        ".pytest_cache",
        ".import_linter_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
# Skipped folders that are identified by a path suffix rather than a name.
# `.openhood/tool-output` holds spilled tool results (core/context.py), never project content.
SKIPPED_PATHS = (".claude/worktrees", ".openhood/tool-output")

# Said when a search or glob finds nothing: the usual reason is a skipped or ignored folder.
EMPTY_HINT = (
    " (.gitignore'd files and skipped folders such as node_modules, dist and build are not "
    "searched; pass `path` to search inside one.)"
)

RG_TIMEOUT_SECONDS = 60
_RG_LINE_LIMIT = 8 * 1024 * 1024


def skipped_dir(rel: str) -> bool:
    """True when the folder at `rel` (posix, relative to the root) is on the skip list."""
    if rel.rsplit("/", 1)[-1] in SKIPPED_DIRS:
        return True
    return any(rel == p or rel.endswith("/" + p) for p in SKIPPED_PATHS)


def inside_skipped(rel: str) -> bool:
    """True when any folder along `rel` is skipped: an explicit search there is not filtered."""
    parts = rel.split("/") if rel not in ("", ".") else []
    return any(skipped_dir("/".join(parts[: i + 1])) for i in range(len(parts)))


def find_rg() -> str | None:
    """ripgrep: PATH first, then the `ripgrep-bin` wheel's script next to this interpreter."""
    found = shutil.which("rg")
    if found:
        return found
    return shutil.which("rg", path=sysconfig.get_path("scripts"))


# ---------------------------------------------------------------------------- glob dialect


def expand_braces(pattern: str) -> list[str]:
    """`*.{py,md}` -> [`*.py`, `*.md`]; nested braces work, `{a}` without a comma stays literal."""
    start = pattern.find("{")
    if start == -1:
        return [pattern]
    depth = 0
    parts: list[str] = []
    last = start + 1
    for i in range(start, len(pattern)):
        c = pattern[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                parts.append(pattern[last:i])
                head, tail = pattern[:start], pattern[i + 1 :]
                if len(parts) < 2:  # no comma: literal braces
                    return [head + "{" + p + "}" + t for p in parts for t in expand_braces(tail)]
                return [e for p in parts for e in expand_braces(head + p + tail)]
        elif c == "," and depth == 1:
            parts.append(pattern[last:i])
            last = i + 1
    return [pattern]  # unbalanced: literal


def _translate(pattern: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                i += 2
                if pattern.startswith("/", i):
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            end = pattern.find("]", i + 2)
            if end == -1:
                out.append(r"\[")
            else:
                body = pattern[i + 1 : end]
                body = "^" + body[1:] if body.startswith("!") else body
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class GlobMatcher:
    """gitignore-style globs: no `/` matches the file name at any depth, with `/` the whole
    path relative to the root (`**` crosses folders)."""

    def __init__(self, pattern: str) -> None:
        self._rules: list[tuple[bool, re.Pattern[str]]] = []
        for item in expand_braces(pattern.strip()):
            item = item.removeprefix("./")
            anchored = item.startswith("/")
            item = item.lstrip("/")
            by_name = "/" not in item and not anchored
            self._rules.append((by_name, re.compile(_translate(item) + r"\Z", re.DOTALL)))

    def match(self, rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return any(rx.match(name if by_name else rel) for by_name, rx in self._rules)


class GitIgnore:
    """Reads the root `.gitignore` only (nested files and global excludes are ignored)."""

    def __init__(self, root: Path) -> None:
        self._rules: list[tuple[bool, bool, GlobMatcher]] = []  # negated, dir_only, matcher
        try:
            lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return
        for raw in lines:
            line = raw.rstrip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            line = line.removeprefix("!")
            dir_only = line.endswith("/")
            self._rules.append((negated, dir_only, GlobMatcher(line.rstrip("/"))))

    def ignored(self, rel: str, *, is_dir: bool) -> bool:
        verdict = False
        for negated, dir_only, matcher in self._rules:
            if (not dir_only or is_dir) and matcher.match(rel):
                verdict = not negated
        return verdict


# ----------------------------------------------------------------------------- python walk


def walk_files(
    root: Path, base: Path, matcher: GlobMatcher | None, *, filtered: bool = True
) -> Iterator[str]:
    """Files under `base` as posix paths relative to `root`, in name order.

    filtered=False (the search starts inside a skipped folder) turns the skip list and
    .gitignore off."""
    ignore = GitIgnore(root) if filtered else None
    protected_files, protected_dirs = credential_files(), credential_dirs()
    if base.is_file():
        rel = _rel(root, base)
        if matcher is None or matcher.match(rel):
            yield rel
        return

    def visit(folder: Path) -> Iterator[str]:
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            rel = _rel(root, Path(entry.path))
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if filtered and (skipped_dir(rel) or (ignore and ignore.ignored(rel, is_dir=True))):
                    continue
                yield from visit(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):  # like rg: links are not followed
                if ignore and ignore.ignored(rel, is_dir=False):
                    continue
                if Path(entry.path) in protected_files or any(
                    Path(entry.path).is_relative_to(d) for d in protected_dirs
                ):
                    continue
                if matcher is None or matcher.match(rel):
                    yield rel

    yield from visit(base)


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def display_arg(root: Path, base: Path) -> str:
    """The path argument handed to rg (cwd=root): '.' for the root, else relative or absolute."""
    if base == root:
        return "."
    return _rel(root, base)


# ---------------------------------------------------------------------------------- ripgrep


def rg_base_args(*, filtered: bool, base: Path | None = None) -> list[str]:
    """Flags shared by every rg call: hidden files in, .git out, skip list, gitignore honoured.

    base: the folder being searched; credential files below it (bypass mode can reach the home
    folder) are left out."""
    args = ["--no-config", "--hidden", "--no-require-git", "--color", "never"]
    if base is not None:
        for secret in credential_files() | credential_dirs():
            if secret.is_relative_to(base):
                args += ["--glob", f"!{secret.name}"]
    if filtered:
        for name in sorted(SKIPPED_DIRS):
            args += ["--glob", f"!{name}"]
        for path in SKIPPED_PATHS:
            args += ["--glob", f"!{path}"]
    else:
        args.append("--no-ignore")
    return args


@asynccontextmanager
async def rg_process(
    rg: str, args: list[str], cwd: Path
) -> AsyncGenerator[tuple[asyncio.subprocess.Process, "asyncio.Task[bytes]"]]:
    """Starts rg; always killed and reaped on exit. Yields (process, stderr task)."""
    proc = await asyncio.create_subprocess_exec(
        rg,
        *args,
        cwd=cwd,
        env=command_environment(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=_RG_LINE_LIMIT,
    )
    assert proc.stderr is not None
    stderr_task = asyncio.create_task(proc.stderr.read())
    try:
        yield proc, stderr_task
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        if not stderr_task.done():
            stderr_task.cancel()


async def _rg_list(rg: str, root: Path, base: Path, glob: str | None) -> list[str]:
    filtered = not inside_skipped(_rel(root, base))
    args = [*rg_base_args(filtered=filtered, base=base), "--files"]
    if glob and glob != "*":
        args += ["--glob", rg_glob(glob)]
    args.append(display_arg(root, base))
    found: list[str] = []
    async with asyncio.timeout(RG_TIMEOUT_SECONDS):
        async with rg_process(rg, args, root) as (proc, _):
            assert proc.stdout is not None
            async for raw in proc.stdout:
                found.append(clean_path(raw.decode("utf-8", errors="replace").rstrip("\r\n")))
    return found


async def rg_allowed(rg: str, root: Path, base: Path) -> set[str] | None:
    """Files rg would search under `base` ignoring any glob; None when nothing is ignored.

    A positive `--glob` whitelists files even if the ignore files exclude them, so callers that
    pass a glob intersect their results with this set."""
    if inside_skipped(_rel(root, base)):
        return None
    return set(await _rg_list(rg, root, base, None))


async def rg_files(rg: str, root: Path, base: Path, glob: str | None) -> list[str]:
    """`rg --files` under `base`, optionally filtered by a glob (ignore files still win)."""
    if not glob or glob == "*":
        return await _rg_list(rg, root, base, None)
    found, allowed = await asyncio.gather(
        _rg_list(rg, root, base, glob), rg_allowed(rg, root, base)
    )
    return found if allowed is None else [path for path in found if path in allowed]


def clean_path(path: str) -> str:
    if sys.platform == "win32":  # on POSIX a backslash is a legal part of a file name
        path = path.replace("\\", "/")
    return path[2:] if path.startswith("./") else path


def rg_glob(pattern: str) -> str:
    """A glob as ripgrep wants it: no leading `./` (it would match nothing)."""
    return pattern.removeprefix("./")


async def list_files(root: Path, base: Path, glob: str | None, rg: str | None) -> list[str]:
    """Files under `base` matching `glob`, newest first (ties by path)."""
    if rg is not None:
        found = await rg_files(rg, root, base, glob)
    else:
        matcher = GlobMatcher(glob) if glob and glob != "*" else None
        filtered = not inside_skipped(_rel(root, base))
        found = await asyncio.to_thread(
            lambda: list(walk_files(root, base, matcher, filtered=filtered))
        )
    return sort_newest_first(root, found)


def sort_newest_first(root: Path, rels: list[str]) -> list[str]:
    def mtime(rel: str) -> float:
        try:
            return (root / rel).stat().st_mtime
        except OSError:
            return 0.0

    keyed = sorted((-mtime(rel), rel) for rel in rels)
    return [rel for _, rel in keyed]
