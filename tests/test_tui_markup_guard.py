"""Dynamic text (commands, output, errors, diffs, names) is never read as Textual markup.

A bash command or a tool result may hold any bracket sequence; each widget that shows one must
draw it as written and never raise while rendering.
"""

# pyright: reportPrivateUsage=false
# (these tests look inside the app on purpose)

import json
from pathlib import Path

import pytest
from test_tui import make_app
from textual.dom import DOMNode
from textual.pilot import Pilot
from textual.widgets import Static

from openhood.cli.tui import ErrorCard, HarnessApp, ToolRow
from openhood.core.permissions import PermissionMode
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools.file_state import FileTracker

pytestmark = pytest.mark.anyio

NASTY = [
    "[bold",
    "[/usr",
    "[red]x",
    "\x1b[31mred",
    "\\[",
    "[/]",
    "[$error]boom[/]",
    "a\\",
    "[link=x]",
]


def shown(root: DOMNode) -> str:
    """Plain text of every Static under `root` (collapsible titles included); a render error
    fails the test."""
    texts: list[str] = []
    for widget in root.query("*"):
        if isinstance(widget, Static):
            visual = widget.render()
            texts.append(getattr(visual, "plain", str(visual)))
    return bare("\n".join(texts))


async def settle(pilot: Pilot[None], rounds: int = 20) -> None:
    for _ in range(rounds):
        await pilot.pause()


def bare(text: str) -> str:
    return text.replace("\x1b", "")  # control characters are dropped, never drawn


@pytest.mark.parametrize("bad", NASTY)
async def test_tool_rows_diff_and_permission_block_show_brackets_as_written(
    tmp_path: Path, bad: str
) -> None:
    (tmp_path / "ex.py").write_text("a = 1\nc = 3\n")
    edit = {"path": "ex.py", "old_text": "c = 3", "new_text": f"c = '{bad}'"}
    calls = (
        ToolCall(id="1", name="bash", arguments=json.dumps({"command": f'echo "{bad}"'})),
        ToolCall(id="2", name="read_file", arguments=json.dumps({"path": f"x{bad}.txt"})),
        ToolCall(id="3", name="edit_file", arguments=json.dumps(edit)),
        ToolCall(
            id="4",
            name="write_file",
            arguments=json.dumps({"path": "w.txt", "content": f"{bad}\nline"}),
        ),
    )
    replies = [
        AssistantMessage(text=f"yanıt {bad}", tool_calls=calls),
        AssistantMessage(text=f"son {bad}"),
    ]
    app = make_app(ScriptedLLM(replies), tmp_path, anatomy="bash+tool_guidance")
    FileTracker.for_root(tmp_path).record((tmp_path / "ex.py").resolve())
    in_block = ""
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("başla")
        for step in range(400):
            await pilot.pause()
            block = app.permission_block
            if block is not None:
                await pilot.pause()
                in_block += shown(block)
                block.choose("always")
            if not app.busy and step > 5:
                break
        await settle(pilot)
        assert not app.turn_failed, app._turn_error
        for row in app.query(ToolRow):
            row.collapsed = False
        await settle(pilot)
        assert bare(f'echo "{bad}"') in shown(app)
    assert bare(f"c = '{bad}'") in in_block or bare(f"{bad}") in in_block


@pytest.mark.parametrize("bad", NASTY)
async def test_error_card_note_flow_and_toasts_show_brackets_as_written(
    tmp_path: Path, bad: str
) -> None:
    app: HarnessApp = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.show_turn_error(RuntimeError(f"dosya {bad} yok"))
        await app.show_turn_note("!", bad, state="warn")
        await app.add_flow(f"? {bad}")
        app.notice(f"hata {bad}")
        await settle(pilot)
        assert bare(f"dosya {bad} yok") in shown(app)
        assert app.query(ErrorCard)


async def test_bash_output_ending_in_a_slash_bracket_does_not_crash_the_app(
    tmp_path: Path,
) -> None:
    call = ToolCall(id="1", name="bash", arguments=json.dumps({"command": "printf '\\133/usr'"}))
    replies = [AssistantMessage(text="", tool_calls=(call,)), AssistantMessage(text="bitti")]
    app = make_app(
        ScriptedLLM(replies),
        tmp_path,
        anatomy="bash+tool_guidance",
        permission_mode=PermissionMode.BYPASS,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("başla")
        await settle(pilot, 60)
        app.query_one(ToolRow).collapsed = False
        await settle(pilot)
        assert app.is_running and "[/usr" in shown(app)
