"""Çalışma özeti: tam ekranın sağ panelindeki "Özet" görünümü.

Akış günlüğü her olayı sırayla yazar (eğitim için); özet ise "şu an ne durumda?"
sorusunu cevaplar: hangi turdayız, ne çalışıyor, plan nerede, hangi dosyalara
dokunuldu, ne kadar token gitti. Olayları okur, kendisi hiçbir şey yürütmez.
"""

import json
import time
from dataclasses import dataclass, field

from rich.text import Text

from openhood.cli import glyphs as g
from openhood.cli.render import plan_lines
from openhood.core.events import (
    ContextCompacted,
    Event,
    ModelReplied,
    ModelStarted,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)

# Dosyaya ne yapıldı: harf ve sıralama önceliği (değiştirilenler üstte).
FILE_MARKS = {"read_file": "O", "edit_file": "D", "write_file": "Y", "delete_file": "S"}
_CHANGED = {"D", "Y", "S"}
MAX_FILES = 12
LEGEND = {"O": "oku", "D": "düzen", "Y": "yaz", "S": "sil"}
FINISH_LABELS = {
    "done": "bitti",
    "step_limit": "adım sınırı",
    "cancelled": "durduruldu",
    "error": "hata",
}


def elapsed(value: float) -> str:
    """Canlı sayaç için kısa süre: 4.2 sn, 37 sn, 2 dk 05 sn."""
    if value < 10:
        return f"{value:.1f} sn"
    if value < 60:
        return f"{value:.0f} sn"
    minutes, rest = divmod(int(value), 60)
    return f"{minutes} dk {rest:02d} sn"


def cost_text(cost: float) -> str:
    """Session cost in dollars: cents are enough above a cent, else the leading digits."""
    return f"${cost:.2f}" if cost >= 0.01 else f"${cost:.4f}"


def _compact(count: int | None) -> str:
    if count is None:
        return "—"
    return f"{count / 1000:.1f}k" if count >= 1000 else str(count)


def _path_of(arguments: str) -> str | None:
    try:
        data: object = json.loads(arguments)
    except ValueError:
        return None
    if isinstance(data, dict):
        path = data.get("path")  # type: ignore[union-attr]
        return path if isinstance(path, str) and path else None
    return None


def fit_path(path: str, width: int) -> str:
    """Dar panele sığdırır: baştan kısaltılır, dosya adı hep görünür."""
    if len(path) <= width:
        return path
    return "…" + path[-(width - 1) :] if width > 1 else path[-1:]


