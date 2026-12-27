"""Oturum kaydedici: SessionLogger (rapor Bölüm 12, FR-08).

Her model yanıtını, araç çağrısını ve sonucunu JSONL dosyasına satır satır
yazar; oturum sonradan adım adım incelenebilir. API anahtarları kayda girmez.

Kayıt, çekirdeğin ürettiği olayların kendisidir: her satır bir olay. Bu yüzden
kayıt geri okunup aynı ön yüzle yeniden oynatılabilir.
"""

import errno
import json
import os
import secrets
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, cast

from pydantic import TypeAdapter

from openhood.core.config import OPENHOOD_HOME
from openhood.core.events import (
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReplied,
    Steered,
    TaskStarted,
    ToolFinished,
)
from openhood.core.finish_check import note as finish_note
from openhood.core.history import close_open_calls
from openhood.core.private_files import (
    FILE_MODE,
    open_private,
    private_dir,
    write_flags,
    write_private_bytes,
)
from openhood.messages import AssistantMessage, Message, SystemMessage, UserMessage

_EVENT = TypeAdapter[Event](Event)


class SessionLogger:
    """Olayları bir JSONL dosyasına, geldikçe ekler.

    Bağlam olayı her adımda konuşmanın tamamını taşır; dosyaya yalnız bir önceki bağlamdan
    farklı kısmı yazılır (bkz. `ContextAssembled`). Okuyan `read_session` birebir geri kurar.
    """

    def __init__(self, path: Path) -> None:
        if OPENHOOD_HOME in path.parents:  # eval output elsewhere keeps the user's folder modes
            private_dir(path.parent)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._context: ContextAssembled | None = None  # bu kaydedicinin yazdığı son bağlam
        self._lock: IO[bytes] | None = None

    def lock(self) -> bool:
        """Takes the log for this process (held until it exits or the logger is dropped).

        False when another process holds it: two writers would break the delta contexts."""
        if self._lock is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.path, write_flags(append=True), FILE_MODE)
        except OSError:
            return True  # not writable: nothing to protect here, resume stays read-only
        handle = os.fdopen(descriptor, "ab")
        held = _try_lock(handle)
        if held is False:
            handle.close()
            return False
        if held:
            self._lock = handle
        else:
            handle.close()  # locking unsupported here: carry on without
        return True

    def release(self) -> None:
        """Gives the log up for other processes; a later `write` takes it again."""
        if self._lock is not None:
            self._lock.close()
            self._lock = None
        self._context = None  # another writer may have appended: next context is written full

    def write(self, event: Event) -> None:
        if self._lock is None and not self.lock():
            # Another process holds the log; dropping the event beats corrupting its deltas.
            return
        _trim_torn_tail(self.path)  # a torn last line must not swallow this event
        stored = event
        if isinstance(event, ContextAssembled):
            stored = compact_context(event, self._context)
            self._context = event
        # Her olay ayrı açılıp eklenir: oturum yarıda kesilse de o ana kadarki kayıt diskte kalır.
        with open_private(self.path, append=True, make_dir=False) as f:
            f.write(_EVENT.dump_json(stored).decode() + "\n")


def _trim_torn_tail(path: Path) -> None:
    """Cuts an unfinished or invalid last line before appending to the log.

    A torn line from a killed writer would otherwise merge with the next event. Blank lines,
    half a JSON line and a UTF-8 character cut mid-sequence all go; earlier valid lines stay.
    A valid last line without a trailing newline is a complete event: it is kept and only
    separated from the next event with a newline."""
    try:
        with path.open("r+b") as stream:
            stream.seek(0, os.SEEK_END)
            size = end = stream.tell()
            if end > 0:
                stream.seek(end - 1)
                if stream.read(1) != b"\n":
                    start = _line_start(stream, end)
                    stream.seek(start)
                    raw = stream.read(end - start)
                    if _is_event_line(raw):
                        stream.seek(0, os.SEEK_END)
                        stream.write(b"\n")  # the next event starts on its own line
                        return
                    stream.truncate(start)
                    end = size = start
            while end > 0:
                start = _line_start(stream, end - 1)
                stream.seek(start)
                raw = stream.read(end - 1 - start)
                if _is_event_line(raw):
                    if end < size:
                        stream.truncate(end)
                    return
                end = start
            stream.truncate(0)
    except OSError:
        pass


def _line_start(stream: IO[bytes], end: int) -> int:
    """Offset just after the last newline in bytes [0, end), or 0 when there is none."""
    position = end
    while position > 0:
        chunk_start = max(0, position - 65536)
        stream.seek(chunk_start)
        chunk = stream.read(position - chunk_start)
        index = chunk.rfind(b"\n")
        if index != -1:
            return chunk_start + index + 1
        position = chunk_start
    return 0


def _is_event_line(raw: bytes) -> bool:
    if not raw.strip():
        return False
    try:
        _EVENT.validate_json(raw.decode("utf-8"))
    except ValueError:
        return False
    return True


