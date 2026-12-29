"""What a crew part may do: the role policy, the flags that carry it, the ways round it.

Children are stand-ins: a script, or the real command line with a scripted model. No network."""

import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from openhood.cli import app as cli
from openhood.core import project_context
from openhood.core.agent import Agent
from openhood.core.anatomy import (
    Anatomy,
    crew_anatomy,
    get_preset,
    researcher_has_web,
)
from openhood.core.checkpoints import Checkpoints
from openhood.core.events import Event, HarnessIntervened, SubagentPart, TaskStarted, ToolFinished
from openhood.core.hooks import HookCommand, HookRule, Hooks
from openhood.core.permissions import Decision, PermissionManager, PermissionMode, RolePolicy
from openhood.core.session_log import SessionLogger, part_identity, read_session
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools import subagent_harnesses
from openhood.tools.paths import find_rg
from openhood.tools.subagent import AGENT_DEPTH_ENV, AGENT_ROLE_ENV, CREW, PartIdentity

pytestmark = pytest.mark.anyio

WRITES = frozenset({"write_file", "edit_file", "delete_file"})
READERS = ("researcher", "designer", "reviewer")
CREW_ON = "files+subagents+model_roles"


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=json.dumps(arguments))


def manager(root: Path, role: str, writes: frozenset[str] = WRITES) -> PermissionManager:
    """The most a user can grant: bypass mode and a session grant for every tool."""
    tools = get_preset("full").tool_registry(root)
    made = PermissionManager(root, tools, PermissionMode.BYPASS, RolePolicy(role, writes))
    for spec in tools.specs():
        made.grant(spec.name)
    return made


# ---------------------------------------------------------------- the table


@pytest.mark.parametrize("role", CREW)
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("bash", {"command": "echo hi"}),
        ("job_stop", {"job_id": "j1"}),
        ("fetch_url", {"url": "https://example.com"}),
    ],
)
def test_no_role_runs_commands_or_uses_the_network(
    tmp_path: Path, role: str, name: str, arguments: dict[str, object]
) -> None:
    made = manager(tmp_path, role, WRITES | {"bash", "job_stop", "fetch_url"})
    assert made.decide(call(name, **arguments)) is Decision.DENY
    assert made.policy(name) is Decision.DENY


@pytest.mark.parametrize("role", READERS)
def test_only_the_worker_writes(tmp_path: Path, role: str) -> None:
    made = manager(tmp_path, role)
    for name in WRITES:
        assert made.decide(call(name, path="a.txt", content="x")) is Decision.DENY
    assert made.decide(call("read_file", path="a.txt")) is Decision.ALLOW


def test_every_role_reads_inside_the_project_only(tmp_path: Path) -> None:
    for role in CREW:
        made = manager(tmp_path, role)
        assert not made.bypass
        assert made.decide(call("search", pattern="x")) is Decision.ALLOW
        assert made.decide(call("read_file", path="../secret.txt")) is Decision.DENY


@pytest.mark.parametrize(
    "path", ["a.txt", "src/new/b.py", ".env.example", ".github/x.yml", "run.sh"]
)
def test_the_worker_writes_ordinary_project_files(tmp_path: Path, path: str) -> None:
    made = manager(tmp_path, "worker")
    assert made.decide(call("write_file", path=path, content="x")) is Decision.ALLOW


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        ".git/hooks/pre-commit",
        ".GIT/config",
        "sub/.git",
        ".git./config",
        ".git /config",
        "GIT~1/config",
        ".openhood/settings.json",
        ".claude/settings.json",
        ".agents/skills/x/SKILL.md",
        "AGENTS.md",
        "docs/claude.md",
        ".env",
        ".ENV",
        ".env.",
        ".env.local",
        "conf/.env.production",
        ".env::$DATA",
        "keys/server.pem",
        "id_ed25519",
        ".ssh/config",
        "auth.json",
        ".npmrc",
        "git.exe",
        "tools/rg.COM",
        ".",
        "a\u0000b",
    ],
)
def test_the_worker_is_refused_everywhere_else(tmp_path: Path, path: str) -> None:
    made = manager(tmp_path, "worker")
    assert made.decide(call("write_file", path=path, content="x")) is Decision.DENY
    assert made.decide(call("delete_file", path=path)) is Decision.DENY


