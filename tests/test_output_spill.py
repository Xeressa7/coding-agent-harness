"""`output_spill`: taşan araç çıktısı dosyaya yazılır, modele baş + son + yol gider."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from openhood.core.agent import Agent
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, get_preset
from openhood.core.context import SPILL_KEEP_CHARS, spill_output
from openhood.core.events import Event, HarnessIntervened, ToolFinished
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools.base import Tool, ToolRegistry
from openhood.tools.read_file import ReadFile

pytestmark = pytest.mark.anyio

HEAD, TAIL = "BAŞ" * 3_000, "SON" * 3_000  # 9.000'er karakter
OUTPUT = HEAD + "ORTA" * 20_000 + TAIL  # 98.000 karakter


class Nothing(BaseModel):
    pass


class Big(Tool[Nothing]):
    name = "big"
    description = "büyük çıktı"
    params_model = Nothing
    category = "read"

    async def run(self, params: Nothing) -> str:
        return OUTPUT


def call(call_id: str, name: str, arguments: str = "{}") -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall(id=call_id, name=name, arguments=arguments),))


async def run(root: Path, anatomy: str, replies: list[AssistantMessage]) -> list[Event]:
    tools = ToolRegistry([Big(), ReadFile(root=root)])
    agent = Agent(
        ScriptedLLM(replies),
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=get_preset(anatomy),
        root=root,
    )
    return [event async for event in agent.run("göster")]


def test_layer_is_listed_and_in_the_product_default_but_not_in_the_baseline() -> None:
    assert "output_spill" in LAYERS and "hooks" in LAYERS
    assert get_preset(DEFAULT_PRESET).output_spill and not get_preset(DEFAULT_PRESET).hooks
    assert not get_preset("bash").output_spill and not get_preset("bash").hooks


def test_short_output_is_untouched_and_long_output_keeps_head_tail_and_the_path(
    tmp_path: Path,
) -> None:
    assert spill_output("kısa", tmp_path, "c1") is None

    shown = spill_output(OUTPUT, tmp_path, "c1")

    assert shown is not None
    assert shown.startswith(OUTPUT[:SPILL_KEEP_CHARS]) and shown.endswith(
        OUTPUT[-SPILL_KEEP_CHARS:]
    )
    assert ".openhood/tool-output/c1.txt" in shown and "start_line" in shown
    assert "ORTA" * 100 not in shown and len(shown) < 13_000
    folder = tmp_path / ".openhood" / "tool-output"
    assert (folder / "c1.txt").read_text(encoding="utf-8") == OUTPUT
    assert (folder / ".gitignore").read_text(encoding="utf-8").strip() == "*"  # depo kirlenmez


def test_call_id_cannot_escape_the_folder(tmp_path: Path) -> None:
    spill_output(OUTPUT, tmp_path, "../../etc/x")

    folder = tmp_path / ".openhood" / "tool-output"
    assert {p.name for p in folder.iterdir()} == {".gitignore", ".._.._etc_x.txt"}
    assert not (tmp_path / "etc").exists()


async def test_agent_spills_and_the_model_can_read_the_file_by_range(tmp_path: Path) -> None:
    path = ".openhood/tool-output/c1.txt"
    events = await run(
        tmp_path,
        "files+output_spill",
        [
            call("c1", "big"),
            call("c2", "read_file", f'{{"path": "{path}", "start_line": 1, "end_line": 1}}'),
            AssistantMessage(text="tamam"),
        ],
    )

    first, second = [e for e in events if isinstance(e, ToolFinished)]
    assert path in first.result.content and "ORTA" * 100 not in first.result.content
    assert first.full_content == OUTPUT  # kayıtta tam hâl
    notes = [e for e in events if isinstance(e, HarnessIntervened)]
    assert [(n.layer, n.action) for n in notes] == [("output_spill", "truncate")]
    assert (tmp_path / path).read_text(encoding="utf-8") == OUTPUT
    assert not second.result.is_error and "BAŞ" in second.result.content


async def test_layer_off_keeps_the_middle_cut_and_writes_nothing(tmp_path: Path) -> None:
    events = await run(tmp_path, "files", [call("c1", "big"), AssistantMessage(text="tamam")])

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert "were dropped" in finished.result.content
    notes = [e for e in events if isinstance(e, HarnessIntervened)]
    assert [(n.layer, n.action) for n in notes] == [("output_limit", "truncate")]
    assert not (tmp_path / ".openhood").exists()


async def test_unwritable_folder_falls_back_to_the_middle_cut(tmp_path: Path) -> None:
    (tmp_path / ".openhood").write_text("dosya", encoding="utf-8")  # klasör açılamaz

    events = await run(
        tmp_path, "files+output_spill", [call("c1", "big"), AssistantMessage(text="tamam")]
    )

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert "were dropped" in finished.result.content
    notes = [e for e in events if isinstance(e, HarnessIntervened)]
    assert [(n.layer, n.action) for n in notes] == [("output_limit", "truncate")]
