"""JSONL kaydından çevrimdışı, çalıştırılabilir içerik barındırmayan inceleme raporu."""

import json
import os
import stat
import tempfile
from collections.abc import Sequence
from html import escape
from pathlib import Path

from openhood.cli import copy
from openhood.cli.themes import report_css
from openhood.cli.timeline import build_turns, render_turn
from openhood.cli.tool_rows import is_blocked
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
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.metrics import ReadStats, WorkStats, read_stats, work_stats
from openhood.core.session_log import compact_context, read_session
from openhood.messages import AssistantMessage, Message, ToolResult


def code_blocks_summary(event: CodeBlocksSaved) -> str:
    """Files the harness wrote out of the reply at level 0; every front end prints this."""
    return copy.code_blocks_text(event.saved, event.rejected, event.unnamed)


LAYER_NAMES = copy.LAYER_NAMES
SECTION_KINDS = copy.SECTION_KINDS


def intervention_summary(event: HarnessIntervened) -> str:
    """A harness layer stepped in; every front end prints this."""
    layer = LAYER_NAMES.get(event.layer, event.layer)
    text = copy.intervention_text(event.layer, event.summary, event.data)
    label = copy.action_label(event.layer, event.action)
    return f"{layer}: {text}" + (f" · {label}" if label else "")


def compaction_summary(event: ContextCompacted) -> str:
    """The "context summarized" line; every front end prints this."""
    return copy.compaction_text(event.tokens_before, event.tokens_after, event.trigger)


def reread_text(reading: ReadStats) -> str:
    """ "%48 (1.230 satırın 590'ı)": how much of what was read had been read before."""
    if reading.reread_ratio is None:
        return "—"
    return copy.reread_text(reading.reread_ratio, reading.reread_lines, reading.lines_read)


def work_rows(work: WorkStats) -> list[tuple[str, str]]:
    """First edit, verification tail, peak context: where the cost came from."""
    if work.first_edit_step is None:
        first = copy.NO_EDIT if work.steps else "—"
    else:
        first = copy.first_edit_text(work.first_edit_step, work.steps)
    return [
        (copy.ITEM_FIRST_EDIT, first),
        (
            copy.ITEM_AFTER_LAST_EDIT,
            copy.call_count(work.after_last_edit) if work.after_last_edit is not None else "—",
        ),
        (
            copy.ITEM_PEAK_CONTEXT,
            copy.context_peak_text(work.peak_context) if work.peak_context else "—",
        ),
    ]


def summary_items(events: Sequence[Event]) -> list[tuple[str, str]]:
    """The same measure definitions in terminal and HTML; no partial totals are invented."""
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
    interventions = sum(isinstance(e, HarnessIntervened) and e.is_intervention for e in events)
    reading = read_stats(events)
    status = copy.label_of(copy.FINISH_LABELS, finish.reason) if finish else copy.UNFINISHED
    return [
        (copy.ITEM_STATUS, status),
        (copy.ITEM_TASK_TIME, seconds(finish.duration_seconds if finish else None)),
        (copy.ITEM_MODEL_TIME, seconds(model_seconds)),
        (copy.ITEM_MODEL_CALLS, copy.thousands(len(replies))),
        (
            copy.ITEM_TOOL_CALLS,
            f"{copy.thousands(len(tools))} / "
            f"{copy.thousands(sum(e.result.is_error and not is_blocked(e) for e in tools))}",
        ),
        (copy.ITEM_INPUT_TOKENS, copy.thousands(input_total) if input_total is not None else "—"),
        (
            copy.ITEM_OUTPUT_TOKENS,
            copy.thousands(output_total) if output_total is not None else "—",
        ),
        (copy.ITEM_CACHED, f"%{cache_share * 100:.0f}" if cache_share is not None else "—"),
        (copy.ITEM_INTERVENTIONS, copy.thousands(interventions)),
        (copy.ITEM_REREAD, reread_text(reading)),
        *work_rows(work_stats(events)),
        (
            copy.ITEM_SPEED,
            copy.decimal(output_total / model_seconds, 2)
            if output_total is not None and model_seconds and model_seconds > 0
            else "—",
        ),
    ]


def visible_items(events: Sequence[Event]) -> list[tuple[str, str]]:
    """summary_items without placeholders and zeros: what a live panel or /usage shows."""
    return [(label, value) for label, value in summary_items(events) if copy.is_meaningful(value)]


def seconds(value: float | None) -> str:
    return f"{copy.decimal(value)} {copy.UNIT_SECONDS}" if value is not None else "—"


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
                    f"<td>{escape(copy.section_name(i.kind, i.name))}</td>"
                    f"<td>{escape(copy.label_of(copy.SECTION_SOURCES, i.source))}</td>"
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
            title = copy.compaction_title(compaction_summary(event), step)
            detail = f"<p>{copy.compaction_history(max(len(messages) - 1, 0))}.</p>"
            if focus:
                detail += f"<p>{copy.COMPACT_FOCUS}: {escape(focus)}</p>"
            if event.usage and event.usage.input_tokens is not None:
                call = copy.compaction_call(
                    event.usage.input_tokens,
                    event.usage.output_tokens or 0,
                    seconds(event.duration_seconds),
                )
                detail += f"<p>{call}</p>"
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
        case SubagentPart(phase=phase):
            title = copy.part_line(event.role, event.title, phase, event.result, event.denials)
            used = " · ".join(x for x in (event.provider, event.model, event.effort) if x)
            detail = _pre("\n".join(x for x in (used, event.action) if x)) if used else ""
        case TaskFinished():
            title = f"{copy.label_of(copy.FINISH_LABELS, event.reason)} · {event.steps} adım"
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
            f"<h2 id='turn-{number}'>{copy.report_task_heading(number)}</h2>"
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
        "yazılan dosya tokenları tahmindir. Bitti, model döngüsünün sona erdiğini "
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
    events = read_session(log_path)
    if not events:
        raise ValueError("no events in the log")  # an empty page would hide a broken log
    html = render_report(events, str(log_path))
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
                descriptor, name = tempfile.mkstemp(
                    dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
                )
                temporary = Path(name)
                try:
                    try:
                        info = target.lstat()
                        mode = stat.S_IMODE(info.st_mode) if stat.S_ISREG(info.st_mode) else None
                    except OSError:
                        mode = None
                    stream = None
                    try:
                        if mode is not None:
                            os.chmod(temporary, mode)  # applied before any content is written
                        stream = os.fdopen(descriptor, "w", encoding="utf-8")
                    except BaseException:
                        if stream is None:
                            os.close(descriptor)
                        raise
                    with stream:
                        stream.write(html)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, target)
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
                return target
            index += 1
            target = log_path.with_name(f"{log_path.stem}-{index}.html")
