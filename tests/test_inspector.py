"""Görev sonrası inceleme: gerçek kayıt, eksik ölçümler, güvenli HTML ve eski biçim."""

import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from openhood.cli.inspector import render_report, summary_items, write_report
from openhood.core.events import (
    ContextAssembled,
    Event,
    ModelReplied,
    TaskFinished,
    TaskStarted,
    ToolFinished,
)
from openhood.core.instructions import SectionInfo
from openhood.core.session_log import SessionLogger
from openhood.messages import SystemMessage, TokenUsage, ToolCall, ToolResult, ToolSpec, UserMessage


def turn(usage: TokenUsage | None = None) -> list[Event]:
    return [
        TaskStarted(task="Dosyayı incele", model="test-model"),
        ModelReplied(step=1, text="Sonuç", usage=usage, duration_seconds=2),
        TaskFinished(reason="done", steps=1, duration_seconds=3),
    ]


def test_unknown_usage_is_not_zero_and_zero_is_not_missing() -> None:
    missing = dict(summary_items(turn()))
    assert missing["Girdi tokeni"] == "—"
    assert missing["Çıktı tokeni"] == "—"
    assert missing["Hız (token/sn)"] == "—"
    zero = dict(summary_items(turn(TokenUsage(input_tokens=0, output_tokens=0))))
    assert zero["Girdi tokeni"] == "0" and zero["Çıktı tokeni"] == "0"
    assert zero["Hız (token/sn)"] == "0,00"


def test_totals_and_rate_do_not_add_subsets_and_reject_partial_counts() -> None:
    events = turn(
        TokenUsage(input_tokens=100, output_tokens=20, cached_tokens=80, reasoning_tokens=5)
    )
    totals = dict(summary_items(events))
    assert totals["Girdi tokeni"] == "100"
    assert totals["Çıktı tokeni"] == "20"
    assert totals["Hız (token/sn)"] == "10,00"
    events.insert(2, ModelReplied(step=2, text="Kullanım yok", duration_seconds=1))
    assert dict(summary_items(events))["Çıktı tokeni"] == "—"
    assert dict(summary_items(events))["Hız (token/sn)"] == "—"


def test_missing_finish_is_not_success_or_a_complete_total() -> None:
    events = turn(TokenUsage(input_tokens=5, output_tokens=2))[:-1]
    totals = dict(summary_items(events))
    assert totals["Durum"] == "Yarım kaldı"
    assert totals["Çıktı tokeni"] == "—"
    assert "Yarım kaldı" in render_report(events, "old.jsonl")


@pytest.mark.parametrize(
    "reason,label",
    [("error", "Hata"), ("cancelled", "Durduruldu"), ("step_limit", "Adım sınırı doldu")],
)
def test_non_success_states_are_distinct(reason: str, label: str) -> None:
    finish = TaskFinished.model_validate({"reason": reason, "steps": 1, "error": "Örnek hata"})
    assert dict(summary_items([finish]))["Durum"] == label
    assert "Örnek hata" in render_report([finish], "x")


def test_untrusted_text_and_tool_data_never_become_html() -> None:
    payload = '</pre><script>alert("x")</script><img src=x onerror=alert(1)>'
    call = ToolCall(id=payload, name=payload, arguments=payload)
    events: list[Event] = [
        TaskStarted(task=payload, model=payload, effort=payload),
        ContextAssembled(
            step=1,
            messages=(SystemMessage(text=payload), UserMessage(text=payload)),
            tools=(ToolSpec(name=payload, description=payload, parameters={payload: payload}),),
        ),
        ModelReplied(step=1, text=payload, tool_calls=(call,)),
        ToolFinished(
            call=call, result=ToolResult(tool_call_id=payload, content=payload, is_error=True)
        ),
    ]
    html = render_report(events, payload)
    assert "<script>" not in html and "<img" not in html
    assert "&lt;script&gt;" in html and "&lt;img" in html
    assert "Content-Security-Policy" in html
    assert "<details>" in html and "<summary>" in html
    assert "hassas bilgi" in html


def test_turns_are_separate_even_when_step_and_call_ids_repeat() -> None:
    html = render_report([*turn(), *turn()], "two.jsonl")
    assert "Görev 1" in html and "Görev 2" in html
    assert html.count("Dosyayı incele") == 2
    assert "Bu kayıtta henüz olay yok" in render_report([], "empty.jsonl")


def test_old_log_and_exclusive_output_preserve_source_and_user_file(tmp_path: Path) -> None:
    source = tmp_path / "old.jsonl"
    old = '{"kind":"task_started","task":"eski"}\n'
    old += '{"kind":"model_replied","step":1,"text":"cevap"}\n'
    old += '{"kind":"task_finished","reason":"done","steps":1}\n'
    source.write_text(old, encoding="utf-8")
    user_file = source.with_suffix(".html")
    user_file.write_text("Kullanıcının dosyası", encoding="utf-8")
    report = write_report(source)
    assert report != user_file
    assert "eski" in report.read_text(encoding="utf-8")
    assert user_file.read_text(encoding="utf-8") == "Kullanıcının dosyası"
    assert source.read_text(encoding="utf-8") == old
    with pytest.raises(ValueError, match="oturum kaydı"):
        write_report(source, source)
    with pytest.raises(FileExistsError):
        write_report(source, user_file)
    if hasattr(Path, "hardlink_to"):
        alias = tmp_path / "alias.html"
        alias.hardlink_to(source)
        with pytest.raises(FileExistsError):
            write_report(source, alias)
        assert source.read_text(encoding="utf-8") == old


