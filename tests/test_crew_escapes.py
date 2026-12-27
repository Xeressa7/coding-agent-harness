"""Ways a worker's files could run, or a refusal could be walked around, without a question.

Children are stand-ins, or the real command line asked only for its version. No model, no net."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_crew import agent_call, child, collect, crew_session, parts, router, until  # noqa: F401
from test_crew_flow import END, argvs, call, crew_codes, finished, make, step  # noqa: F401
from test_crew_policy import manager

import openhood
from openhood.cli import copy
from openhood.cli.desktop.overview import read_git
from openhood.core.events import Event, PermissionRequested
from openhood.core.hooks import run_process
from openhood.core.permissions import Decision, PermissionManager, PermissionMode
from openhood.environments.git import git_program
from openhood.environments.processes import NO_CURRENT_FOLDER
from openhood.tools import subagent_harnesses
from openhood.tools.subagent import child_python_path
from openhood.tools.subagent_harnesses import SubagentResult, openhood_command

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("classic_world")]

SOURCE = str(Path(openhood.__file__).parent.parent)
ROOT = Path(__file__).resolve().parent.parent
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows program lookup")


@pytest.fixture
def plain_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some shells already switch the current folder off; the user's may not."""
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)


def plant(project: Path, *names: str) -> Path:
    """Python files that leave a mark when they are imported."""
    project.mkdir(exist_ok=True)
    mark = project / "ran.txt"
    for name in names:
        path = project / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"open({str(mark)!r}, 'a').write(__name__)\n", encoding="utf-8")
    return mark


def version_of(command: list[str], project: Path) -> subprocess.CompletedProcess[str]:
    given = os.environ.get("PYTHONPATH", "").split(os.pathsep)  # may hold the dependencies
    paths = [SOURCE, *(p for p in given if os.path.isabs(p))]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(paths)}
    return subprocess.run(
        [*command, "--version"], cwd=project, env=env, capture_output=True, text=True, timeout=60
    )


# ---------------------------------------------------------------- python in the project folder


def test_a_child_imports_nothing_from_the_project(tmp_path: Path) -> None:
    project = tmp_path / "proje"
    mark = plant(project, "typer.py", "json.py", "openhood/__init__.py", "sitecustomize.py")
    done = version_of(subagent_harnesses.HARNESSES["openhood"].command(), project)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("openhood") and not mark.exists()


def test_python_dash_m_openhood_imports_nothing_from_the_project(tmp_path: Path) -> None:
    project = tmp_path / "proje"
    mark = plant(project, "typer.py", "json.py")
    done = version_of([sys.executable, "-m", "openhood"], project)
    assert done.returncode == 0, done.stderr
    assert not mark.exists()


def test_the_packaged_program_starts_a_child_as_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "openhood-sidecar.exe")
    assert openhood_command() == ["openhood-sidecar.exe", "--agent-child"]
    monkeypatch.undo()
    entry = [sys.executable, "-P", str(ROOT / "packaging" / "sidecar_entry.py")]
    done = version_of([*entry, "--agent-child"], tmp_path)
    assert done.returncode == 0 and done.stdout.startswith("openhood"), done.stderr


def test_a_child_gets_no_import_folder_inside_the_project(tmp_path: Path) -> None:
    outside = tmp_path / "lib"
    project = tmp_path / "proje"
    given = os.pathsep.join(["", ".", "src", str(project / "src"), str(project), str(outside)])
    assert child_python_path(given, project) == str(outside)
    assert child_python_path(os.pathsep.join([SOURCE, "."]), Path(SOURCE)) == SOURCE  # openhood
    assert child_python_path("", project) == ""


@pytest.mark.parametrize("folder", [".venv", ""])
def test_the_running_interpreter_is_not_the_workers_to_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    prefix = tmp_path / folder
    monkeypatch.setattr(sys, "prefix", str(prefix))
    made = manager(tmp_path, "worker")

    def decide(path: str) -> Decision:
        return made.decide(call("write_file", path=path, content="x"))

    inside = f"{folder}/" if folder else ""
    for path in ("Lib/site-packages/x.pth", "lib/python3.12/site-packages/x.pth", "pyvenv.cfg"):
        assert decide(inside + path) is Decision.DENY
    assert decide(f"{inside}Scripts/activate.bat") is Decision.DENY
    assert decide("src/a.py") is Decision.ALLOW
    # A project inside the interpreter's own prefix (/usr/local/app) is an ordinary project.
    monkeypatch.setattr(sys, "prefix", str(tmp_path.parent))
    assert decide("Lib/a.py") is Decision.ALLOW


