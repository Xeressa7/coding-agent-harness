"""Sub-agent tools against fake harness executables (no real model calls)."""

import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, Anatomy, get_preset
from openhood.core.config import Settings
from openhood.core.permissions import Decision, PermissionManager
from openhood.environments import subagents as subagents_module
from openhood.environments.local import LocalEnvironment
from openhood.environments.processes import ProcessTree
from openhood.environments.subagents import MAX_SUBAGENTS
from openhood.messages import ToolCall
from openhood.tools import subagent_harnesses
from openhood.tools.base import ToolRegistry
from openhood.tools.subagent import AGENT_DEPTH_ENV, AgentTool

pytestmark = pytest.mark.anyio

# Fake harness: logs argv and env, behaves by keyword in the prompt.
FAKE = """\
#!{python}
import json, os, subprocess, sys, time

argv = sys.argv[1:]
log = os.environ["FAKE_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": argv, "depth": os.environ.get("{depth}"),
                         "cwd": os.getcwd()}}) + "\\n")
prompt = next((a[8:] for a in argv if a.startswith("--print=")), argv[-1])
resume = next((argv[i + 1] for i, a in enumerate(argv) if a in ("--session", "--resume")), None)
if "hang" in prompt:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(os.environ["FAKE_PID"], "w") as f:
        f.write(str(child.pid))
    time.sleep(60)
if "detach" in prompt:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    with open(os.environ["FAKE_PID"], "w") as f:
        f.write(str(child.pid))
    time.sleep(60)
if "orphan" in prompt:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    with open(os.environ["FAKE_PID"], "w") as f:
        f.write(str(child.pid))
    sys.exit(0)
if "slow" in prompt:
    time.sleep(0.6)
if "garbage" in prompt:
    print("not json at all")
    sys.exit(0)
if "fail" in prompt:
    print("boom: model unreachable", file=sys.stderr)
    sys.exit(3)
result = {{
    "type": "result", "subtype": "success", "is_error": False,
    "result": "answer to: " + prompt, "session_id": resume or "sess-1",
    "num_turns": 4, "duration_ms": 1200, "total_cost_usd": 0.0123,
    "usage": {{"input_tokens": 10, "output_tokens": 5}},
}}
if "{flavor}" == "openhood":
    result.update(error=None, log_path="/logs/sess-1.jsonl", permission_denials=["edit_file"])
else:
    denied = {{"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {{}}}}
    result["permission_denials"] = [denied]
print(json.dumps(result))
"""


def write_fake(path: Path, flavor: str) -> Path:
    body = FAKE.format(python=sys.executable, depth=AGENT_DEPTH_ENV, flavor=flavor)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake `claude` on PATH and a fake openhood command; returns the call log path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        # `which` only finds PATHEXT names on Windows: a .cmd shim runs the python stub.
        script = write_fake(bin_dir / "claude_stub.py", "claude")
        (bin_dir / "claude.cmd").write_text(
            f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline=""
        )
    else:
        write_fake(bin_dir / "claude", "claude")
    openhood = write_fake(tmp_path / "openhood_fake.py", "openhood")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", [sys.executable, str(openhood)])
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_PID", str(tmp_path / "child.pid"))
    monkeypatch.delenv(AGENT_DEPTH_ENV, raising=False)
    # Safety net: a real `claude` must never be reachable from these tests.
    resolved = shutil.which("claude")
    assert resolved is not None and Path(resolved).resolve().is_relative_to(tmp_path.resolve()), (
        f"claude resolves outside tmp_path: {resolved}"
    )
    return log


def calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


ROLE = ["--agent-role=worker", "--agent-writes="]  # always the last flags of an openhood child


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=json.dumps(arguments))


def registry(root: Path, **settings: Any) -> ToolRegistry:
    base = "bash+subagents"
    if settings.get("worktrees"):
        base += "+subagent_worktrees"
    anatomy = get_preset(base)
    return anatomy.tool_registry(root, subagent_args=settings.get("subagent_args"))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proje"
    root.mkdir()
    return root


@pytest.fixture
def git_project(project: Path) -> Path:
    """`project`, gerçek bir git deposu olarak: worktree izolasyonu testleri için."""
    if shutil.which("git") is None:
        pytest.skip("git yok")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(project)]
    subprocess.run([*git, "init", "-q"], check=True)
    (project / "README.md").write_text("proje\n", encoding="utf-8")
    subprocess.run([*git, "add", "README.md"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "ilk"], check=True)
    return project


