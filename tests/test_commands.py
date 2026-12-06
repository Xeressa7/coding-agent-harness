"""Sohbet içi /komutlar: model/effort değişir ama geçmiş kalır; oturumlar listelenir ve sürer."""

import asyncio
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli import app as cli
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


def make_session(tmp_path: Path) -> tuple[ChatSession, list[tuple[str, str | None]]]:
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
    assert first.name.endswith("a-proje")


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
    assert session.label == "sol · düşünme: high · chatgpt"
    assert built[-1] == ("sol", "high")
    started = [e for e in read_session(session.log.path) if isinstance(e, TaskStarted)]
    assert [(e.model, e.effort) for e in started] == [("luna", None), ("sol", None)]


async def test_bad_choices_change_nothing(tmp_path: Path) -> None:
    session, built = make_session(tmp_path)
    assert "yok" in (await session.run("/model gpt-99")).text
    assert "yok" in (await session.run("/effort high")).text  # luna'da high yok
    assert "yok" in (await session.run("/model 9")).text
    assert "Bilinmeyen" in (await session.run("/uçur")).text
    assert session.label == "luna · düşünme: varsayılan · chatgpt" and len(built) == 1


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
    assert "yok" in (await session.run("/resume 7")).text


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


async def test_anatomy_switch_changes_tools_prompt_and_resets_grants(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    session.permissions.grant("write_file")

    reply = await session.run("/anatomy raw")

    assert "raw" in reply.text and session.tools.specs() == []
    assert session.agent.history[0].text == "talimat:raw"  # type: ignore[union-attr]
    assert "araç yok" in (await session.run("/tools")).text
    await session.run("/anatomy bash")
    assert "bash" in [s.name for s in session.tools.specs()]
    assert (
        session.permissions.decide(
            ToolCall(id="w", name="write_file", arguments='{"path": "a", "content": ""}')
        )
        is Decision.ASK
    )
    assert "yok" in (await session.run("/anatomy uçuş")).text


async def test_anatomy_picker_toggles_layers_and_keeps_them_across_presets(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    toggle = next(c for c in picker.choices if c.detail.startswith("loop_guard"))
    assert not toggle.current and toggle.value == "files+loop_guard"

    await session.choose("anatomy", toggle.value)
    assert session.anatomy.loop_guard and session.anatomy.name == "files+loop_guard"
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    bash = next(c for c in picker.choices if c.label == "bash")
    assert bash.value == "bash+loop_guard"  # paket değişince açık katman korunur
    off = next(c for c in picker.choices if c.detail.startswith("loop_guard"))
    assert off.current and off.value == "files"

    assert "katman yok" in (await session.run("/anatomy files+uydurma")).text


async def test_anatomy_picker_offers_the_product_default_first(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    reply = await session.run("/anatomy")
    picker = reply.picker
    assert picker is not None
    first = picker.choices[0]
    assert first.group == "Önerilen" and first.value == DEFAULT_PRESET and not first.current
    assert "Deney tabanı açık" in picker.title
    bases = [c for c in picker.choices if c.value in ("raw", "files", "bash", "full")]
    assert [c.label for c in bases] == ["raw", "files", "bash", "full"]
    assert next(c for c in bases if c.label == "files").current

    reply = await session.choose("anatomy", DEFAULT_PRESET)
    assert "ürün varsayılanı" in reply.text and DEFAULT_PRESET not in reply.text
    assert "ürün varsayılanı" in (await session.run("/status")).text
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    assert picker.choices[0].current
    assert not any(c.current for c in picker.choices if c.group == "Deney")
    assert "Deney tabanı açık" not in picker.title
    groups = list(dict.fromkeys(c.group for c in picker.choices))
    assert groups == ["Önerilen", "Açık katmanlar", "Deney"]  # every daily layer is on
    assert all(c.current for c in picker.choices if c.group == "Açık katmanlar")
    await session.choose("anatomy", "bash")
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    daily = [c for c in picker.choices if c.group == "Günlük katmanlar"]
    assert daily and all(not c.current for c in daily)


async def test_anatomy_picker_has_no_instruction_rows_but_status_has_them(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    picker = (await session.run("/anatomy")).picker
    assert picker is not None
    assert not [c for c in picker.choices if c.value.startswith("section:")]
    assert "ilk görevde eklenir" in (await session.run("/status")).text

    await turn(session, "selam")
    status = (await session.run("/status")).text
    assert "taban" in status and "proje" in status and "ilk görevde" not in status


async def test_tools_status_and_usage_describe_the_session(tmp_path: Path) -> None:
    session, _ = make_session(tmp_path)
    assert "henüz tur yok" in (await session.run("/usage")).text

    tools = (await session.run("/tools")).text
    assert "| `read_file` |" in tools and "sormadan" in tools and "sorar" in tools
    await turn(session, "selam")
    status = (await session.run("/status")).text
    assert "chatgpt" in status and "`luna`" in status and str(tmp_path) in status
    assert "**Talimat:** taban custom" in status
    usage = (await session.run("/cost")).text  # takma ad
    assert "Tur / model çağrısı | 1 / 1" in usage
    assert "Girdi tokenı | —" in usage  # sahte model sayım vermez; 0 yazılmaz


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
    assert not reply.reset and "yeni oturum" in reply.text


def test_usage_shows_the_cache_share_and_harness_interventions() -> None:
    def reply(step: int, cached: int | None) -> ModelReplied:
        usage = TokenUsage(input_tokens=1000, output_tokens=10, cached_tokens=cached)
        return ModelReplied(step=step, text="", usage=usage)

    guard = HarnessIntervened(step=2, layer="loop_guard", action="warn", summary="read_file 3. kez")
    text = usage_text([TaskStarted(task="t"), reply(1, 0), reply(2, 750), guard])
    assert "| önbellekten | 750 (%38) |" in text.replace("  ", "")
    assert "| Openhood müdahalesi | 1 (loop_guard ×1) |" in text
    # Bir çağrı sayım vermediyse yüzde uydurulmaz.
    partial = usage_text([TaskStarted(task="t"), reply(1, None), reply(2, 750)])
    assert "en az 750 |" in partial and "%" not in partial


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
    assert newest.label == "kdv raporu" and newest.group == "Bugün"
    assert "2 tur" in newest.detail and "son: kdv raporunu kısalt" in newest.detail

    actions = (await session.choose("sessions", "2")).picker
    assert actions is not None and [c.label for c in actions.choices] == [
        "Devam et",
        "Panelde aç",
        "Dışa aktar",
    ]
    exported = await session.choose("session", actions.choices[2].value)
    target = Path(exported.text.split("`")[1])
    text = target.read_text(encoding="utf-8")
    assert "## Sen" in text and "indirim hatası" in text
    resumed = await session.choose("session", actions.choices[0].value)
    assert resumed.reset and resumed.transcript[0] == ("Sen", "indirim hatası")

    found = await session.run("/resume kdv")  # tek eşleşme: doğrudan devam
    assert found.reset and found.transcript[0] == ("Sen", "kdv raporu")
    assert "geçen oturum yok" in (await session.run("/resume uçak")).text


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
    assert session.anatomy.memory and "context.yaml" in on.text  # neden çalışmayacağını söyler
    off = await session.run("/memory")
    assert not session.anatomy.memory and off.text.startswith("Hafıza kapandı")

    assert "git deposu değil" in (await session.run("/diff")).text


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
    assert (session.panel, session.thinking) == ("ozet", "katli")
    listing = asyncio.run(session.run("/panel"))
    assert listing.picker is not None and [c.value for c in listing.picker.choices] == [
        "ozet",
        "akis",
        "kapali",
    ]
    reply = asyncio.run(session.run("/flow Akış"))  # takma ad + Türkçe harf
    assert reply.display and session.panel == "akis"
    assert "yok" in asyncio.run(session.run("/panel yan")).text and session.panel == "akis"
    assert session.cycle_panel() == "kapali" and session.cycle_panel() == "ozet"
    assert asyncio.run(session.run("/thinking GİZLİ")).display and session.thinking == "gizli"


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
    assert "kısa" in reply.text and session.style == "concise"
    kinds = [s.kind for s in session.agent.instructions.sections]
    assert kinds == ["base", "style"]
    assert "## Response style: concise" in session.agent.instructions.text()
    assert len(session.agent.history) > 1  # geçmiş korundu

    await session.run("/style default")
    assert [s.kind for s in session.agent.instructions.sections] == ["base"]
    assert "yok" in (await session.run("/style uzun")).text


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

    assert "bypassPermissions" in (await session.run("/permissions bypassPermissions")).text
    assert session.permissions.decide(write) is Decision.ALLOW
    assert session.permissions.decide(outside) is Decision.ALLOW
    assert session.agent.permissions is session.permissions
    for rebuild in ("/anatomy bash", "/new", "/model sol", "/effort low"):
        await session.run(rebuild)
        assert session.permissions.bypass, rebuild
        assert session.agent.permissions.decide(outside) is Decision.ALLOW, rebuild
    assert "bypassPermissions" in (await session.run("/status")).text

    await session.run("/permissions default")
    assert session.permissions.decide(write) is Decision.ASK
    assert "adlı izin kipi yok" in (await session.run("/permissions bilinmeyen")).text
    assert any(c.name == "/permissions" for c in COMMANDS)


async def test_style_accepts_turkish_names_and_cycle_permissions_toggles_bypass(
    tmp_path: Path,
) -> None:
    session, _ = make_session(tmp_path)
    assert "kısa" in (await session.run("/style kısa")).text and session.style == "concise"
    picker = (await session.run("/style")).picker
    assert picker is not None and [c.label for c in picker.choices] == [
        "varsayılan",
        "kısa",
        "anlatan",
    ]
    assert "- **Düşünme:**" in (await session.run("/status")).text
    assert session.permissions.bypass is False
    assert session.cycle_permissions().value == "bypassPermissions" and session.permissions.bypass
    assert session.cycle_permissions().value == "default" and not session.permissions.bypass
