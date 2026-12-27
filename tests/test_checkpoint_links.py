"""Undo and folder links: nothing outside the project changes, nothing is lost silently."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core import checkpoints as module
from openhood.core.anatomy import get_preset
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable, Restored
from openhood.environments import links
from openhood.llm.base import ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM

pytestmark = pytest.mark.anyio
Link = Callable[[Path, Path], None]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="junctions exist on Windows")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def reasons(restored: Restored | None) -> dict[str, str]:
    assert restored is not None
    return {s.path: s.reason for s in restored.skipped}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write(tmp_path / "project" / "a.txt", "a")
    return tmp_path / "project"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    write(tmp_path / "outside" / "keep.txt", "keep")
    return tmp_path / "outside"


@pytest.fixture
def points(root: Path, tmp_path: Path) -> Checkpoints:
    return Checkpoints(root, home=tmp_path / "shadow", session="s")


def test_a_folder_replaced_by_a_link_comes_back(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / "data" / "keep.txt", "project")
    write(root / "data" / "sub" / "b.txt", "b")
    points.save("task")
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")

    restored = points.undo()

    assert restored is not None and not restored.skipped
    assert not links.is_link(root / "data")
    assert read(root / "data" / "keep.txt") == "project"
    assert read(root / "data" / "sub" / "b.txt") == "b"
    assert read(outside / "keep.txt") == "keep" and not (outside / "sub").exists()
    assert len(points) == 0


def test_a_file_replaced_by_a_link_comes_back(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("task")
    (root / "a.txt").unlink()
    dir_link(outside, root / "a.txt")
    restored = points.undo()
    assert restored is not None and not restored.skipped
    assert read(root / "a.txt") == "a" and read(outside / "keep.txt") == "keep"


def test_a_new_link_is_removed_and_its_target_stays(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("task")
    dir_link(outside, root / "new")
    restored = points.undo()
    assert restored is not None and restored.removed == ("new",)
    assert links.kind(root / "new") == "missing" and read(outside / "keep.txt") == "keep"


def test_a_removed_link_is_recreated(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    (root / "sub").mkdir()
    dir_link(outside, root / "sub" / "ln")
    points.save("task")
    links.remove_link(root / "sub" / "ln")
    (root / "sub").rmdir()
    restored = points.undo()
    assert restored is not None and restored.rewritten == ("sub/ln",) and not restored.skipped
    assert links.is_link(root / "sub" / "ln") and read(root / "sub" / "ln" / "keep.txt") == "keep"


def test_a_link_pointed_elsewhere_points_back(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    write(tmp_path / "other" / "o.txt", "o")
    dir_link(outside, root / "ln")
    points.save("task")
    links.remove_link(root / "ln")
    dir_link(tmp_path / "other", root / "ln")
    restored = points.undo()
    assert restored is not None and not restored.skipped
    assert read(root / "ln" / "keep.txt") == "keep" and read(tmp_path / "other" / "o.txt") == "o"


@windows_only  # on Linux git tracks the symlink itself, see test_checkpoint_retry.py
def test_a_folder_that_replaced_a_link_is_never_deleted(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "data")
    points.save("task")
    links.remove_link(root / "data")
    write(root / "data" / "only-copy.txt", "precious")
    write(root / "a.txt", "changed")

    restored = points.undo()

    assert reasons(restored) == {"data": "occupied"}
    assert read(root / "data" / "only-copy.txt") == "precious"
    assert read(root / "a.txt") == "a"  # the rest is still put back
    assert len(points) == 1  # nothing is forgotten while something is missing

    (root / "data").rename(root.parent / "data-moved")
    again = points.undo()
    assert again is not None and not again.skipped and len(points) == 0
    assert links.is_link(root / "data")


@windows_only
def test_a_link_whose_target_is_gone_is_reported(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "data")
    points.save("task")
    links.remove_link(root / "data")
    outside.rename(outside.with_name("moved"))
    assert reasons(points.undo()) == {"data": "target_missing"}
    assert len(points) == 1
    outside.with_name("moved").rename(outside)
    assert points.undo() is not None and read(root / "data" / "keep.txt") == "keep"


@windows_only
def test_a_retargeted_link_stays_when_its_old_target_is_gone(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    write(tmp_path / "other" / "o.txt", "o")
    dir_link(outside, root / "ln")
    points.save("task")
    links.remove_link(root / "ln")
    dir_link(tmp_path / "other", root / "ln")
    shutil.rmtree(outside)
    assert reasons(points.undo()) == {"ln": "target_missing"}
    assert read(root / "ln" / "o.txt") == "o"


@windows_only
def test_a_file_in_use_is_reported_and_the_point_is_kept(points: Checkpoints, root: Path) -> None:
    points.save("task")
    write(root / "log.txt", "x")
    with (root / "log.txt").open(encoding="utf-8"):
        assert reasons(points.undo()) == {"log.txt": "blocked"}
        assert len(points) == 1
    restored = points.undo()
    assert restored is not None and restored.removed == ("log.txt",) and not restored.skipped


def test_a_folder_with_ignored_content_is_not_wiped_to_bring_a_file_back(
    points: Checkpoints, root: Path
) -> None:
    write(root / ".gitignore", "*.db\n")
    points.save("task")
    (root / "a.txt").unlink()
    write(root / "a.txt" / "local.db", "ignored but real")
    assert reasons(points.undo()) == {"a.txt": "occupied"}
    assert read(root / "a.txt" / "local.db") == "ignored but real"


@windows_only
def test_restore_to_keeps_its_step_while_something_is_missing(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "data")
    points.save("one")
    links.remove_link(root / "data")
    write(root / "data" / "only-copy.txt", "precious")
    points.save("two")
    write(root / "a.txt", "changed")
    assert reasons(points.restore_to(0)) == {"data": "occupied"}
    assert len(points) == 1 and read(root / "a.txt") == "a"
    assert read(root / "data" / "only-copy.txt") == "precious"


def test_restore_to_brings_back_a_folder_replaced_by_a_link(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / "data" / "old.txt", "old")
    points.save("one")
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")
    points.save("two")
    assert points.timeline()  # another snapshot between the swap and the restore
    restored = points.restore_to(0)
    assert restored is not None and not restored.skipped and len(points) == 0
    assert read(root / "data" / "old.txt") == "old" and not (outside / "old.txt").exists()


@windows_only
def test_a_link_that_replaced_a_nested_repository_stays(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    nested = root / "vendor" / "lib"
    write(nested / "x.c", "x")
    git = ["git", "-C", str(nested), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    points.save("task")
    nested.rename(outside / "lib")  # the snapshot does not hold what a nested repository has
    dir_link(outside / "lib", nested)
    write(root / "a.txt", "changed")
    assert reasons(points.undo()) == {"vendor/lib": "occupied"}
    assert read(nested / "x.c") == "x" and read(root / "a.txt") == "a"
    assert len(points) == 1


def test_a_single_file_is_not_reverted_through_a_link(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / "data" / "keep.txt", "project")
    points.save("task")
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")
    with pytest.raises((ValueError, CheckpointUnavailable)):
        points.revert("data/keep.txt")
    assert read(outside / "keep.txt") == "keep"


# ------------------------------------------------------------------ stored points


def test_the_links_survive_a_resume(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "ln")
    points.save("task")
    links.remove_link(root / "ln")
    resumed = Checkpoints(root, home=tmp_path / "shadow", session="s")
    resumed.load(expected=True)
    restored = resumed.undo()
    assert restored is not None and restored.rewritten == ("ln",)
    assert read(root / "ln" / "keep.txt") == "keep"


@windows_only
def test_a_point_without_a_link_list_refuses_instead_of_guessing(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    write(root / "data" / "keep.txt", "project")
    points.save("task")
    stored = points.points_file()
    assert stored is not None
    data = json.loads(read(stored))
    for item in data["points"]:
        del item["links"]
    write(stored, json.dumps(data))
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")
    resumed = Checkpoints(root, home=tmp_path / "shadow", session="s")
    resumed.load(expected=True)
    assert reasons(resumed.undo()) == {"data": "blocked"}
    assert len(resumed) == 1 and links.is_link(root / "data")
    assert read(outside / "keep.txt") == "keep"


@windows_only
def test_a_stored_link_outside_the_project_is_not_used(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path
) -> None:
    points.save("task")
    stored = points.points_file()
    assert stored is not None
    data = json.loads(read(stored))
    data["links"] = [[["../escaped", str(outside)]]]
    data["points"][0]["links"] = 0
    write(stored, json.dumps(data))
    resumed = Checkpoints(root, home=tmp_path / "shadow", session="s")
    resumed.load(expected=True)
    resumed.undo()
    assert not (tmp_path / "escaped").exists()


# ------------------------------------------------------------------ what a snapshot walks


def deep_folder(base: Path) -> Path:
    """A folder whose path is past 260 characters."""
    folder = base / "deep"
    while len(str(folder)) < 300:
        folder = folder / ("d" * 40)
    return folder


def deep_write(path: Path, text: str) -> None:
    os.makedirs(links.long_path(path.parent), exist_ok=True)
    with open(links.long_path(path), "w", encoding="utf-8") as stream:
        stream.write(text)


def test_a_link_past_260_characters_is_seen(points: Checkpoints, root: Path, outside: Path) -> None:
    folder = deep_folder(root)
    deep_write(folder / "data" / "keep.txt", "project")
    points.save("task")
    shutil.rmtree(links.long_path(folder / "data"))
    if sys.platform == "win32":
        links.make_junction(str(outside), folder / "data")
    else:
        (folder / "data").symlink_to(outside, target_is_directory=True)

    restored = points.undo()

    assert read(outside / "keep.txt") == "keep"
    assert restored is not None and not restored.skipped
    with open(links.long_path(folder / "data" / "keep.txt"), encoding="utf-8") as stream:
        assert stream.read() == "project"


def test_an_entry_that_cannot_be_read_counts_as_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: object, **kwargs: object) -> os.stat_result:
        raise PermissionError(13, "denied")

    assert links.kind(tmp_path / "none") == "missing" and not links.is_link(tmp_path)
    monkeypatch.setattr(links.os, "lstat", refuse)
    assert links.kind(tmp_path) == "unknown" and links.is_link(tmp_path)


@windows_only
def test_a_folder_that_could_not_be_read_is_left_alone_later(
    points: Checkpoints, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "locked" / "mine.txt", "mine")
    real = os.scandir

    def refuse(path: str) -> object:
        if str(path).endswith("locked"):
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", refuse)
    points.save("task")
    monkeypatch.setattr(os, "scandir", real)
    assert reasons(points.undo()) == {"locked": "blocked"}
    assert read(root / "locked" / "mine.txt") == "mine"


def test_a_gitignore_cannot_bring_a_linked_folder_back_in(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / ".gitignore", "!*/\n!*\n")
    dir_link(outside, root / "ln")
    dir_link(root, root / "loop1")  # two links to the root: a walk into them never ends
    dir_link(root, root / "loop2")
    points.save("task")
    write(outside / "keep.txt", "changed outside")
    write(root / "a.txt", "changed")
    restored = points.undo()
    assert restored is not None and restored.rewritten == ("a.txt",)
    assert read(outside / "keep.txt") == "changed outside"


def test_ignoring_a_replaced_folder_opens_no_way_out(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / "data" / "keep.txt", "project")
    points.save("task")
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")
    write(root / ".gitignore", "data\ndata/\n")
    assert "a.txt" not in {c.path for c in points.changes()}

    restored = points.undo()

    assert restored is not None and not restored.skipped
    assert read(outside / "keep.txt") == "keep"
    assert read(root / "data" / "keep.txt") == "project"
    assert not (root / ".gitignore").exists()


def test_what_was_ignored_before_the_task_is_not_deleted(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / ".gitignore", "secret.env\nmodules/\nln\n")
    write(root / "secret.env", "KEY")
    write(root / "modules" / ".gitignore", "x\n")
    write(root / "modules" / "m.js", "m")
    dir_link(outside, root / "ln")
    points.save("task")
    write(root / ".gitignore", "")  # the task stops ignoring them
    write(root / "new.txt", "new")

    restored = points.undo()

    assert restored is not None and not restored.skipped
    assert restored.removed == ("new.txt",) and restored.rewritten == (".gitignore",)
    assert read(root / "secret.env") == "KEY" and read(root / "modules" / "m.js") == "m"
    assert (root / "modules" / ".gitignore").exists()
    assert links.is_link(root / "ln")
    assert points.undo() is None


@windows_only
def test_ignored_folders_are_not_walked(
    points: Checkpoints,
    root: Path,
    outside: Path,
    dir_link: Link,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(root / ".gitignore", "node_modules/\n")
    write(root / "node_modules" / "pkg" / "index.js", "x")
    dir_link(outside, root / "node_modules" / "linked")
    seen: list[str] = []
    real = os.scandir

    def record(path: str) -> object:
        seen.append(str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", record)
    points.save("task")
    assert seen and not [p for p in seen if "node_modules" in p]
    write(root / "a.txt", "changed")
    assert points.undo() is not None
    assert links.is_link(root / "node_modules" / "linked")


@windows_only
def test_the_walk_has_a_time_limit(points: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "SCAN_SECONDS", -1)
    with pytest.raises(CheckpointUnavailable):
        points.save("task")
    assert points.broken is not None


@windows_only
def test_a_link_name_with_broken_unicode_does_not_fail_the_task(
    points: Checkpoints, root: Path, outside: Path
) -> None:
    name = "bad\ud800name"
    links.make_junction(str(outside), root / name)
    points.save("task")
    write(root / "a.txt", "changed")
    links.remove_link(root / name)
    restored = points.undo()
    assert restored is not None and not restored.skipped
    assert "\n".join([*restored.rewritten, *restored.uncovered]).encode("utf-8")
    assert links.is_link(root / name) and read(outside / "keep.txt") == "keep"
    stored = points.points_file()
    assert stored is not None and stored.exists()


def test_a_git_stopped_by_the_time_limit_leaves_no_lock(
    points: Checkpoints, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    points.save("one")
    real = subprocess.run
    lock = next((root.parent / "shadow").iterdir()) / "index.lock"

    def slow(command: list[str], **kwargs: object) -> object:
        if "add" in command:
            lock.touch()  # what a killed git leaves behind
            raise subprocess.TimeoutExpired(command, 1)
        return real(command, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(CheckpointUnavailable):
        points.save("two")
    monkeypatch.setattr(subprocess, "run", real)
    points.save("three")


# ------------------------------------------------------------------ what the user is told


def chat(root: Path, tmp_path: Path, points: Checkpoints) -> ChatSession:
    async def no_models(provider: Provider) -> list[ModelInfo]:
        return []

    session = ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([]),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "kayitlar",
        checkpoints=True,
    )
    session.checkpoints = points
    return session


async def test_undo_says_what_stayed_and_what_it_does_not_cover(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    write(root / ".gitignore", "*.db\n")
    dir_link(outside, root / "data")
    dir_link(outside, root / "shared")
    points.save("task")
    links.remove_link(root / "data")
    write(root / "data" / "only-copy.db", "precious")
    session = chat(root, tmp_path, points)

    reply = (await session.run("/undo")).text

    assert copy.undo_skipped([("data", "occupied")]) in reply
    assert copy.undo_uncovered(["shared"]) in reply
    again = (await session.run("/undo")).text
    assert copy.undo_dropped([("data", "occupied")]) in again
    assert not session.agent.notes  # nothing went back, so the model hears of no undo
    assert (await session.run("/undo")).text.startswith(copy.UNDO_NONE)


async def test_undo_with_nothing_to_undo_still_names_the_linked_folders(
    points: Checkpoints, root: Path, outside: Path, tmp_path: Path, dir_link: Link
) -> None:
    session = chat(root, tmp_path, points)
    assert (await session.run("/undo")).text == copy.UNDO_NONE  # no links, no extra line
    dir_link(outside, root / "shared")
    dir_link(root, root / "inside")  # its files are covered under their real path
    points.save("task")
    write(outside / "keep.txt", "changed by the task")
    reply = (await session.run("/undo")).text
    assert reply == f"{copy.UNDO_NONE}\n\n{copy.undo_uncovered(['shared'])}"
