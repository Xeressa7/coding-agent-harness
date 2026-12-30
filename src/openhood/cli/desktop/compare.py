"""The layer experiment: the same task run twice, with two layer settings, in two throw-away copies.

Nothing here touches the project itself: each arm works in its own copy of the folder (build
folders and dependencies left out), and the copies are deleted when the comparison is closed.
The two arms run with every tool allowed, because nobody can answer two permission prompts at
once. That is the same trade `openhood eval` makes, and the window says so before anything starts.

One run per arm proves nothing about a layer: the numbers show what happened this time. The window
says that too, and keeps the choice of what to conclude with the person.
"""

import asyncio
import errno
import os
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.review import worth_review
from openhood.cli.desktop.tab import Tab
from openhood.cli.layer_menu import build_menu
from openhood.core.checkpoints import CheckpointUnavailable, FileChange
from openhood.environments import links
from openhood.environments.processes import NO_CURRENT_FOLDER
from openhood.tools.base import short

# Folders that are rebuilt or downloaded: not copied, so a node_modules does not decide the size.
SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "release",
        "target",
        ".next",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)
MAX_COPY_BYTES = 100 * 1024 * 1024  # a larger project is refused instead of copied twice
CHECK_SECONDS = 180
ANSWER_CHARS = 700
OUTPUT_CHARS = 600
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CompareRefused(Exception):
    """The comparison cannot start; the text is plain words for the window."""


def project_files(root: Path) -> list[tuple[Path, int]]:
    """Every regular file that would be copied with its size; symlinks and junctions are left
    out."""
    found: list[tuple[Path, int]] = []
    total = 0
    for folder, names, files in links.walk(root):
        names[:] = [n for n in names if n not in SKIP_DIRS]
        for name in files:
            path = folder / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):  # symlinks, FIFOs, sockets: never copy
                continue
            size = info.st_size
            total += size
            if total > MAX_COPY_BYTES:
                raise CompareRefused(copy.DESKTOP_COMPARE_TOO_LARGE)
            found.append((path, size))
    return found


def copy_project(root: Path, target: Path) -> None:
    for path, _ in project_files(root):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        _copy_regular(root, rel, destination)


DIR_FD = (
    os.name == "posix"
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and getattr(os, "supports_dir_fd", None) is not None
    and os.open in os.supports_dir_fd
)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def _open_dirs(root: Path, parts: tuple[str, ...]) -> int:
    """Descriptor of `root/parts...`; a link at any component is refused (ELOOP/ENOTDIR)."""
    descriptor = os.open(root.resolve(), os.O_RDONLY | _DIRECTORY | _CLOEXEC)
    try:
        for part in parts:
            child = os.open(
                part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC, dir_fd=descriptor
            )
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_regular(root: Path, rel: Path) -> int:
    parts = rel.parts
    if not parts:
        raise OSError("empty path")
    parent = _open_dirs(root, parts[:-1])
    try:
        descriptor = os.open(
            parts[-1],
            os.O_RDONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC | _BINARY,
            dir_fd=parent,
        )
    finally:
        os.close(parent)
    try:
        info = os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        raise OSError("refusing non-regular file")
    return descriptor


