"""Kontrol noktası ve `/undo`: tur öncesi hâle dönülür, kullanıcının git deposu değişmez."""

import json
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core import checkpoints as checkpoints_module
from openhood.core.anatomy import get_preset
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable
from openhood.core.events import HarnessIntervened, TaskStarted
from openhood.llm.base import ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

pytestmark = pytest.mark.anyio


def write(call_id: str, path: str, content: str) -> ToolCall:
    arguments = json.dumps({"path": path, "content": content})
    return ToolCall(id=call_id, name="write_file", arguments=arguments)


def test_chats_in_one_folder_can_snapshot_at_the_same_time(tmp_path: Path) -> None:
    """Desktop tabs share the folder and so the shadow repo: no snapshot may fail on the lock."""
    root = tmp_path / "proje"
    root.mkdir()
    for n in range(40):
        (root / f"f{n}.txt").write_text(str(n), encoding="utf-8")
    home = tmp_path / "shadow"
    chats = [Checkpoints(root, home) for _ in range(6)]

    def snapshot(chat: Checkpoints) -> str:
        return chat.save("aynı anda")

    with ThreadPoolExecutor(max_workers=6) as pool:
        trees = list(pool.map(snapshot, chats * 3))
    assert all(c.broken is None for c in chats)
    assert len(set(trees)) == 1  # same files, same snapshot


