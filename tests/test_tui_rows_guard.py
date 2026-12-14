"""Transcript rows and the permission block at small sizes: the full bash command on Ctrl+O, a
chat free of the `:last-child` rule that made every mount restyle all siblings, answers that stay
inside a small terminal."""

import asyncio
import json
from pathlib import Path

import pytest
from test_tui import layout_settled, make_app, open_dialog, until
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli.tool_rows import full_command
from openhood.cli.tui import ChatMessage, ToolRow
from openhood.cli.tui.permission import PermissionOption
from openhood.core.permissions import PermissionMode
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

pytestmark = pytest.mark.anyio

LONG = "echo " + "uzun-bir-argüman " * 8 + "&& echo bitti"
LONG_READ = (
    "grep -rn " + "uzun-bir-argüman " * 8 + "src tests"
)  # a read-only command: an exploration row


def bash(command: str) -> ToolCall:
    return ToolCall(id="b1", name="bash", arguments=json.dumps({"command": command}))


def test_full_command_only_when_the_row_label_cuts_it() -> None:
    root = Path("/work/proj")
    assert full_command(bash("ls -la"), root) == ""
    assert full_command(bash(LONG), root) == LONG
    assert full_command(bash("cd /work/proj && " + LONG), root) == LONG  # the cd prefix stays out
    assert full_command(bash("echo a\necho b"), root) == "echo a\necho b"  # heredoc-like
    assert full_command(ToolCall(id="r", name="read_file", arguments="{}"), root) == ""


@pytest.mark.parametrize("command", [LONG, LONG_READ], ids=["write-capable", "read-only"])
async def test_ctrl_o_shows_the_whole_bash_command_with_its_output(
    tmp_path: Path, command: str
) -> None:
    replies = [
        AssistantMessage(text="", tool_calls=(bash(command),)),
        AssistantMessage(text="bitti"),
    ]
    app = make_app(
        ScriptedLLM(replies),
        tmp_path,
        anatomy="bash+tool_guidance",
        permission_mode=PermissionMode.BYPASS,
    )
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("başla")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy and bool(app.query(ToolRow)), "the tool row")
        row = app.query_one(ToolRow)
        await until(pilot, lambda: row.expandable and row.collapsed, "the row to be expandable")
        assert command not in row.plain  # the row label is cut
        await pilot.press("ctrl+o")
        await until(pilot, lambda: not row.collapsed, "the row to expand")
        body = "\n".join(str(w.render()) for w in row.query(Static) if "tool-detail" in w.classes)
        assert command in body  # the whole command heads the expanded body


async def test_the_last_block_of_a_reply_has_no_blank_line_below_it(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        message = ChatMessage("Ajan", "ilk paragraf\n\nikinci paragraf\n\nüçüncü paragraf")
        await app.query_one("#conversation").mount(message)
        await until(pilot, lambda: len(message.markdown.children) == 3, "the three blocks")
        await layout_settled(app, pilot)
        blocks = list(message.markdown.children)
        assert len(blocks) == 3
        assert [b.styles.margin.bottom for b in blocks] == [1, 1, 0]
        await message.append_delta("\n\ndördüncü")  # streaming: the tail moves to the new block
        await message.close_stream()
        await until(pilot, lambda: len(message.markdown.children) == 4, "the fourth block")
        await layout_settled(app, pilot)
        blocks = list(message.markdown.children)
        assert blocks[-1].styles.margin.bottom == 0 and blocks[-2].styles.margin.bottom == 1


def test_the_stylesheet_has_no_structural_pseudo_class_on_the_chat() -> None:
    css = (Path(copy.__file__).parent / "tui" / "tui.tcss").read_text(encoding="utf-8")
    assert ":last-child" not in css and ":first-child" not in css and ":nth-" not in css


@pytest.mark.parametrize("size", [(60, 16), (40, 12)])
async def test_permission_answers_stay_inside_a_small_terminal(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    call = ToolCall(
        id="e1", name="edit_file", arguments=json.dumps({"path": "a.py", "old_text": "x"})
    )
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=size) as pilot:
        asking = asyncio.create_task(app.ask_permission(call, "a.py"))
        block = await open_dialog(app, pilot)
        await layout_settled(app, pilot)
        for option in block.query(PermissionOption):
            region = option.region
            assert region.right <= size[0] and region.bottom <= size[1] and region.height > 0
        warned = block.query_one("#permission-small").display
        assert warned == (size == (40, 12))  # a plain warning below the supported size only
        block.choose("deny")
        assert await asking == "deny"