# ---------------------------------------------------------------- programs by bare name


@windows
def test_a_hook_never_runs_a_program_of_the_project_by_bare_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_shell: None
) -> None:
    tools, project = tmp_path / "tools", tmp_path / "proje"
    for folder, said in ((tools, "real"), (project, "planted")):
        folder.mkdir()
        (folder / "zzruff.bat").write_text(f"@echo {said}\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    assert run_process("zzruff", {}, project, 30).stdout.strip() == "real"
    own_env = run_process("zzruff", {}, project, 30, dict(os.environ))
    assert own_env.stdout.strip() == "real"
    assert run_process(r".\zzruff", {}, project, 30).stdout.strip() == "planted"  # said so


@windows
def test_git_is_never_taken_from_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_shell: None
) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git yok")
    subprocess.run([git, "init", "-q", "-b", "ana", str(tmp_path)], check=True)
    whoami = Path(os.environ["SYSTEMROOT"]) / "System32" / "whoami.exe"
    shutil.copy(whoami, tmp_path / "git.exe")
    monkeypatch.chdir(tmp_path)
    assert not Path(git_program()).is_relative_to(tmp_path)
    info = read_git(tmp_path)
    assert info is not None and info.branch == "ana"


def test_without_git_on_the_path_there_is_no_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        git_program()
    assert read_git(tmp_path) is None


@windows
async def test_a_claude_shim_finds_no_program_in_the_project(
    child: Path,  # noqa: F811
    make: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    plain_shell: None,
) -> None:
    shim = child / "claude.cmd"
    shim.write_text("@zznode\n", encoding="utf-8")
    (child / "zznode.bat").write_text("@echo real\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{child}{os.pathsep}{os.environ['PATH']}")
    session = make([step(agent_call("a", harness="claude")), END])
    (session.root / "zznode.bat").write_text("@echo> planted.txt x\n", encoding="utf-8")
    await collect(session.agent)
    assert not (session.root / "planted.txt").exists()


def test_the_lookup_switch_is_for_windows_only() -> None:
    assert bool(NO_CURRENT_FOLDER) is (sys.platform == "win32")


# ---------------------------------------------------------------- after a refusal


WRITE = {"path": "a.txt", "content": "x"}


async def answered(session: Any, answer: bool, task: str = "iş") -> list[Event]:
    """Runs a task where the user answers every permission question the same way."""
    session.permissions.mode = PermissionMode.DEFAULT
    stream, events, send = session.agent.run(task), [], None
    while True:
        try:
            event = await stream.asend(send)
        except StopAsyncIteration:
            return events
        events.append(event)
        send = answer if isinstance(event, PermissionRequested) else None


async def test_a_refused_write_is_not_handed_to_a_worker(child: Path, make: Any) -> None:  # noqa: F811
    script = [
        step(agent_call("önce")),
        step(call("write_file", **WRITE), agent_call("aynı")),
        step(agent_call("sonra")),
        step(agent_call("oku", role="researcher")),
        END,
        step(agent_call("yeni")),
        END,
    ]
    session = make(script)
    events = await answered(session, False)
    assert sum(isinstance(e, PermissionRequested) for e in events) == 1
    given = [argv[-1] for argv in argvs(child)]
    every = "--agent-writes=delete_file,edit_file,write_file"
    assert given == [every, "--agent-writes=", "--agent-writes=", "--agent-writes="]
    assert set(crew_codes(events)) == {"worker_refused"}
    assert "user refused" in finished(events)[2]
    await answered(session, False, "yeni iş")  # the next task starts afresh
    assert argvs(child)[-1][-1] == every


async def test_an_allowed_write_changes_nothing(child: Path, make: Any) -> None:  # noqa: F811
    session = make([step(call("write_file", **WRITE), agent_call("a")), END])
    assert crew_codes(await answered(session, True)) == []
    assert argvs(child)[0][-1] != "--agent-writes="


