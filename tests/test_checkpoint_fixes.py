"""Checkpoint fixes: unwritable store, long timelines, failed restores, owner-only files."""

import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.checkpoints import MAX_STORED_POINTS, Checkpoints, CheckpointUnavailable
from openhood.core.events import HarnessIntervened, TaskFinished
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage
from openhood.tools.base import ToolRegistry

pytestmark = pytest.mark.anyio


def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    return root


def read_only(folder: Path) -> Path:
    folder.mkdir()
    folder.chmod(stat.S_IRUSR | stat.S_IXUSR)
    return folder


skip_root = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a user who cannot write to a read-only folder",
)


@skip_root
def test_an_unwritable_store_makes_checkpoints_unavailable_not_a_crash(tmp_path: Path) -> None:
    points = Checkpoints(project(tmp_path), home=read_only(tmp_path / "ro"), session="s")
    with pytest.raises(CheckpointUnavailable):
        points.save("task")
    assert points.broken is not None


def test_a_git_that_cannot_be_started_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "run", refuse)
    points = Checkpoints(project(tmp_path), home=tmp_path / "home")
    with pytest.raises(CheckpointUnavailable):
        points.save("task")
    assert points.broken is not None


@skip_root
async def test_a_turn_with_an_unwritable_store_finishes_and_stops_trying(tmp_path: Path) -> None:
    root = project(tmp_path)
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="ok")] * 3),
        tools,
        "sys",
        permissions=PermissionManager(root, tools),
        root=root,
        checkpoints=Checkpoints(root, home=read_only(tmp_path / "ro")),
    )
    first = [e async for e in agent.run("hi")]
    second = [e async for e in agent.run("hi")]
    for events in (first, second):
        assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    skipped = [e for e in first if isinstance(e, HarnessIntervened) and e.layer == "checkpoint"]
    assert [e.action for e in skipped] == ["skip"]
    assert not any(isinstance(e, HarnessIntervened) and e.layer == "checkpoint" for e in second)


def test_a_timeline_longer_than_the_limit_keeps_its_newest_points(tmp_path: Path) -> None:
    root, home = project(tmp_path), tmp_path / "home"
    points = Checkpoints(root, home=home, session="s1")
    for n in range(MAX_STORED_POINTS + 1):
        (root / "a.txt").write_text(str(n), encoding="utf-8")
        points.save(f"task {n}")
    resumed = Checkpoints(root, home=home, session="s1")
    resumed.load(expected=True)
    assert len(resumed) == MAX_STORED_POINTS
    assert resumed.timeline()[-1].label == f"task {MAX_STORED_POINTS}"


def test_a_failed_undo_keeps_the_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = project(tmp_path)
    points = Checkpoints(root, home=tmp_path / "home")
    points.save("task")
    (root / "a.txt").write_text("changed", encoding="utf-8")

    def fail(*args: object, **kwargs: object) -> None:
        raise CheckpointUnavailable("git checkout: boom")

    monkeypatch.setattr(points, "_put_back", fail)
    with pytest.raises(CheckpointUnavailable):
        points.undo()
    assert len(points) == 1
    monkeypatch.undo()
    restored = points.undo()
    assert restored is not None and (root / "a.txt").read_text(encoding="utf-8") == "x"


def test_a_failed_restore_to_keeps_the_later_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = project(tmp_path)
    points = Checkpoints(root, home=tmp_path / "home")
    points.save("one")
    (root / "a.txt").write_text("y", encoding="utf-8")
    points.save("two")
    (root / "a.txt").write_text("z", encoding="utf-8")

    def fail(*args: object, **kwargs: object) -> None:
        raise CheckpointUnavailable("git checkout: boom")

    monkeypatch.setattr(points, "_put_back", fail)
    with pytest.raises(CheckpointUnavailable):
        points.restore_to(0)
    assert len(points) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_checkpoint_store_and_points_are_owner_only(tmp_path: Path) -> None:
    root, home = project(tmp_path), tmp_path / "home"
    old = os.umask(0o002)
    try:
        Checkpoints(root, home=home, session="s1").save("task")
    finally:
        os.umask(old)
    folders = [home, *[p for p in home.iterdir() if p.is_dir()]]
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o700 for p in folders)
    saved = next((home).rglob("s1.json"))
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_undo_never_reaches_through_a_folder_link(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "project"
    (root / "data").mkdir(parents=True)
    (root / "data" / "old.txt").write_text("old", encoding="utf-8")
    dir_link(outside, root / "before [1]")
    points = Checkpoints(root, home=tmp_path / "shadow")
    points.save("task")
    dir_link(outside, root / "later")
    shutil.rmtree(root / "data")  # tracked folder replaced by a link
    dir_link(outside, root / "data")
    (outside / "new.txt").write_text("new", encoding="utf-8")
    (outside / "keep.txt").write_text("changed", encoding="utf-8")

    # git tracks a symlink itself; a junction is left out of the change list
    added = [] if sys.platform == "win32" else ["data", "later"]
    assert [c.path for c in points.changes() if c.status != "D"] == added
    points.undo()

    assert (root / "data" / "old.txt").read_text(encoding="utf-8") == "old"
    assert sorted(p.name for p in root.iterdir()) == ["before [1]", "data"]
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "changed"
    assert (outside / "new.txt").exists() and not (outside / "old.txt").exists()
