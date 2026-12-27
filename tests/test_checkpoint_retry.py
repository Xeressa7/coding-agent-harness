"""Undo that could not finish: retries, earlier steps, and files that are never deleted."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.desktop.review import Review
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable, Restored
from openhood.environments import links

Link = Callable[[Path, Path], None]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions and locks")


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
    write(tmp_path / "project" / "a.txt", "a0")
    return tmp_path / "project"


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    write(tmp_path / "outside" / "keep.txt", "keep")
    return tmp_path / "outside"


@pytest.fixture
def points(root: Path, tmp_path: Path) -> Checkpoints:
    return Checkpoints(root, home=tmp_path / "shadow", session="s")


def resumed(points: Checkpoints) -> Checkpoints:
    """The same chat after a restart: what matters has to survive in the points file."""
    again = Checkpoints(points.root, home=points._git_dir.parent, session="s")  # pyright: ignore[reportPrivateUsage]
    again.load(expected=True)
    return again


def two_tasks_with_an_obstacle(points: Checkpoints, root: Path) -> None:
    """Task one edits a.txt; task two edits it again and puts a folder with ignored content where
    b.txt was, which undo must not clear."""
    write(root / ".gitignore", "*.db\n")
    write(root / "b.txt", "b")
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / "a.txt", "a2")
    (root / "b.txt").unlink()
    write(root / "b.txt" / "x.db", "data")


# ------------------------------------------------------------------ 1. retry


@pytest.mark.parametrize("restart", [False, True])
def test_a_retry_leaves_later_edits_alone_and_frees_the_earlier_step(
    points: Checkpoints, root: Path, restart: bool
) -> None:
    two_tasks_with_an_obstacle(points, root)
    assert reasons(points.undo()) == {"b.txt": "occupied"}
    assert read(root / "a.txt") == "a1" and len(points) == 2
    write(root / "a.txt", "edited by the user")
    write(root / "mine.txt", "mine")
    if restart:
        points = resumed(points)

    again = points.undo()

    assert again is not None and again.dropped and reasons(again) == {"b.txt": "occupied"}
    assert not again.rewritten and not again.removed
    assert read(root / "a.txt") == "edited by the user" and read(root / "mine.txt") == "mine"
    assert len(points) == 1

    earlier = points.undo()
    assert earlier is not None and earlier.label == "one" and "a.txt" in earlier.rewritten
    assert read(root / "a.txt") == "a0" and read(root / "b.txt" / "x.db") == "data"


def test_a_retry_after_the_obstacle_is_gone_finishes_only_the_rest(
    points: Checkpoints, root: Path
) -> None:
    two_tasks_with_an_obstacle(points, root)
    points.undo()
    write(root / "a.txt", "edited by the user")
    shutil.rmtree(root / "b.txt")
    again = points.undo()
    assert again is not None and again.rewritten == ("b.txt",) and not again.dropped
    assert read(root / "b.txt") == "b" and read(root / "a.txt") == "edited by the user"
    assert len(points) == 1


def test_a_retry_with_nothing_left_does_not_undo_an_earlier_task(
    points: Checkpoints, root: Path
) -> None:
    two_tasks_with_an_obstacle(points, root)
    points.undo()
    shutil.rmtree(root / "b.txt")
    write(root / "b.txt", "b")  # the user put it back by hand
    again = points.undo()
    assert again is not None and again.dropped and not again.skipped
    assert read(root / "a.txt") == "a1" and len(points) == 1


def test_a_partial_restore_to_is_retried_for_the_rest_only(points: Checkpoints, root: Path) -> None:
    write(root / ".gitignore", "*.db\n")
    write(root / "b.txt", "b")
    points.save("zero")
    write(root / "z.txt", "z")
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    (root / "b.txt").unlink()
    write(root / "b.txt" / "x.db", "data")
    assert reasons(points.restore_to(1)) == {"b.txt": "occupied"}
    assert read(root / "a.txt") == "a0" and len(points) == 2  # "two" is undone, not redoable
    write(root / "a.txt", "edited by the user")
    again = points.restore_to(1)
    assert again is not None and again.dropped and len(points) == 1
    assert read(root / "a.txt") == "edited by the user"
    earlier = points.undo()
    assert earlier is not None and earlier.label == "zero" and not (root / "z.txt").exists()


def test_a_step_with_later_tasks_goes_back_as_a_whole(points: Checkpoints, root: Path) -> None:
    two_tasks_with_an_obstacle(points, root)
    points.undo()
    write(root / "new.txt", "n")
    points.save("three")
    write(root / "c.txt", "c")
    shutil.rmtree(root / "b.txt")
    restored = points.restore_to(1)
    assert restored is not None and not restored.skipped
    assert not (root / "c.txt").exists() and read(root / "b.txt") == "b"


@windows_only
def test_old_points_in_a_project_with_a_junction_do_not_block_for_ever(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / "ln" / "keep.txt", "keep")  # the old version stored what is behind a junction
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / "a.txt", "a2")
    shutil.rmtree(root / "ln")
    dir_link(outside, root / "ln")
    stored = points.points_file()
    assert stored is not None
    data = json.loads(read(stored))
    old = [{k: p[k] for k in ("tree", "label", "at")} for p in data["points"]]
    write(stored, json.dumps({"version": 1, "points": old}))
    points = resumed(points)

    assert reasons(points.undo()) == {"ln": "blocked"} and read(root / "a.txt") == "a1"
    again = points.undo()
    assert again is not None and again.dropped
    earlier = points.undo()
    assert earlier is not None and earlier.label == "one" and not earlier.skipped
    assert read(root / "a.txt") == "a0" and len(points) == 0
    assert links.is_link(root / "ln") and read(outside / "keep.txt") == "keep"


@pytest.mark.skipif(sys.platform == "win32", reason="git tracks symlinks itself")
def test_a_symlink_replaced_by_a_folder_comes_back(
    points: Checkpoints, root: Path, outside: Path
) -> None:
    (root / "data").symlink_to(outside, target_is_directory=True)
    points.save("task")
    (root / "data").unlink()
    write(root / "data" / "new.txt", "made by the task")
    restored = points.undo()
    assert restored is not None and not restored.skipped and len(points) == 0
    assert (root / "data").is_symlink() and read(outside / "keep.txt") == "keep"


@contextmanager
def in_use(path: Path) -> Iterator[None]:
    """While this runs nobody can replace or delete `path`."""
    if sys.platform == "win32":
        with path.open(encoding="utf-8"):  # like an office program: no sharing for delete
            yield
        return
    if os.geteuid() == 0:
        pytest.skip("root can write to a read-only folder")
    path.parent.chmod(0o555)
    try:
        yield
    finally:
        path.parent.chmod(0o755)


@pytest.mark.parametrize("timeline", [False, True])
@pytest.mark.parametrize("status", ["changed", "new"])
def test_a_file_in_use_comes_back_once_the_program_is_closed(
    points: Checkpoints, root: Path, timeline: bool, status: str
) -> None:
    report = root / "docs" / "report.txt"
    write(root / "docs" / "other.txt", "o")
    if status == "changed":
        write(report, "original")
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / "a.txt", "a2")
    write(report, "damaged")

    def back() -> Restored | None:
        return points.restore_to(1) if timeline else points.undo()

    with in_use(report):
        assert reasons(back()) == {"docs/report.txt": "in_use"}
        assert read(root / "a.txt") == "a1"
        write(root / "a.txt", "edited by the user")
        for _ in range(2):
            again = back()
            assert reasons(again) == {"docs/report.txt": "in_use"}
            assert again is not None and not again.dropped and len(points) == 2
        points = resumed(points)
    assert read(report) == "damaged"

    last = back()

    assert last is not None and not last.skipped and len(points) == 1
    assert (read(report) if status == "changed" else report.exists()) == (
        "original" if status == "changed" else False
    )
    assert read(root / "a.txt") == "edited by the user"


@windows_only
def test_a_junction_in_use_does_not_cost_the_files_it_replaced(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root / "data" / "old.txt", "old")
    points.save("task")
    shutil.rmtree(root / "data")
    dir_link(outside, root / "data")

    def refuse(path: object) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(links, "remove_link", refuse)
    for _ in range(3):
        assert "in_use" in reasons(points.undo()).values() and len(points) == 1
    monkeypatch.undo()
    restored = points.undo()
    assert restored is not None and not restored.skipped
    assert read(root / "data" / "old.txt") == "old"


def test_a_given_up_file_is_put_back_by_the_earlier_step(points: Checkpoints, root: Path) -> None:
    """Only new files are protected from earlier points, not what a retry could not restore."""
    two_tasks_with_an_obstacle(points, root)
    points.undo()
    points.undo()  # given up: b.txt is still a folder with ignored content
    assert len(points) == 1
    shutil.rmtree(root / "b.txt")
    write(root / "b.txt", "something else")
    restored = points.undo()
    assert restored is not None and not restored.skipped and read(root / "b.txt") == "b"


def test_a_new_ignored_file_in_the_place_of_a_deleted_one_is_not_overwritten(
    points: Checkpoints, root: Path
) -> None:
    write(root / "s.txt", "old")
    points.save("task")
    (root / "s.txt").unlink()
    write(root / ".gitignore", "s.txt\n")
    points.changes()  # the deletion is seen, then the user writes a file of the same name
    write(root / "s.txt", "written by the user")
    assert reasons(points.undo()) == {"s.txt": "occupied"}
    assert read(root / "s.txt") == "written by the user"


# ------------------------------------------------------------------ 2. files that became visible


@pytest.mark.parametrize("restart", [False, True])
def test_a_file_shown_by_the_first_undo_survives_the_second(
    points: Checkpoints, root: Path, restart: bool
) -> None:
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    assert points.undo() is not None and not (root / ".gitignore").exists()
    if restart:
        points = resumed(points)
    restored = points.undo()
    assert restored is not None and restored.rewritten == ("a.txt",) and not restored.removed
    assert read(root / ".env") == "KEY"


@pytest.mark.parametrize("new_task", [False, True])
def test_a_file_shown_by_a_partial_undo_survives_a_restore_to_the_start(
    points: Checkpoints, root: Path, new_task: bool
) -> None:
    write(root / "b.txt", "b")
    points.save("zero")
    write(root / "a.txt", "a1")
    points.save("one")
    write(root / ".gitignore", ".env\n*.db\n")
    write(root / ".env", "KEY")
    (root / "b.txt").unlink()
    write(root / "b.txt" / "x.txt", "x")
    write(root / "b.txt" / ".gitignore", "*.txt\n.gitignore\n")  # keeps the folder in place
    assert "b.txt" in reasons(points.undo()) and not (root / ".gitignore").exists()
    if new_task:
        points.save("new")
        write(root / "n.txt", "n")
    points = resumed(points)
    points.restore_to(0)
    assert read(root / ".env") == "KEY" and read(root / "a.txt") == "a0"


def test_an_ignored_file_in_a_renamed_folder_survives_every_undo(
    points: Checkpoints, root: Path
) -> None:
    write(root / "sub" / ".gitignore", "*.key\n")
    write(root / "sub" / "k.key", "KEY")
    write(root / "sub" / "f.txt", "f")
    for label in ("one", "two", "three"):
        points.save(label)
        write(root / f"{label}.txt", label)
    (root / "sub").rename(root / "moved")
    while points.undo() is not None:
        pass
    assert read(root / "moved" / "k.key") == "KEY"
    assert sorted(p.name for p in root.iterdir()) == ["a.txt", "moved", "sub"]


def test_files_that_were_ignored_all_along_are_no_change(points: Checkpoints, root: Path) -> None:
    write(root / "a.txt", "a1")
    points.save("one")
    write(root / "log.txt", "log")
    points.changes()  # another snapshot takes the file in, then a global rule hides it
    points._git("config", "core.excludesFile", str(root.parent / "rules"))  # pyright: ignore[reportPrivateUsage]
    write(root.parent / "rules", "log.txt\n")
    assert points.undo() is None and len(points) == 0
    assert read(root / "log.txt") == "log"


def test_a_kept_file_does_not_protect_the_same_name_in_a_later_task(
    points: Checkpoints, root: Path
) -> None:
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    points.undo()
    (root / ".env").unlink()
    points.save("three")
    write(root / ".env", "made by task three")
    restored = points.undo()
    assert restored is not None and restored.removed == (".env",)


# ------------------------------------------------------------------ 3. moved in from a link


def test_files_moved_in_from_a_linked_folder_are_not_deleted(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("one")
    write(root / "a.txt", "a1")
    dir_link(outside, root / "x")
    points.save("two")
    write(root / "a.txt", "a2")
    links.remove_link(root / "x")
    shutil.move(outside, root / "data")

    found = reasons(points.undo())
    assert found["data/keep.txt"] == "link_lost" and read(root / "a.txt") == "a1"
    points = resumed(points)
    again = points.undo()
    while again is not None:
        again = points.undo()
    assert read(root / "data" / "keep.txt") == "keep" and read(root / "a.txt") == "a0"


def test_a_step_before_the_link_existed_keeps_what_took_its_place(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("one")
    dir_link(outside, root / "x")
    points.save("two")
    links.remove_link(root / "x")
    shutil.move(outside, root / "x")
    assert reasons(points.restore_to(0))
    points = resumed(points)
    while points.undo() is not None:
        pass
    assert read(root / "x" / "keep.txt") == "keep"


@windows_only
def test_a_retry_remembers_the_links_of_the_steps_it_ended(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("zero")
    write(root / "z.txt", "z")
    points.save("one")
    dir_link(outside, root / "x")
    points.save("two")
    links.remove_link(root / "x")
    write(root / "x" / "only-copy.txt", "precious")
    assert reasons(points.restore_to(1)) == {"x": "occupied"}
    points = resumed(points)
    again = points.undo()
    assert again is not None and again.dropped and reasons(again) == {"x": "occupied"}
    while points.undo() is not None:
        pass
    assert read(root / "x" / "only-copy.txt") == "precious" and not (root / "z.txt").exists()


def test_a_link_left_pointing_nowhere_is_noticed(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    points.save("one")
    dir_link(outside, root / "x")
    points.save("two")
    shutil.move(outside, root / "data")  # the link stays and leads nowhere
    assert reasons(points.restore_to(0)) == {"data/keep.txt": "link_lost"}
    while points.undo() is not None:
        pass
    assert read(root / "data" / "keep.txt") == "keep"


def test_new_files_go_again_once_the_linked_folder_is_back(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "x")
    points.save("task")
    outside.rename(outside.with_name("away"))
    write(root / "new.txt", "n")
    assert reasons(points.undo()) == {"new.txt": "link_lost"}
    outside.with_name("away").rename(outside)
    restored = points.undo()
    assert restored is not None and restored.removed == ("new.txt",) and len(points) == 0


def test_a_link_that_led_nowhere_before_the_task_changes_nothing(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    dir_link(outside, root / "x")
    shutil.rmtree(outside)
    points.save("task")
    write(root / "new.txt", "n")
    restored = points.undo()
    assert restored is not None and restored.removed == ("new.txt",) and not restored.skipped


def test_a_linked_folder_inside_the_project_comes_back_with_the_files(
    points: Checkpoints, root: Path, dir_link: Link
) -> None:
    write(root / "real" / "f.txt", "f")
    dir_link(root / "real", root / "alias")
    points.save("task")
    (root / "real").rename(root / "renamed")
    restored = points.undo()
    assert restored is not None and not restored.skipped
    assert not (root / "renamed").exists() and read(root / "alias" / "f.txt") == "f"


# ------------------------------------------------------------------ 4. ignore file not restored


def test_no_new_file_is_deleted_while_an_ignore_file_is_missing(
    points: Checkpoints, root: Path
) -> None:
    write(root / ".gitignore", ".env\n*.db\n")
    write(root / ".env", "KEY")
    points.save("task")
    (root / ".gitignore").unlink()
    write(root / ".gitignore" / "x", "x")
    write(root / ".gitignore" / "sub" / ".gitignore", "*\n")  # hidden, so the folder stays
    write(root / "new.txt", "n")
    found = reasons(points.undo())
    assert found[".gitignore"] == "occupied" and found[".env"] == "rules_lost"
    assert read(root / ".env") == "KEY" and (root / "new.txt").exists()
    while points.undo() is not None:
        pass
    assert read(root / ".env") == "KEY"


@windows_only
def test_no_new_file_is_deleted_while_the_ignore_file_is_in_use(
    points: Checkpoints, root: Path
) -> None:
    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    points.save("task")
    write(root / ".gitignore", "\n")
    write(root / "new.txt", "n")
    with (root / ".gitignore").open(encoding="utf-8"):
        found = reasons(points.undo())
    assert found == {".gitignore": "in_use", ".env": "rules_lost", "new.txt": "rules_lost"}
    assert read(root / ".env") == "KEY"
    restored = points.undo()  # the file is free now
    assert restored is not None and not restored.skipped and restored.removed == ("new.txt",)
    assert read(root / ".env") == "KEY"


def test_no_new_file_is_deleted_while_an_ignore_file_is_occupied(
    points: Checkpoints, root: Path, outside: Path, dir_link: Link
) -> None:
    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    dir_link(outside, root / "x")
    points.save("zero")
    (root / ".gitignore").unlink()
    points.save("one")
    write(root / ".gitignore", "other\n")
    outside.rename(outside.with_name("away"))
    assert reasons(points.undo()) == {".gitignore": "link_lost"}
    again = points.undo()
    assert again is not None and again.dropped
    outside.with_name("away").rename(outside)

    found = reasons(points.undo())  # the kept new ignore file stands in the way of the old one

    assert found == {".gitignore": "occupied", ".env": "rules_lost"}
    while points.undo() is not None:
        pass
    assert read(root / ".env") == "KEY"


# ------------------------------------------------------------------ 5. single file


@pytest.mark.parametrize("rule", [("", ".env"), ("sub/", "*.key"), ("", "sub/")])
def test_a_file_that_was_only_ignored_is_not_rejected_away(
    points: Checkpoints, root: Path, rule: tuple[str, str]
) -> None:
    folder, pattern = rule
    path = ".env" if pattern == ".env" else "sub/k.key"
    write(root / f"{folder}.gitignore", f"{pattern}\n")
    write(root / path, "KEY")
    points.save("task")
    write(root / f"{folder}.gitignore", "\n")
    write(root / "new.txt", "n")
    assert path in {c.path for c in points.changes()}
    with pytest.raises(CheckpointUnavailable):
        points.revert(path)
    assert read(root / path) == "KEY"
    points.revert("new.txt")
    assert not (root / "new.txt").exists()


def test_a_file_kept_by_an_undo_is_not_rejected_away(points: Checkpoints, root: Path) -> None:
    points.save("one")
    write(root / "a.txt", "a1")
    points.save("two")
    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    points.undo()
    with pytest.raises(CheckpointUnavailable):
        points.revert(".env")
    assert read(root / ".env") == "KEY"


@pytest.mark.anyio
async def test_the_review_says_why_the_file_stays(points: Checkpoints, root: Path) -> None:
    class Session:
        checkpoints = points

    write(root / ".gitignore", ".env\n")
    write(root / ".env", "KEY")
    points.save("task")
    write(root / ".gitignore", "\n")
    review = Review()
    await review.refresh(Session())  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    text = await review.reject(Session(), ".env")  # type: ignore[arg-type]  # pyright: ignore[reportArgumentType]
    assert text == copy.desktop_reject_existed(".env")
    assert read(root / ".env") == "KEY"


# ------------------------------------------------------------------ 6. the lock


@pytest.mark.parametrize("command", ["ls-files", "check-ignore", "diff-tree", "ls-tree"])
def test_a_command_that_takes_no_lock_leaves_the_lock_of_another_process(
    points: Checkpoints, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    points.save("one")
    lock = points._git_dir / "index.lock"  # pyright: ignore[reportPrivateUsage]
    lock.touch()

    def slow(args: list[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(CheckpointUnavailable):
        points._git(command)  # pyright: ignore[reportPrivateUsage]
    assert lock.exists()
    with pytest.raises(CheckpointUnavailable):
        points._git("add")  # pyright: ignore[reportPrivateUsage]
    assert not os.path.exists(lock)