def test_jsonl_report_keeps_full_real_tool_result(tmp_path: Path) -> None:
    call = ToolCall(id="1", name="read_file", arguments='{"path":"a.txt"}')
    result = "\n".join(f"satır {n}" for n in range(100))
    log = SessionLogger(tmp_path / "events.jsonl")
    log.write(TaskStarted(task="oku"))
    log.write(ToolFinished(call=call, result=ToolResult(tool_call_id="1", content=result)))
    html = write_report(log.path).read_text(encoding="utf-8")
    assert "satır 99" in html and "a.txt" in html


def test_context_shows_what_was_sent_and_its_size_per_role() -> None:
    context = ContextAssembled(
        step=1,
        messages=(SystemMessage(text="talimat"), UserMessage(text="görevim")),
        tools=(ToolSpec(name="read_file", description="okur", parameters={}),),
    )
    html = render_report([TaskStarted(task="t"), context], "c.jsonl")
    assert "Modele giden bağlam · adım 1 · 2 mesaj · 1 araç" in html
    assert "system" in html and "talimat" in html and "görevim" in html
    assert "7 karakter" in html  # "talimat" ve "görevim" ayrı ayrı 7 karakter


def test_auto_report_overwrites_its_own_previous_report(tmp_path: Path) -> None:
    log = SessionLogger(tmp_path / "oturum.jsonl")
    log.write(TaskStarted(task="ilk tur"))
    first = write_report(log.path)
    log.write(TaskStarted(task="ikinci tur"))
    second = write_report(log.path)
    assert second == first == log.path.with_suffix(".html")
    assert "ikinci tur" in second.read_text(encoding="utf-8")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["oturum.html", "oturum.jsonl"]


def test_auto_report_overwrite_keeps_the_report_file_mode(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("dosya modu POSIX'te anlamlı")
    log = SessionLogger(tmp_path / "oturum.jsonl")
    log.write(TaskStarted(task="ilk"))
    target = write_report(log.path)
    os.chmod(target, 0o644)
    log.write(TaskStarted(task="ikinci"))
    assert write_report(log.path) == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_report_overwrite_cleans_temp_and_keeps_old_report_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = SessionLogger(tmp_path / "oturum.jsonl")
    log.write(TaskStarted(task="ilk"))
    target = write_report(log.path)
    before = target.read_text(encoding="utf-8")
    log.write(TaskStarted(task="ikinci"))

    def boom(descriptor: int) -> None:
        raise OSError("disk dolu")

    monkeypatch.setattr("openhood.cli.inspector.os.fsync", boom)
    with pytest.raises(OSError):
        write_report(log.path)
    assert target.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["oturum.html", "oturum.jsonl"]


def test_report_prints_repeated_context_only_once() -> None:
    first = (SystemMessage(text="UZUN_TALIMAT"), UserMessage(text="görev"))
    events = [
        TaskStarted(task="görev"),
        ContextAssembled(step=1, messages=first),
        ContextAssembled(step=2, messages=(*first, UserMessage(text="YENI_MESAJ"))),
    ]
    html = render_report(events, "oturum.jsonl")
    assert html.count("UZUN_TALIMAT") == 1
    assert "İlk 2 mesaj adım 1 bağlamındakiyle birebir aynı" in html
    assert "YENI_MESAJ" in html and "adım 2 · 3 mesaj" in html


def test_turn_start_lists_the_instruction_sections_in_order() -> None:
    sections = (
        SectionInfo(kind="base", name="system.md", source="prompts/system.md", chars=1200),
        SectionInfo(kind="project", name="AGENTS.md", source="AGENTS.md", chars=80),
        SectionInfo(kind="language", name="Turkish", source="settings.language", chars=120),
    )
    html = render_report([TaskStarted(task="t", instructions=sections)], "c.jsonl")

    assert "Talimat bölümleri" in html
    assert html.index("taban") < html.index("proje") < html.index("ayarlardaki dil")
    assert "1.200" in html


def test_report_overwrite_keeps_an_existing_tmp_file_and_symlink(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    log = SessionLogger(tmp_path / "oturum.jsonl")
    log.write(TaskStarted(task="ilk"))
    target = write_report(log.path)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text("kullanıcının geçici dosyası", encoding="utf-8")

    log.write(TaskStarted(task="ikinci"))
    assert write_report(log.path) == target
    assert "ikinci" in target.read_text(encoding="utf-8")
    assert temporary.read_text(encoding="utf-8") == "kullanıcının geçici dosyası"

    temporary.unlink()
    victim = tmp_path / "kurban.txt"
    victim.write_text("dokunma", encoding="utf-8")
    symlink(victim, temporary)
    log.write(TaskStarted(task="üçüncü"))
    assert write_report(log.path) == target
    assert "üçüncü" in target.read_text(encoding="utf-8")
    assert victim.read_text(encoding="utf-8") == "dokunma"
    assert temporary.is_symlink()
