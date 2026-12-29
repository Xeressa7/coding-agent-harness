"""Sohbet içi /komutlar: model/effort değişir ama geçmiş kalır; oturumlar listelenir ve sürer."""

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from openhood.cli import app as cli
from openhood.cli import copy
from openhood.cli.commands import (
    CHAT_STEP_LIMIT,
    COMMANDS,
    ChatSession,
    is_command,
    matching_commands,
    usage_text,
)
from openhood.core.anatomy import DEFAULT_PRESET, get_preset
from openhood.core.config import project_sessions_dir
from openhood.core.events import (
    HarnessIntervened,
    ModelReplied,
    TaskFinished,
    TaskStarted,
    ToolFinished,
)
from openhood.core.permissions import Decision, PermissionMode
from openhood.core.session_log import (
    SessionLogger,
    history_from_events,
    list_sessions,
    read_session,
)
from openhood.llm.base import Effort, ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)

MODELS = [
    ModelInfo(
        slug="luna",
        display_name="Luna",
        description="hızlı",
        default_effort="medium",
        efforts=[Effort(name="low", description="az"), Effort(name="medium", description="orta")],
    ),
    ModelInfo(
        slug="sol",
        display_name="Sol",
        description="güçlü",
        default_effort="high",
        efforts=[Effort(name="medium", description="orta"), Effort(name="high", description="çok")],
    ),
]


pytestmark = pytest.mark.anyio


class EchoModel:
    """Her soruya hangi modelle/effort'la çağrıldığını söyler; gördüğü geçmişi saklar."""

    def __init__(self, name: str, effort: str | None, seen: list[tuple[Message, ...]]) -> None:
        self.name, self.effort, self.seen = name, effort, seen

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.seen.append(tuple(history))
        return AssistantMessage(text=f"{self.name}/{self.effort}")


def make_session(tmp_path: Path, **kwargs: Any) -> tuple[ChatSession, list[tuple[str, str | None]]]:
    built: list[tuple[str, str | None]] = []
    seen: list[tuple[Message, ...]] = []

    def make_llm(provider: Provider, name: str, effort: str | None) -> EchoModel:
        built.append((name, effort))
        return EchoModel(name, effort, seen)

    async def load_models(provider: Provider) -> list[ModelInfo]:
        return MODELS

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: f"talimat:{anatomy.name}",
        sessions_dir=tmp_path / "logs",
        **kwargs,
    )
    return session, built


async def turn(session: ChatSession, question: str) -> str:
    """Ön yüzün yaptığı gibi: olaylar oturumun o anki kaydına yazılır."""
    text = ""
    async for event in session.agent.run(question):
        session.log.write(event)
        if isinstance(event, ModelReplied):
            text = event.text
    return text


def test_project_sessions_dir_is_readable_and_separates_same_named_projects(
    tmp_path: Path,
) -> None:
    first = project_sessions_dir(tmp_path / "a" / "proje", home=tmp_path / "home")
    second = project_sessions_dir(tmp_path / "b" / "proje", home=tmp_path / "home")
    assert first != second
    assert first.parent == tmp_path / "home"
    assert "a-proje-" in first.name