# ---------------------------------------------------------------- stopping a part


async def test_stopping_an_own_part_needs_no_question(make: Any) -> None:  # noqa: F811
    session = make(
        [
            step(agent_call("wait", background=True)),
            step(call("agent_stop", agent_id="a1")),
            step(agent_call("wait 2", background=True, role="reviewer")),
            step(call("agent_stop", "2", agent_id="a2")),
            END,
        ]
    )
    session.agent.unattended = True
    session.allow(["write_file"])
    events = await answered(session, False)
    assert not [e for e in events if isinstance(e, PermissionRequested)]
    texts = finished(events)
    assert "half done" in texts[1] and "stopped" in texts[3] and "half done" not in texts[3]


def test_stopping_a_message_to_an_open_chat_still_asks(tmp_path: Path) -> None:
    from openhood.core.anatomy import get_preset
    from openhood.environments.subagents import LiveCall

    tools = get_preset("files+subagents").tool_registry(tmp_path)
    assert tools.subagents is not None
    tools.subagents._agents["a1"] = LiveCall.__new__(LiveCall)  # pyright: ignore[reportPrivateUsage]
    permissions = PermissionManager(tmp_path, tools)
    assert permissions.decide(call("agent_stop", agent_id="a1")) is Decision.ASK
    assert tools.precheck(call("agent_stop", agent_id="a9"))  # nothing to ask about


# ---------------------------------------------------------------- token budgets


def test_a_token_cap_counts_what_sub_agents_used() -> None:
    rig = router(budgets={"worker": {"max_tokens": 1000}})
    token = rig.subagent_launch("openhood", "worker").token
    usage = {"input_tokens": 600, "output_tokens": 100, "cached_tokens": 500}
    rig.child_done(SubagentResult("openhood", "success", False, "ok", usage=usage), token)
    assert rig.spent["worker"].tokens == 700 and rig.resolve("worker").target is not None
    rig.child_done(SubagentResult("openhood", "success", False, "ok", usage=usage), token)
    route = rig.resolve("worker")
    assert route.target is None and "1400 >= 1000" in route.reason


@pytest.mark.parametrize("prompt", ["a", "crash"])
async def test_the_tokens_of_a_child_are_booked_however_it_ends(make: Any, prompt: str) -> None:  # noqa: F811
    session = make([step(agent_call(prompt)), END])
    await collect(session.agent)
    assert session.roles.spent["worker"].tokens == {"a": 330, "crash": 110}[prompt]


# ---------------------------------------------------------------- what the user is told


async def test_a_new_conversation_says_that_it_stopped_parts(make: Any) -> None:  # noqa: F811
    session = make([step(agent_call("wait", background=True)), END, END])
    await collect(session.agent)
    assert copy.parts_left(1) in (await session.run("/new")).text
    await until(lambda: not session.children_running)
    assert copy.parts_left(1) not in (await session.run("/new")).text


async def test_a_worker_outside_its_worktree_is_said_once(make: Any) -> None:  # noqa: F811
    calls = [step(agent_call("a")), step(agent_call("b")), END, step(agent_call("c")), END]
    session = make(calls, "files+subagents+model_roles+subagent_worktrees")
    first, second = await collect(session.agent), await collect(session.agent, "sonra")
    assert crew_codes([*first, *second]) == ["worktree_skipped"]
    assert "worktree" in finished(first)[0] and "worktree" not in finished(first)[1]


@pytest.mark.parametrize(
    "path",
    [
        ".husky/pre-commit",
        "web/.vscode/tasks.json",
        ".envrc",
        "alt/.git-credentials",
        ".mcp.json",
        ".memory/facts/a.md",
    ],
)
def test_files_that_run_or_are_trusted_later_are_not_a_workers(tmp_path: Path, path: str) -> None:
    made = manager(tmp_path, "worker")
    assert made.decide(call("write_file", path=path, content="x")) is Decision.DENY


def test_every_crew_note_has_words() -> None:
    for code in ("worker_refused", "worktree_skipped"):
        assert copy.CREW_NOTES[code]
    assert json.dumps(copy.CREW_NOTES)