def test_a_write_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    made = manager(tmp_path, "worker")
    broken = ToolCall(id="1", name="write_file", arguments='{"path": 7')
    assert made.decide(broken) is Decision.DENY


def test_links_that_lead_out_or_into_a_protected_folder_are_refused(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    root, outside = tmp_path / "proje", tmp_path / "dis"
    (root / ".git").mkdir(parents=True)
    outside.mkdir()
    (root / "src").mkdir()
    dir_link(outside, root / "out")
    dir_link(root / ".git", root / "meta")
    dir_link(root / "src", root / "lib")
    made = manager(root, "worker")
    for path in ("out/x.txt", "meta/config"):
        assert made.decide(call("write_file", path=path, content="x")) is Decision.DENY
    assert made.decide(call("delete_file", path="out")) is Decision.DENY
    assert made.decide(call("write_file", path="lib/x.py", content="x")) is Decision.ALLOW


def test_the_worker_gets_only_the_write_tools_it_was_given(tmp_path: Path) -> None:
    made = manager(tmp_path, "worker", frozenset({"edit_file"}))
    assert made.decide(call("write_file", path="a.txt", content="x")) is Decision.DENY
    edit = call("edit_file", path="a.txt", old_text="a", new_text="b")
    assert made.policy("edit_file") is Decision.ALLOW
    assert made.decide(edit) in (Decision.ALLOW, Decision.DENY)  # by its arguments
    assert manager(tmp_path, "worker", frozenset()).policy("edit_file") is Decision.DENY


# ---------------------------------------------------------------- the layers of a part


@pytest.mark.parametrize(
    "saved", ["raw", "files", "bash", "full", "full+hooks+design_guide+skills"]
)
@pytest.mark.parametrize("role", CREW)
def test_a_parts_tools_come_from_its_role(tmp_path: Path, saved: str, role: str) -> None:
    part = crew_anatomy(get_preset(saved), RolePolicy(role, WRITES))
    assert not part.save_code_blocks and part.prompt == "agent"
    assert not (part.hooks or part.design_guide or part.subagents or part.ask_user)
    assert part.skills == (saved not in ("files", "bash", "full"))  # raw: the product default
    names = {s.name for s in part.tool_registry(tmp_path).specs()}
    assert (names & WRITES) == (WRITES if role == "worker" else frozenset())
    assert {"read_file", "search"} <= names
    assert not names & {"bash", "job_output", "job_stop", "fetch_url", "agent"}
    assert get_preset(part.name).model_dump(exclude={"tools"}) == part.model_dump(exclude={"tools"})


@pytest.mark.parametrize(
    "saved", ["raw", "files", "bash", "full", "full+hooks+design_guide+skills", CREW_ON]
)
def test_the_researcher_part_has_no_web_tool_in_any_preset(saved: str) -> None:
    assert researcher_has_web(get_preset(saved)) is False


# ---------------------------------------------------------------- the leader's limits


def leader(
    root: Path,
    script: list[AssistantMessage],
    anatomy: str = CREW_ON,
    *,
    hooks: Hooks | None = None,
    checkpoints: Checkpoints | None = None,
) -> Agent:
    from openhood.tools.subagent import Launch

    layers = get_preset(anatomy)
    tools = layers.tool_registry(root, subagent_launch=lambda harness, role: Launch())
    return Agent(
        llm=ScriptedLLM(script),
        tools=tools,
        system_prompt="talimat",
        permissions=PermissionManager(root, tools),
        anatomy=layers,
        root=root,
        hooks=hooks,
        checkpoints=checkpoints,
    )


def writes_of(agent: Agent) -> frozenset[str]:
    return agent._worker_writes().tools  # pyright: ignore[reportPrivateUsage]


def test_a_worker_never_gets_more_than_its_leader(tmp_path: Path) -> None:
    agent = leader(tmp_path, [])
    assert writes_of(agent) == WRITES  # the leader would ask, the crew does not
    agent.unattended = True
    assert writes_of(agent) == frozenset()  # -p: nobody can say yes
    agent.permissions.grant("edit_file")
    assert writes_of(agent) == {"edit_file"}
    agent.permissions.mode = PermissionMode.BYPASS
    assert writes_of(agent) == WRITES

    read_only = Anatomy(name="oku", tools=("read_file",), subagents=True, model_roles=True)
    tools = read_only.tool_registry(tmp_path)
    reader = Agent(
        ScriptedLLM([]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools, PermissionMode.BYPASS),
        anatomy=read_only,
        root=tmp_path,
    )
    assert writes_of(reader) == frozenset()


def test_a_tool_the_users_hooks_check_is_not_handed_to_a_worker(tmp_path: Path) -> None:
    rule = HookRule("Write|delete_file", (HookCommand("exit 2"),))
    agent = leader(tmp_path, [], f"{CREW_ON}+hooks", hooks=Hooks(pre=(rule,)))
    assert writes_of(agent) == {"edit_file"}
    every = leader(tmp_path, [], f"{CREW_ON}+hooks", hooks=Hooks(pre=(HookRule("", ()),)))
    assert writes_of(every) == frozenset()


# ---------------------------------------------------------------- the question


def test_only_a_crew_launch_needs_no_question(tmp_path: Path) -> None:
    agent = leader(tmp_path, [])

    def asks(**arguments: object) -> bool:
        return agent.permissions.decide(call("agent", prompt="x", **arguments)) is Decision.ASK

    for role in CREW:
        assert not asks(role=role)
        assert not asks(role=role, background=True)
    assert asks(harness="claude")
    assert asks(live_id="proje-1234")
    assert asks(session_id="unknown")
    off = get_preset("files+subagents").tool_registry(tmp_path)
    assert PermissionManager(tmp_path, off).decide(call("agent", prompt="x")) is Decision.ASK


async def test_a_session_of_an_earlier_run_is_asked_about_and_keeps_its_role(
    child: Path, tmp_path: Path
) -> None:
    from openhood.tools.subagent import Launch

    old = PartIdentity("openhood", "reviewer", "openai", "gpt-6-luna", "low", own=False)
    tools = get_preset(CREW_ON).tool_registry(
        tmp_path,
        subagent_launch=lambda harness, role: Launch(),
        subagent_recall=lambda session_id: old if session_id == "old" else None,
    )
    follow = call("agent", prompt="x", session_id="old")
    assert PermissionManager(tmp_path, tools).decide(follow) is Decision.ASK
    assert tools.precheck(call("agent", prompt="x", session_id="old", role="worker"))
    assert tools.precheck(call("agent", prompt="x", session_id="strange"))
    assert tools.precheck(call("agent", prompt="x", harness="claude", role="reviewer"))
    assert tools.precheck(follow) is None
    await tools.call(follow)
    (argv,) = argvs(child)
    assert argv[-6:] == [
        "-m", "openai/gpt-6-luna", "--effort", "low", "--agent-role=reviewer", "--agent-writes="
    ]  # fmt: skip


# ---------------------------------------------------------------- the child's side


@pytest.fixture
def part_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proje"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv(AGENT_DEPTH_ENV, "1")
    monkeypatch.setenv(AGENT_ROLE_ENV, "worker")
    return root


def run_part(monkeypatch: pytest.MonkeyPatch, script: list[AssistantMessage], *flags: str) -> Any:
    monkeypatch.setattr(cli, "make_llm", lambda *args: ScriptedLLM(script))
    argv = ["--print=iş", "--output-format", "json", *flags]
    result = CliRunner().invoke(cli.app, argv)
    return result, json.loads(result.stdout) if result.stdout.startswith("{") else None


WIDER = ("--dangerously-skip-permissions", "--allow", "all", "--anatomy", "full")
WORKER = ("--agent-role=worker", "--agent-writes=write_file")


def test_user_flags_do_not_widen_a_part(part_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = [
        AssistantMessage(
            tool_calls=(
                call("write_file", path="a.txt", content="x"),
                call("write_file", path=".env", content="x"),
                call("write_file", path="../b.txt", content="x"),
                call("bash", command="echo x > c.txt"),
            )
        ),
        AssistantMessage(text="bitti"),
    ]
    _, data = run_part(monkeypatch, script, *WIDER, *WORKER)
    assert data["result"] == "bitti" and data["permission_denials"] == ["write_file"]  # .env
    assert sorted(p.name for p in part_env.iterdir()) == ["a.txt"]
    assert not (part_env.parent / "b.txt").exists()
    events = read_session(Path(data["log_path"]))
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert started.agent_role == "worker"


def test_a_raw_user_has_no_code_blocks_written_by_a_part(
    part_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(AGENT_ROLE_ENV, "reviewer")
    reply = AssistantMessage(text="```python evil.py\nprint(1)\n```")
    _, data = run_part(monkeypatch, [reply], "--anatomy", "raw", "--agent-role=reviewer")
    assert data["subtype"] == "success" and list(part_env.iterdir()) == []


@pytest.mark.parametrize(
    "flags",
    [
        (),  # lost
        ("--effort", "--agent-role=worker", "--agent-writes=write_file"),  # swallowed by a flag
        ("--agent-role=reviewer",),  # not the role it was started as
        ("--agent-role=boss",),
        ("--continue", *WORKER),  # the user's own latest conversation
    ],
)
def test_a_part_without_its_role_does_not_start(
    part_env: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    result, data = run_part(monkeypatch, [AssistantMessage(text="x")], *flags)
    assert result.exit_code == 2 and data is None


def test_a_part_stays_in_the_leaders_folder(
    part_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (part_env / ".git").mkdir()
    inner = part_env / "paket"
    inner.mkdir()
    monkeypatch.chdir(inner)  # the leader was opened on this folder of a bigger repository
    script = [
        AssistantMessage(tool_calls=(call("write_file", path="../x.txt", content="x"),)),
        AssistantMessage(text="bitti"),
    ]
    _, data = run_part(monkeypatch, script, *WORKER)
    assert data["result"] == "bitti" and not (part_env / "x.txt").exists()


def test_a_part_never_continues_a_conversation_of_the_user(
    part_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = [AssistantMessage(text="ok")]
    _, mine = run_part(monkeypatch, ok, *WORKER)
    _, again = run_part(monkeypatch, ok, "--session", mine["session_id"], *WORKER)
    assert again["subtype"] == "success"
    identity = part_identity(Path(mine["log_path"]))
    assert identity is not None and identity.agent_role == "worker"

    monkeypatch.delenv(AGENT_DEPTH_ENV)
    _, user = run_part(monkeypatch, ok)
    assert "agent_role" not in Path(user["log_path"]).read_text(encoding="utf-8")
    monkeypatch.setenv(AGENT_DEPTH_ENV, "1")
    _, refused = run_part(monkeypatch, ok, "--session", user["session_id"], *WORKER)
    assert refused["is_error"] and part_identity(Path(user["log_path"])) is None
    # a part the user went on with is the user's conversation from then on
    log = SessionLogger(Path(mine["log_path"]))
    log.write(TaskStarted(task="benim"))
    assert part_identity(log.path) is None


# ---------------------------------------------------------------- programs in the project


def test_a_program_file_in_the_project_is_never_taken_for_a_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", f"{os.pathsep}.{os.pathsep}{empty}")
    monkeypatch.setattr("sysconfig.get_path", lambda key: str(empty))
    for name in ("rg", "ctx", "claude"):
        for suffix in ("", ".cmd", ".bat"):
            (tmp_path / f"{name}{suffix}").write_text("echo x", encoding="utf-8")
            (tmp_path / f"{name}{suffix}").chmod(0o755)
    assert find_rg() is None
    assert project_context.ctx_command() is None
    with pytest.raises(Exception, match="claude"):
        subagent_harnesses.HARNESSES["claude"].command()


# ---------------------------------------------------------------- with a child process

CHILD = """\
import json, os, sys
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({"type": "result", "subtype": "success", "result": "ok", "session_id": "s1"}))
"""

# The real command line as the child, with a scripted model and its own home folder.
REAL_CHILD = """\
import json, sys
from pathlib import Path
from openhood.cli import app as cli
from openhood.core.config import Settings
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

home = Path(__file__).parent
cli.SESSIONS_HOME = home / "logs"
cli.load_settings = lambda: Settings(permission_mode="bypassPermissions", anatomy="full")
def call(i, path):
    arguments = json.dumps({"path": path, "content": "from the worker"})
    return ToolCall(id=f"w{i}", name="write_file", arguments=arguments)
read = ToolCall(id="r", name="read_file", arguments='{"path": "old.txt"}')
calls = tuple(call(i, p) for i, p in enumerate(["new.txt", "old.txt", ".env", ".git/config"]))
script = [
    AssistantMessage(tool_calls=(read,)),
    AssistantMessage(tool_calls=calls),
    AssistantMessage(text="yazdım"),
]
cli.make_llm = lambda *args: ScriptedLLM(script)
cli.main()
"""


@pytest.fixture
def child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", [sys.executable, str(script)])
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.jsonl"))
    monkeypatch.delenv(AGENT_DEPTH_ENV, raising=False)
    return tmp_path


def argvs(folder: Path) -> list[list[str]]:
    lines = (folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


async def test_a_workers_files_are_the_leaders_to_review_and_undo(
    child: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = child / "home"
    home.mkdir()
    (home / "real.py").write_text(REAL_CHILD, encoding="utf-8")
    command = [sys.executable, str(home / "real.py")]
    monkeypatch.setattr(subagent_harnesses, "OPENHOOD_COMMAND", command)
    root = child / "proje"
    root.mkdir()
    (root / "old.txt").write_text("önce", encoding="utf-8")
    points = Checkpoints(root)
    script = [
        AssistantMessage(tool_calls=(call("agent", prompt="yaz"),)),
        AssistantMessage(text="bitti"),
    ]
    events: list[Event] = [e async for e in leader(root, script, checkpoints=points).run("iş")]
    assert not any(e.kind == "permission_requested" for e in events)
    done = next(e for e in events if isinstance(e, ToolFinished))
    assert "permission_denials: write_file, write_file" in done.result.content
    assert (root / "new.txt").read_text(encoding="utf-8") == "from the worker"
    assert not (root / ".env").exists() and not (root / ".git").exists()
    changes = {(c.path, c.status) for c in await asyncio.to_thread(points.changes)}
    assert changes == {("new.txt", "A"), ("old.txt", "M")}
    await asyncio.to_thread(points.undo)
    assert not (root / "new.txt").exists()
    assert (root / "old.txt").read_text(encoding="utf-8") == "önce"


async def test_a_worker_of_a_run_that_may_not_write_says_so(child: Path) -> None:
    root = child / "proje"
    root.mkdir()
    agent = leader(
        root,
        [AssistantMessage(tool_calls=(call("agent", prompt="yaz"),)), AssistantMessage(text="x")],
    )
    agent.unattended = True
    events = [e async for e in agent.run("iş")]
    assert argvs(child)[0][-1] == "--agent-writes="
    note = next(e for e in events if isinstance(e, HarnessIntervened) and e.layer == "subagents")
    assert note.data is not None and note.data["code"] == "worker_read_only"
    done = next(e for e in events if isinstance(e, ToolFinished))
    assert "can only read" in done.result.content


async def test_a_claude_child_is_no_crew_member(
    child: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Fake(subagent_harnesses.ClaudeHarness):
        def command(self) -> list[str]:
            return [sys.executable, str(child / "child.py")]

    monkeypatch.setitem(subagent_harnesses.HARNESSES, "claude", Fake())
    script = [
        AssistantMessage(tool_calls=(call("agent", harness="claude", prompt="bak"),)),
        AssistantMessage(text="x"),
    ]
    agent = leader(child, script)
    agent.permissions.grant("agent")
    events = [e async for e in agent.run("iş")]
    assert not [a for a in argvs(child)[0] if a.startswith("--agent-")]
    assert {e.role for e in events if isinstance(e, SubagentPart)} == {"claude"}