def test_session_dirs_of_paths_that_differ_only_in_separators_do_not_collide(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    dashed = project_sessions_dir(tmp_path / "my-proj", home=home)
    nested = project_sessions_dir(tmp_path / "my" / "proj", home=home)

    assert dashed != nested


def test_an_old_sessions_folder_is_renamed_in_place(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    root = Path("/proje")  # a short name: the old folder carried the whole path
    new = project_sessions_dir(root, home=home)
    legacy = new.with_name(new.name.rsplit("-", 1)[0])
    legacy.mkdir()

    assert project_sessions_dir(root, home=home) == new
    assert new.is_dir() and not legacy.exists()


def test_is_command() -> None:
    assert is_command("/model") and not is_command("model nedir?")


async def test_model_switch_keeps_history_and_next_turn_records_new_model(tmp_path: Path) -> None:
    session, built = make_session(tmp_path)
    assert await turn(session, "ilk") == "luna/None"

    listing = (await session.run("/model")).picker
    assert listing is not None
    current = [c.value for c in listing.choices if c.current]
    assert current == ["chatgpt/luna"] and "chatgpt/sol" in [c.value for c in listing.choices]

    await session.run("/effort low")
    assert session.effort == "low"
    # Sol'da "low" yok: model değişince effort modelin varsayılanına döner.
    reply = await session.run("/model sol")
    assert "sol" in reply.text and session.model == "sol" and session.effort is None
    assert reply.picker is None  # adı yazılarak seçilen model effort sormaz
    assert await turn(session, "ikinci") == "sol/None"
    # Yeni model eski konuşmayı görür.
    users = [m.text for m in session.agent.history if isinstance(m, UserMessage)]
    assert users == ["ilk", "ikinci"]

    efforts = (await session.run("/effort")).picker
    assert efforts is not None and "high" in [c.value for c in efforts.choices]
    await session.run("/effort high")
    assert session.label == copy.session_label("sol", "high", "chatgpt")
    assert built[-1] == ("sol", "high")
    started = [e for e in read_session(session.log.path) if isinstance(e, TaskStarted)]
    assert [(e.model, e.effort) for e in started] == [("luna", None), ("sol", None)]


async def test_switching_keeps_the_environment_section_of_the_session_start(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    session, _ = make_session(tmp_path)
    await turn(session, "ilk")
    before = session.agent.history[0]
    (tmp_path / "new.py").write_text("x", encoding="utf-8")  # the agent changed files since

    await session.run("/effort low")  # rebuilds the agent
    await turn(session, "ikinci")
    after = session.agent.history[0]

    assert isinstance(before, SystemMessage) and isinstance(after, SystemMessage)
    assert "(at session start)" in before.text and "1 paths" not in before.text
    assert after.text == before.text  # same system message: the cache prefix stays valid


async def test_bad_choices_change_nothing(tmp_path: Path) -> None:
    session, built = make_session(tmp_path)
    missing = copy.not_found
    assert (await session.run("/model gpt-99")).text == missing(copy.KIND_MODEL, "gpt-99", "/model")
    assert (await session.run("/effort high")).text == missing(
        copy.KIND_EFFORT, "high", "/effort"
    )  # luna has no "high"
    assert (await session.run("/model 9")).text == missing(copy.KIND_MODEL, "9", "/model")
    assert (await session.run("/uçur")).text.startswith(
        missing(copy.KIND_COMMAND, "/uçur", "/help")
    )
    assert session.label == copy.session_label("luna", None, "chatgpt") and len(built) == 1


async def test_model_list_failure_is_reported_not_raised(tmp_path: Path) -> None:
    async def offline(provider: Provider) -> list[ModelInfo]:
        raise RuntimeError("ağ yok")

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, name, effort: ScriptedLLM([]),
        load_models=offline,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )
    assert "ağ yok" in (await session.run("/model sol")).text
    assert "ağ yok" in (await session.run("/effort")).text
    picker = (await session.run("/model")).picker
    assert picker is not None and "ağ yok" in picker.choices[0].detail


async def test_new_starts_empty_history_in_a_new_log(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "ilk")
    old_log = session.log.path
    reply = await session.run("/new")
    assert reply.reset and not reply.transcript
    assert session.log.path != old_log
    assert len(session.agent.history) == 1  # yalnız talimat


async def test_session_grants_survive_model_switch_but_not_a_new_or_resumed_session(
    tmp_path: Path,
) -> None:
    session, built = make_session(tmp_path)
    write = ToolCall(id="c1", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    await turn(session, "merhaba")  # /resume'un bulacağı bir kayıt olsun
    assert session.agent.permissions.decide(write) is Decision.ASK

    session.agent.permissions.grant("write_file")
    await session.run("/model sol")
    assert built[-1] == ("sol", None)  # ajan gerçekten yeniden kuruldu
    assert session.agent.permissions.decide(write) is Decision.ALLOW

    await session.run("/new")
    assert session.agent.permissions.decide(write) is Decision.ASK

    session.agent.permissions.grant("write_file")
    reply = await session.run("/resume 1")
    assert reply.reset
    assert session.agent.permissions.decide(write) is Decision.ASK


async def test_resume_continues_an_old_session_in_its_own_log(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "eski görev")
    old_log = session.log.path
    await session.run("/new")
    await asyncio.sleep(0.01)  # dosya zamanları sıralansın
    await turn(session, "yeni görev")
    os.utime(old_log, (1, 1))  # eski oturum gerçekten daha eski

    listing = (await session.run("/resume")).picker
    assert listing is not None and listing.kind == "resume"
    labels = [c.label for c in listing.choices]
    assert labels == ["yeni görev", "eski görev"]  # satır = görev (aranır), en yeni önce
    assert [c.current for c in listing.choices] == [True, False]

    reply = await session.run("/resume 2")
    assert reply.reset and reply.transcript == (("Sen", "eski görev"), ("Ajan", "luna/None"))
    assert session.log.path == old_log
    await turn(session, "devam")
    users = [m.text for m in session.agent.history if isinstance(m, UserMessage)]
    assert users == ["eski görev", "devam"]
    tasks = [e.task for e in read_session(old_log) if isinstance(e, TaskStarted)]
    assert tasks == ["eski görev", "devam"]
    assert (await session.run("/resume 7")).text == copy.not_found(
        copy.KIND_SESSION, "7", "/resume"
    )


def test_history_from_events_drops_the_unfinished_tool_step() -> None:
    done = ToolCall(id="c1", name="read_file", arguments="{}")
    cut = ToolCall(id="c2", name="read_file", arguments="{}")
    other = ToolCall(id="c3", name="read_file", arguments="{}")
    result = ToolResult(tool_call_id="c1", content="içerik")
    events = [
        TaskStarted(task="oku"),
        ModelReplied(step=1, text="", tool_calls=(done,)),
        ToolFinished(call=done, result=result),
        ModelReplied(step=2, text="okudum"),
        TaskFinished(reason="done", steps=2),
        TaskStarted(task="iki dosya oku"),
        ModelReplied(step=1, text="", tool_calls=(cut, other)),
        ToolFinished(call=cut, result=ToolResult(tool_call_id="c2", content="yarım")),
        TaskFinished(reason="cancelled", steps=1),
    ]
    history = history_from_events(events)
    assert history == [
        UserMessage(text="oku"),
        AssistantMessage(tool_calls=(done,)),
        result,
        AssistantMessage(text="okudum"),
        UserMessage(text="iki dosya oku"),
    ]


def test_list_sessions_skips_logs_without_tasks(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "a.jsonl")
    log.write(TaskStarted(task="birinci"))
    log.write(TaskStarted(task="ikinci"))
    (tmp_path / "bos.jsonl").write_text("", encoding="utf-8")
    (summary,) = list_sessions(tmp_path)
    assert summary.turns == 2 and summary.first_task == "birinci"


def test_plain_chat_model_command_switches_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    used: list[str] = []

    def factory(provider: object, model: str, effort: str | None, http: object) -> ScriptedLLM:
        used.append(model)
        return ScriptedLLM([AssistantMessage(text=f"cevap-{model}")])

    async def models(provider: object, http: object) -> list[ModelInfo]:
        return MODELS

    monkeypatch.setattr(cli, "make_llm", factory)
    monkeypatch.setattr(cli, "list_models", models)
    result = CliRunner().invoke(
        cli.app,
        ["chat", "--model", "luna"],
        input="/help\n/model sol\nselam\n/exit\n",
    )
    assert result.exit_code == 0, result.output
    assert "/resume" in result.output  # yardım tablosu
    assert "cevap-sol" in result.output
    assert used == ["luna", "sol"]


def test_plain_chat_prints_the_deps_summary_after_the_progress_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("httpx==0.28.1\n", encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "make_llm",
        lambda provider, model, effort, http: ScriptedLLM([]),  # type: ignore[arg-type]
    )

    result = CliRunner().invoke(
        cli.app, ["chat", "--model", "luna"], input="/deps offline\n/exit\n"
    )

    assert result.exit_code == 0, result.output
    assert "1 bağımlılık" in result.output and "/deps all" in result.output


def _edit_call(old: str = "x = 1", new: str = "x = 2") -> ToolCall:
    arguments = json.dumps({"path": "a.txt", "old_text": old, "new_text": new})
    return ToolCall(id="e", name="edit_file", arguments=arguments)


def _read_call() -> ToolCall:
    return ToolCall(id="r", name="read_file", arguments='{"path": "a.txt"}')


async def test_anatomy_change_keeps_read_files_known_in_the_session(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x = 1\n", encoding="utf-8")
    session, _ = make_session(tmp_path)
    read = await session.tools.call(_read_call())
    assert not read.is_error

    await session.run("/anatomy files+loop_guard")
    edit = await session.tools.call(_edit_call())

    assert not edit.is_error, edit.content


async def test_two_chat_sessions_have_independent_read_state(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x = 1\n", encoding="utf-8")
    first, _ = make_session(tmp_path)
    second, _ = make_session(tmp_path)
    read = await first.tools.call(_read_call())
    assert not read.is_error

    blocked = await second.tools.call(_edit_call())
    allowed = await first.tools.call(_edit_call())

    assert blocked.is_error and "read it with read_file before editing" in blocked.content
    assert not allowed.is_error


async def test_mark_read_seeds_a_chat_sessions_tracker(
    tmp_path: Path, mark_read: Callable[..., None]
) -> None:
    (tmp_path / "a.txt").write_text("x = 1\n", encoding="utf-8")
    mark_read("a.txt")
    session, _ = make_session(tmp_path)

    edit = await session.tools.call(_edit_call())

    assert not edit.is_error, edit.content


async def test_anatomy_switch_changes_tools_prompt_and_resets_grants(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    session.permissions.grant("write_file")

    reply = await session.run("/anatomy raw")

    assert "raw" in reply.text and session.tools.specs() == []
    assert session.agent.history[0].text == "talimat:raw"  # type: ignore[union-attr]
    assert (await session.run("/tools")).text.startswith(copy.TOOLS_NONE)
    await session.run("/anatomy bash")
    assert "bash" in [s.name for s in session.tools.specs()]
    assert (
        session.permissions.decide(
            ToolCall(id="w", name="write_file", arguments='{"path": "a", "content": ""}')
        )
        is Decision.ASK
    )
    assert (await session.run("/anatomy uçuş")).text == copy.not_found(
        copy.KIND_ANATOMY, "uçuş", "/anatomy"
    )


async def test_anatomy_picker_toggles_layers_and_keeps_them_across_presets(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    toggle = next(c for c in picker.choices if c.label == copy.LAYER_TITLES["loop_guard"])
    assert not toggle.current and toggle.value == "files+loop_guard"

    await session.choose("anatomy", toggle.value)
    assert session.anatomy.loop_guard and session.anatomy.name == "files+loop_guard"
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    bash = next(c for c in picker.choices if c.label == "bash")
    assert bash.value == "bash+loop_guard"  # paket değişince açık katman korunur
    off = next(c for c in picker.choices if c.label == copy.LAYER_TITLES["loop_guard"])
    assert "loop_guard" not in off.detail and "loop_guard" not in off.label
    assert off.current and off.value == "files"

    assert (await session.run("/anatomy files+uydurma")).text == copy.not_found(
        copy.KIND_ANATOMY, "files+uydurma", "/anatomy"
    )


async def test_anatomy_reply_carries_the_layer_menu_and_apply_layers_says_what_changed(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    reply = await session.run("/anatomy")
    assert reply.layers is not None and reply.picker is not None  # window and plain list
    assert reply.layers.base == "files" and not reply.layers.is_default
    on = reply.layers.on

    assert session.apply_layers(on).text == ""  # nothing changed: nothing to say
    done = session.apply_layers(on | {"loop_guard"})
    assert session.anatomy.loop_guard and session.anatomy.name == "files+loop_guard"
    assert done.text == "Katmanlar: +Döngü koruması · hemen geçerli"  # a behavior layer
    done = session.apply_layers((on | {"loop_guard"}) - {"agents_md"} | {"memory"})
    assert done.text == "Katmanlar: +Hafıza · −AGENTS.md · önbellek sıfırlanır"  # prompt layers
    assert session.anatomy.memory and not session.anatomy.agents_md
    assert session.anatomy.loop_guard  # the layer this call did not mention stays as it was


async def test_apply_layers_keeps_layers_the_menu_does_not_show(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await session.run("/anatomy files+timeout_hint")
    assert session.anatomy.timeout_hint
    menu = (await session.run("/anatomy")).layers
    assert menu is not None
    session.apply_layers(menu.on | {"loop_guard"})
    assert session.anatomy.timeout_hint and session.anatomy.loop_guard


async def test_anatomy_picker_offers_the_product_default_first(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    reply = await session.run("/anatomy")
    picker = reply.picker
    assert picker is not None
    first = picker.choices[0]
    assert first.group == copy.GROUP_RECOMMENDED and first.value == DEFAULT_PRESET
    assert not first.current
    assert copy.ANATOMY_EXPERIMENT_OPEN in picker.title
    bases = [c for c in picker.choices if c.value in ("raw", "files", "bash", "full")]
    assert [c.label for c in bases] == ["raw", "files", "bash", "full"]
    assert next(c for c in bases if c.label == "files").current

    reply = await session.choose("anatomy", DEFAULT_PRESET)
    assert copy.ANATOMY_DEFAULT_LABEL in reply.text and DEFAULT_PRESET not in reply.text
    status = (await session.run("/status")).text
    assert f"{copy.STATUS_LAYERS}:** {copy.STATUS_LAYERS_DEFAULT}" in status
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    assert picker.choices[0].current
    assert not any(c.current for c in picker.choices if c.group == copy.GROUP_EXPERIMENT)
    assert copy.ANATOMY_EXPERIMENT_OPEN not in picker.title
    groups = list(dict.fromkeys(c.group for c in picker.choices))
    assert groups == [
        copy.GROUP_RECOMMENDED,
        copy.GROUP_OPEN_LAYERS,
        copy.GROUP_EXPERIMENT,
    ]  # every daily layer is on
    assert all(c.current for c in picker.choices if c.group == copy.GROUP_OPEN_LAYERS)
    await session.choose("anatomy", "bash")
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    daily = [c for c in picker.choices if c.group == copy.GROUP_DAILY_LAYERS]
    assert daily and all(not c.current for c in daily)


async def test_anatomy_picker_and_status_have_no_instruction_rows(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    assert not [c for c in picker.choices if c.value.startswith("section:")]
    assert "Talimat" not in (await session.run("/status")).text

    await turn(session, "selam")
    assert "Talimat" not in (await session.run("/status")).text


async def test_tools_status_and_usage_describe_the_session(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    assert (await session.run("/usage")).text == copy.USAGE_NO_TASKS

    tools = (await session.run("/tools")).text
    assert "read_file" in tools and copy.TOOL_DESCRIPTIONS["read_file"] in tools
    assert "|" not in tools
    assert copy.TOOLS_ALLOWED in tools and copy.TOOLS_ASKS in tools
    await turn(session, "selam")
    status = (await session.run("/status")).text
    assert "chatgpt" in status and "`luna`" in status and f"`{tmp_path.name}`" in status
    assert str(session.log.path) in status  # where the session record lives
    assert copy.STATUS_CONNECTION in status and copy.STATUS_OPEN_LAYERS in status
    assert str(tmp_path) not in status.replace(str(session.log.path), "")  # no full project path
    usage = (await session.run("/cost")).text  # alias
    assert f"- **{copy.USAGE_TASKS}:** 1" in usage
    assert f"- **{copy.USAGE_MODEL_CALLS}:** 1" in usage
    assert copy.USAGE_INPUT not in usage  # the fake model reports no counts; no zero shown


async def test_aliases_and_effort_back_to_default(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await session.run("/effort low")
    assert session.effort == "low"
    await session.run("/effort varsayılan")
    assert session.effort is None
    assert (await session.run("/quit")).exit
    cleared = await session.run("/clear")
    assert cleared.reset


async def test_resume_latest_without_sessions_is_a_fresh_start(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    reply = session.resume_latest()
    assert not reply.reset and reply.text == copy.RESUME_NONE


def test_usage_shows_the_cache_share_and_harness_interventions() -> None:
    def reply(step: int, cached: int | None) -> ModelReplied:
        usage = TokenUsage(input_tokens=1000, output_tokens=10, cached_tokens=cached)
        return ModelReplied(step=step, text="", usage=usage)

    guard = HarnessIntervened(step=2, layer="loop_guard", action="warn", summary="read_file 3. kez")
    text = usage_text([TaskStarted(task="t"), reply(1, 0), reply(2, 750), guard])
    assert f"  - {copy.USAGE_CACHED}: 750 (%38)" in text
    layer = copy.LAYER_TITLES["loop_guard"]
    assert f"- **{copy.USAGE_INTERVENTIONS}:** 1 ({layer} ×1)" in text
    assert "loop_guard" not in text
    # Bir çağrı sayım vermediyse yüzde uydurulmaz.
    partial = usage_text([TaskStarted(task="t"), reply(1, None), reply(2, 750)])
    assert f"{copy.USAGE_AT_LEAST} 750" in partial and "%" not in partial


async def test_info_commands_open_a_panel_and_confirmations_are_notes(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    for name in ("/help", "/status", "/tools", "/usage"):
        reply = await session.run(name)
        assert reply.view == "panel" and reply.title, name
    assert (await session.run("/new")).view == "note"
    palette = (await session.run("/")).picker
    assert palette is not None and palette.kind == "command"
    offered = {c.value for c in palette.choices}
    assert {"/sessions", "/diff", "/copy", "/export", "/memory"} <= offered
    assert (await session.choose("command", "/status")).view == "panel"
    assert [c.name for c in matching_commands("/se")] == ["/sessions"]
    assert "/exit" in [c.name for c in matching_commands("/q")]  # takma ad da önerilir


async def test_sessions_browser_offers_continue_panel_and_export(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "indirim hatası")
    await session.run("/new")
    await asyncio.sleep(0.01)
    await turn(session, "kdv raporu")
    await turn(session, "kdv raporunu kısalt")

    listing = (await session.run("/sessions")).picker
    assert listing is not None and listing.kind == "sessions"
    newest = listing.choices[0]
    assert newest.label == "kdv raporu" and newest.group == copy.SESSION_GROUPS["today"]
    assert newest.detail.endswith(copy.session_detail("", 2, None, "kdv raporunu kısalt"))

    actions = (await session.choose("sessions", "2")).picker
    assert actions is not None and [c.label for c in actions.choices] == [
        copy.SESSION_ACTION_RESUME,
        copy.SESSION_ACTION_WATCH,
        copy.SESSION_ACTION_EXPORT,
    ]
    exported = await session.choose("session", actions.choices[2].value)
    target = Path(exported.text.split("`")[1])
    text = target.read_text(encoding="utf-8")
    assert "## Sen" in text and "indirim hatası" in text
    resumed = await session.choose("session", actions.choices[0].value)
    assert resumed.reset and resumed.transcript[0] == ("Sen", "indirim hatası")

    found = await session.run("/resume kdv")  # tek eşleşme: doğrudan devam
    assert found.reset and found.transcript[0] == ("Sen", "kdv raporu")
    assert (await session.run("/resume uçak")).text == copy.not_found(
        copy.KIND_SESSION, "uçak", "/resume"
    )


async def test_copy_export_memory_and_diff(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    assert (await session.run("/copy")).clipboard is None
    await turn(session, "selam")
    copied = await session.run("/copy")
    assert copied.clipboard == "luna/None"  # EchoModel'in cevabı
    exported = await session.run("/export notlar/oturum.md")
    assert (tmp_path / "notlar" / "oturum.md").read_text(encoding="utf-8").count("## Sen") == 1
    assert "notlar" in exported.text

    on = await session.run("/memory")
    assert session.anatomy.memory and copy.MEMORY_NO_CONFIG in on.text  # says why it won't work
    off = await session.run("/memory")
    assert not session.anatomy.memory and off.text == copy.MEMORY_OFF

    assert (await session.run("/diff")).text == copy.DIFF_NO_REPO


async def test_diff_lists_untracked_files_with_spaces_and_turkish_letters(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git yok")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    (tmp_path / "a.txt").write_text("1\n", encoding="utf-8")
    subprocess.run([*git, "add", "a.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "ilk"], check=True)
    (tmp_path / "rapor özeti.md").write_text("x\n", encoding="utf-8")

    session, _ = make_session(tmp_path)
    reply = await session.run("/diff")
    assert "`rapor özeti.md`" in reply.text and reply.view == "panel"


async def test_allow_survives_new_session_resume_and_anatomy_change(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    cli.grant(session, ["write_file"])
    write = ToolCall(id="w", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    assert session.permissions.decide(write) is Decision.ALLOW
    await turn(session, "selam")

    await session.run("/new")
    assert session.permissions.decide(write) is Decision.ALLOW
    assert (await session.run("/resume selam")).reset
    assert session.permissions.decide(write) is Decision.ALLOW
    await session.run("/anatomy bash")
    assert session.permissions.decide(write) is Decision.ALLOW
    bash = ToolCall(id="b", name="bash", arguments='{"command": "dir"}')
    assert session.permissions.decide(bash) is Decision.ASK  # yalnız verilen araç
    assert session.agent.permissions is session.permissions  # ajan aynı izinleri kullanır

    everything, _ = make_session(tmp_path)
    cli.grant(everything, ["all"])
    await everything.run("/anatomy bash")  # "all" yeni anatominin araçlarını da kapsar
    assert everything.permissions.decide(bash) is Decision.ALLOW


async def test_memory_session_id_survives_rebuilds_but_not_a_new_session(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await session.run("/memory")

    def memory_id() -> str:
        memory = session.agent._memory  # type: ignore[attr-defined]
        assert memory is not None
        return memory._session_id  # type: ignore[no-any-return]

    first = memory_id()
    await session.run("/anatomy files+memory+loop_guard")  # ajan yeniden kurulur
    assert memory_id() == first
    await session.run("/new")
    assert memory_id() != first


async def test_step_limit_is_configurable_and_survives_rebuilds(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    assert session.agent._max_steps == CHAT_STEP_LIMIT == 150  # type: ignore[attr-defined]  # varsayılan
    session.max_steps = 200  # `harness --max-steps 200`
    await session.run("/anatomy bash")  # ajan yeniden kurulur
    assert session.agent._max_steps == 200  # type: ignore[attr-defined]
    help_text = CliRunner().invoke(cli.app, ["--help"], env={"COLUMNS": "200"}).output
    assert "--max-steps" in help_text


async def test_address_giving_commands_stay_in_a_window(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "selam")
    assert (await session.run("/export notlar.md")).view == "panel"


def test_panel_and_thinking_views_accept_turkish_spelling_and_cycle(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    assert (session.panel, session.thinking) == ("off", "folded")
    listing = asyncio.run(session.run("/panel"))
    assert listing.picker is not None and [c.value for c in listing.picker.choices] == [
        "summary",
        "flow",
        "off",
    ]
    reply = asyncio.run(session.run("/flow Akış"))  # takma ad + Türkçe harf
    assert reply.display and session.panel == "flow"
    unknown = asyncio.run(session.run("/panel yan")).text
    assert unknown == copy.not_found(copy.KIND_PANEL, "yan", "/panel")
    assert session.panel == "flow"
    assert session.cycle_panel() == "off" and session.cycle_panel() == "summary"
    assert asyncio.run(session.run("/thinking GİZLİ")).display and session.thinking == "hidden"


async def test_style_adds_its_own_section_and_keeps_the_conversation(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "selam")
    picker = (await session.run("/style")).picker
    assert picker is not None and [c.value for c in picker.choices] == [
        "default",
        "concise",
        "explanatory",
    ]

    reply = await session.run("/style concise")
    assert copy.STYLE_LABELS["concise"] in reply.text and session.style == "concise"
    kinds = [s.kind for s in session.agent.instructions.sections]
    assert kinds == ["base", "style"]
    assert "## Response style: concise" in session.agent.instructions.text()
    assert len(session.agent.history) > 1  # geçmiş korundu

    await session.run("/style default")
    assert [s.kind for s in session.agent.instructions.sections] == ["base"]
    assert (await session.run("/style uzun")).text == copy.not_found(
        copy.KIND_STYLE, "uzun", "/style"
    )


async def test_permission_mode_survives_rebuilds_and_switches_with_the_command(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    write = ToolCall(id="w", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    outside = ToolCall(id="o", name="write_file", arguments='{"path": "../a.txt", "content": "x"}')
    assert session.permission_mode is PermissionMode.DEFAULT
    assert session.permissions.decide(outside) is Decision.DENY

    reply = await session.run("/permissions")  # no argument: picker, current mode marked
    assert reply.picker is not None and reply.picker.kind == "permissions"
    assert [c.value for c in reply.picker.choices if c.current] == ["default"]
    assert [c.label for c in reply.picker.choices] == [copy.PERM_ASK, copy.PERM_BYPASS]
    assert [c.detail for c in reply.picker.choices] == list(copy.PERM_DETAILS.values())

    bypassed = (await session.run("/permissions bypassPermissions")).text
    assert copy.PERM_BYPASS in bypassed and "bypassPermissions" not in bypassed
    assert session.permissions.decide(write) is Decision.ALLOW
    assert session.permissions.decide(outside) is Decision.ALLOW
    assert session.agent.permissions is session.permissions
    for rebuild in ("/anatomy bash", "/new", "/model sol", "/effort low"):
        await session.run(rebuild)
        assert session.permissions.bypass, rebuild
        assert session.agent.permissions.decide(outside) is Decision.ALLOW, rebuild
    status = (await session.run("/status")).text
    assert copy.PERM_BYPASS in status and "bypassPermissions" not in status

    await session.run("/permissions default")
    assert session.permissions.decide(write) is Decision.ASK
    await session.run(f"/permissions {copy.PERM_BYPASS}")  # the label works as an argument
    assert session.permissions.bypass
    await session.run(f"/permissions {copy.PERM_ASK}")
    assert not session.permissions.bypass
    assert (await session.run("/permissions bilinmeyen")).text == copy.not_found(
        copy.KIND_PERMISSION, "bilinmeyen", "/permissions"
    )
    assert any(c.name == "/permissions" for c in COMMANDS)


async def test_style_accepts_turkish_names_and_cycle_permissions_toggles_bypass(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    typed = copy.STYLE_LABELS["concise"].casefold()
    assert copy.STYLE_LABELS["concise"] in (await session.run(f"/style {typed}")).text
    assert session.style == "concise"
    picker = (await session.run("/style")).picker
    assert picker is not None and [c.label for c in picker.choices] == list(
        copy.STYLE_LABELS.values()
    )
    assert f"- **{copy.STATUS_EFFORT}:**" in (await session.run("/status")).text
    assert session.permissions.bypass is False
    assert session.cycle_permissions().value == "bypassPermissions" and session.permissions.bypass
    assert session.cycle_permissions().value == "default" and not session.permissions.bypass


def test_saved_turkish_view_values_are_read_back_as_internal_values(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path, theme="Gece", panel="akis", thinking="gizli")
    assert (session.theme, session.panel, session.thinking) == ("night", "flow", "hidden")


async def test_picker_labels_are_display_names_and_values_stay_internal(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    for name, labels in (("panel", copy.PANEL_LABELS), ("thinking", copy.THINKING_LABELS)):
        picker = (await session.run(f"/{name}")).picker
        assert picker is not None
        assert [(c.value, c.label) for c in picker.choices] == list(labels.items())
    assert (await session.run("/panel Akış")).text == copy.panel_set(copy.PANEL_LABELS["flow"])
    assert session.panel == "flow"
    assert (await session.run("/thinking flow")).text == copy.not_found(
        copy.KIND_THINKING, "flow", "/thinking"
    )


def test_help_is_short_and_has_no_stale_sentences() -> None:
    from openhood.cli.commands import HELP

    assert HELP.endswith(copy.HELP_FOOTER)
    assert all(";" not in c.summary and ":" not in c.summary for c in COMMANDS)
    assert {c.group for c in COMMANDS} <= set(copy.GROUP_TITLES)
    assert all(len(c.summary.split()) <= 7 for c in COMMANDS)


async def test_anatomy_plus_layer_hint_adds_a_layer_to_the_current_anatomy(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await session.run("/anatomy +design_guide")
    assert session.anatomy.design_guide and session.anatomy.name == "files+design_guide"
    await session.run("/anatomy +model_roles")
    assert session.anatomy.design_guide and session.anatomy.model_roles
    await session.run("/anatomy -design_guide")
    assert not session.anatomy.design_guide and session.anatomy.model_roles
    assert (await session.run("/anatomy +uydurma")).text == copy.not_found(
        copy.KIND_LAYER, "uydurma", "/anatomy"
    )


async def test_anatomy_layer_hint_without_a_name_shows_the_usage(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    for argument in ("-", "+-loop_guard", "+"):
        assert (await session.run(f"/anatomy {argument}")).text == copy.ANATOMY_LAYER_USAGE


async def test_resuming_a_session_another_window_writes_continues_on_a_copy(
    tmp_path: Path,
) -> None:
    first, _ = make_session(tmp_path)
    await turn(first, "ilk pencere görevi")
    original = first.log.path
    second, _ = make_session(tmp_path)

    reply = await second.run("/resume 1")

    assert reply.text.endswith(copy.RESUME_FORKED)
    assert second.log.path != original and "-fork-" in second.log.path.name
    await turn(second, "ikinci pencere görevi")
    await turn(first, "ilk pencere devam")
    tasks = [e.task for e in read_session(original) if isinstance(e, TaskStarted)]
    assert tasks == ["ilk pencere görevi", "ilk pencere devam"]  # the rival never wrote here
    forked = [e.task for e in read_session(second.log.path) if isinstance(e, TaskStarted)]
    assert forked == ["ilk pencere görevi", "ikinci pencere görevi"]


async def test_resuming_the_log_this_window_already_holds_does_not_fork(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "görev")
    original = session.log.path

    reply = await session.run("/resume 1")

    assert not reply.text.endswith(copy.RESUME_FORKED) and session.log.path == original


def test_list_sessions_skips_a_failed_attempt_without_any_model_reply(tmp_path: Path) -> None:
    failed = SessionLogger(tmp_path / "failed.jsonl")
    failed.write(TaskStarted(task="anahtarsız"))
    failed.write(TaskFinished(reason="error", steps=0, error="HTTP 401"))
    worked = SessionLogger(tmp_path / "worked.jsonl")
    worked.write(TaskStarted(task="çalıştı"))
    worked.write(ModelReplied(step=1, text="tamam"))
    worked.write(TaskFinished(reason="error", steps=1, error="sonradan hata"))
    cancelled = SessionLogger(tmp_path / "cancelled.jsonl")
    cancelled.write(TaskStarted(task="iptal"))
    cancelled.write(TaskFinished(reason="cancelled", steps=0))
    names = {s.first_task for s in list_sessions(tmp_path)}
    assert names == {"çalıştı", "iptal"}


def test_resume_and_continue_still_see_a_failed_first_attempt(tmp_path: Path) -> None:
    failed = SessionLogger(tmp_path / "failed.jsonl")
    failed.write(TaskStarted(task="anahtarsız"))
    failed.write(TaskFinished(reason="error", steps=0, error="HTTP 401"))
    assert list_sessions(tmp_path) == []
    (summary,) = list_sessions(tmp_path, keep_failed=True)
    assert summary.failed and summary.first_task == "anahtarsız"
    assert copy.SESSION_FAILED in copy.session_detail("12:00", 1, None, None, True)
    assert copy.SESSION_FAILED not in copy.session_detail("12:00", 1, None, None)


async def test_model_advise_refresh_rebuilds_the_scorecard_and_logs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from openhood.core import model_scorecard as ms

    session, _ = make_session(tmp_path)
    cand = ms.Candidate("chatgpt", "gpt-6.3-astra")
    score = ms.Score(
        "gpt-6.3-astra", "Terminal-Bench 4.1", 68.18, "percent", "https://x/", "2026-08-14",
        "entry", "GPT-6.3 Astra", "terminal-bench", "coding", "Codex",
    )  # fmt: skip
    card = ms.Scorecard(
        datetime(2026, 12, 16, tzinfo=UTC), (cand.label,), (score,), (), dropped_total=2
    )
    calls: list[object] = []

    async def fake_refresh(llm: object, candidates: object, **kwargs: Any) -> ms.Refresh:
        calls.append(candidates)
        kwargs["on_progress"]("extract")
        return ms.Refresh(card, event={"rows_verified": 1, "rows_dropped": 2})

    monkeypatch.setattr(ms, "refresh", fake_refresh)
    monkeypatch.setattr(ms, "candidates_for", lambda advice: [cand])
    steps: list[str] = []
    from openhood.core import capability

    async def fake_openrouter(**kwargs: Any) -> bool:
        return True

    monkeypatch.setattr(capability, "refresh_openrouter", fake_openrouter)
    reply = await session.run("/model advise --yenile", on_progress=steps.append)

    assert calls == [[cand]] and copy.SCORECARD_EXTRACTING in steps
    assert "gpt-6.3-astra" in reply.text and "%68,18" in reply.text and "Codex" in reply.text
    assert "2 satır doğrulanamadı" in reply.text and reply.title == copy.SCORECARD_TITLE
    logged = [e for e in read_session(session.log.path) if getattr(e, "action", "") == "scorecard"]
    assert logged and logged[0].data == {"rows_verified": 1, "rows_dropped": 2}


def test_scorecard_refresh_runs_openrouter_refresh_best_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from openhood.core import capability
    from openhood.core import model_scorecard as ms

    calls: list[str] = []

    async def fake_openrouter(**kwargs: Any) -> bool:
        calls.append("openrouter")
        raise RuntimeError("offline")

    async def fake_refresh(llm: object, candidates: object, **kwargs: Any) -> ms.Refresh:
        calls.append("refresh")
        card = ms.Scorecard(datetime.now(UTC), ("openai/gpt-test",), (), ())
        return ms.Refresh(card)

    async def fake_list_models(provider: object, http: object) -> list[Any]:
        return []

    monkeypatch.setattr(capability, "refresh_openrouter", fake_openrouter)
    monkeypatch.setattr(ms, "refresh", fake_refresh)
    monkeypatch.setattr(
        ms, "candidates_from", lambda connected, served=None: [ms.Candidate("openai", "gpt-test")]
    )
    monkeypatch.setattr(cli, "readiness", lambda provider: (True, ""))
    monkeypatch.setattr(cli, "list_models", fake_list_models)
    monkeypatch.setattr(cli, "make_llm", lambda *args, **kwargs: object())
    result = CliRunner().invoke(cli.app, ["scorecard", "--refresh"])
    assert result.exit_code == 0, result.output
    assert calls == ["refresh", "openrouter"]


async def test_model_advise_refresh_without_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import model_scorecard as ms

    session, _ = make_session(tmp_path)
    monkeypatch.setattr(ms, "candidates_for", lambda advice: [])

    assert (await session.run("/model advise --yenile")).text == copy.SCORECARD_NO_CANDIDATES


async def test_export_refuses_existing_explicit_target_symlink_and_the_session_log(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "selam")
    source = session.log.path
    log_before = source.read_text(encoding="utf-8")

    existing = tmp_path / "mevcut.md"
    existing.write_text("kullanıcının dosyası", encoding="utf-8")
    refused = await session.run("/export mevcut.md")
    assert refused.text == copy.export_target_exists(existing)
    assert existing.read_text(encoding="utf-8") == "kullanıcının dosyası"

    victim = tmp_path / "kurban.md"
    victim.write_text("dokunma", encoding="utf-8")
    link = tmp_path / "link.md"
    symlink(victim, link)
    refused_link = await session.run("/export link.md")
    assert refused_link.text == copy.export_target_exists(link)
    assert victim.read_text(encoding="utf-8") == "dokunma" and link.is_symlink()

    refused_log = await session.run(f"/export {source}")
    assert refused_log.text == copy.export_same_as_log()
    assert source.read_text(encoding="utf-8") == log_before


async def test_export_leaves_no_partial_file_or_temp_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "selam")
    real_fdopen = os.fdopen

    class HalfWriter:
        def __init__(self, stream: object) -> None:
            self._stream = stream

        def __enter__(self) -> "HalfWriter":
            return self

        def __exit__(self, *args: object) -> None:
            self._stream.close()  # type: ignore[attr-defined]

        def write(self, text: str) -> int:
            self._stream.write(text[: len(text) // 2])  # type: ignore[attr-defined]
            self._stream.flush()  # type: ignore[attr-defined]
            raise OSError("disk dolu")

        def flush(self) -> None:
            self._stream.flush()  # type: ignore[attr-defined]

        def fileno(self) -> int:
            return self._stream.fileno()  # type: ignore[attr-defined]

    monkeypatch.setattr(
        "openhood.cli.commands.os.fdopen",
        lambda fd, *args, **kwargs: HalfWriter(real_fdopen(fd, *args, **kwargs)),
    )

    miss = tmp_path / "yarim.md"
    reply = await session.run("/export yarim.md")
    assert reply.text == copy.write_failed(copy.error_text(OSError("disk dolu")))
    assert not miss.exists()
    assert not list(tmp_path.glob(".*.tmp"))

    default = await session.run("/export")
    assert default.text == copy.write_failed(copy.error_text(OSError("disk dolu")))
    assert not session.log.path.with_suffix(".md").exists()
    assert not list(tmp_path.glob(".*.tmp"))


async def test_export_falls_back_to_exclusive_create_and_never_clobbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.cli.commands import _write_new_file

    session, _ = make_session(tmp_path)
    await turn(session, "selam")

    def no_link(source: object, target: object) -> None:
        raise OSError("hard links are not supported here")

    monkeypatch.setattr("openhood.cli.commands.os.link", no_link)
    target = tmp_path / "notlar.md"
    exported = await session.run("/export notlar.md")
    assert exported.text == copy.export_done(target)
    assert "## Sen" in target.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".*.tmp"))

    existing = tmp_path / "mevcut.md"
    existing.write_text("kullanıcının dosyası", encoding="utf-8")
    assert _write_new_file(existing, "yeni içerik") is False
    assert existing.read_text(encoding="utf-8") == "kullanıcının dosyası"
    assert not list(tmp_path.glob(".*.tmp"))


async def test_export_default_target_picks_the_next_free_name(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    await turn(session, "selam")
    default = session.log.path.with_suffix(".md")
    default.write_text("önceki", encoding="utf-8")

    first = await session.run("/export")
    second = await session.run("/export")

    next_target = default.with_name(f"{default.stem}-2.md")
    third_target = default.with_name(f"{default.stem}-3.md")
    assert default.read_text(encoding="utf-8") == "önceki"
    assert next_target.exists() and third_target.exists()
    assert "## Sen" in next_target.read_text(encoding="utf-8")
    assert first.text == copy.export_done(next_target)
    assert second.text == copy.export_done(third_target)


def test_a_deep_project_still_gets_a_short_session_folder(tmp_path: Path) -> None:
    home = tmp_path / "home"
    deep = tmp_path / ("a" * 150) / ("b" * 150) / "proje"

    folder = project_sessions_dir(deep, home=home)

    assert len(folder.name) <= 89 and "proje-" in folder.name  # one slug limit + digest
    assert folder != project_sessions_dir(deep.parent / "other" / "proje", home=home)
