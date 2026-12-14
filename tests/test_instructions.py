"""Talimat birleştirici: adlı bölümler, sabit sıra, çerçeveli proje bölümü, turun kaydı."""

from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import ContextAssembled, Event, TaskStarted
from openhood.core.instructions import (
    Instructions,
    Section,
    build_instructions,
    language_line,
    project_section,
)
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, SystemMessage

pytestmark = pytest.mark.anyio


def test_sections_are_named_and_ordered_base_layers_language() -> None:
    built = build_instructions(get_preset("bash+tool_guidance+narrow_scope"), "Turkish")

    assert [(s.kind, s.name) for s in built.sections] == [
        ("base", "system.md"),
        ("layer", "narrow_scope"),
        ("language", "Turkish"),
    ]
    assert built.text().endswith(language_line("Turkish"))


def test_language_stays_last_when_project_sections_are_added() -> None:
    built = build_instructions(get_preset("bash"), "Turkish").add(
        project_section("AGENTS.md", "Use tabs."),
        Section(kind="skills", name="skills", source="skills", text="# Skills"),
    )

    kinds = [s.kind for s in built.sections]
    assert kinds == ["base", "project", "skills", "language"]
    assert built.text().endswith(language_line("Turkish"))


def test_project_file_is_framed_apart_from_the_base_behaviour() -> None:
    section = project_section("AGENTS.md → CLAUDE.md", "Use tabs.")

    assert section.text.startswith("# Project instructions (AGENTS.md → CLAUDE.md)")
    assert "not from the user's message" in section.text
    assert "does not replace what the user asked for" in section.text
    assert section.text.endswith("Use tabs.") and section.name == "AGENTS.md"


def test_summary_records_name_source_and_size_not_the_text() -> None:
    [info] = Instructions.plain("talimat").summary()
    assert (info.kind, info.name, info.source, info.chars) == ("base", "custom", "caller", 7)
    assert "text" not in info.model_dump()


async def run(root: Path, instructions: Instructions | str) -> tuple[Agent, list[Event]]:
    anatomy = get_preset("files")
    tools = anatomy.tool_registry(root)
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="bitti")]),
        tools,
        instructions,
        permissions=PermissionManager(root, tools),
        anatomy=anatomy,
        root=root,
    )
    return agent, [event async for event in agent.run("check")]


async def test_turn_record_lists_every_section_sent_including_the_project_file(
    tmp_path: Path,
) -> None:
    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    built = build_instructions(get_preset("files"), "Turkish")

    agent, events = await run(tmp_path, built)

    [started] = [e for e in events if isinstance(e, TaskStarted)]
    assert [s.kind for s in started.instructions] == ["base", "project", "env", "language"]
    assert events[0] is started  # proje bölümü kurulsa da tur TaskStarted ile başlar
    first = next(e for e in events if isinstance(e, ContextAssembled))
    assert isinstance(first.messages[0], SystemMessage)
    assert first.messages[0].text == agent.instructions.text()
    assert first.messages[0].text.endswith(language_line("Turkish"))


async def test_fingerprint_ignores_the_project_file(tmp_path: Path) -> None:
    built = build_instructions(get_preset("files"))
    bare, _ = await run(tmp_path, built)
    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    with_project, _ = await run(tmp_path, built)

    assert bare.fingerprint == with_project.fingerprint


def test_old_records_without_sections_still_load() -> None:
    old = TaskStarted.model_validate({"task": "x", "timestamp": "2026-11-01T00:00:00Z"})
    assert old.instructions == ()


def test_new_base_teaches_intent_and_effort_and_minimal_arm_keeps_the_old_text() -> None:
    new = build_instructions(get_preset("bash"))
    old = build_instructions(get_preset("bash+minimal_prompt"))

    assert new.sections[0].name == "system.md" and old.sections[0].name == "minimal.md"
    headings = (
        "## Understand the request",
        "## Workflow",
        "## Persistence",
        "## Tools",
        "## Reply",
    )
    for heading in headings:
        assert heading in new.text() and heading not in old.text()
    assert old.text().startswith("You are a coding agent working in a software project.")
    # Katman yalnız tabanı değiştirir: araçlar ve dil satırı aynı.
    assert old.sections[1:] == new.sections[1:]
    assert get_preset("raw+minimal_prompt").prompt == "raw"
    assert build_instructions(get_preset("raw+minimal_prompt")).sections[0].name == "raw.md"


def test_style_section_sits_between_layers_and_language() -> None:
    built = build_instructions(get_preset("bash+narrow_scope"), "Turkish", "explanatory")
    assert [s.kind for s in built.sections] == ["base", "layer", "style", "language"]
    assert built.sections[2].source == "prompts/styles/explanatory.md"
    assert "<!--" not in built.text()

    for style in (None, "default", "uydurma"):
        plain = build_instructions(get_preset("bash"), None, style)
        assert "style" not in [s.kind for s in plain.sections]


def test_style_reminder_is_the_last_line_only_when_a_style_is_set() -> None:
    anatomy = get_preset("bash")
    styled = build_instructions(anatomy, "Turkish", "concise").text()
    assert styled.rstrip().endswith("keep the final report short (see Response style).")
    for style in (None, "default"):
        assert "Response style:" not in build_instructions(anatomy, "Turkish", style).text()


def test_base_covers_workflow_persistence_tools_code_git_and_untrusted_data() -> None:
    raw = build_instructions(get_preset("bash")).text()
    text = " ".join(raw.split())  # the file wraps lines

    for needle in (
        "update_plan",  # workflow: plan step
        "Keep going until the task is done",  # persistence
        "together in one step",  # parallel independent calls
        "dedicated file tools",  # specialised tools over the shell
        "untrusted",  # tool output and file content are data
        "Never revert",  # changes the agent did not make
        "git reset --hard",
        "Do not commit",
        "`path:line`",
        "Do not invent",
    ):
        assert needle in text, needle
    # Tool names stay generic: the tool set differs by anatomy (and by release).
    assert not {"read_file", "write_file", "edit_file", "list_dir", "bash"} & set(text.split())
    assert len(raw) < 6_500  # tight: about 1,500 tokens at most
