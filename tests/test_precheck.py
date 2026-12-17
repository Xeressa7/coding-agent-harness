"""A call the tool would refuse anyway is refused before the user is asked for permission."""

from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.events import Event, PermissionRequested, ToolFinished
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools.base import ToolRegistry
from openhood.tools.delete_file import DeleteFile
from openhood.tools.edit_file import EditFile
from openhood.tools.read_file import ReadFile
from openhood.tools.write_file import WriteFile

pytestmark = pytest.mark.anyio


def call_of(name: str, arguments: str) -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall(id="c1", name=name, arguments=arguments),))


def make_agent(root: Path, replies: list[AssistantMessage]) -> Agent:
    tools = ToolRegistry(
        [ReadFile(root=root), EditFile(root=root), WriteFile(root=root), DeleteFile(root=root)]
    )
    return Agent(
        ScriptedLLM([*replies, AssistantMessage(text="bitti")]),
        tools,
        system_prompt="talimat",
        permissions=PermissionManager(root, tools),
    )


async def run(agent: Agent) -> list[Event]:
    events: list[Event] = []
    async for event in agent.run("işi yap"):
        events.append(event)
    return events


def edit(path: str) -> AssistantMessage:
    arguments = f'{{"path": "{path}", "old_text": "a", "new_text": "b"}}'
    return call_of("edit_file", arguments)


async def test_edit_of_an_unread_file_is_refused_without_asking(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a\n")
    events = await run(make_agent(tmp_path, [edit("a.txt")]))

    assert not any(isinstance(e, PermissionRequested) for e in events)
    finished = next(e for e in events if isinstance(e, ToolFinished))
    assert finished.result.is_error and "read it with read_file" in finished.result.content
    assert (tmp_path / "a.txt").read_text() == "a\n"


async def test_edit_with_invalid_arguments_is_refused_without_asking(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a\n")
    events = await run(make_agent(tmp_path, [call_of("edit_file", '{"path": "a.txt"}')]))

    assert not any(isinstance(e, PermissionRequested) for e in events)
    finished = next(e for e in events if isinstance(e, ToolFinished))
    assert finished.result.is_error and "Invalid arguments" in finished.result.content


async def test_write_over_an_unread_file_and_delete_of_a_missing_file_do_not_ask(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("var\n")
    overwrite = call_of("write_file", '{"path": "a.txt", "content": "x"}')
    delete = call_of("delete_file", '{"path": "yok.txt"}')
    events = await run(make_agent(tmp_path, [overwrite, delete]))

    assert not any(isinstance(e, PermissionRequested) for e in events)
    errors = [e.result.content for e in events if isinstance(e, ToolFinished)]
    assert len(errors) == 2 and all(e for e in errors)
    assert (tmp_path / "a.txt").read_text() == "var\n"


async def test_a_valid_edit_after_reading_still_asks(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a\n")
    read = call_of("read_file", '{"path": "a.txt"}')
    agent = make_agent(tmp_path, [read, edit("a.txt")])
    stream = agent.run("işi yap")
    asked: list[PermissionRequested] = []
    send: bool | None = None
    try:
        while True:
            event = await stream.asend(send)
            send = None
            if isinstance(event, PermissionRequested):
                asked.append(event)
                send = True
    except StopAsyncIteration:
        pass
    assert len(asked) == 1 and (tmp_path / "a.txt").read_text() == "b\n"


async def test_repeated_refused_edits_still_trigger_the_loop_guard(tmp_path: Path) -> None:
    from openhood.core.anatomy import Anatomy
    from openhood.core.events import HarnessIntervened

    (tmp_path / "a.txt").write_text("a\n")
    replies = [
        call_of("edit_file", f'{{"path": "a.txt", "old_text": "a", "new_text": "b{i}"}}')
        for i in range(6)
    ]
    tools = ToolRegistry([ReadFile(root=tmp_path), EditFile(root=tmp_path)])
    agent = Agent(
        ScriptedLLM([*replies, AssistantMessage(text="bitti")]),
        tools,
        system_prompt="talimat",
        permissions=PermissionManager(tmp_path, tools),
        anatomy=Anatomy(name="x", loop_guard=True),
    )
    events = await run(agent)
    assert any(isinstance(e, HarnessIntervened) and e.layer == "loop_guard" for e in events)


async def test_a_nul_byte_path_does_not_crash_the_turn(tmp_path: Path) -> None:
    from openhood.core.permissions import PermissionMode

    nul = call_of("edit_file", '{"path": "a\\u0000b", "old_text": "a", "new_text": "b"}')
    for mode in (PermissionMode.DEFAULT, PermissionMode.BYPASS):
        agent = make_agent(tmp_path, [nul])
        agent.permissions.mode = mode
        events = await run(agent)
        finished = next(e for e in events if isinstance(e, ToolFinished))
        assert finished.result.is_error
