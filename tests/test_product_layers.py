"""Ürün varsayılanı, koşu parmak izi ve iki kapalı katman (timeout_hint, scope_focus).

Varsayılan `bash+tool_guidance` oldu ama `bash` hazır ayarı değişmedi: deneylerin tabanı (A0)
odur. Deney kolu A1 = `bash+tool_guidance`, 26b3096'daki tanımıyla donuk kalmalı; yeni katmanlar
ona girmez. Parmak izi, adlar değişse de iki koşunun aynı harness ayarıyla koşup koşmadığını söyler.
"""

import hashlib
import json
from pathlib import Path

import pytest

from openhood.core.agent import Agent, harness_fingerprint
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, get_preset
from openhood.core.events import TaskStarted
from openhood.core.instructions import language_line, load_system_prompt
from openhood.core.permissions import PermissionManager
from openhood.environments.base import CommandResult
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall
from openhood.tools.base import ToolRegistry
from openhood.tools.bash import Bash

pytestmark = pytest.mark.anyio

# 26b3096'da (G03 ön kaydı) A1'in araç şemaları + talimat özeti; test_tool_guidance.py'deki
# A0 özetleriyle aynı yöntem. Değişirse G03 ile 5. tur arasında A1 değişmiştir.
# 2026-11-30: İngilizce talimat + cevap dili satırıyla bilinçli olarak yenilendi
# ve yeni bölümlü tabanla (eski 2f8baa08dd59467a, ara 22e0ff15696373b9).
# 2026-12-07: base instruction rewritten (tool_guidance text folded into the base), then the tool
# overhaul and the glob tool; previous af87330c519859e2. Experiments are retired: this digest is
# now a "base must not change unnoticed" guard. Later the denial rule in the base was sharpened
# (no other tool for the same goal); previous 1b2f68a1d08e4ece. Schemas unchanged.
# 2026-12-07 review fixes changed the base prompt and the tool hardening changed tool texts and
# schemas; previous 8fe7015e0daccedb, then 7b5fadd7ef0b695d.
A1_BASELINE = "4b5375a4ec34bc4f"


def digest(name: str, root: Path) -> str:
    anatomy = get_preset(name)
    specs = [vars(spec) for spec in anatomy.tool_registry(root).specs()]
    blob = json.dumps(specs, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256((blob + load_system_prompt(anatomy)).encode()).hexdigest()[:16]


def test_product_default_is_bash_with_tool_guidance_and_skills() -> None:
    default = get_preset(DEFAULT_PRESET)

    assert DEFAULT_PRESET == (
        "bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction"
        "+loop_guard"
    )
    assert default.loop_guard and not get_preset("bash").loop_guard
    assert default.compaction and not get_preset("bash").compaction
    assert default.skills and not get_preset("bash").skills
    assert default.tool_guidance and default.tool_call_fallback and default.output_spill
    assert not default.timeout_hint and not default.scope_focus
    assert not get_preset("bash").tool_guidance  # A0 aynı kaldı


def test_experiment_arm_a1_is_frozen(tmp_path: Path) -> None:
    assert digest("bash+tool_guidance", tmp_path) == A1_BASELINE


def test_new_layers_are_off_and_named() -> None:
    assert {"timeout_hint", "scope_focus"} <= set(LAYERS)
    for name in ("raw", "files", "bash", "full"):
        anatomy = get_preset(name)
        assert not anatomy.timeout_hint and not anatomy.scope_focus
    assert not get_preset(DEFAULT_PRESET).scope_focus


# --- parmak izi --------------------------------------------------------------------------------


def registry_of(name: str, root: Path) -> ToolRegistry:
    return get_preset(name).tool_registry(root)


def test_fingerprint_follows_prompt_and_tool_schemas_not_names(tmp_path: Path) -> None:
    a0 = harness_fingerprint("talimat", registry_of("bash", tmp_path))

    assert a0 == harness_fingerprint("talimat", registry_of("bash", tmp_path))
    assert a0 != harness_fingerprint("talimat", registry_of("bash+tool_guidance", tmp_path))
    assert a0 != harness_fingerprint("başka talimat", registry_of("bash", tmp_path))
    assert len(a0) == 16


async def test_task_started_records_the_fingerprint(tmp_path: Path) -> None:
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="tamam")]),
        tools,
        system_prompt="talimat",
        permissions=PermissionManager(tmp_path, tools),
    )

    events = [event async for event in agent.run("görev")]

    started = next(e for e in events if isinstance(e, TaskStarted))
    assert started.fingerprint == harness_fingerprint("talimat", tools) == agent.fingerprint


def test_old_task_started_without_fingerprint_still_reads() -> None:
    old = TaskStarted.model_validate(
        {"kind": "task_started", "task": "x", "timestamp": "2026-11-18T10:00:00Z"}
    )

    assert old.fingerprint is None


# --- timeout message (was the `timeout_hint` layer; now the baseline) -----------------------------


class TimingOut:
    async def run(self, command: str, timeout_seconds: float) -> CommandResult:
        return CommandResult(stdout="yarım", stderr="", exit_code=None, timed_out=True)


def bash_call(command: str, seconds: int = 5) -> ToolCall:
    arguments = json.dumps({"command": command, "timeout_seconds": seconds})
    return ToolCall(id="c1", name="bash", arguments=arguments)


async def test_timeout_always_names_the_fix_and_keeps_partial_output() -> None:
    result = await ToolRegistry([Bash(TimingOut())]).call(bash_call("sleep 9"))

    assert result.is_error and "timed out after 5s and was killed" in result.content
    assert (
        "larger timeout_seconds (max 600)" in result.content
        and "background: true" in result.content
    )
    assert "yarım" in result.content
    assert "test suite" not in result.content  # not a test command


async def test_test_suite_advice_only_for_test_like_commands() -> None:
    result = await ToolRegistry([Bash(TimingOut())]).call(bash_call("uv run pytest -q"))

    assert "long test suite" in result.content and "job_output" in result.content


async def test_timeout_at_the_maximum_points_to_background_only() -> None:
    result = await ToolRegistry([Bash(TimingOut())]).call(bash_call("sleep 9", seconds=600))

    assert "already at its max" in result.content and "larger timeout_seconds" not in result.content


def test_timeout_hint_flag_is_accepted_but_changes_nothing(tmp_path: Path) -> None:
    on = get_preset("bash+timeout_hint").tool_registry(tmp_path).get("bash")
    off = get_preset("bash").tool_registry(tmp_path).get("bash")

    assert on is not None and off is not None and on.description == off.description


# --- scope_focus (pilot madde 4) ----------------------------------------------------------------


def test_scope_focus_appends_its_sentences_only_when_on() -> None:
    on = load_system_prompt(get_preset("bash+scope_focus"))
    off = load_system_prompt(get_preset("bash"))

    assert on.startswith(prompt_body(off))
    assert "Work with the installed environment" in on
    assert "Work with the installed environment" not in off
    assert "<!--" not in on


def prompt_body(prompt: str) -> str:
    """Talimat, sondaki cevap dili satırı olmadan: katman ekleri ondan önce gelir."""
    return prompt.removesuffix("\n\n" + language_line(None))