# ---------------------------------------------------------------- layer


def test_subagents_layer_is_off_by_default_and_opt_in() -> None:
    assert not Anatomy(name="x").subagents
    assert "subagents" in LAYERS and "subagents" not in DEFAULT_PRESET
    assert not get_preset(DEFAULT_PRESET).subagents
    assert get_preset("bash+tool_guidance+skills+subagents").subagents


def test_tools_exist_only_when_the_layer_is_on(project: Path) -> None:
    off = {s.name for s in get_preset(DEFAULT_PRESET).tool_registry(project).specs()}
    on = {s.name for s in registry(project).specs()}
    assert not off & {"agent", "agent_output", "agent_stop"}
    assert {"agent", "agent_output", "agent_stop"} <= on


def test_agent_schema_lists_the_harnesses(project: Path) -> None:
    spec = next(s for s in registry(project).specs() if s.name == "agent")
    props = spec.parameters["properties"]
    assert props["harness"]["enum"] == ["openhood", "claude"]
    assert set(props) == {
        "harness",
        "prompt",
        "role",
        "title",
        "session_id",
        "background",
        "live_id",
    }
    assert props["role"]["enum"] == ["worker", "researcher", "designer", "reviewer"]
    assert spec.parameters["required"] == ["prompt"]
    assert props["harness"]["default"] == "openhood"


def test_permission_asks_for_agent_but_not_for_reading_output(project: Path) -> None:
    tools = registry(project)
    permissions = PermissionManager(project, tools)
    assert permissions.policy("agent") is Decision.ASK
    assert permissions.policy("agent_stop") is Decision.ASK
    assert permissions.policy("agent_output") is Decision.ALLOW
    assert permissions.decide(call("agent", harness="claude", prompt="x")) is Decision.ASK
    permissions.grant("agent")
    assert permissions.decide(call("agent", harness="claude", prompt="x")) is Decision.ALLOW


def test_subagent_worktrees_layer_is_off_by_default_and_opt_in() -> None:
    assert not Anatomy(name="x").subagent_worktrees
    assert "subagent_worktrees" in LAYERS and "subagent_worktrees" not in DEFAULT_PRESET
    assert not get_preset("bash+subagents").subagent_worktrees
    assert get_preset("bash+subagents+subagent_worktrees").subagent_worktrees


def test_settings_carry_subagent_args() -> None:
    assert Settings().subagent_args == {}
    raw = '{"subagent_args": {"claude": ["--permission-mode", "acceptEdits"]}}'
    assert Settings.model_validate_json(raw).subagent_args["claude"][0] == "--permission-mode"


# ---------------------------------------------------------------- foreground


async def test_foreground_openhood_returns_result_and_session(fakes: Path, project: Path) -> None:
    outcome = await registry(project).execute(call("agent", harness="openhood", prompt="özetle"))

    assert not outcome.result.is_error
    lines = outcome.result.content.splitlines()
    assert "can only read" in lines[0]  # nobody said what this session may write
    assert lines[1].startswith("openhood · success · 4 turns")
    assert "$0.0123" in lines[1]
    assert "session_id: sess-1" in outcome.result.content
    assert "log_path: /logs/sess-1.jsonl" in outcome.result.content
    assert "permission_denials: edit_file" in outcome.result.content
    assert outcome.result.content.endswith("--- result ---\nanswer to: özetle")
    (record,) = calls(fakes)
    assert record["argv"] == ["--print=özetle", "--output-format", "stream-json", *ROLE]
    assert Path(record["cwd"]).resolve() == project.resolve()


async def test_foreground_claude_parses_object_denials(fakes: Path, project: Path) -> None:
    outcome = await registry(project).execute(call("agent", harness="claude", prompt="-x görev"))

    assert not outcome.result.is_error
    assert "permission_denials: Bash" in outcome.result.content
    assert "answer to: -x görev" in outcome.result.content
    (record,) = calls(fakes)
    assert record["argv"] == ["-p", "--output-format", "json", "--", "-x görev"]


async def test_follow_up_resumes_the_session(fakes: Path, project: Path) -> None:
    tools = registry(project)

    await tools.call(call("agent", harness="openhood", prompt="a"))
    await tools.call(call("agent", harness="openhood", prompt="b", session_id="sess-1"))
    await tools.call(call("agent", harness="claude", prompt="c", session_id="sess-8"))

    _, first, second = calls(fakes)
    follow = ["--print=b", "--output-format", "stream-json", "--session", "sess-1"]
    assert first["argv"] == [*follow, *ROLE]
    assert second["argv"] == [
        "-p",
        "--output-format",
        "json",
        "--resume",
        "sess-8",
        "--",
        "c",
    ]


