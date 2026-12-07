"""JSONL kaydından çevrimdışı, çalıştırılabilir içerik barındırmayan inceleme raporu."""

import json
from collections.abc import Sequence
from html import escape
from pathlib import Path

from openhood.cli.themes import report_css
from openhood.cli.timeline import build_turns, render_turn
from openhood.core.context import grouped
from openhood.core.events import (
    CodeBlocksSaved,
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    PromptRefined,
    QuestionAsked,
    Steered,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.instructions import SectionInfo
from openhood.core.metrics import ReadStats, WorkStats, read_stats, work_stats
from openhood.core.session_log import compact_context, read_session
from openhood.messages import AssistantMessage, Message, ToolResult

_STATUS = {
    "done": "Tamamlandı",
    "step_limit": "Adım sınırı",
    "error": "Hata",
    "cancelled": "Durduruldu",
}


def code_blocks_summary(event: CodeBlocksSaved) -> str:
    """Seviye 0'da harness'ın cevaptan çıkarıp yazdığı dosyalar; bütün ön yüzler bunu yazar."""
    parts = [
        f"{len(event.saved)} dosya kaydedildi"
        + (f": {', '.join(event.saved)}" if event.saved else "")
    ]
    if event.rejected:
        parts.append(f"reddedilen: {', '.join(event.rejected)}")
    if event.unnamed:
        parts.append(f"yolsuz blok: {event.unnamed}")
    return " · ".join(parts)


LAYER_NAMES = {
    "loop_guard": "Takılma uyarısı",
    "output_limit": "Çıktı sınırı",
    "agents_md": "Proje talimatı",
    "memory": "Hafıza",
    "test_guard": "Test koruyucusu",
    "context_prune": "Bağlam budama",
    "compaction": "Bağlam özeti",
    "checkpoint": "Kontrol noktası",
    "finish_check": "Bitiş kontrolü",
    "prompt_refine": "Netleştirme",
}
_ACTIONS = {
    "warn": "modele hatırlatıldı",
    "block": "çağrı çalıştırılmadı",
    "truncate": "ortası kesildi, modele söylendi",
    "inject": "sistem talimatına eklendi",
    "recall": "sonuca not eklendi",
    "skip": "bir şey eklemedi",
    "prune": "eski araç sonuçları bağlamdan çıkarıldı",
    "start": "özet çağrısı yapılıyor",
    "save": "alındı (/undo ile geri dönülebilir)",
    "rewrite": "mesaj yeniden yazıldı",
    "keep": "mesaj aynen gitti",
}


# Talimat bölümlerinin türleri (core/instructions.py); sıra talimattaki sıradır.
SECTION_KINDS = {
    "base": "taban",
    "layer": "katman",
    "style": "üslup",
    "user": "kullanıcı",
    "project": "proje",
    "memory": "hafıza",
    "skills": "skill'ler",
    "env": "ortam",
    "language": "dil",
}


def section_label(info: SectionInfo) -> str:
    """Bir talimat bölümü tek satırda: `taban system.md · 412 karakter`."""
    return f"{SECTION_KINDS.get(info.kind, info.kind)} {info.name} · {grouped(info.chars)} karakter"


def instructions_line(sections: Sequence[SectionInfo]) -> str:
    """Turun talimatı tek satırda: `taban system.md · katman tool_guidance · dil Turkish`."""
    return " · ".join(f"{SECTION_KINDS.get(s.kind, s.kind)} {s.name}" for s in sections)


def intervention_summary(event: HarnessIntervened) -> str:
    """Harness katmanının araya girişi; bütün ön yüzler bunu yazar."""
    layer = LAYER_NAMES.get(event.layer, event.layer)
    return f"{layer}: {event.summary} · {_ACTIONS.get(event.action, event.action)}"


_TRIGGERS = {"auto": "otomatik", "manual": "elle", "overflow": "pencere dolunca"}


def _tokens(count: int) -> str:
    return f"~{count // 1000}k" if count >= 1000 else f"~{count}"


def compaction_summary(event: ContextCompacted) -> str:
    """Bağlam özetlendi satırı; bütün ön yüzler bunu yazar."""
    return (
        f"Bağlam özetlendi · {_tokens(event.tokens_before)} → {_tokens(event.tokens_after)} token"
        f" · {_TRIGGERS.get(event.trigger, event.trigger)}"
    )


def reread_text(reading: ReadStats) -> str:
    """ "%48 (590 / 1.230)": okunan satırların ne kadarı daha önce okunmuştu."""
    if reading.reread_ratio is None:
        return "—"
    counts = f"{reading.reread_lines:,} / {reading.lines_read:,}".replace(",", ".")
    return f"%{reading.reread_ratio * 100:.0f} ({counts})"


def work_rows(work: WorkStats) -> list[tuple[str, str]]:
    """İlk düzenleme, doğrulama kuyruğu, tepe bağlam: maliyetin nereden geldiğinin özeti."""
    if work.first_edit_step is None:
        first = "düzenleme yok" if work.steps else "—"
    else:
        share = work.first_edit_share
        first = f"{work.first_edit_step}. çağrı" + (f" (%{share * 100:.0f})" if share else "")
    return [
        ("İlk düzenleme", first),
        (
            "Son düzenlemeden sonra",
            f"{work.after_last_edit} çağrı" if work.after_last_edit is not None else "—",
        ),
        ("Tepe bağlam", f"{work.peak_context:,}".replace(",", ".") if work.peak_context else "—"),
    ]


def summary_items(events: Sequence[Event]) -> list[tuple[str, str]]:
    """Aynı ölçüm tanımları terminal ve HTML'de kullanılır; kısmi toplam uydurulmaz."""
    replies = [e for e in events if isinstance(e, ModelReplied)]
    tools = [e for e in events if isinstance(e, ToolFinished)]
    finishes = [e for e in events if isinstance(e, TaskFinished)]
    finish = finishes[-1] if finishes else None
    complete = finish is not None and finish.reason in {"done", "step_limit"}
    model_seconds = (
        sum(e.duration_seconds for e in replies if e.duration_seconds is not None)
        if complete and replies and all(e.duration_seconds is not None for e in replies)
        else None
    )
    inputs = [e.usage.input_tokens if e.usage else None for e in replies]
    outputs = [e.usage.output_tokens if e.usage else None for e in replies]
    input_total = (
        sum(n for n in inputs if n is not None)
        if complete and inputs and all(n is not None for n in inputs)
        else None
    )
    output_total = (
        sum(n for n in outputs if n is not None)
        if complete and outputs and all(n is not None for n in outputs)
        else None
    )
    cached = [e.usage.cached_tokens if e.usage else None for e in replies]
    cache_share = (
        sum(n for n in cached if n is not None) / input_total
        if input_total and cached and all(n is not None for n in cached)
        else None
    )
    interventions = sum(isinstance(e, HarnessIntervened) for e in events)
    reading = read_stats(events)
    return [
        ("Durum", _STATUS[finish.reason] if finish else "Yarım kaldı"),
        ("Tur süresi", seconds(finish.duration_seconds if finish else None)),
        ("Model süresi", seconds(model_seconds)),
        ("Model yanıtı", str(len(replies))),
        ("Araç sonucu / hata", f"{len(tools)} / {sum(e.result.is_error for e in tools)}"),
        ("Girdi tokenı", str(input_total) if input_total is not None else "—"),
        ("Çıktı tokenı", str(output_total) if output_total is not None else "—"),
        ("Önbellekten girdi", f"%{cache_share * 100:.0f}" if cache_share is not None else "—"),
        ("Openhood müdahalesi", str(interventions)),
        ("Tekrar okunan satır", reread_text(reading)),
        *work_rows(work_stats(events)),
        (
            "Ortalama token/sn",
            f"{output_total / model_seconds:.2f}"
            if output_total is not None and model_seconds and model_seconds > 0
            else "—",
        ),
    ]


def seconds(value: float | None) -> str:
    return f"{value:.3f} sn" if value is not None else "—"


def _pre(text: str) -> str:
    return f"<pre>{escape(text)}</pre>"


def _message_text(message: Message) -> str:
    """Mesajın modele giden metni; araç istekleri ad ve ham argümanla yazılır."""
    match message:
        case AssistantMessage(text=text, tool_calls=calls):
            return "\n".join([text, *(f"{c.name}({c.arguments})" for c in calls)]).strip()
        case ToolResult(content=content):
            return content
        case _:
            return message.text


def _event_html(event: Event, previous: ContextAssembled | None = None) -> str:
    """`previous`: aynı turdaki bir önceki bağlam; onunla aynı baş kısım yeniden basılmaz."""
    detail = ""
    match event:
        case TaskStarted(instructions=sections):
            title = "Görev başladı"
            if sections:
                rows = "".join(
                    f"<tr><td>{escape(SECTION_KINDS.get(i.kind, i.kind))}</td>"
                    f"<td>{escape(i.name)}</td><td>{escape(i.source)}</td>"
                    f"<td>{grouped(i.chars)}</td></tr>"
                    for i in sections
                )
                detail += (
                    "<h4>Talimat bölümleri (bu sırayla tek sistem mesajı)</h4>"
                    "<table><tr><th>tür</th><th>ad</th><th>kaynak</th><th>karakter</th></tr>"
                    f"{rows}</table>"
                )
        case ContextAssembled(step=step, messages=messages, tools=tools):
            title = f"Modele giden bağlam · adım {step} · {len(messages)} mesaj · {len(tools)} araç"
            same = compact_context(event, previous)
            if same.reused:
                detail += (
                    f"<p>İlk {same.reused} mesaj adım {previous.step if previous else '?'} "
                    "bağlamındakiyle birebir aynı; aşağıda yalnız sonrası var.</p>"
                )
            for message in messages[same.reused :]:
                text = _message_text(message)
                detail += f"<h4>{escape(message.role)} · {len(text)} karakter</h4>" + _pre(text)
            if same.tools_reused:
                detail += "<p>Araç şemaları önceki bağlamdakiyle aynı.</p>"
                tools = ()
            for spec in tools:
                schema = f"{spec.description}\n{json.dumps(spec.parameters, ensure_ascii=False)}"
                detail += f"<h4>Araç şeması: {escape(spec.name)}</h4>" + _pre(schema)
        case ContextCompacted(step=step, summary=summary, focus=focus, messages=messages):
            title = f"{compaction_summary(event)} · adım {step}"
            detail = f"<p>Yeni geçmiş: özet + {max(len(messages) - 1, 0)} kullanıcı mesajı.</p>"
            if focus:
                detail += f"<p>Odak: {escape(focus)}</p>"
            if event.usage and event.usage.input_tokens is not None:
                detail += (
                    f"<p>Özet çağrısı: {event.usage.input_tokens} girdi / "
                    f"{event.usage.output_tokens or 0} çıktı token · "
                    f"{seconds(event.duration_seconds)}</p>"
                )
            detail += _pre(summary)
        case ModelStarted(step=step):
            title = f"Model çağrısı başladı · adım {step}"
        case ModelTextDelta(step=step, text=text):
            title = f"Kısmi model metni · adım {step} (tamamlanmadı)"
            detail = _pre(text)
        case ModelReasoningDelta(step=step, text=text):
            title = f"Kısmi düşünce · adım {step} (tamamlanmadı)"
            detail = _pre(text)
        case ModelReplied(step=step):
            title = f"Model yanıtı · adım {step} · {seconds(event.duration_seconds)}"
            detail = _pre(event.text) if event.text else "<p>Metin yok; araç isteği olabilir.</p>"
            detail += f"<p>İlk metne kadar: {seconds(event.first_text_seconds)}</p>"
            if event.usage:
                usage = event.usage
                fields = [
                    ("Girdi", usage.input_tokens),
                    ("Çıktı", usage.output_tokens),
                    ("Cache (girdinin alt kümesi)", usage.cached_tokens),
                    ("Reasoning (çıktının alt kümesi)", usage.reasoning_tokens),
                ]
                detail += (
                    "<dl class='metrics'>"
                    + "".join(
                        f"<div><dt>{escape(label)}</dt><dd>{n if n is not None else '—'}</dd></div>"
                        for label, n in fields
                    )
                    + "</dl>"
                )
            else:
                detail += "<p>Token kullanımı: — (bildirilmedi)</p>"
            for call in event.tool_calls:
                detail += f"<h4>Araç isteği: {escape(call.name)} · {escape(call.id)}</h4>"
                detail += _pre(call.arguments)
        case PermissionRequested(call=call):
            title = f"İzin istendi · {call.name} · {call.id}"
            detail = _pre(call.arguments)
        case PromptRefined(original=original, refined=refined, english=english):
            title = "Mesaj netleştirildi (prompt_refine) · seçim kullanıcıda"
            detail = _pre(
                f"Yazılan:\n{original}\n\nKendi dilinde:\n{refined}\n\nİngilizce:\n{english}"
            )
        case QuestionAsked(question=question, options=options):
            title = f"Ajan kullanıcıya sordu · adım {event.step}"
            detail = _pre("\n".join([question, *(f"{i}. {o}" for i, o in enumerate(options, 1))]))
        case Steered(step=step, text=text):
            title = f"Kullanıcı araya girdi · adım {step}"
            detail = _pre(text)
        case ToolStarted(call=call):
            title = f"Araç başladı · {call.name} · {call.id}"
            detail = _pre(call.arguments)
        case ToolFinished(call=call, result=result):
            state = "Hata" if result.is_error else "Sonuç alındı"
            title = f"{state} · {call.name} · {call.id} · {seconds(event.duration_seconds)}"
            detail = "<h4>Argümanlar</h4>" + _pre(call.arguments)
            detail += "<h4>Gerçek araç sonucu</h4>" + _pre(result.content)
        case CodeBlocksSaved(step=step):
            title = f"Openhood cevaptaki kod bloklarını yazdı · adım {step}"
            detail = f"<p>{escape(code_blocks_summary(event))}</p>"
        case HarnessIntervened(step=step):
            title = f"Openhood araya girdi · adım {step} · {intervention_summary(event)}"
        case TaskFinished():
            title = f"{_STATUS[event.reason]} · {event.steps} adım"
            detail = _pre(event.error) if event.error else ""
    stamp = event.timestamp.isoformat() if event.timestamp else "Zaman: —"
    if not detail:
        return f"<li><p>{escape(title)}</p><small>{escape(stamp)}</small></li>"
    return (
        f"<li><details><summary>{escape(title)}</summary>"
        f"<small>{escape(stamp)}</small>{detail}</details></li>"
    )


# Raporun kendi imzası: üstüne yazılabilecek dosyayı kullanıcı dosyasından ayırır.
REPORT_MARK = '<meta name="generator" content="harness-inspector">'


def _events_html(events: Sequence[Event]) -> str:
    previous: ContextAssembled | None = None
    parts: list[str] = []
    for event in events:
        parts.append(_event_html(event, previous))
        if isinstance(event, ContextAssembled):
            previous = event
    return "".join(parts)


def render_report(events: Sequence[Event], source: str) -> str:
    """Her tur için okunur zaman çizelgesi; en altta ham olay kaydının tamamı (kapalı)."""
    turns: list[list[Event]] = []
    for event in events:
        if isinstance(event, TaskStarted) or not turns:
            turns.append([])
        turns[-1].append(event)
    views = build_turns(list(events))
    sections: list[str] = []
    for number, (turn, view) in enumerate(zip(turns, views, strict=False), start=1):
        metrics = "".join(
            f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>"
            for label, value in summary_items(turn)
        )
        completed_steps = {e.step for e in turn if isinstance(e, ModelReplied)}
        visible = [
            e
            for e in turn
            if not isinstance(e, ModelTextDelta | ModelReasoningDelta)
            or e.step not in completed_steps
        ]
        sections.append(
            f"<section class='turn' aria-labelledby='turn-{number}'>"
            f"<h2 id='turn-{number}'>Tur {number}</h2>"
            + render_turn(view)
            + "<details class='raw'><summary>Ham olay kaydı ve ölçümler "
            f"({len(visible)} olay)</summary><dl class='metrics'>{metrics}</dl><ol>"
            + _events_html(visible)
            + "</ol></details></section>"
        )
    content = "".join(sections) if sections else "<p>Bu kayıtta henüz olay yok.</p>"
    css = (
        report_css() + "\n" + Path(__file__).with_name("inspector.css").read_text(encoding="utf-8")
    )
    return (
        '<!doctype html><html lang="tr"><head><meta charset="utf-8">'
        f"{REPORT_MARK}"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;; '
        'base-uri &#39;none&#39;; form-action &#39;none&#39;">'
        f"<title>Koşu incelemesi · Openhood</title><style>{css}</style></head>"
        '<body><a class="skip" href="#main">Kayda geç</a><main id="main">'
        '<header><p class="eyebrow">OPENHOOD / KOŞU İNCELEMESİ</p>'
        "<h1>Koşu incelemesi</h1>"
        f'<p class="source">{escape(source)}</p>'
        "<p class='sub'>Yerel kayıt; istemler ve dosya içerikleri hassas bilgi içerebilir. "
        "Paylaşmadan önce kontrol edin.</p></header>"
        f"{content}<footer><h2>Ölçümler nasıl okunur?</h2>"
        "<p>—: ölçülmedi veya tam toplam için veri eksik. Model süresi ağ ve sağlayıcı "
        "beklemesini de içerir. İlk kelime süresi ilk boş olmayan metin parçasına kadardır; "
        "yalnız araç isteyen yanıtta yoktur.</p>"
        "<p>Önbellek ve düşünme tokenları alt kümedir, toplamlara tekrar eklenmez. Düşünce "
        "özeti sağlayıcının verdiği özettir; modelin iç düşüncesinin kendisi değildir. ≈ ile "
        "yazılan dosya tokenları tahmindir. Tamamlandı, model döngüsünün sona erdiğini "
        "belirtir; testlerin geçtiğini garanti etmez.</p>"
        "</footer></main></body></html>"
    )


def _is_report(path: Path) -> bool:
    """Dosya daha önce bu modülün yazdığı bir rapor mu (baştaki imzadan)?"""
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            return REPORT_MARK in stream.read(400)
    except OSError:
        return False


def write_report(log_path: Path, output: Path | None = None) -> Path:
    """Kullanıcı dosyalarını ezmez. Otomatik hedef (`<kayıt>.html`) bizim eski raporumuzsa
    üstüne yazılır (oturum başına tek rapor); başka bir dosyaysa yeni bir ad seçilir."""
    if output is not None and output.resolve() == log_path.resolve():
        raise ValueError("Rapor hedefi oturum kaydı olamaz.")
    html = render_report(read_session(log_path), str(log_path))
    target = output or log_path.with_suffix(".html")
    index = 1
    while True:
        try:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(html)
            return target
        except FileExistsError:
            if output is not None:
                raise
            if target.is_file() and _is_report(target):
                temporary = target.with_name(target.name + ".tmp")
                temporary.write_text(html, encoding="utf-8")
                temporary.replace(target)
                return target
            index += 1
            target = log_path.with_name(f"{log_path.stem}-{index}.html")