def _try_lock(handle: IO[bytes]) -> bool | None:
    """Non-blocking exclusive lock on the open log file; released with the handle.

    False: another process holds it. None: this file system cannot lock (carry on unlocked)."""
    busy = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK}
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(1 << 40)  # a byte past any real data: writers through other handles pass
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # pyright: ignore
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        return False if e.errno in busy else None
    return True


def fork_session(path: Path) -> Path:
    """A copy of the log under a new name; the copy is a consistent prefix (append-only file)."""
    target = path.with_name(f"{path.stem}-fork-{secrets.token_hex(3)}{path.suffix}")
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        start = data.rfind(b"\n") + 1
        tail = data[start:]
        data = data + b"\n" if _is_event_line(tail) else data[:start]
    write_private_bytes(target, data)
    return target


def compact_context(event: ContextAssembled, previous: ContextAssembled | None) -> ContextAssembled:
    """Öncekiyle ortak baştaki mesajları ve aynı araç şemalarını atar; kayıt için."""
    if previous is None:
        return event
    reused = 0
    for old, new in zip(previous.messages, event.messages, strict=False):
        if old is not new and old != new:
            break
        reused += 1
    tools_reused = bool(event.tools) and event.tools == previous.tools
    if not reused and not tools_reused:
        return event
    return event.model_copy(
        update={
            "messages": event.messages[reused:],
            "reused": reused,
            "tools": () if tools_reused else event.tools,
            "tools_reused": tools_reused,
        }
    )


def expand_context(event: ContextAssembled, previous: ContextAssembled | None) -> ContextAssembled:
    """`compact_context`'in tersi: kayıttaki kısaltılmış bağlamı tam kopyaya çevirir."""
    if not event.reused and not event.tools_reused:
        return event
    if previous is None or event.reused > len(previous.messages):
        raise ValueError(f"Adım {event.step}: bağlam önceki bağlama dayanıyor ama o kayıtta yok.")
    return event.model_copy(
        update={
            "messages": previous.messages[: event.reused] + event.messages,
            "reused": 0,
            "tools": previous.tools if event.tools_reused else event.tools,
            "tools_reused": False,
        }
    )


def read_session(path: Path) -> list[Event]:
    """Kaydı geri okur; her satır doğru olay sınıfına oturur, bağlamlar tam hâline açılır.

    Append-only dosyada yalnız son satır yarım kalabilir (kill -9, güç kesintisi): o satır
    atlanır ve ondan önceki bütün olaylar okunur. Ortadaki bozuk satır yine hatadır.
    """
    events: list[Event] = []
    context: ContextAssembled | None = None
    lines = path.read_bytes().split(b"\n")
    for index, raw in enumerate(lines):
        if not raw.strip():
            continue
        try:
            event = _EVENT.validate_json(raw.decode("utf-8"))
        except ValueError:
            if not any(rest.strip() for rest in lines[index + 1 :]):  # yarım son satır
                break
            raise
        if isinstance(event, ContextAssembled):
            event = context = expand_context(event, context)
        events.append(event)
    return events


def part_identity(path: Path) -> TaskStarted | None:
    """How a crew part's log says it ran (role, model, effort): its last task. None when the file
    is missing or unreadable, or when any task in it was not run as that role: a conversation of
    the user is never a part."""
    try:
        lines = [raw for raw in path.read_bytes().split(b"\n") if b'"task_started"' in raw]
        events = [_EVENT.validate_json(raw) for raw in lines]
    except (OSError, ValueError):
        return None
    tasks = [e for e in events if isinstance(e, TaskStarted)]
    if not tasks or tasks[-1].agent_role is None:
        return None
    return tasks[-1] if len({t.agent_role for t in tasks}) == 1 else None