async def test_extra_args_come_from_settings(fakes: Path, project: Path) -> None:
    tools = registry(
        project,
        subagent_args={
            "openhood": ["--allow", "edit_file"],
            "claude": ["--permission-mode", "acceptEdits"],
        },
    )

    await tools.call(call("agent", harness="openhood", prompt="a"))
    await tools.call(call("agent", harness="claude", prompt="b"))

    first, second = calls(fakes)
    assert first["argv"][-4:] == ["--allow", "edit_file", *ROLE]
    assert second["argv"] == [
        "-p", "--output-format", "json", "--permission-mode", "acceptEdits", "--", "b"
    ]  # fmt: skip


async def test_nonzero_exit_gives_error_result_with_stderr_tail(fakes: Path, project: Path) -> None:
    outcome = await registry(project).execute(call("agent", harness="claude", prompt="fail"))

    assert "claude · error" in outcome.result.content
    assert "exited with code 3" in outcome.result.content
    assert "boom: model unreachable" in outcome.result.content
    assert outcome.details["subtype"] == "error" and outcome.details["exit_code"] == 3


async def test_unparsable_output_gives_error_result(fakes: Path, project: Path) -> None:
    outcome = await registry(project).execute(call("agent", harness="openhood", prompt="garbage"))

    assert "openhood · error" in outcome.result.content
    assert "could not be parsed" in outcome.result.content


