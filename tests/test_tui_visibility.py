"""What the default screen shows of the harness: layer notes, /context, /help, layer ids."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_tui import make_app, picker_app, until
from textual.containers import VerticalScroll
from textual.widgets import Static

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import COMMANDS, HELP
from openhood.cli.tui import InfoScreen, LayerScreen
from openhood.cli.tui.widgets import TurnNote
from openhood.core.events import HarnessIntervened
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage

pytestmark = pytest.mark.anyio


def intervened(layer: str, summary: str = "özet") -> HarnessIntervened:
    return HarnessIntervened(
        step=1, layer=layer, action="warn", summary=summary, timestamp=datetime.now(UTC)
    )


def notes(app: object) -> list[str]:
    return [n.plain for n in app.query(".harness-note")]  # type: ignore[attr-defined]


async def test_a_layer_intervention_shows_as_one_dim_line_in_the_chat(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.handle_event(intervened("loop_guard", "read_file art arda 3. kez"), [])
        await app.handle_event(intervened("checkpoint", "alındı"), [])  # state only: no line
        for quiet in ("retry", "output_limit", "output_spill", "step_limit"):
            await app.handle_event(intervened(quiet), [])  # flow panel only
        await until(pilot, lambda: len(notes(app)) == 1, "the intervention line")
        (line,) = notes(app)
        assert line.startswith(f"{g.INTERVENTION} {copy.APP_NAME} · ")
        assert copy.LAYER_TITLES["loop_guard"] in line and "art arda 3. kez" in line
        assert isinstance(app.query_one(".harness-note"), TurnNote)
        assert (
            app.query_one("#conversation", VerticalScroll)
            in app.query_one(".harness-note").ancestors
        )


def test_layer_names_agree_with_the_menu_titles() -> None:
    for layer, name in copy.LAYER_NAMES.items():
        if layer in copy.LAYER_TITLES:
            assert name == copy.LAYER_TITLES[layer], layer


async def test_context_lists_sections_tools_and_messages_with_shares(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([AssistantMessage(text="merhaba")]), tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("selam")
        await app.wait_turn()
        await until(pilot, lambda: not app.busy, "the turn to finish")
        reply = await app.session.run("/context")
        assert reply.view == "panel" and reply.title == copy.WINDOW_TITLES["/context"]
        text = reply.text
        assert copy.CONTEXT_TOKENS in text and copy.CONTEXT_SHARE in text and "%" in text
        assert copy.CONTEXT_INSTRUCTIONS in text and copy.CONTEXT_MESSAGES in text
        assert copy.context_tools(len(app.session.tools.specs())) in text
        assert copy.context_users(1) in text
        assert copy.CONTEXT_ESTIMATED in text  # the scripted model reports no counts
        await app.submit("/context")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the context window")


async def test_help_shows_one_line_per_command_and_fits_many_on_a_small_screen(
    tmp_path: Path,
) -> None:
    assert "| Komut" not in HELP and all(c.name in HELP for c in COMMANDS)
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await app.submit("/help")
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the help window")
        await pilot.pause(0.2)
        body = app.screen.query_one("#info-body")
        assert body.region.height >= 18  # one line per command: 18+ commands in view


async def test_layer_menu_detail_shows_the_layer_id(tmp_path: Path) -> None:
    app = picker_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await app.submit("/anatomy")
        await until(pilot, lambda: isinstance(app.screen, LayerScreen), "the layer window")
        screen = app.screen
        assert isinstance(screen, LayerScreen)
        await until(pilot, lambda: screen.current_row() is not None, "the cursor row")
        detail = str(screen.query_one("#layer-detail", Static).render())
        assert "context_prune" in detail and copy.LAYER_TITLES["context_prune"] in detail


async def test_welcome_shows_example_prompts(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)):
        welcome = str(app.query_one("#welcome", Static).render())
        assert copy.WELCOME_EXAMPLES_TITLE in welcome
        assert all(line in welcome for line in copy.WELCOME_EXAMPLES)


def test_context_text_gives_the_window_fill_and_marks_a_provider_count() -> None:
    from openhood.cli.context_view import context_text
    from openhood.core.instructions import Section
    from openhood.messages import SystemMessage, TokenUsage, UserMessage

    sections = [Section(kind="layer", name="tool_guidance", source="runtime", text="x" * 350)]
    history = [
        SystemMessage(text="x" * 350),
        UserMessage(text="soru"),
        AssistantMessage(text="cevap", usage=TokenUsage(input_tokens=5000, output_tokens=10)),
    ]
    text = context_text(sections, history, [], 100_000)
    assert copy.CONTEXT_COUNTED in text and "%5 " in text and "100k" in text
    assert "katman · tool_guidance" in text


async def test_loop_guard_block_reads_as_a_harness_intervention_not_a_failure(
    tmp_path: Path,
) -> None:
    import json

    from openhood.core.events import ToolFinished, ToolStarted
    from openhood.messages import ToolCall, ToolResult

    app = make_app(ScriptedLLM([]), tmp_path)
    call = ToolCall(id="c5", name="read_file", arguments=json.dumps({"path": "README.md"}))
    async with app.run_test(size=(100, 30)) as pilot:
        await app.handle_event(ToolStarted(call=call, category="read", summary="README.md"), [])
        outcome = copy.blocked_outcome(5)
        finished = ToolFinished(
            call=call,
            result=ToolResult(tool_call_id="c5", content="x", is_error=True),
            category="read",
            summary="README.md",
            details={"blocked": "loop_guard", "repeats": 5},
        )
        await app.handle_event(finished, [])
        await pilot.pause(0.2)
        rows = list(app.query("ToolLine, ToolRow"))
        shown = " ".join(str(r.render()) for r in rows)
        assert copy.TOOL_BLOCKED in shown and outcome in shown
        assert "Okuyamadı" not in shown and g.FAIL not in shown
        assert not any(r.has_class("tool-error") for r in rows)


async def test_info_window_colors_a_leading_warning_line(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.push_screen(InfoScreen("Başlık", f"{g.WARN} dikkat\n\ngövde"))
        await until(pilot, lambda: isinstance(app.screen, InfoScreen), "the window")
        assert [s.has_class("dialog-warning") for s in app.screen.query(Static)].count(True) == 1
    assert copy.split_warning("düz metin") == ("", "düz metin")


async def test_a_blocked_call_adds_no_second_harness_line_but_a_warning_does(
    tmp_path: Path,
) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await app.handle_event(intervened("loop_guard", "read_file art arda 3. kez"), [])
        block = HarnessIntervened(
            step=1, layer="loop_guard", action="block", summary="x", timestamp=datetime.now(UTC)
        )
        await app.handle_event(block, [])
        await pilot.pause(0.2)
        assert len(notes(app)) == 1 and "3. kez" in notes(app)[0]


def test_usage_errors_do_not_count_a_blocked_call() -> None:
    import json

    from openhood.cli.commands import usage_text
    from openhood.core.events import TaskStarted, ToolFinished
    from openhood.messages import ToolCall, ToolResult

    call = ToolCall(id="c", name="read_file", arguments=json.dumps({"path": "a"}))
    blocked = ToolFinished(
        call=call,
        result=ToolResult(tool_call_id="c", content="x", is_error=True),
        details={"blocked": "loop_guard"},
    )
    failed = blocked.model_copy(update={"details": {}})
    assert copy.usage_errors(1) not in usage_text([TaskStarted(task="t"), blocked])
    assert copy.usage_errors(1) in usage_text([TaskStarted(task="t"), failed])


async def test_hook_and_guide_blocks_keep_their_reason_in_the_chat(tmp_path: Path) -> None:
    app = make_app(ScriptedLLM([]), tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        for layer in ("hooks", "design_guide"):
            block = HarnessIntervened(
                step=1, layer=layer, action="block", summary="gerekçe", timestamp=datetime.now(UTC)
            )
            await app.handle_event(block, [])
        await pilot.pause(0.2)
        assert len(notes(app)) == 2 and all("gerekçe" in n for n in notes(app))