def test_changes_list_every_file_and_revert_touches_only_the_one_asked(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_bytes(b"bir\n")
    (root / "sil.txt").write_bytes(b"silinecek\n")
    (root / "dokunma.txt").write_bytes("aynı\n".encode())
    points = Checkpoints(root, tmp_path / "shadow")
    assert points.changes() == []  # nothing before a task
    points.save("görev")

    (root / "a.txt").write_bytes(b"iki\n")
    (root / "sil.txt").unlink()
    (root / "yeni" / "alt").mkdir(parents=True)
    (root / "yeni" / "alt" / "c.py").write_bytes(b"print(1)\n")
    (root / "ikili.bin").write_bytes(b"\x00\x01\x02")
    found = {c.path: c for c in points.changes()}
    assert set(found) == {"a.txt", "sil.txt", "yeni/alt/c.py", "ikili.bin"}
    assert (found["a.txt"].status, found["a.txt"].old, found["a.txt"].new) == (
        "M",
        "bir\n",
        "iki\n",
    )
    assert (found["sil.txt"].status, found["sil.txt"].old, found["sil.txt"].new) == (
        "D",
        "silinecek\n",
        None,
    )
    assert found["yeni/alt/c.py"].status == "A" and found["yeni/alt/c.py"].new == "print(1)\n"
    assert found["ikili.bin"].note == "binary" and found["ikili.bin"].new is None

    points.revert("a.txt")
    points.revert("sil.txt")
    points.revert("yeni/alt/c.py")
    assert (root / "a.txt").read_bytes() == b"bir\n"
    assert (root / "sil.txt").read_bytes() == b"silinecek\n"
    assert not (root / "yeni").exists()  # the created file and its empty folders are gone
    assert (root / "ikili.bin").exists()  # not asked for: left alone
    assert [c.path for c in points.changes()] == ["ikili.bin"]


def test_revert_refuses_a_path_that_is_not_a_listed_change(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "disarida.txt").write_text("dış", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a.txt").write_text("y", encoding="utf-8")
    for bad in ("../disarida.txt", "yok.txt", str(tmp_path / "disarida.txt"), ""):
        with pytest.raises(ValueError):
            points.revert(bad)
    assert (tmp_path / "disarida.txt").read_text(encoding="utf-8") == "dış"
    assert (root / "a.txt").read_text(encoding="utf-8") == "y"


def test_undo_restores_changed_deleted_and_created_files(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (root / "a.txt").write_bytes(b"bir\r\n")  # satır sonu baytı baytına korunur
    (root / "sil.txt").write_text("x", encoding="utf-8")
    points = Checkpoints(root)
    points.save("düzelt")

    (root / "a.txt").write_text("iki\n", encoding="utf-8")
    (root / "sil.txt").unlink()
    (root / "yeni" / "alt").mkdir(parents=True)
    (root / "yeni" / "alt" / "çalışma.py").write_text("y", encoding="utf-8")  # Türkçe ad
    (root / "node_modules").mkdir()
    (root / "node_modules" / "p.js").write_text("z", encoding="utf-8")

    restored = points.undo()

    assert restored is not None and restored.label == "düzelt"
    assert set(restored.rewritten) == {"a.txt", "sil.txt"}
    assert restored.removed == ("yeni/alt/çalışma.py",)
    assert restored.summary() == "2 dosya eski hâline döndü, 1 yeni dosya silindi"
    assert (root / "a.txt").read_bytes() == b"bir\r\n"
    assert (root / "sil.txt").read_text(encoding="utf-8") == "x"
    assert not (root / "yeni").exists()  # boş kalan klasörler de gider
    assert (root / "node_modules" / "p.js").exists()  # yok sayılan dosyaya dokunulmaz
    assert len(points) == 0 and points.undo() is None


def test_turns_without_file_changes_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("1", encoding="utf-8")
    points = Checkpoints(tmp_path)
    points.save("ilk")
    (tmp_path / "a.txt").write_text("2", encoding="utf-8")
    points.save("yalnız soru")  # bu tur dosyaya dokunmadı

    restored = points.undo()

    assert restored is not None and restored.label == "ilk"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "1"


def test_the_users_own_git_repository_is_untouched(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, check=True)
        return done.stdout.decode()

    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "ilk")
    (tmp_path / "a.txt").write_text("1", encoding="utf-8")
    git("add", "a.txt")
    head, status = git("rev-parse", "HEAD"), git("status", "--porcelain")
    points = Checkpoints(tmp_path)
    points.save("tur")
    (tmp_path / "a.txt").write_text("2", encoding="utf-8")
    points.undo()

    assert (git("rev-parse", "HEAD"), git("status", "--porcelain")) == (head, status)
    assert not git("stash", "list")


def test_missing_git_disables_checkpoints_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_git(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(checkpoints_module.subprocess, "run", no_git)
    points = Checkpoints(tmp_path)
    with pytest.raises(CheckpointUnavailable, match="git bulunamadı"):
        points.save("tur")
    assert points.broken is not None and "git" in points.broken


def session_for(
    tmp_path: Path, replies: list[AssistantMessage], *, checkpoints: bool = True
) -> ChatSession:
    async def no_models(provider: Provider) -> list[ModelInfo]:
        return []

    script = ScriptedLLM(replies)
    session = ChatSession(
        root=tmp_path / "proje",
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: script,
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "kayitlar",  # proje dışında: kayıt geri alınmaz
        checkpoints=checkpoints,
    )
    session.allow(["all"])
    return session


async def test_chat_undo_reverts_the_turn_and_tells_the_model(tmp_path: Path) -> None:
    (tmp_path / "proje").mkdir()
    session = session_for(
        tmp_path,
        [
            AssistantMessage(tool_calls=(write("c1", "yeni.py", "print(1)\n"),)),
            AssistantMessage(text="yazdım"),
            AssistantMessage(text="tamam"),
        ],
    )
    events = [event async for event in session.agent.run("bir dosya yaz")]
    saved = [e for e in events if isinstance(e, HarnessIntervened)]
    assert [(e.layer, e.action) for e in saved] == [("checkpoint", "save")]
    assert (tmp_path / "proje" / "yeni.py").exists()

    reply = await session.run("/undo")

    assert not (tmp_path / "proje" / "yeni.py").exists()
    assert reply.text == copy.undo_done(["yeni.py"], 0)
    assert reply.view == "chat"
    session._rebuild()  # model değişse de not kaybolmaz  # pyright: ignore[reportPrivateUsage]
    second = [event async for event in session.agent.run("şimdi ne var?")]
    started = next(e for e in second if isinstance(e, TaskStarted))
    assert started.task.startswith(copy.undo_note("bir dosya yaz", "`yeni.py`"))
    assert started.task.endswith("şimdi ne var?")
    assert (await session.run("/undo")).text == copy.UNDO_NONE


async def test_single_shot_sessions_take_no_snapshots(tmp_path: Path) -> None:
    (tmp_path / "proje").mkdir()
    session = session_for(tmp_path, [AssistantMessage(text="tamam")], checkpoints=False)
    events = [event async for event in session.agent.run("soru")]

    assert not [e for e in events if isinstance(e, HarnessIntervened)]
    assert (await session.run("/undo")).text == copy.UNDO_CHAT_ONLY


def test_revert_treats_the_path_literally_not_as_a_glob(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a[1].txt").write_text("x", encoding="utf-8")
    (root / "a1.txt").write_text("x", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a[1].txt").write_text("y", encoding="utf-8")
    (root / "a1.txt").write_text("elle", encoding="utf-8")
    points.revert("a[1].txt")
    assert (root / "a[1].txt").read_text(encoding="utf-8") == "x"
    assert (root / "a1.txt").read_text(encoding="utf-8") == "elle"


def test_a_nested_repository_does_not_break_the_change_list(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    (root / "ic").mkdir(parents=True)
    (root / "a.txt").write_text("x", encoding="utf-8")
    inner = ["git", "-C", str(root / "ic"), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*inner, "init", "--quiet"], check=True)
    (root / "ic" / "f.txt").write_text("i", encoding="utf-8")
    subprocess.run([*inner, "add", "."], check=True)
    subprocess.run([*inner, "commit", "--quiet", "-m", "i"], check=True)
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a.txt").write_text("y", encoding="utf-8")
    (root / "ic" / "g.txt").write_text("z", encoding="utf-8")
    subprocess.run([*inner, "add", "."], check=True)
    subprocess.run([*inner, "commit", "--quiet", "-m", "j"], check=True)
    assert [c.path for c in points.changes()] == ["a.txt"]


def test_reverting_an_added_symlink_removes_the_link_not_its_target(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "hedef.txt").write_text("x", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    symlink("hedef.txt", root / "bag.txt")
    assert "bag.txt" in [c.path for c in points.changes()]
    points.revert("bag.txt")
    assert not (root / "bag.txt").is_symlink()
    assert (root / "hedef.txt").read_text(encoding="utf-8") == "x"


def test_undo_leaves_a_nested_repository_added_after_the_snapshot_alone(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    (root / "ic").write_text("dosya", encoding="utf-8")  # becomes a nested repository later
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a.txt").write_text("y", encoding="utf-8")
    (root / "ic").unlink()
    (root / "ic").mkdir()
    inner = ["git", "-C", str(root / "ic"), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*inner, "init", "--quiet"], check=True)
    (root / "ic" / "f.txt").write_text("i", encoding="utf-8")
    subprocess.run([*inner, "add", "."], check=True)
    subprocess.run([*inner, "commit", "--quiet", "-m", "i"], check=True)
    assert {c.path: c.status for c in points.changes()} == {"a.txt": "M", "ic": "D"}
    restored = points.undo()
    assert restored is not None and restored.rewritten == ("a.txt",)
    assert (root / "a.txt").read_text(encoding="utf-8") == "x"
    assert (root / "ic" / "f.txt").read_text(encoding="utf-8") == "i"


def _nested_repo(path: Path) -> None:
    inner = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t"]
    path.mkdir(exist_ok=True)
    subprocess.run([*inner, "init", "--quiet"], check=True)
    (path / "f.txt").write_text("i", encoding="utf-8")
    subprocess.run([*inner, "add", "."], check=True)
    subprocess.run([*inner, "commit", "--quiet", "-m", "i"], check=True)


def test_a_nested_repository_added_after_the_snapshot_is_not_listed(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a.txt").write_text("y", encoding="utf-8")
    _nested_repo(root / "ic")
    assert [c.path for c in points.changes()] == ["a.txt"]


def test_a_nested_repository_removed_after_the_snapshot_is_not_listed(tmp_path: Path) -> None:
    import shutil
    import stat

    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    _nested_repo(root / "ic")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "a.txt").write_text("y", encoding="utf-8")

    def writable(func: Callable[[str], object], name: str, _exc: object) -> None:
        Path(name).chmod(stat.S_IWRITE)
        func(name)

    shutil.rmtree(root / "ic", onerror=writable)
    assert [c.path for c in points.changes()] == ["a.txt"]


def test_a_file_that_became_a_nested_repository_cannot_be_reverted(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "ic").write_text("dosya", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("görev")
    (root / "ic").unlink()
    _nested_repo(root / "ic")
    (root / "ic" / "izlenmeyen.txt").write_text("u", encoding="utf-8")
    listed = {c.path: c for c in points.changes()}
    assert listed["ic"].status == "D" and not listed["ic"].revertable
    with pytest.raises(CheckpointUnavailable):
        points.revert("ic")
    assert (root / "ic" / ".git").is_dir()
    assert (root / "ic" / "f.txt").read_text(encoding="utf-8") == "i"
    assert (root / "ic" / "izlenmeyen.txt").read_text(encoding="utf-8") == "u"


def test_the_timeline_lists_each_task_with_the_files_it_changed(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("bir", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("ilk görev")
    (root / "a.txt").write_text("iki", encoding="utf-8")
    (root / "b.txt").write_text("yeni", encoding="utf-8")
    points.save("ikinci görev")
    (root / "a.txt").unlink()

    first, second = points.timeline()

    assert (first.index, first.label) == (0, "ilk görev")
    assert set(first.files) == {("M", "a.txt"), ("A", "b.txt")}
    assert (second.index, second.label) == (1, "ikinci görev")
    assert second.files == (("D", "a.txt"),)
    assert 0 < first.at <= second.at
    change = points.step_change(0, "a.txt")
    assert change is not None and (change.old, change.new) == ("bir", "iki")
    assert points.step_change(1, "b.txt") is None  # that task did not touch it
    assert points.step_change(7, "a.txt") is None


def test_restore_to_puts_the_folder_back_and_forgets_that_task_and_the_later_ones(
    tmp_path: Path,
) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("bir", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("ilk")
    (root / "a.txt").write_text("iki", encoding="utf-8")
    points.save("ikinci")
    (root / "a.txt").write_text("üç", encoding="utf-8")
    (root / "yeni.txt").write_text("x", encoding="utf-8")

    restored = points.restore_to(1)  # before the second task

    assert restored is not None and restored.label == "ikinci"
    assert (root / "a.txt").read_text(encoding="utf-8") == "iki"
    assert not (root / "yeni.txt").exists()
    assert len(points) == 1  # the first task is still on the timeline

    restored = points.restore_to(0)
    assert restored is not None and (root / "a.txt").read_text(encoding="utf-8") == "bir"
    assert len(points) == 0 and points.timeline() == []
    with pytest.raises(ValueError):
        points.restore_to(0)


def test_restore_to_with_nothing_changed_still_forgets_the_tasks(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("bir", encoding="utf-8")
    points = Checkpoints(root, tmp_path / "shadow")
    points.save("sadece okudu")
    assert points.restore_to(0) is None
    assert len(points) == 0


async def _two_tasks_then_resume(tmp_path: Path) -> tuple[ChatSession, str]:
    """A chat runs two tasks; a second chat object then resumes its log like a restarted app."""
    (tmp_path / "proje").mkdir()
    first = session_for(
        tmp_path,
        [
            AssistantMessage(tool_calls=(write("c1", "a.py", "1\n"),)),
            AssistantMessage(text="bir"),
            AssistantMessage(tool_calls=(write("c2", "b.py", "2\n"),)),
            AssistantMessage(text="iki"),
        ],
    )
    for task in ("a yaz", "b yaz"):  # what the chat does: every event also goes to the log
        async for event in first.agent.run(task):
            first.log.write(event)
    first.log.release()  # the first app is gone, like a restart
    second = session_for(tmp_path, [])
    return second, first.log.path.stem


async def test_a_resumed_chat_gets_its_timeline_back(tmp_path: Path) -> None:
    second, name = await _two_tasks_then_resume(tmp_path)
    assert second.resume_session(name) is not None
    points = second.checkpoints
    assert points is not None and points.restore_problem == ""
    steps = points.timeline()
    assert [s.label for s in steps] == ["a yaz", "b yaz"]
    assert [s.files for s in steps] == [(("A", "a.py"),), (("A", "b.py"),)]
    # The way back still works after the resume: the second task goes, the first stays.
    restored = points.restore_to(1)
    assert restored is not None and restored.removed == ("b.py",)
    assert (tmp_path / "proje" / "a.py").exists() and not (tmp_path / "proje" / "b.py").exists()
    assert len(points) == 1


async def test_a_missing_or_brokenpoints_file_gives_an_empty_timeline_and_a_reason(
    tmp_path: Path,
) -> None:
    second, name = await _two_tasks_then_resume(tmp_path)
    points = Checkpoints(tmp_path / "proje", session=name)
    file = points.points_file()
    assert file is not None and file.is_file()

    file.unlink()
    assert second.resume_session(name) is not None
    assert second.checkpoints is not None
    assert second.checkpoints.timeline() == []
    assert second.checkpoints.restore_problem == "missing"

    for broken in ("{not json", "[]", '{"points": "x"}', "\x00\x01"):
        file.write_text(broken, encoding="utf-8")
        assert second.resume_session(name) is not None
        assert second.checkpoints is not None
        assert second.checkpoints.timeline() == []
        assert second.checkpoints.restore_problem == "corrupt"


async def test_a_record_the_shadow_repo_does_not_know_is_skipped_not_fatal(
    tmp_path: Path,
) -> None:
    second, name = await _two_tasks_then_resume(tmp_path)
    file = Checkpoints(tmp_path / "proje", session=name).points_file()
    assert file is not None
    data = json.loads(file.read_text(encoding="utf-8"))
    gone = {"tree": "0123456789abcdef" * 2 + "01234567", "label": "silinmiş", "at": 1.0}
    data["points"] = [gone, data["points"][1], {"tree": 5}, "x", {**gone, "tree": "zz"}]
    file.write_text(json.dumps(data), encoding="utf-8")

    assert second.resume_session(name) is not None
    points = second.checkpoints
    assert points is not None and points.restore_problem == "partial"
    assert [s.label for s in points.timeline()] == ["b yaz"]

    # Nothing the repo knows: an empty timeline, still no crash.
    data["points"] = [gone]
    file.write_text(json.dumps(data), encoding="utf-8")
    assert second.resume_session(name) is not None
    assert second.checkpoints is not None
    assert second.checkpoints.timeline() == [] and second.checkpoints.restore_problem == "partial"


async def test_the_points_follow_undo_and_a_fresh_chat_has_no_problem(tmp_path: Path) -> None:
    second, name = await _two_tasks_then_resume(tmp_path)
    file = Checkpoints(tmp_path / "proje", session=name).points_file()
    assert file is not None
    assert len(json.loads(file.read_text(encoding="utf-8"))["points"]) == 2
    assert second.resume_session(name) is not None
    assert second.checkpoints is not None
    second.checkpoints.undo()
    assert len(json.loads(file.read_text(encoding="utf-8"))["points"]) == 1
    # A chat with no earlier tasks and no file is simply new: nothing to explain.
    fresh = Checkpoints(tmp_path / "proje", session="yeni")
    fresh.load(expected=False)
    assert fresh.restore_problem == "" and len(fresh) == 0