async def test_missing_executable_is_a_tool_error(
    project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    result = await registry(project).call(call("agent", harness="claude", prompt="x"))

    assert result.is_error and "`claude` command not found" in result.content


async def test_unknown_harness_lists_the_known_ones(fakes: Path, project: Path) -> None:
    result = await registry(project).call(call("agent", harness="codex", prompt="x"))

    assert result.is_error and "openhood, claude" in result.content


async def test_telemetry_details_show_what_the_sub_agent_did(fakes: Path, project: Path) -> None:
    outcome = await registry(project).execute(call("agent", harness="openhood", prompt="x"))

    assert outcome.summary == "openhood · success · 4 adım · $0.0123"
    assert outcome.details["session_id"] == "sess-1"
    assert outcome.details["log_path"] == "/logs/sess-1.jsonl"
    assert outcome.details["num_turns"] == 4
    assert outcome.details["usage"] == {"input_tokens": 10, "output_tokens": 5}
    assert outcome.details["total_cost_usd"] == 0.0123
    assert outcome.details["subtype"] == "success"
    tool = registry(project).get("agent")
    assert tool is not None
    assert tool.describe(AgentTool.params_model(harness="claude", prompt="  iş\n  yap")) == (
        "claude $ iş yap"
    )


# ---------------------------------------------------------------- background


async def test_background_start_poll_and_finish(fakes: Path, project: Path) -> None:
    tools = registry(project)

    started = await tools.execute(call("agent", harness="claude", prompt="slow", background=True))
    assert started.result.content.startswith("Sub-agent a1 (claude) started in the background")
    assert started.details["agent_id"] == "a1"

    running = await tools.call(call("agent_output", agent_id="a1", wait_seconds=0))
    assert "a1 · claude · running" in running.content
    listing = await tools.call(call("agent_output"))
    assert listing.content.startswith("a1 · claude · running")

    finished = await tools.execute(call("agent_output", agent_id="a1", wait_seconds=10))
    assert "claude · success" in finished.result.content
    assert "answer to: slow" in finished.result.content
    assert finished.details["session_id"] == "sess-1" and finished.details["agent_id"] == "a1"
    again = await tools.call(call("agent_output", agent_id="a1"))
    assert again.content == finished.result.content
    assert (await tools.call(call("agent_output"))).content.startswith("a1 · claude · finished")


async def test_agent_output_without_background_agents(project: Path) -> None:
    assert (await registry(project).call(call("agent_output"))).content == (
        "No background sub-agents."
    )
    unknown = await registry(project).call(call("agent_output", agent_id="a9"))
    assert unknown.is_error


def alive(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) would send CTRL_C_EVENT there
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def wait_for(path: Path) -> None:
    deadline = time.monotonic() + 10
    while not path.exists() or not path.read_text():
        assert time.monotonic() < deadline, f"{path} oluşmadı"
        await asyncio.sleep(0.05)


async def wait_for_calls(log: Path, count: int) -> list[dict[str, Any]]:
    """Arka plan süreçleri log satırını yazana kadar bekler (işletim sistemi onları henüz
    zamanlamamış olabilir; `tools.call` sürecin başladığını, çalıştığını değil bildirir)."""
    deadline = time.monotonic() + 10
    while True:
        entries = calls(log) if log.exists() else []
        if len(entries) >= count:
            return entries
        assert time.monotonic() < deadline, f"{log}: {count} kayıt oluşmadı"
        await asyncio.sleep(0.05)


async def test_agent_stop_kills_the_whole_process_tree(
    fakes: Path, project: Path, tmp_path: Path
) -> None:
    tools = registry(project)
    await tools.call(call("agent", harness="openhood", prompt="hang", background=True))
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    grandchild = int(pid_file.read_text())
    assert alive(grandchild)

    stopped = await tools.call(call("agent_stop", agent_id="a1"))

    assert stopped.content == "a1 stopped."
    deadline = time.monotonic() + 5
    while alive(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(grandchild)
    output = await tools.call(call("agent_output", agent_id="a1"))
    assert "openhood · stopped" in output.content
    assert "had already finished" in (await tools.call(call("agent_stop", agent_id="a1"))).content


@pytest.mark.skipif(sys.platform != "linux", reason="marker sweep is /proc-based on Linux only")
async def test_agent_stop_kills_a_detached_grandchild_in_its_own_session(
    fakes: Path, project: Path, tmp_path: Path
) -> None:
    tools = registry(project)
    await tools.call(call("agent", harness="openhood", prompt="detach", background=True))
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    grandchild = int(pid_file.read_text())
    assert alive(grandchild)
    assert os.getsid(grandchild) == grandchild  # its own session: killpg will not reach it

    stopped = await tools.call(call("agent_stop", agent_id="a1"))

    assert stopped.content == "a1 stopped."
    deadline = time.monotonic() + 5
    while alive(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(grandchild)


@pytest.mark.skipif(sys.platform != "linux", reason="marker sweep is /proc-based on Linux only")
async def test_stop_all_kills_a_detached_descendant_after_the_harness_exited(
    fakes: Path, project: Path, tmp_path: Path
) -> None:
    env = LocalEnvironment(project)
    argv = subagent_harnesses.HARNESSES["openhood"].argv("orphan", None, [])
    agent = env.subagents.start(
        "openhood", "orphan", argv, project, dict(os.environ), background=True
    )
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    grandchild = int(pid_file.read_text())
    try:
        assert alive(grandchild)
        assert os.getsid(grandchild) == grandchild  # its own session
        deadline = time.monotonic() + 10
        while not agent.finished and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert agent.finished
        assert alive(grandchild)  # the harness exited, its descendant did not

        env.subagents.stop_all()

        deadline = time.monotonic() + 5
        while alive(grandchild) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not alive(grandchild)
    finally:
        if alive(grandchild):
            os.kill(grandchild, 9)


@pytest.mark.skipif(sys.platform != "linux", reason="marker sweep is /proc-based on Linux only")
async def test_stop_uses_one_deadline_for_a_slow_closing_descendant(
    fakes: Path, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = registry(project)
    started = await tools.execute(
        call("agent", harness="openhood", prompt="detach", background=True)
    )
    agent_id = started.details["agent_id"]
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    grandchild = int(pid_file.read_text())

    with monkeypatch.context() as patch:
        patch.setattr(subagents_module, "STOP_DEADLINE_SECONDS", 1.0, raising=False)
        patch.setattr(ProcessTree, "kill", lambda self: None)  # descendant that will not die
        began = time.monotonic()
        stopped = await tools.call(call("agent_stop", agent_id=agent_id))
        elapsed = time.monotonic() - began

    assert stopped.content == f"{agent_id} stopped."
    assert alive(grandchild)
    assert elapsed < 2.5  # one shared deadline, not marker loop + wait + wait (11s)

    await tools.call(call("agent_stop", agent_id=agent_id))  # real kill again, clean up
    deadline = time.monotonic() + 5
    while alive(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(grandchild)


async def test_concurrent_sub_agents_are_capped(fakes: Path, project: Path) -> None:
    tools = registry(project)
    for _ in range(MAX_SUBAGENTS):
        started = await tools.call(call("agent", harness="claude", prompt="hang", background=True))
        assert not started.is_error

    over = await tools.call(call("agent", harness="claude", prompt="x", background=True))

    assert over.is_error and f"At most {MAX_SUBAGENTS} sub-agents" in over.content
    for n in range(1, MAX_SUBAGENTS + 1):
        await tools.call(call("agent_stop", agent_id=f"a{n}"))
    after = await tools.call(call("agent", harness="claude", prompt="x"))
    assert not after.is_error


async def test_cancelling_a_foreground_call_kills_the_child(
    fakes: Path, project: Path, tmp_path: Path
) -> None:
    tools = registry(project)
    task = asyncio.create_task(tools.call(call("agent", harness="claude", prompt="hang")))
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    grandchild = int(pid_file.read_text())

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    deadline = time.monotonic() + 5
    while alive(grandchild) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not alive(grandchild)


# ---------------------------------------------------------------- recursion


async def test_children_get_the_depth_env_and_depth_one_hides_the_tools(
    fakes: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await registry(project).call(call("agent", harness="claude", prompt="x"))
    assert calls(fakes)[0]["depth"] == "1"

    monkeypatch.setenv(AGENT_DEPTH_ENV, "1")
    names = {s.name for s in registry(project).specs()}
    assert not names & {"agent", "agent_output", "agent_stop"}


async def test_the_tool_itself_refuses_at_depth_one(
    fakes: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = registry(project)  # built at depth 0
    monkeypatch.setenv(AGENT_DEPTH_ENV, "1")

    result = await tools.call(call("agent", harness="claude", prompt="x"))

    assert result.is_error and "cannot start another sub-agent" in result.content
    assert not fakes.exists()


# ---------------------------------------------------------------- worktrees


async def test_without_a_git_repo_worktrees_fall_back_to_the_shared_root_with_a_note(
    fakes: Path, project: Path
) -> None:
    outcome = await registry(project, worktrees=True).execute(
        call("agent", harness="openhood", prompt="x")
    )

    assert not outcome.result.is_error
    (record,) = calls(fakes)
    assert Path(record["cwd"]).resolve() == project.resolve()
    # İzolasyon sessizce kapanmaz: model paylaşılan kökte çalıştığını görür.
    assert "Worktree isolation is unavailable" in outcome.result.content


async def test_with_a_git_repo_the_sub_agent_runs_in_its_own_worktree(
    fakes: Path, git_project: Path
) -> None:
    tools = registry(git_project, worktrees=True)
    started = await tools.execute(call("agent", harness="openhood", prompt="hang", background=True))

    (record,) = await wait_for_calls(fakes, 1)
    cwd = Path(record["cwd"]).resolve()
    assert cwd != git_project.resolve()
    assert started.details["isolated"] is True
    assert (cwd / "README.md").read_text(encoding="utf-8") == "proje\n"  # alt ajan hâlâ çalışırken

    await tools.call(call("agent_stop", agent_id=started.details["agent_id"]))


async def test_concurrent_sub_agents_get_different_worktrees(
    fakes: Path, git_project: Path
) -> None:
    tools = registry(git_project, worktrees=True)
    await tools.call(call("agent", harness="openhood", prompt="hang", background=True))
    await tools.call(call("agent", harness="openhood", prompt="hang", background=True))

    first, second = await wait_for_calls(fakes, 2)
    assert first["cwd"] != second["cwd"]
    assert Path(first["cwd"]).resolve() != git_project.resolve()
    assert Path(second["cwd"]).resolve() != git_project.resolve()

    await tools.call(call("agent_stop", agent_id="a1"))
    await tools.call(call("agent_stop", agent_id="a2"))


async def test_worktree_is_removed_after_the_sub_agent_finishes_normally(
    fakes: Path, git_project: Path
) -> None:
    await registry(git_project, worktrees=True).execute(
        call("agent", harness="openhood", prompt="x")
    )

    (record,) = calls(fakes)
    assert not Path(record["cwd"]).exists()


async def test_worktree_is_removed_after_the_sub_agent_is_stopped(
    fakes: Path, git_project: Path, tmp_path: Path
) -> None:
    tools = registry(git_project, worktrees=True)
    started = await tools.execute(call("agent", harness="openhood", prompt="hang", background=True))
    pid_file = tmp_path / "child.pid"
    await wait_for(pid_file)
    (record,) = calls(fakes)
    worktree = Path(record["cwd"])
    assert worktree.exists()

    await tools.call(call("agent_stop", agent_id=started.details["agent_id"]))

    deadline = time.monotonic() + 5
    while worktree.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not worktree.exists()
