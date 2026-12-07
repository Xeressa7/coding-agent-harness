"""Environment section: cwd, OS, shell, git snapshot, date and model, appended once per session."""

import subprocess
from datetime import date
from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.environment import GitSnapshot, environment_text, parse_status
from openhood.core.events import ContextAssembled, Event, TaskStarted
from openhood.core.instructions import build_instructions, language_line
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, SystemMessage

pytestmark = pytest.mark.anyio


def test_status_header_gives_branch_and_changed_paths() -> None:
    assert parse_status("## main...origin/main [ahead 1]\n M a.py\n?? b.py\n") == GitSnapshot(
        "main", 2
    )
    assert parse_status("## feat/x\n") == GitSnapshot("feat/x", 0)
    assert parse_status("## HEAD (no branch)\n") == GitSnapshot("HEAD (detached)", 0)
    assert parse_status("## No commits yet on trunk\n?? a\n") == GitSnapshot("trunk", 1)
    assert parse_status("") is None and parse_status("fatal: nope") is None


def test_text_names_shell_git_date_and_model(tmp_path: Path) -> None:
    text = environment_text(
        tmp_path,
        model="opencode-go/glm-5.3",
        today=date(2026, 12, 7),
        git=GitSnapshot("main", 3),
        has_shell=True,
        windows=True,
    )
    assert f"Working directory: {tmp_path}" in text
    assert "Git for Windows" in text and "not PowerShell" in text
    assert "Today's date: 2026-12-07" in text and "Model: opencode-go/glm-5.3" in text
    # Stable lines first, the volatile git snapshot last.
    assert text.splitlines()[-1].startswith("- Git repository: yes, branch main, 3 paths")

    plain = environment_text(
        tmp_path, model=None, today=date(2026, 12, 7), git=None, has_shell=False, windows=False
    )
    assert "Shell" not in plain and "Model" not in plain
    assert plain.splitlines()[-1] == "- Git repository: no"


async def session(root: Path, name: str) -> tuple[Agent, list[Event]]:
    anatomy = get_preset(name)
    tools = anatomy.tool_registry(root)
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam")]),
        tools,
        build_instructions(anatomy, "Turkish"),
        permissions=PermissionManager(root, tools),
        anatomy=anatomy,
        root=root,
        model_label="m-1",
    )
    return agent, [event async for event in agent.run("selam")]


async def test_section_sits_before_the_language_line_and_reads_the_repository(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", "-b", "work"], cwd=tmp_path, check=True)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")

    agent, events = await session(tmp_path, "bash")

    system = next(e for e in events if isinstance(e, ContextAssembled)).messages[0]
    assert isinstance(system, SystemMessage)
    text = system.text
    assert text.endswith(language_line("Turkish"))
    assert "# Environment" in text and "branch work, 1 paths with uncommitted" in text
    assert date.today().isoformat() in text and "Model: m-1" in text
    assert text.index("# Environment") < text.index(language_line("Turkish"))
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert [s.kind for s in started.instructions] == ["base", "env", "language"]
    assert agent.instructions.text() == text


async def test_layer_off_adds_nothing_and_the_fingerprint_ignores_it(tmp_path: Path) -> None:
    on, _ = await session(tmp_path, "bash")
    off, events = await session(tmp_path, "bash-environment")

    assert "# Environment" not in off.instructions.text()
    assert on.fingerprint == off.fingerprint
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert [s.kind for s in started.instructions] == ["base", "language"]


async def test_a_directory_outside_a_repository_says_so(tmp_path: Path) -> None:
    agent, _ = await session(tmp_path, "files")

    assert "- Git repository: no" in agent.instructions.text()
    assert "Shell" not in agent.instructions.text()  # files has no shell tool