@dataclass
class WorkSummary:
    turn: int = 0
    step: int = 0
    activity: str = "Hazır"
    started: float | None = None  # sürmekte olan turun başlangıcı (monotonic)
    last_duration: float | None = None
    last_finish: str = ""
    plan: list[str] = field(default_factory=lambda: [])
    files: dict[str, str] = field(default_factory=lambda: {})  # yol -> harfler ("OD")
    model_calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usage_seen: bool = False
    cost: float | None = None  # sum of the replies' cost; None while no price is known
    last_context: int | None = None  # son model çağrısının girdi token'ı ≈ bağlam boyutu
    last_output: int | None = None  # son çağrının çıktısı: bir sonraki isteğin girdisine eklenir

    def reset(self) -> None:
        vars(self).update(vars(WorkSummary()))

    def update(self, event: Event) -> None:
        match event:
            case TaskStarted():
                self.turn += 1
                self.step = 0
                self.started = time.monotonic()
                self.activity = "Başladı"
            case ModelStarted(step=step):
                self.step = step
                self.activity = "Model düşünüyor"
            case ModelReplied(usage=usage, cost_usd=cost):
                self.model_calls += 1
                if cost is not None:
                    self.cost = (self.cost or 0.0) + cost
                if usage is not None:
                    self.usage_seen = True
                    self.input_tokens += usage.input_tokens or 0
                    self.output_tokens += usage.output_tokens or 0
                    if usage.input_tokens is not None:
                        self.last_context = usage.input_tokens
                        self.last_output = usage.output_tokens
            case ContextCompacted(tokens_after=after, cost_usd=cost):
                if cost is not None:
                    self.cost = (self.cost or 0.0) + cost
                self.last_context = after  # next reply's usage replaces the estimate
                self.last_output = 0
            case ToolStarted(call=call):
                self.activity = f"{call.name} çalışıyor"
            case ToolFinished(call=call, result=result, details=details):
                self.tool_calls += 1
                self.activity = "Model bekleniyor"
                if result.is_error:
                    self.tool_errors += 1
                    return
                if call.name == "update_plan":
                    self.plan = plan_lines(details)
                mark = FILE_MARKS.get(call.name)
                path = _path_of(call.arguments) if mark else None
                if mark and path:
                    seen = self.files.get(path, "")
                    self.files[path] = seen if mark in seen else seen + mark
            case TaskFinished(reason=reason):
                if self.started is not None:
                    self.last_duration = time.monotonic() - self.started
                self.started = None
                self.last_finish = FINISH_LABELS.get(reason, reason)
                self.activity = "Hazır"
            case _:
                pass

    @property
    def context_used(self) -> int | None:
        """Bağlamın dolu kısmı: son isteğin girdisi (önbellekten gelen dahil) + çıktısı; çıktı bir
        sonraki isteğin girdisine eklenir (OpenCode ve Codex de böyle sayar)."""
        if self.last_context is None:
            return None
        return self.last_context + (self.last_output or 0)

    def render(self, width: int = 30) -> Text:
        text = Text()
        if self.turn == 0:
            text.append("Henüz görev yok.\n", style="dim")
            text.append("Ctrl+B: panel görünümü", style="dim")
            return text
        if self.started is not None:
            took = elapsed(time.monotonic() - self.started)
            text.append(f"Tur {self.turn} · adım {self.step} · {took}\n", style="bold")
            text.append(f"{g.RUNNING} {self.activity}\n")
        else:
            took = f" · {elapsed(self.last_duration)}" if self.last_duration is not None else ""
            text.append(f"Tur {self.turn} · {self.last_finish}{took}\n", style="bold")
        if self.plan:
            text.append("\nPlan\n", style="bold")
            for line in self.plan:
                text.append(fit_path(line, width) + "\n")
        if self.files:
            text.append("\nDosyalar\n", style="bold")
            ordered = sorted(self.files.items(), key=lambda item: not (_CHANGED & set(item[1])))
            for path, marks in ordered[:MAX_FILES]:
                style = "" if _CHANGED & set(marks) else "dim"
                text.append(f"{marks:<2} {fit_path(path, width - 3)}\n", style=style)
            if len(ordered) > MAX_FILES:
                text.append(f"… +{len(ordered) - MAX_FILES} dosya\n", style="dim")
            present = set("".join(self.files.values()))
            legend = [f"{m} {w}" for m, w in LEGEND.items() if m in present]
            text.append("harf: " + " · ".join(legend) + "\n", style="dim")
        rows: list[tuple[str, str]] = []
        if self.model_calls:
            rows.append(("model", str(self.model_calls)))
        if self.tool_calls:
            errors = f" · {self.tool_errors} hata" if self.tool_errors else ""
            rows.append(("araç", f"{self.tool_calls}{errors}"))
        if self.usage_seen:
            tokens = f"↑{_compact(self.input_tokens)} ↓{_compact(self.output_tokens)}"
            rows.append(("token", tokens))
        if self.last_context is not None:
            rows.append(("bağlam", _compact(self.last_context)))
        if self.cost is not None:
            rows.append(("maliyet", cost_text(self.cost)))
        if rows:
            text.append("\nOturum\n", style="bold")
        for label, value in rows:
            text.append(f"{label:<8}", style="dim")
            text.append(f"{value}\n")
        text.rstrip()
        return text
