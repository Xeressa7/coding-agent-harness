"""Bitirmeden önce kontrol (`finish_check` katmanı): model çağrısı yapmadan, yalnız olaylardan.

Model araç istemeyi bırakınca ("bitti") görev boyunca görülenlere bakılır: son dosya
düzenlemesinden sonra komut çalıştı mı, planda bitmemiş adım kaldı mı, test koruyucusunun
uyarısına özette cevap verildi mi. Eksik varsa modele bir kez hatırlatılır, döngü bir adım
daha sürer; ikinci "bitti" kabul edilir. Claude Code'daki Stop kancasının karşılığıdır.

Hatırlatma geçmişe kullanıcı mesajı olarak girer. Kayıtta müdahale olarak durur; oturuma
devam edilince `note()` aynı metni özetten yeniden kurar (core/session_log.py).
"""

import re
from collections.abc import Mapping
from typing import cast

from openhood.core.guards import CONTRACT_LINE
from openhood.messages import ToolCall, ToolResult
from openhood.tools.ask_user import ASSUMPTION_LINE, NEEDS_DECISION_LINE

_EDIT_TOOLS = frozenset({"edit_file", "write_file", "delete_file"})
_SEPARATOR = " · "
# The model may write the summary line in the user's language.
_CONTRACT_ALIASES = (CONTRACT_LINE, "Değişen sözleşme")
_ASSUMPTION_ALIASES = (ASSUMPTION_LINE, "Varsayım", NEEDS_DECISION_LINE, "Karar gerekli")
_EXIT_CODE = re.compile(r"exit code (-?\d+)")


def note(summary: str) -> str:
    """Modele giden hatırlatma; kayıttaki müdahale özetinden de aynısı kurulur."""
    reasons = "\n".join(f"- {reason}" for reason in summary.split(_SEPARATOR))
    return (
        "[harness] Check before finishing:\n"
        f"{reasons}\n"
        "Do it now if needed; if not, say why in one sentence and finish."
    )


class FinishCheck:
    """Bir görev boyunca araç sonuçlarını izler; ilk "bitti"de eksikleri bir kez söyler."""

    def __init__(self, *, can_run_commands: bool) -> None:
        self._can_run = can_run_commands
        self._unverified = False  # son başarılı düzenlemeden sonra komut çalışmadı
        self._command_failed = False  # ... ya da çalıştırılan komut hata verdi
        self._pending_jobs: set[str] = set()  # düzenlemeden sonra başlatılan arka plan işleri
        self._open_steps: list[str] = []
        self._guard_warned = False
        self._unanswered = False  # ask_user cevapsız kaldı: varsayım özette yazılmalı
        self._used = False

    def saw(self, call: ToolCall, result: ToolResult, details: Mapping[str, object]) -> None:
        if result.is_error:
            if call.name == "bash":
                self._command_failed = True  # denendi ama başarısız: "hiç çalışmadı" denmez
            return
        if call.name in _EDIT_TOOLS:
            self._unverified = True
            self._command_failed = False
            self._pending_jobs.clear()  # yalnız bu düzenlemeden sonra başlayan iş doğrular
        elif call.name == "bash":
            job_id = details.get("job_id")
            if details.get("running") is True:
                if isinstance(job_id, str) and job_id:
                    self._pending_jobs.add(job_id)
                return  # still running: not a finished command, the edit stays unverified
            if isinstance(job_id, str) and job_id:
                self._pending_jobs.discard(job_id)
            exit_code = details.get("exit_code")
            if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
                self._command_failed = True  # ran after the edit but failed: keep _unverified
                return
            self._unverified = False  # çalıştırdığı şeyin test olup olmadığına karışılmaz
            self._command_failed = False
        elif call.name == "job_output":
            job_id = details.get("job_id")
            if not isinstance(job_id, str) or job_id not in self._pending_jobs:
                return
            if details.get("running") is True:
                return  # the job started after the edit is still running: wait
            exit_code = _job_exit_code(details, result)
            if exit_code is None:
                return
            self._pending_jobs.discard(job_id)
            if exit_code != 0:
                self._command_failed = True  # finished but failed: keep _unverified
                return
            self._unverified = False  # the background command ran after the edit and succeeded
            self._command_failed = False
        elif call.name == "update_plan":
            self._open_steps = _open_steps(details.get("steps"))
        elif call.name == "ask_user" and details.get("answered") is False:
            self._unanswered = True

    def guard_warned(self) -> None:
        self._guard_warned = True

    def check(self, final_text: str) -> str | None:
        """Eksiklerin özeti (kayda girer, `note()` ile modele gider); eksik yoksa None."""
        if self._used:
            return None
        reasons: list[str] = []
        if self._can_run and self._unverified:
            if self._command_failed:
                reasons.append(
                    "the command you ran after the last file edit failed; read its output and "
                    "fix it, or say why the failure is expected"
                )
            else:
                reasons.append(
                    "you ran no command after the last file edit (a test, a build, or at least "
                    "running the code)"
                )
        if self._open_steps:
            shown = ", ".join(f'"{s}"' for s in self._open_steps[:3])
            more = f" and {len(self._open_steps) - 3} more" if len(self._open_steps) > 3 else ""
            reasons.append(f"the plan has unfinished steps: {shown}{more}")
        if self._guard_warned and not any(a in final_text for a in _CONTRACT_ALIASES):
            reasons.append(
                "the test guard said an old assertion changed; your summary has no "
                f'"{CONTRACT_LINE}: …" line'
            )
        if self._unanswered and not any(a in final_text for a in _ASSUMPTION_ALIASES):
            reasons.append(
                f'your question went unanswered; your summary has no "{ASSUMPTION_LINE}: …" or '
                f'"{NEEDS_DECISION_LINE}: …" line'
            )
        if not reasons:
            return None
        self._used = True
        return _SEPARATOR.join(reasons)


def _job_exit_code(details: Mapping[str, object], result: ToolResult) -> int | None:
    """job_output's finished exit code: from details when given, else from its text."""
    code = details.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool):
        return code
    match = _EXIT_CODE.search(result.content)
    return int(match.group(1)) if match else None


def _open_steps(steps: object) -> list[str]:
    """update_plan ayrıntısından tamamlanmamış adımların adları."""
    if not isinstance(steps, list):
        return []
    found: list[str] = []
    for item in cast(list[object], steps):
        if isinstance(item, dict):
            entry = cast(dict[str, object], item)
            if entry.get("status") != "completed":
                found.append(str(entry.get("step", "")))
    return found
