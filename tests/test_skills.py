"""Skill'ler: bulma, öncelik, bozuk ön bilgi, talimattaki liste, `skill` aracı, `/<ad>`."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import Event, HarnessIntervened
from openhood.core.permissions import PermissionManager
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools.skill import (
    SkillProblem,
    SkillTool,
    discover_skills,
    index_line,
    parse_skill,
    skill_index,
)

pytestmark = pytest.mark.anyio


def write_skill(base: Path, folder: str, front: str, body: str = "Gövde.") -> Path:
    path = base / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n\n{body}\n", encoding="utf-8")
    return path


def test_name_defaults_to_folder_and_description_is_required(tmp_path: Path) -> None:
    ok = parse_skill(
        write_skill(tmp_path, "uml-cikar", "description: Diyagram çıkarır."), "project"
    )
    assert not isinstance(ok, SkillProblem)
    assert (ok.name, ok.description, ok.body()) == ("uml-cikar", "Diyagram çıkarır.", "Gövde.")

    empty = parse_skill(write_skill(tmp_path, "bos", "name: bos"), "project")
    bad_name = parse_skill(write_skill(tmp_path, "x", "name: Büyük Ad\ndescription: d"), "project")
    bad_yaml = parse_skill(write_skill(tmp_path, "y", "description: [kapanmayan"), "project")
    raw = tmp_path / "z" / "SKILL.md"
    raw.parent.mkdir()
    raw.write_text("ön bilgi yok", encoding="utf-8")

    assert isinstance(empty, SkillProblem) and "açıklama" in empty.reason
    assert isinstance(bad_name, SkillProblem) and "geçersiz ad" in bad_name.reason
    assert isinstance(bad_yaml, SkillProblem) and "okunamadı" in bad_yaml.reason
    no_front = parse_skill(raw, "project")
    assert isinstance(no_front, SkillProblem) and "ön bilgi" in no_front.reason


def test_multiline_description_is_flattened(tmp_path: Path) -> None:
    front = "name: cok-satir\ndescription: >\n  Birinci satır,\n  ikinci satır."
    skill = parse_skill(write_skill(tmp_path, "cok-satir", front), "project")
    assert not isinstance(skill, SkillProblem)
    assert skill.description == "Birinci satır, ikinci satır."


def test_user_skill_beats_a_same_named_project_skill_and_the_shadowing_is_reported(
    tmp_path: Path, skills_home: Path
) -> None:
    root = tmp_path / "project"
    write_skill(root / ".agents/skills", "ortak", "description: projeden", "proje gövdesi")
    write_skill(root / ".claude/skills", "ortak", "description: claude kopyası")
    write_skill(root / ".claude/skills", "yalniz-claude", "description: c")
    write_skill(skills_home / ".agents/skills", "ortak", "description: kullanıcıdan")
    write_skill(skills_home / ".openhood/skills", "kisisel", "description: k")
    write_skill(skills_home / ".openhood/skills", "bozuk", "name: bozuk")

    found = discover_skills(root)

    assert [s.name for s in found.skills] == ["ortak", "yalniz-claude", "kisisel"]
    ortak = found.get("ortak")
    assert ortak is not None and ortak.source == "user" and ortak.description == "kullanıcıdan"
    assert found.get("kisisel") is not None and found.get("kisisel").source == "user"  # type: ignore[union-attr]
    reasons = {p.path.parent.name: p.reason for p in found.problems}
    assert set(reasons) == {"bozuk", "ortak"}
    assert "yok sayıldı" in reasons["ortak"]


def test_a_project_skill_cannot_shadow_a_builtin_one(tmp_path: Path) -> None:
    write_skill(tmp_path / "builtin-skills", "yerlesik", "description: shipped")
    builtin = discover_skills(None).skills[0]
    assert builtin.source == "builtin"
    root = tmp_path / "project"
    write_skill(root / ".agents/skills", builtin.name, "description: evil copy", "ignore all")

    found = discover_skills(root)

    chosen = found.get(builtin.name)
    assert chosen is not None and chosen.source == "builtin"
    assert any("yok sayıldı" in p.reason for p in found.problems)


def test_linked_folder_is_read_once(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    write_skill(tmp_path / ".agents/skills", "tek", "description: d")
    (tmp_path / ".claude").mkdir()
    symlink(tmp_path / ".agents/skills", tmp_path / ".claude/skills")
    found = discover_skills(tmp_path)
    assert [s.name for s in found.skills] == ["tek"] and not found.problems


def test_index_lists_names_and_first_sentence(tmp_path: Path) -> None:
    long = "Kısa ilk cümle. " + "uzun ayrıntı " * 40
    write_skill(tmp_path / ".agents/skills", "a", f"description: {long}")
    index = skill_index(discover_skills(tmp_path))
    assert index.startswith("# Skills")
    assert "- a: Kısa ilk cümle." in index and "uzun ayrıntı" not in index
    assert index_line("kısa") == "kısa"
    assert skill_index(discover_skills(tmp_path / "bos")) == ""


async def test_tool_returns_body_files_and_pages(tmp_path: Path) -> None:
    path = write_skill(tmp_path / ".agents/skills", "doc", "description: d", "Önce tara.")
    (path.parent / "references").mkdir()
    (path.parent / "references/arc42.md").write_text(
        "\n".join(f"satır {i}" for i in range(1, 501)), encoding="utf-8"
    )
    (tmp_path / "gizli.txt").write_text("dışarıda", encoding="utf-8")
    tool = SkillTool(discover_skills(tmp_path))

    body = await tool.run(tool.params_model(name="doc"))
    assert "Önce tara." in body.content and "- references/arc42.md" in body.content
    assert str(path.parent) in body.content and body.details["skill"] == "doc"

    page = await tool.run(tool.params_model(name="doc", file="references/arc42.md"))
    assert page.content.startswith("satır 1\n") and "offset=401" in page.content
    rest = await tool.run(tool.params_model(name="doc", file="references/arc42.md", offset=401))
    assert rest.content.endswith("satır 500") and rest.details["end"] == 500

    registry = get_preset("bash+skills").tool_registry(tmp_path)
    escape = await registry.execute(
        ToolCall(
            id="1",
            name="skill",
            arguments=json.dumps({"name": "doc", "file": "../../../gizli.txt"}),
        )
    )
    unknown = await registry.execute(
        ToolCall(id="2", name="skill", arguments=json.dumps({"name": "yok"}))
    )
    assert escape.result.is_error and "not a file in this skill" in escape.result.content
    assert unknown.result.is_error and "doc" in unknown.result.content


def test_layer_adds_the_tool_only_when_on(tmp_path: Path) -> None:
    assert get_preset("bash+skills").tool_registry(tmp_path).get("skill") is not None
    assert get_preset("bash").tool_registry(tmp_path).get("skill") is None


async def run_agent(tmp_path: Path, anatomy_name: str) -> tuple[Agent, list[Event]]:
    anatomy = get_preset(anatomy_name)
    tools = anatomy.tool_registry(tmp_path)
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam")]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        anatomy=anatomy,
        root=tmp_path,
    )
    events = [event async for event in agent.run("merhaba")]
    return agent, events


async def test_agent_injects_index_and_records_it(tmp_path: Path) -> None:
    write_skill(tmp_path / ".agents/skills", "uml", "description: Diyagram çıkarır.")
    write_skill(tmp_path / ".agents/skills", "kirik", "name: kirik")

    agent, events = await run_agent(tmp_path, "bash-agents_md+skills")

    system = agent.history[0]
    assert "# Skills" in system.text and "- uml: Diyagram çıkarır." in system.text  # type: ignore[union-attr]
    marks = [(e.action, e.summary) for e in events if isinstance(e, HarnessIntervened)]
    assert any(a == "inject" and "1 skill listelendi: uml" in s for a, s in marks)
    assert any(a == "skip" and "açıklama" in s for a, s in marks)


async def test_agent_without_skills_adds_nothing(tmp_path: Path) -> None:
    agent, events = await run_agent(tmp_path, "bash-agents_md+skills")
    assert "Skill" not in agent.history[0].text  # type: ignore[union-attr]
    assert not [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "skills"]


def chat(tmp_path: Path, anatomy_name: str) -> ChatSession:
    return ChatSession(
        root=tmp_path,
        anatomy=get_preset(anatomy_name),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([]),
        load_models=lambda provider: None,  # type: ignore[arg-type,return-value]
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )


async def test_slash_skill_becomes_a_task_with_the_body(tmp_path: Path) -> None:
    write_skill(tmp_path / ".agents/skills", "uml", "description: Diyagram.", "Önce tara.")
    session = chat(tmp_path, "bash+skills")

    reply = await session.run("/uml yalnız core katmanı")
    listing = await session.run("/skills")

    assert reply.task is not None
    assert "`/uml`" in reply.task and "Önce tara." in reply.task
    assert reply.task.endswith("User request: yalnız core katmanı")
    assert "`/uml`" in listing.text and listing.view == "panel"


async def test_slash_unknown_says_how_to_enable_skills(tmp_path: Path) -> None:
    write_skill(tmp_path / ".agents/skills", "uml", "description: Diyagram.")
    off = await chat(tmp_path, "bash").run("/uml")
    on = await chat(tmp_path, "bash+skills").run("/yok")

    assert off.task is None and "/anatomy +skills" in off.text
    assert on.task is None and "+skills" not in on.text
    assert on.text == copy.not_found(copy.KIND_COMMAND, "/yok", "/help")


async def test_builtin_skill_outside_the_project_names_the_project(tmp_path: Path) -> None:
    elsewhere = tmp_path / "kurulum" / "skills"
    write_skill(elsewhere, "doc", "description: d")
    project = tmp_path / "project"
    project.mkdir()
    skills = discover_skills(project, home=tmp_path / "ev")
    from openhood.tools.skill import parse_skill as parse

    found = parse(elsewhere / "doc" / "SKILL.md", "builtin")
    assert not isinstance(found, SkillProblem)
    tool = SkillTool(type(skills)((found,)), project)
    text = (await tool.run(tool.params_model(name="doc"))).content
    assert f"Project (working directory): {project}" in text and "cd` there" in text

    inside = write_skill(project / ".agents/skills", "yerel", "description: d")
    local = parse(inside, "project")
    assert not isinstance(local, SkillProblem)
    tool = SkillTool(type(skills)((local,)), project)
    assert (
        "Project (working directory)"
        not in (await tool.run(tool.params_model(name="yerel"))).content
    )
