"""Koruyucular: takılma uyarısı (RepeatGuard) ve test koruyucusu (TestGuard).

Takılma uyarısı: aynı araç çağrısı art arda tekrarlanınca modeli uyarır, sonra durdurur.

Model bazen aynı dosyayı aynı satırlarla tekrar tekrar okur ya da aynı komutu
yeniden çalıştırır; sonuç değişmediği için ilerleyemez. Bu katman ardışık özdeş
çağrıları (aynı ad + aynı argümanlar) sayar: `warn_after`. tekrarda çağrı çalışır
ama sonucuna bir hatırlatma eklenir; `block_after`. tekrarda çağrı hiç çalışmaz,
modele hata döner. Farklı bir çağrı sayacı sıfırlar. Model çağrısı yapmaz.

İki ek: (1) tekrarlanan çağrının sonucu her seferinde değişiyorsa (iş çıktısı bekleyen
`job_output`) çağrı engellenmez, yalnız uyarılır: ilerleme var. (2) Aynı hata iletisi
argümanlar farklı olsa da art arda gelirse (uydurma araç adı, hep aynı eksik alan) uyarılır;
başarılı bir sonuç sayacı sıfırlar.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from openhood.messages import ToolCall, ToolResult

GuardAction = Literal["warn", "block"]
CONTRACT_LINE = "Changed contract"  # summary line the test guard asks for (core/finish_check.py)


@dataclass(frozen=True)
class GuardVerdict:
    action: GuardAction
    repeats: int
    error: bool = False  # the same error message came back `repeats` times (arguments differ)

    def message(self, tool: str) -> str:
        if self.error:
            return (
                f"[harness] `{tool}` returned the same error {self.repeats} times in a row. "
                "Calling it again with other arguments will not help: read the error, change "
                "your approach or finish."
            )
        if self.action == "block":
            return (
                f"[harness] `{tool}` was called with the same arguments {self.repeats} times in a "
                "row; this call was not run. The result will not change: try another approach "
                "or finish."
            )
        return (
            f"[harness] `{tool}` was called with the same arguments {self.repeats} times in a "
            "row. Look at the earlier result; change your approach or finish."
        )


class RepeatGuard:
    """Ardışık özdeş araç çağrılarını sayar; her görev başında yenisi kurulur."""

    def __init__(self, warn_after: int = 3, block_after: int = 5) -> None:
        self._warn_after = warn_after
        self._block_after = block_after
        self._last: tuple[str, str] | None = None
        self._repeats = 0
        self._last_result: str | None = None
        self._progress = False  # the repeated call returned something new
        self._error_key: str | None = None
        self._error_repeats = 0

    def check(self, call: ToolCall) -> GuardVerdict | None:
        """Before the call runs: counts identical calls in a row."""
        signature = (call.name, _normalized(call.arguments))
        if signature != self._last:
            self._repeats = 0
            self._last_result = None
            self._progress = False
        self._repeats += 1
        self._last = signature
        if self._repeats >= self._block_after and not self._progress:
            return GuardVerdict("block", self._repeats)
        if self._repeats >= self._warn_after:
            return GuardVerdict("warn", self._repeats)
        return None

    def observe(self, call: ToolCall, result: ToolResult) -> GuardVerdict | None:
        """After the call ran: remembers whether the result changed and counts a repeated
        error message. Returns a warning for the error repeat (the call already ran)."""
        if (call.name, _normalized(call.arguments)) == self._last:
            if self._last_result is not None:
                # Progress is the *latest* repeat's output being new: once the result stops
                # changing again, blocking at `block_after` applies (and vice versa).
                self._progress = result.content != self._last_result
            self._last_result = result.content
        if not result.is_error:
            self._error_key, self._error_repeats = None, 0
            return None
        key = _error_key(call.name, result.content)
        self._error_repeats = self._error_repeats + 1 if key == self._error_key else 1
        self._error_key = key
        # An identical call is already counted by `check`; do not say it twice.
        if self._error_repeats >= self._warn_after and self._repeats < self._warn_after:
            return GuardVerdict("warn", self._error_repeats, error=True)
        return None


_QUOTED_OR_NUMBER = re.compile(r"'[^']*'|\"[^\"]*\"|\d+")


def _error_key(tool: str, message: str) -> str:
    """Tool name plus the error without per-call parts: names in quotes, numbers.

    The tool stays in the key: two tools failing with the same sentence are not the same loop.
    """
    return f"{tool}\0{_QUOTED_OR_NUMBER.sub('#', message.strip())[:200]}"


def _normalized(arguments: str) -> str:
    """`{"a":1, "b":2}` ile `{"b": 2, "a": 1}` aynı çağrıdır."""
    try:
        return json.dumps(json.loads(arguments), sort_keys=True, ensure_ascii=False)
    except ValueError:
        return arguments


# --------------------------------------------------------------- test koruyucusu
# Ajan bazen istenmeyen bir davranış değişikliği yapıp onunla çakışan ESKİ testteki doğrulamayı
# yeniden yazıyor; testi kırmızı görmeden, kaynağı düzenledikten hemen sonra (2. tur, 2026-11-18).
# Bu katman dosya araçlarıyla yapılan düzenlemede, görevden önce var olan bir test dosyasından
# doğrulama satırı eksilirse sonuca bir not ekler. Engellemez: eski testi değiştirmek bazen
# doğrudur (istek o davranışın değişmesini açıkça istiyorsa). bash ile yapılan düzenleme görülmez.

_TEST_NAME = re.compile(r"(\.(test|spec)\.[^.]+$)|(^test_.*\.py$)|(_test\.(py|go)$)", re.IGNORECASE)
_TEST_DIRS = {"tests", "test", "__tests__"}
_ASSERTION = re.compile(
    r"\bexpect\s*\(|\bassert\w*\b|\bself\.assert\w+|\brequire\.\w+\(|\bt\.(Error|Errorf|Fatal|Fatalf|Fail)\b"
    r"|\.(to|not\.to)[A-Z]\w*\(|\bpytest\.raises\b"
)
_FILE_TOOLS = {"edit_file", "write_file", "delete_file"}
_SHOWN = 3


def is_test_file(path: str) -> bool:
    parts = Path(path.replace("\\", "/")).parts
    if not parts:
        return False
    return _TEST_NAME.search(parts[-1]) is not None or bool(_TEST_DIRS & set(parts[:-1]))


def assertion_lines(text: str) -> Counter[str]:
    """Doğrulama satırları (baştaki/sondaki boşluk atılmış) çoklu küme olarak."""
    return Counter(s for line in text.splitlines() if _ASSERTION.search(s := line.strip()))


@dataclass(frozen=True)
class TestGuardVerdict:
    path: str
    removed: tuple[str, ...]  # yeni eksilen satırlar
    total: int  # görev başındaki hâle göre eksik doğrulama sayısı

    def message(self) -> str:
        shown = "\n".join(f"  {line[:160]}" for line in self.removed[:_SHOWN])
        extra = len(self.removed) - _SHOWN
        more = f"\n  … and {extra} more lines" if extra > 0 else ""
        return (
            f"[harness] This edit removed or changed {len(self.removed)} assertion(s) in "
            f"`{self.path}` that existed before the task:\n{shown}{more}\n"
            "Does the request explicitly ask for this behaviour to change? If not, narrow the "
            "source change and restore the assertion; if so, continue and put a "
            f'"{CONTRACT_LINE}: …" line in your summary.'
        )


class TestGuard:
    """Test dosyalarının görevdeki ilk dokunuştan önceki doğrulamalarını hatırlar."""

    __test__ = False  # pytest bunu test sınıfı sanmasın

    def __init__(self, root: Path) -> None:
        self._root = root
        self._baseline: dict[Path, Counter[str] | None] = {}  # None: dosya görevde doğdu
        self._warned: dict[Path, Counter[str]] = {}

    def _target(self, call: ToolCall) -> tuple[str, Path] | None:
        if call.name not in _FILE_TOOLS:
            return None
        try:
            path = json.loads(call.arguments).get("path")
        except (ValueError, AttributeError):
            return None
        if not isinstance(path, str) or not is_test_file(path):
            return None
        return path, (self._root / path).resolve()

    def before(self, call: ToolCall) -> None:
        """Araç çalışmadan önce: dosyanın ilk hâli kaydedilir (yoksa yeni dosyadır)."""
        target = self._target(call)
        if target is None or target[1] in self._baseline:
            return
        file = target[1]
        self._baseline[file] = assertion_lines(_read(file)) if file.is_file() else None

    def after(self, call: ToolCall) -> TestGuardVerdict | None:
        """Araç çalıştıktan sonra: ilk hâle göre yeni eksilen doğrulama varsa karar döner."""
        target = self._target(call)
        if target is None:
            return None
        shown, file = target
        baseline = self._baseline.get(file)
        if baseline is None:
            return None
        current = assertion_lines(_read(file)) if file.is_file() else Counter[str]()
        missing = baseline - current
        fresh = missing - self._warned.get(file, Counter())
        self._warned[file] = missing  # geri getirilen satır yeniden eksilirse yine uyarılır
        if not fresh:
            return None
        return TestGuardVerdict(path=shown, removed=tuple(fresh.elements()), total=missing.total())


def _read(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