def history_from_events(events: Sequence[Event]) -> list[Message]:
    """Kayıttan, oturuma devam etmek için gereken konuşmayı (talimat hariç) yeniden kurar.

    Son `ContextAssembled` modelin gördüğü geçmişin birebir kopyasıdır (düşünce verisi ve
    budama notları dahil); konuşma ondan başlar, sonrasındaki olaylar üstüne eklenir.
    Bağlam kaydı olmayan eski oturumlar yalnız olaylardan kurulur.

    `ContextCompacted` geçmişi özet tabanlı yeni geçmişle değiştirir; ondan sonraki bağlam
    olayı yoksa (elle `/compact` sonrası kapanan oturum) devam buradan kurulur.

    Yarıda kalmış adım atılır: araç istemiş ama sonuçlarının hepsini alamamış bir
    model cevabı sağlayıcıya geri gönderilemez. Böylece durdurulmuş ya da hata
    almış bir oturum da kaldığı yerden sürer.
    """
    start = next(
        (i for i in range(len(events) - 1, -1, -1) if isinstance(events[i], ContextAssembled)),
        None,
    )
    history: list[Message] = []
    if start is not None:
        context = cast(ContextAssembled, events[start])
        seed = list(context.messages)
        if seed and isinstance(seed[0], SystemMessage):
            seed = seed[1:]  # talimatı ajan kendisi kurar
        history = close_open_calls(seed)
        events = events[start + 1 :]
    pending: list[Message] = []  # sonuçları tamamlanana kadar bekleyen adım
    waiting: set[str] = set()

    for event in events:
        if isinstance(event, ContextCompacted):
            pending, waiting = [], set()
            history = list(event.messages)
        elif isinstance(event, TaskStarted):
            pending, waiting = [], set()
            history.append(UserMessage(text=event.task, images=event.images))
        elif isinstance(event, ModelReplied) and event.side:
            continue  # a job's call (design_guide): never part of the conversation
        elif isinstance(event, ModelReplied):
            pending, waiting = [], set()
            reply = AssistantMessage(
                text=event.text,
                tool_calls=event.tool_calls,
                usage=event.usage,
                reasoning=event.reasoning,
                provider_data=event.provider_data,
            )
            if not event.tool_calls:
                history.append(reply)
            else:
                pending = [reply]
                waiting = {call.id for call in event.tool_calls}
        elif (
            isinstance(event, HarnessIntervened)
            and event.layer == "finish_check"
            and event.action == "warn"
        ):
            history.append(UserMessage(text=finish_note(event.summary)))  # modele giden metin
        elif (
            isinstance(event, HarnessIntervened)
            and event.layer == "design_guide"
            and event.data is not None
            and isinstance(event.data.get("prompt"), str)
        ):
            history.append(UserMessage(text=event.data["prompt"]))  # the stage prompt
        elif (
            isinstance(event, HarnessIntervened)
            and event.layer == "step_limit"
            and event.action == "warn"
        ):
            history.append(UserMessage(text=event.summary))  # kapanış raporu çağrısının notu
        elif (
            isinstance(event, HarnessIntervened)
            and event.layer == "empty_reply"
            and event.action == "warn"
        ):
            history.append(UserMessage(text=event.summary))  # the "continue" note
        elif isinstance(event, Steered):
            history.append(UserMessage(text=event.text, images=event.images))
        elif isinstance(event, ToolFinished) and event.call.id in waiting:
            pending.append(event.result)
            waiting.discard(event.call.id)
            if not waiting:
                history.extend(pending)
                pending = []
    return history


@dataclass(frozen=True)
class SessionSummary:
    """Oturum listesinde bir satır: dosyayı baştan sona doğrulamadan hızlıca çıkarılır."""

    path: Path
    updated: datetime
    turns: int
    first_task: str
    last_task: str = ""
    model: str | None = None  # son turun modeli
    anatomy: str | None = None  # son turun anatomisi
    failed: bool = False  # hiç model yanıtı almadan hatayla bitti


def list_sessions(folder: Path, *, keep_failed: bool = False) -> list[SessionSummary]:
    """Klasördeki oturumlar, en son kullanılan önce.

    Görevi olmayan kayıt listelenmez; hiç model yanıtı almadan hatayla biten oturum da
    (sağlayıcı bağlı değil, yanlış anahtar) listeye girmez; `keep_failed` onu `failed` işaretiyle
    getirir (`-c` ve `/resume` bunu ister: son oturumu atlamasın)."""
    summaries: list[SessionSummary] = []
    for path in folder.glob("*.jsonl"):
        tasks: list[str] = []
        model: str | None = None
        anatomy: str | None = None
        replied = False
        last_reason: object = None
        raw_lines = path.read_bytes().split(b"\n")
        for index, raw in enumerate(raw_lines):
            if not raw.strip():
                continue
            is_last = not any(rest.strip() for rest in raw_lines[index + 1 :])
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                if is_last:  # a torn multibyte last line from a killed writer
                    break
                raise
            # Bağlam kayıtları büyük olabilir; yalnız görev satırları çözülür.
            if '"model_replied"' in line:
                replied = True
                continue
            if '"task_started"' not in line and '"task_finished"' not in line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                if is_last:
                    break
                raise
            if record.get("kind") == "task_finished":
                last_reason = record.get("reason")
            if record.get("kind") == "task_started":
                tasks.append(str(record.get("request") or record.get("task", "")))
                model = record.get("model") or model
                shape: object = record.get("anatomy")
                if isinstance(shape, dict):
                    anatomy = str(cast(dict[str, object], shape).get("name") or "") or None
        failed = not replied and last_reason == "error"
        if tasks and (keep_failed or not failed):
            updated = datetime.fromtimestamp(path.stat().st_mtime)
            summaries.append(
                SessionSummary(
                    path, updated, len(tasks), tasks[0], tasks[-1], model, anatomy, failed
                )
            )
    return sorted(summaries, key=lambda s: s.updated, reverse=True)