def _open_regular_fallback(root: Path, rel: Path) -> int | None:
    """Containment + lstat fallback where dir_fd/O_NOFOLLOW are missing (Windows)."""
    source = root.joinpath(*rel.parts)
    try:
        root_real = root.resolve()
        resolved = source.resolve()
    except OSError:
        return None
    if root_real not in resolved.parents:
        return None
    try:
        before = source.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = os.O_RDONLY | _BINARY | _NONBLOCK | _CLOEXEC | _NOFOLLOW
    try:
        descriptor = os.open(source, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
            return None
        raise
    try:
        info = os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    if not stat.S_ISREG(info.st_mode) or (before.st_dev, before.st_ino) != (
        info.st_dev,
        info.st_ino,
    ):
        os.close(descriptor)
        return None
    return descriptor


def _copy_regular(root: Path, rel: Path, destination: Path) -> None:
    """Copies one regular file through a descriptor opened from the root without following links.

    The listing checked the entry earlier; opening it again by path would let a swap turn a
    folder or the file into a link to a file outside the project, or into a FIFO that blocks
    the read. On POSIX every folder component is opened from the root descriptor with
    O_NOFOLLOW|O_DIRECTORY and the file with O_NOFOLLOW|O_NONBLOCK; without dir_fd the entry is
    refused if it is not a regular file before opening and the opened fd must be the same
    regular file."""
    if DIR_FD:
        try:
            descriptor = _open_regular(root, rel)
        except (OSError, ValueError):
            return
    else:
        descriptor = _open_regular_fallback(root, rel)
        if descriptor is None:
            return
    try:
        info = os.fstat(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        return
    try:
        reader = os.fdopen(descriptor, "rb")
    except (OSError, ValueError):
        os.close(descriptor)
        return
    with reader, destination.open("wb") as writer:
        shutil.copyfileobj(reader, writer)


@dataclass
class Arm:
    key: str  # "a" or "b"
    label: str
    layers: frozenset[str]
    root: Path
    session: ChatSession | None = None
    tab: Tab | None = None
    state: str = "waiting"  # waiting | running | done | stopped | error
    seconds: float = 0.0
    changes: list[FileChange] = field(default_factory=lambda: [])
    check_ok: bool | None = None
    check_output: str = ""
    problem: str = ""
    by_user: bool = False  # the person stopped it
    setup: str = ""  # fingerprint of the instructions and tool schemas this arm runs with


class Comparison:
    """One experiment: its arms, their progress and what they produced."""

    def __init__(
        self,
        base: ChatSession,
        make_session: Callable[[Path], ChatSession],
        task: str,
        layers_b: frozenset[str],
        check: str,
        changed: Callable[[], None] = lambda: None,
    ) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.task = task
        self.check = check
        self._make_session = make_session
        self._changed = changed
        self._work = Path(tempfile.mkdtemp(prefix="openhood-compare-"))
        self._source = base.root
        layers_a = build_menu(base.anatomy).on
        self.arms = [
            Arm("a", copy.DESKTOP_COMPARE_ARM_A, layers_a, self._work / "a"),
            Arm("b", copy.DESKTOP_COMPARE_ARM_B, layers_b, self._work / "b"),
        ]
        self._runner: asyncio.Task[None] | None = None
        self.closed = False
        self._cancelled = False

    @property
    def running(self) -> bool:
        return any(a.state in ("waiting", "running") for a in self.arms)

    def start(self) -> None:
        self._runner = asyncio.ensure_future(self._run())

    # ------------------------------------------------------------------ running

    async def _run(self) -> None:
        try:
            await asyncio.to_thread(self._prepare)
            if self._cancelled or self.closed:
                self._abandon_before_start()
            else:
                problem = await self._run_arms()
                if problem is not None:
                    await self._release_arms()
                    self._failed_prepare(problem)
                elif (self._cancelled or self.closed) and not any(
                    arm.session is not None or arm.tab is not None for arm in self.arms
                ):
                    shutil.rmtree(self._work, ignore_errors=True)
        except CompareRefused as exc:
            self._failed_prepare(str(exc))
        except Exception as exc:  # the window must never be left waiting on a failed setup
            await self._release_arms()
            self._failed_prepare(copy.error_text(exc))
        self._changed()

    async def _run_arms(self) -> str | None:
        """Runs both arms; when one fails the other tab stops and every arm task is awaited."""
        tasks = [asyncio.create_task(self._run_arm(arm)) for arm in self.arms]
        failure: str | None = None
        try:
            pending = set(tasks)
            while pending and failure is None:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_EXCEPTION)
                for task in done:
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is None:
                        continue
                    failure = str(exc) if isinstance(exc, CompareRefused) else copy.error_text(exc)
                    break
            if failure is not None:
                for arm in self.arms:
                    if arm.tab is not None and arm.tab.running:
                        arm.tab.stop()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except BaseException:
            for arm in self.arms:
                if arm.tab is not None and arm.tab.running:
                    arm.tab.stop()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return failure

    async def _release_arms(self) -> None:
        """Closes the tabs and drops the sessions of both arms before the copies go away."""
        for arm in self.arms:
            if arm.tab is not None:
                await arm.tab.aclose()
            if arm.session is not None and arm.session.checkpoints is not None:
                arm.session.checkpoints.discard()

    def _failed_prepare(self, problem: str) -> None:
        """Setup failed: clean the copies even when the person had already stopped the run."""
        cancelled = self._cancelled or self.closed
        for arm in self.arms:
            arm.problem = problem
            if cancelled:
                arm.state, arm.by_user = "stopped", True
            else:
                arm.state = "error"
        shutil.rmtree(self._work, ignore_errors=True)

    def _abandon_before_start(self) -> None:
        for arm in self.arms:
            arm.state, arm.by_user = "stopped", True
        shutil.rmtree(self._work, ignore_errors=True)

    def _prepare(self) -> None:
        for arm in self.arms:
            arm.root.mkdir(parents=True)
            copy_project(self._source, arm.root)

    async def _run_arm(self, arm: Arm) -> None:
        if self._cancelled or self.closed:
            arm.state, arm.by_user = "stopped", True
            return
        session = self._make_session(arm.root)
        session.isolate()  # a throw-away session never writes the user's saved choices
        session.apply_layers(arm.layers)
        session.allow(["all"])
        arm.session = session
        arm.setup = session.agent.fingerprint
        arm.tab = Tab(session, finished=self._changed)
        arm.tab.view.changed = self._changed
        arm.state = "running"
        self._changed()
        started = time.monotonic()
        arm.tab.send(self.task)
        while arm.tab.running:
            if arm.tab.state == "waiting":
                arm.tab.send("")  # nobody is there to answer: the model gets the no-answer reply
            await asyncio.sleep(0.1)
        arm.seconds = time.monotonic() - started
        await self._collect(arm)  # the arm counts as finished only once its result is read
        arm.state = "stopped" if arm.by_user else "done"
        self._changed()

    async def _collect(self, arm: Arm) -> None:
        points = arm.session.checkpoints if arm.session is not None else None
        if points is not None and points.broken is None:
            try:
                found = await asyncio.to_thread(points.changes)
                arm.changes = [c for c in found if worth_review(c)]
            except CheckpointUnavailable:
                arm.changes = []
        if self.check and not arm.by_user:
            arm.check_ok, arm.check_output = await asyncio.to_thread(self._check, arm.root)

    def _check(self, root: Path) -> tuple[bool, str]:
        try:
            done = subprocess.run(
                self.check,
                shell=True,
                cwd=root,
                env={**os.environ, **NO_CURRENT_FOLDER},
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=CHECK_SECONDS,
                creationflags=_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return False, copy.DESKTOP_COMPARE_CHECK_TIMEOUT
        except OSError as exc:
            return False, copy.error_text(exc)
        return done.returncode == 0, (done.stdout + done.stderr).strip()[-OUTPUT_CHARS:]

    def stop(self) -> None:
        self._cancelled = True
        for arm in self.arms:
            if arm.tab is not None and arm.tab.running:
                arm.by_user = True
                arm.tab.stop()

    async def close(self) -> None:
        """Stops what runs, releases the sessions and deletes the copies."""
        self.closed = True
        self.stop()
        if self._runner is not None:
            await asyncio.gather(self._runner, return_exceptions=True)
        for arm in self.arms:
            if arm.tab is not None:
                await arm.tab.aclose()
            if arm.session is not None and arm.session.checkpoints is not None:
                arm.session.checkpoints.discard()
        shutil.rmtree(self._work, ignore_errors=True)

    # ------------------------------------------------------------------ what the window reads

    def change_of(self, key: str, path: str) -> FileChange | None:
        arm = next((a for a in self.arms if a.key == key), None)
        return next((c for c in arm.changes if c.path == path), None) if arm else None

    def view(self) -> dict[str, object]:
        a, b = self.arms
        return {
            "id": self.id,
            "task": self.task,
            "check": self.check,
            "running": self.running,
            "sameSetup": self._same_setup(),
            "layerDiff": {
                "onlyA": sorted(a.layers - b.layers),
                "onlyB": sorted(b.layers - a.layers),
            },
            "arms": [self._arm_view(arm) for arm in self.arms],
        }

    def _same_setup(self) -> bool | None:
        """Whether both arms send the model the same instructions and tool schemas (None until
        both arms are built)."""
        a, b = self.arms
        return a.setup == b.setup if a.setup and b.setup else None

    @staticmethod
    def _arm_view(arm: Arm) -> dict[str, object]:
        summary = arm.tab.view.summary if arm.tab is not None else None
        answer = ""
        if arm.tab is not None:
            answer = next(
                (m.text for m in reversed(arm.tab.view.messages) if m.kind == "agent"), ""
            )
        return {
            "key": arm.key,
            "label": arm.label,
            "state": arm.state,
            "problem": arm.problem,
            "steps": summary.model_calls if summary else 0,
            "toolCalls": summary.tool_calls if summary else 0,
            "toolErrors": summary.tool_errors if summary else 0,
            "tokens": (summary.input_tokens + summary.output_tokens)
            if summary and summary.usage_seen
            else None,
            "cost": summary.cost if summary else None,
            "seconds": round(arm.seconds, 1),
            "answer": short(answer, ANSWER_CHARS),
            "files": [
                {
                    "path": c.path,
                    "code": c.status,
                    "status": copy.label_of(copy.DESKTOP_CHANGE_STATUS, c.status),
                }
                for c in arm.changes
            ],
            "check": None
            if arm.check_ok is None
            else {"ok": arm.check_ok, "output": arm.check_output},
        }
