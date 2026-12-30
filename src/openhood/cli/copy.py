"""Every user-visible Turkish string of the terminal front ends lives here.

Voice rules (tests/test_copy_guard.py keeps the code side honest):
1. Short and verb-first: say the state, never the reason ("Durduruldu", not "Durduruldu; ...").
2. One term per concept (glossary below); the second name of a thing is a bug.
3. No internal names on screen: no enum values, tool ids, layer ids, raw exceptions or paths.
4. Address the user as "sen" everywhere; at most one "·" per toast, no semicolons.
5. A fact is shown once: errors in the card only, hints once per surface, zeros stay hidden.
6. Internal values and identifiers stay English; only the display text is Turkish.

Glossary (one word each): oturum (session; never "sohbet" or "konuşma"), görev (one request and
its answer; never "tur"), adım (only in detail views), katman (layer), düşünme (effort level),
düşünce (reasoning block), izin (permission; never "onay"), bitti / durduruldu / reddedildi / hata
(the four ways a task or call ends).
"""

import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openhood.cli import glyphs as g
from openhood.cli.safe_text import safe_display
from openhood.core import capacity as gate
from openhood.core.design_guide import GuideTexts, ReportData, StoryView
from openhood.llm import plan_table, pricing
from openhood.llm.base import (
    CUT_OFF_PREFIX,
    UsageLimitError,
    limit_from_error,
    limit_from_text,
)

if TYPE_CHECKING:  # advisor pulls in the provider registry; only the annotations need it
    from openhood.core.advisor import Advice, RoleAdvice, StaleNote, Unplanned
    from openhood.core.crew_proposal import Proposal
    from openhood.core.model_scorecard import Refresh, Score, Scorecard
    from openhood.core.provider_limits import ProviderLimit

# --- Glossary: how things end ---------------------------------------------------------------
TASK = "Görev"
DONE = "Bitti"
STOPPED = "Durduruldu"
DENIED = "Reddedildi"
FAILED = "Hata"
STEP_LIMIT = "Adım sınırı doldu"

FINISH_LABELS = {
    "done": DONE,
    "step_limit": STEP_LIMIT,
    "cancelled": STOPPED,
    "error": FAILED,
}

# --- Permission: modes and the three answers --------------------------------------------------
PERM_ASK = "Her yazmayı sor"
PERM_BYPASS = "Sormadan çalış"
# Keyed by the PermissionMode values saved in settings.
PERM_LABELS = {"default": PERM_ASK, "bypassPermissions": PERM_BYPASS}
PERM_DETAILS = {
    "default": "Yazma, komut ve ağ işleri izin ister",
    "bypassPermissions": "Hiçbir şey sorulmaz, proje dışına da erişir",
}
PERM_ALLOW = "İzin ver"
PERM_ALWAYS = "Oturum boyu"
PERM_DENY = "Reddet"
PERM_KEYS = {"allow": "e", "always": "o", "deny": "r"}  # answer -> key


# What a session-long grant covers, by tool; the button names it so "o" is never a blind yes.
TOOL_SCOPES = {
    "bash": "bash",
    "edit_file": "düzenleme",
    "write_file": "yazma",
    "delete_file": "silme",
    "fetch_url": "ağ erişimi",
    "message": "dışarıdan mesajlar",
}


def tool_scope(tool: str) -> str:
    return TOOL_SCOPES.get(tool) or tool.replace("_", " ")


TERMINAL_SMALL = "Terminal küçük · en az 60×16 gerekir"


def perm_button(answer: str, tool: str = "") -> str:
    """Button/prompt text with its key: "İzin ver (e)"; the session grant names its tool."""
    label = {"allow": PERM_ALLOW, "always": PERM_ALWAYS, "deny": PERM_DENY}[answer]
    if answer == "always" and tool:
        label = f"{tool_scope(tool)} için {label.lower()}"
    return f"{label} ({PERM_KEYS[answer]})"


def toast_grants_reset(tools: Sequence[str]) -> str:
    return f"İzinler sıfırlandı · {', '.join(tool_scope(t) for t in tools)}"


# --- Display names of internal values ---------------------------------------------------------
PANEL_LABELS = {"summary": "Özet", "flow": "Akış", "off": "Kapalı"}
THINKING_LABELS = {"folded": "Katlı", "open": "Açık", "hidden": "Gizli"}
THEME_LABELS = {
    "dark": "Koyu",
    "light": "Açık",
    "high-contrast": "Yüksek kontrast",
    "colorblind": "Renk körü",
    "night": "Gece",
    "paper": "Kâğıt",
    "phosphor": "Fosfor",
    "violet": "Menekşe",
    "custom": "Kişisel",
}
EXPLORE_LABELS = {"read": "dosya okundu", "search": "arama", "list": "klasör listelendi"}

# --- Tool rows: verb first, past tense when done, present while running -----------------------
# name -> (done, running, ask, failed). A tool without an entry shows its id, spaces for "_".
TOOL_VERBS = {
    "read_file": ("Okudu", "Okuyor", "Oku", "Okuyamadı"),
    "list_dir": ("Listeledi", "Listeliyor", "Listele", "Listeleyemedi"),
    "search": ("Aradı", "Arıyor", "Ara", "Arayamadı"),
    "glob": ("Dosya aradı", "Dosya arıyor", "Dosya ara", "Dosya aranamadı"),
    "edit_file": ("Düzenledi", "Düzenliyor", "Düzenle", "Düzenleyemedi"),
    "write_file": ("Yazdı", "Yazıyor", "Yaz", "Yazamadı"),
    "delete_file": ("Sildi", "Siliyor", "Sil", "Silemedi"),
    "bash": ("Çalıştırdı", "Çalıştırıyor", "Çalıştır", "Çalıştıramadı"),
    "fetch_url": ("Getirdi", "Getiriyor", "Getir", "Getiremedi"),
    "update_plan": (
        "Planı güncelledi",
        "Planı güncelliyor",
        "Planı güncelle",
        "Plan güncellenemedi",
    ),
    "ask_user": ("Sordu", "Soruyor", "Sor", "Soramadı"),
    "skill": ("Skill yükledi", "Skill yüklüyor", "Skill yükle", "Skill yüklenemedi"),
    "agent": (
        "Alt ajan çalıştırdı",
        "Alt ajan çalıştırıyor",
        "Alt ajan çalıştır",
        "Alt ajan çalışmadı",
    ),
    "agent_output": (
        "Alt ajan çıktısı aldı",
        "Alt ajan çıktısı alıyor",
        "Alt ajan çıktısı al",
        "Alt ajan çıktısı alınamadı",
    ),
    "agent_stop": (
        "Alt ajanı durdurdu",
        "Alt ajanı durduruyor",
        "Alt ajanı durdur",
        "Alt ajan durdurulamadı",
    ),
    "job_output": ("İş çıktısı aldı", "İş çıktısı alıyor", "İş çıktısı al", "İş çıktısı alınamadı"),
    "job_stop": ("İşi durdurdu", "İşi durduruyor", "İşi durdur", "İş durdurulamadı"),
}
_FORMS = ("done", "running", "ask", "failed")


TOOL_BLOCKED = "Engellendi"  # a call the harness stopped before it ran


def blocked_outcome(repeats: object) -> str:
    """Why the loop guard did not run a call: built here from `details["repeats"]`."""
    if isinstance(repeats, int):
        return f"aynı çağrı art arda {repeats}. kez, çalıştırılmadı"
    return "aynı çağrı art arda tekrarlandı, çalıştırılmadı"


def tool_verb(name: str, form: str = "done") -> str:
    """`form` is "done", "running", "ask" (permission title) or "failed"."""
    verbs = TOOL_VERBS.get(name)
    if verbs is None:
        return name.replace("_", " ").capitalize()
    return verbs[_FORMS.index(form)]


# --- Activity (the one status vocabulary) ------------------------------------------------------
ACTIVITY_THINKING = "Düşünüyor…"
ACTIVITY_WRITING = "Yazıyor…"
ACTIVITY_WORKING = "Çalışıyor"
ACTIVITY_WAITING_PERMISSION = "İzin bekliyor"
ACTIVITY_WAITING_ANSWER = "Cevap bekliyor"
RUNNING_MARK = "…"  # trailing mark of a row whose tool is still running


def activity_tool(target: str = "") -> str:
    """ "Çalışıyor: pytest -q": what the running tool acts on, never its id."""
    return f"{ACTIVITY_WORKING}: {target}" if target else f"{ACTIVITY_WORKING}…"


def activity_line(activity: str, took: str, stop_key: str) -> str:
    """The one line above the editor while a task runs: activity, time, how to stop."""
    return " ".join(p for p in (activity, took) if p) + f" · {stop_key}"


# --- Units and hints ----------------------------------------------------------------------------
UNIT_SECONDS = "sn"


def decimal(value: float, digits: int = 1) -> str:
    """A number with the Turkish decimal comma, for every figure the user reads."""
    return f"{value:.{digits}f}".replace(".", ",")


# --- Turkish suffixes after numbers: the ending follows how the number is read -----------------
# Last spoken word of a number -> (last vowel as 4-way harmony class, ends in a vowel, ends in a
# voiceless consonant).
_Word = tuple[str, bool, bool]
_ONES: dict[int, _Word] = {
    0: ("ı", False, False),  # sıfır
    1: ("i", False, False),  # bir
    2: ("i", True, False),  # iki
    3: ("ü", False, True),  # üç
    4: ("ü", False, True),  # dört
    5: ("i", False, True),  # beş
    6: ("ı", True, False),  # altı
    7: ("i", True, False),  # yedi
    8: ("i", False, False),  # sekiz
    9: ("u", False, False),  # dokuz
}
_TENS: dict[int, _Word] = {
    1: ("u", False, False),  # on
    2: ("i", True, False),  # yirmi
    3: ("u", False, False),  # otuz
    4: ("ı", False, True),  # kırk
    5: ("i", True, False),  # elli
    6: ("ı", False, True),  # altmış
    7: ("i", False, True),  # yetmiş
    8: ("i", False, False),  # seksen
    9: ("ı", False, False),  # doksan
}
_BIG: dict[int, _Word] = {  # yüz, bin, milyon, milyar, trilyon
    2: ("ü", False, False),
    3: ("i", False, False),
    6: ("u", False, False),
    9: ("ı", False, False),
    12: ("u", False, False),
}
_NUMBER_END = re.compile(r"\d[\d.]*(?:,\d+)?$")


def _last_word(number: int) -> _Word:
    if number == 0:
        return _ONES[0]
    zeros = len(str(number)) - len(str(number).rstrip("0"))
    for size in (12, 9, 6, 3, 2):
        if zeros >= size:
            return _BIG[size]
    last = number % 100
    return _TENS[last // 10] if last % 10 == 0 else _ONES[last % 10]


def number_suffix(text: str, kind: str = "possessive") -> str:
    """Apostrophe + ending for the number that ends `text` ("%16" -> "'sı").

    `kind` is "possessive" (-i/-si: "yüzde on altısı"), "accusative" (-i/-yi) or "locative"
    (-de/-da/-te/-ta). The number is in Turkish form: dot groups thousands, comma starts
    decimals; a decimal takes its ending from the digits read after the comma."""
    found = _NUMBER_END.search(text)
    if found is None:
        raise ValueError(f"no number at the end of {text!r}")
    whole, _, fraction = found.group().replace(".", "").partition(",")
    vowel, open_end, voiceless = _last_word(int(fraction) if fraction else int(whole))
    if kind == "locative":
        return "'" + ("t" if voiceless else "d") + ("e" if vowel in "iü" else "a")
    glue = "s" if kind == "possessive" else "y"
    return f"'{glue if open_end else ''}{vowel}"


def with_suffix(text: str, kind: str = "possessive") -> str:
    """`text` followed by the ending its closing number asks for: "%32" -> "%32'si"."""
    return text + number_suffix(text, kind)


def percent(value: float) -> str:
    """A percentage the user reads: two decimals under 1, one under 10, whole above."""
    # Compare the rounded value: 9.96 shows as "%10", not "%10,0".
    if round(value, 1) >= 10:
        shown = f"{value:.0f}"
    elif round(value, 2) >= 1:
        shown = f"{value:.1f}"
    else:
        shown = f"{value:.2f}"
    return "%" + shown.replace(".", ",")


UNIT_MINUTES = "dk"
HINT_PICK = "↑↓ gez · Enter seç · Esc vazgeç"  # lists you choose from
HINT_VIEW = "↑↓ kaydır · Esc kapat"  # read-only windows
HINT_INPUT = "Enter kaydet · Esc vazgeç"  # single-value inputs
RETRY_HINT = "Enter: yeniden dene"

# --- Outcomes the tools report (their strings are not ours; the UI says them once, shortly) ----
_OUTCOME_RULES = (
    (re.compile(r"^çıkış kodu 0(?: · )?"), ""),
    (re.compile(r"^0 satır çıktı$"), ""),
    (re.compile(r"^çıkış kodu (\d+)(?: · \d+ satır çıktı)?$"), r"çıkış \1"),
    (re.compile(r" · bütçe doldu$"), " · kısaltıldı"),
    (re.compile(r"^izin verilmedi$"), DENIED),
    (re.compile(r"^satır \d+(?: \(\+\d+ yer\))? · −(\d+) \+(\d+)$"), r"+\2 −\1"),
)
_REASON_RULES = (
    (re.compile(r"^'[^']*' adında araç yok.*$"), "bu oturumda kapalı"),
    (re.compile(r"^izin verilmedi$"), DENIED),
    (re.compile(r"^old_text not found\b.*$", re.S), "aranan metin dosyada yok"),
    (re.compile(r"^old_text matches (\d+) places\b.*$", re.S), r"aranan metin \1 yerde geçiyor"),
    (re.compile(r"\bold_text\b"), "aranan metin"),
    (re.compile(r"\bnew_text\b"), "yeni metin"),
    (re.compile(r"^no such file or folder\b.*$", re.S), "dosya ya da klasör yok"),
    (re.compile(r"^no such file\b.*$", re.S), "dosya yok"),
    (re.compile(r"^no such folder\b.*$", re.S), "klasör yok"),
    (re.compile(r"^outside the working directory\b.*$", re.S), "proje dışında"),
    (re.compile(r"^is a directory\b.*$", re.S), "klasör, dosya değil"),
    (re.compile(r"^not a UTF-8 text file\b.*$", re.S), "metin dosyası değil"),
    (re.compile(r"^read it with \w+ before editing it\b.*$", re.S), "düzenlemeden önce okunmalı"),
    (re.compile(r"^changed on disk since you last read it\b.*$", re.S), "okunduktan sonra değişti"),
    (re.compile(r"^(?:search|glob) timed out\b.*$", re.S), "zaman aşımı"),
)
ERROR_UNKNOWN = "Bilinmeyen hata"
OUTPUT_EMPTY = "Çıktı yok"


def outcome_text(outcome: str) -> str:
    for pattern, replacement in _OUTCOME_RULES:
        outcome = pattern.sub(replacement, outcome)
    return outcome


def reason_text(reason: str, action: str = "") -> str:
    """Failure reason for a row: the action's own path is not repeated, parameter names go."""
    head, sep, rest = reason.partition(": ")
    if sep and head and head in action:
        reason = rest
    for pattern, replacement in _REASON_RULES:
        reason = pattern.sub(replacement, reason)
    return reason


def diff_replaced_file(size: int) -> str:
    return f"mevcut {size} baytlık dosya tamamen değişecek"


def more_lines(count: int) -> str:
    return f"… +{count} satır"


def group_title(parts: list[str], errors: int, took: str) -> str:
    """Collapsed read-only group: "3 dosya okundu, 2 arama · 1 hata · 0.5 sn"."""
    return " · ".join(p for p in (", ".join(parts), f"{errors} hata" if errors else "", took) if p)


# --- Errors: one short classified line; the raw text stays in the log and the detail view ------
_URL_HOST = re.compile(r"https?://([^/\s:?#]+)")
_ERRNO = re.compile(r"\[Errno \d+\]\s*")


CUT_OFF_TEXTS = {
    "output_limit": "Yanıt çıktı sınırında kesildi · görevi küçük parçalara böl",
    "context_window": "Yanıt bağlam dolduğu için kesildi · /compact ya da /new",
    "content_filter": "Yanıt içerik süzgecinde kesildi · isteği değiştir",
}
_CUT_OFF = re.compile(rf"^{re.escape(CUT_OFF_PREFIX)} \((\w+)\)")


def _path_pattern(path: Path) -> str:
    """Regex for `path`; on Windows either separator style matches (both show up in text)."""
    parts = [re.escape(part) for part in path.as_posix().split("/")]
    return (r"[\\/]" if os.name == "nt" else "/").join(parts)


_REST_WIN = r"(?:[\w.~-]+|\\(?![nrt](?![\w.~-]*[\\/]))[\w.~-]+|/[\w.~-]+)*"


def _posix_rest(match: re.Match[str]) -> str:
    return match.group(1).replace("\\", "/")


def relativize(text: str, root: Path | None) -> str:
    """Project paths become relative (forward slashes), other home paths `~/…`.

    On Windows both separators and any drive-letter case match; a backslash path is only
    converted up to its first space, and `\\n`, `\\r`, `\\t` text is left alone."""
    text = safe_display(text)
    flags = re.IGNORECASE if os.name == "nt" else 0
    if root is not None:
        base = _path_pattern(root)
        if os.name == "nt":
            text = re.sub(rf"(?<![\w.~-]){base}[\\/]({_REST_WIN})", _posix_rest, text, flags=flags)
        text = re.sub(rf"(?<![\w.~-]){base}/", "", text, flags=flags)
        text = re.sub(rf"(?<![\w.~-]){base}(?![\w./\\-])", ".", text, flags=flags)
    return re.sub(_path_pattern(Path.home()), "~", text, flags=flags)


_HTTP_PREFIX = re.compile(r"HTTP (401|403)\b")


PROVIDER_FALLBACK = "Sağlayıcı"
LIMIT_QUOTA_HEAD = "kullanım sınırı doldu"
LIMIT_BALANCE_HEAD = "bakiyesi boş"
LIMIT_QUOTA_HEAD_YOU = "Kullanım sınırın doldu"
LIMIT_BALANCE_HEAD_YOU = "Bakiyen boş"
LIMIT_HELD_WAY = "yanlışsa /model ile seç, başarılı yanıt kaydı siler"
LIMIT_SWITCH = "şimdilik /model ile başka bir modele geç"
LIMIT_ZEN_BALANCE = (
    "bu model Go aboneliğinde değil, bakiyeden faturalanır · "
    "/model ile opencode-go modeline geç ya da bakiye ekle"
)
LIMIT_BALANCE_OTHER = "/model ile başka bir modele geç ya da bakiye ekle"
MODEL_BILLED_BALANCE = "bakiye ile faturalanır"
MODEL_BALANCE_EMPTY = "bakiye boş"


def provider_label(provider: str, plan: str = "") -> str:
    """Short provider name for messages: `ChatGPT Plus`, `OpenCode Zen`; unknown stays as is."""
    name = DESKTOP_CONN_NAMES.get(provider, provider)
    return f"{name} {plan.capitalize()}" if plan and provider == "chatgpt" else name


def _moment(moment: datetime) -> str:
    """Local clock time, with the day when it is not today."""
    local = moment.astimezone()
    today = datetime.now().astimezone().date()
    return f"{local:%H:%M}" if local.date() == today else f"{local:%d.%m %H:%M}"


def usage_limit_text(error: UsageLimitError, plan: str = "") -> str:
    """A refusal for a used-up allowance or empty balance, in plain words with the way on."""
    who = provider_label(error.provider, plan or error.plan) if error.provider else ""
    if error.kind == "balance":
        head = f"{who} {LIMIT_BALANCE_HEAD}" if who else LIMIT_BALANCE_HEAD_YOU
        way = LIMIT_ZEN_BALANCE if error.provider == "opencode" else LIMIT_BALANCE_OTHER
        text = f"{head} · {way}"
    else:
        head = f"{who} {LIMIT_QUOTA_HEAD}" if who else LIMIT_QUOTA_HEAD_YOU
        when = f" ({_moment(error.resets_at)})" if error.resets_at else ""
        text = f"{head} · sıfırlanınca devam eder{when}, {LIMIT_SWITCH}"
    if " · devir: " in (error.detail or ""):
        text += error.detail[error.detail.index(" · devir: ") :]
    return text


def limit_held_line(item: "ProviderLimit") -> str:
    """Advisor reason for a provider kept out because it refused for a limit."""
    hit = _moment(item.hit_at)
    if item.kind == "balance":
        return f"bakiye boş (saat {hit}), bakiye ekleyip /model ile seçince açılır"
    opens = _moment(item.expected_open)
    return f"kullanım sınırı doldu (saat {hit}), tahmini açılış {opens} · {LIMIT_HELD_WAY}"


def advise_limited_note(item: "ProviderLimit") -> str:
    who = provider_label(item.provider, item.plan)
    return f"{g.WARN} {who}: {limit_held_line(item)}"


def select_limit_warning(label: str, item: "ProviderLimit") -> str:
    """One line at selection time: the chosen model's provider already refused for a limit."""
    return f"{g.WARN} {label} · {limit_held_line(item)}"


def select_gate_warning(label: str, verdict: gate.Verdict) -> str:
    """One line at selection time: what the capacity gate would have said about the choice."""
    return f"{g.WARN} {label} kapıdan geçmezdi: {reasons_text(verdict)}"


def model_in_go(slug: str) -> str:
    return f"bu model Go aboneliğinde de var: opencode-go/{slug}"


def model_limited(item: "ProviderLimit") -> str:
    return limit_held_line(item)


def statusline_limit(item: "ProviderLimit") -> str:
    if item.kind == "balance":
        return MODEL_BALANCE_EMPTY
    return f"sınır doldu → {_moment(item.expected_open)}"


def error_text(error: BaseException | str, root: Path | None = None) -> str:
    """Short classified message for a failed task: what did not work, with the host if known.

    Paths become root-relative before the line is cut, so a cut never leaves `~/…` behind.
    """
    if code := getattr(error, "refused_code", None):
        return login_refused(code)  # a full explanation: never cut
    raw = relativize(str(error), root)
    limit = limit_from_error(error) if isinstance(error, BaseException) else None
    if limit is None and not isinstance(error, BaseException):
        limit = limit_from_text(str(error))  # a task's error string keeps only the text
    if limit is not None:
        return usage_limit_text(limit)
    if (cut := _CUT_OFF.match(raw)) and cut.group(1) in CUT_OFF_TEXTS:
        return CUT_OFF_TEXTS[cut.group(1)]  # also reached from a task's error string
    name = type(error).__name__ if isinstance(error, BaseException) else ""
    host = _host(error, raw)
    where = f" ({host})" if host else ""
    status = getattr(getattr(error, "response", None), "status_code", None)
    lowered = raw.lower()
    # An LLMError carries the HTTP status; a task's error string only has "HTTP 401: {...}".
    llm_status = getattr(error, "status", None)
    if llm_status is None and (sent := _HTTP_PREFIX.match(raw)):
        llm_status = int(sent.group(1))
    if llm_status == 401:
        return "Giriş ya da anahtar geçersiz (401)"
    if llm_status == 403:
        return "Yetki reddedildi (403) · model erişimi ya da bölge kısıtı olabilir"
    if isinstance(status, int):
        if status in (401, 403):
            return f"Yetki reddedildi ({status})"
        if status == 404:
            return f"Adres ya da model bulunamadı{where}"
        if status == 429:
            return "İstek sınırına takıldı"
        return f"Sunucu hatası ({status})" if status >= 500 else f"İstek reddedildi ({status})"
    if "timeout" in name.lower() or "timed out" in lowered:
        return f"Yanıt zaman aşımına uğradı{where}"
    if (
        "connect" in name.lower()
        or "connection" in lowered
        or "getaddrinfo" in lowered
        or "name or service" in lowered
    ):
        return f"Bağlantı kurulamadı{where}"
    if isinstance(error, OSError) and (reason := _file_error(error)):
        return reason
    first = _ERRNO.sub("", next((x for x in raw.splitlines() if x.strip()), "")).strip()
    return (first[:90].rstrip() + "…" if len(first) > 90 else first) or "Beklenmeyen hata"


def _file_error(error: OSError) -> str:
    """A file problem in plain Turkish; empty when the error is something else."""
    target = f": {error.filename}" if error.filename else ""
    if isinstance(error, FileNotFoundError):
        return f"Dosya bulunamadı{target}"
    if isinstance(error, PermissionError):
        return f"Dosyaya erişim izni yok{target}"
    if isinstance(error, IsADirectoryError):
        return f"Dosya yerine klasör verildi{target}"
    return ""


def _host(error: BaseException | str, raw: str) -> str:
    try:  # httpx raises RuntimeError when `.request` was never set
        host = getattr(getattr(getattr(error, "request", None), "url", None), "host", None)
    except RuntimeError:
        host = None
    if isinstance(host, str) and host:
        return host
    found = _URL_HOST.search(raw)
    return found.group(1) if found else ""


def label_of(labels: Mapping[str, str], key: str) -> str:
    """Display text for an internal value; unknown values show as they are."""
    return labels.get(key, key)


# --- Work summary panel ---------------------------------------------------------------------------
SUMMARY_EMPTY = "Henüz görev yok"
SECTION_PLAN = "Plan"
SECTION_FILES = "Dosyalar"
SECTION_SESSION = "Oturum"
ROW_MODEL = "model çağrısı"
ROW_TOOLS = "araç çağrısı"
ROW_TOKENS_IN = "girdi token"
ROW_TOKENS_OUT = "çıktı token"
ROW_CONTEXT = "bağlam"
ROW_COST = "maliyet"
ERRORS_UNIT = "hata"


def summary_header(task: int, took: str, finish: str = "") -> str:
    """ "Görev 2 · 4.2 sn" while running, "Görev 2 · Bitti · 1.5 sn" after."""
    return " · ".join(part for part in (f"{TASK} {task}", finish, took) if part)


def files_more(count: int) -> str:
    return f"… +{count} dosya"


# --- Plain flow (no full-screen UI) ---------------------------------------------------------------
THOUGHT_PREFIX = "Düşünce · "
AGENT_ASKS = "Ajan soruyor:"
REFINED = "Netleştirildi:"
STEERED = "Araya girdin:"
OUTSIDE_MESSAGE = "Dışarıdan mesaj"


def plain_reply_label(step: int) -> str:
    return f"Ajan · {step}. adım"


def plain_finished(label: str, steps: int) -> str:
    return f"{label} · {steps} adım"


# --- Layers, instruction sections, usage rows (shared by the TUI, plain flow and the report) -----
LAYER_NAMES = {
    "loop_guard": "Döngü koruması",
    "output_limit": "Çıktı sınırı",
    "agents_md": "AGENTS.md",
    "memory": "Hafıza",
    "test_guard": "Test koruması",
    "context_prune": "Bağlam budama",
    "compaction": "Bağlam özeti",
    "retry": "Yeniden deneme",
    "checkpoint": "Geri alma noktası",
    "finish_check": "Bitiş kontrolü",
    "prompt_refine": "İstek netleştirme",
    "empty_reply": "Boş yanıt",
    "design_guide": "Mimari rehber",
    "hooks": "Kancalar",
    "skills": "Skill'ler",
    "model_roles": "Model rolleri",
    "tool_call_fallback": "Metindeki araç çağrısı",
    "output_spill": "Uzun çıktı dosyası",
    "step_limit": "Adım sınırı",
    "code_blocks": "Kod blokları",
}
ACTIONS = {
    "warn": "modele hatırlatıldı",
    "block": "çağrı çalıştırılmadı",
    "truncate": "ortası kesildi",
    "inject": "talimata eklendi",
    "recall": "sonuca not eklendi",
    "skip": "bir şey eklenmedi",  # design_guide: see GUIDE_ACTIONS
    "prune": "eski araç sonuçları çıkarıldı",
    "start": "özetleniyor",
    "wait": "bekleniyor",
    "compact": "oturum özetlendi",
    "recover": "metinden araç çağrısı çıkarıldı",
    "save": "alındı · /undo ile geri dönülür",
    "rewrite": "mesaj yeniden yazıldı",
    "keep": "mesaj aynen gitti",
    "stage": "aşama geçildi",
    "reprompt": "modelden düzeltme istendi",
    "degrade": "Açık soruya düşürüldü",
    "unrouted": "rolün modeli uygulanmadı",
    "handover": "lider modele geçildi",
    "handover_skip": "lider devri atlandı",
    "done": "rehber bitti",
}
# Instruction section kinds (core/instructions.py); the order is the order in the instructions.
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
# Kaput: names of instruction sections the code gives in English, as the person reads them.
SECTION_NAMES = {
    ("base", "system.md"): "Ana talimat",
    ("base", "minimal.md"): "Asgari talimat",
    ("base", "raw.md"): "Ham talimat",
    ("base", "custom"): "Verilen talimat",
    ("env", "environment"): "Ortam bilgisi",
    ("language", "user's language"): "Yanıt dili",
    ("memory", "ctx"): "Hafıza not haritası",
    ("skills", "skills"): "Skill listesi",
}
SECTION_SOURCES = {
    "runtime": "oturum başlarken",
    "default": "varsayılan",
    "caller": "çağıran kod",
    "settings.language": "ayarlardaki dil",
}


REPORT_TASK_FINDINGS = "Bu görevde ne oldu?"


def report_task_heading(number: int) -> str:
    return f"Görev {number}"


def report_timeline_title(number: int) -> str:
    return f"{report_task_heading(number)} zaman çizelgesi"


def section_name(kind: str, name: str) -> str:
    """An instruction section's name in Turkish where the code names it in English."""
    if kind == "layer":
        return label_of(LAYER_TITLES, name)
    if kind == "style":
        return label_of(STYLE_LABELS, name)
    return SECTION_NAMES.get((kind, name), name)


def section_texts_json() -> str:
    """Section kind, name and source labels for the pages that draw them in the browser."""
    names = {f"{kind}|{name}": section_name(kind, name) for kind, name in SECTION_NAMES}
    names.update({f"layer|{name}": title for name, title in LAYER_TITLES.items()})
    names.update({f"style|{name}": label for name, label in STYLE_LABELS.items()})
    return json.dumps(
        {
            "kinds": SECTION_KINDS,
            "names": names,
            "sources": SECTION_SOURCES,
            "layers": LAYER_NAMES,
            "actions": ACTIONS,
        },
        ensure_ascii=False,
    )


ITEM_STATUS = "Durum"
ITEM_TASK_TIME = "Görev süresi"
ITEM_MODEL_TIME = "Model süresi"
ITEM_MODEL_CALLS = "Model çağrısı"
ITEM_TOOL_CALLS = "Araç çağrısı / hata"
ITEM_INPUT_TOKENS = "Girdi tokeni"
ITEM_OUTPUT_TOKENS = "Çıktı tokeni"
ITEM_CACHED = "Önbellekten gelen"
ITEM_INTERVENTIONS = "Müdahale"
ITEM_REREAD = "Tekrar okunan satır"
ITEM_FIRST_EDIT = "İlk düzenleme"
ITEM_AFTER_LAST_EDIT = "Son düzenlemeden sonraki çağrı"
ITEM_PEAK_CONTEXT = "En yüksek bağlam"
ITEM_SPEED = "Hız (token/sn)"
UNFINISHED = "Yarım kaldı"
NO_EDIT = "düzenleme yok"
_EMPTY_VALUES = {"—", "0", "0 / 0", "%0", "0,0 sn", "0,00"}


def is_meaningful(value: str) -> bool:
    """False for placeholders and zeros: a live panel shows only what says something."""
    return value not in _EMPTY_VALUES and not value.startswith("%0 (")


def code_blocks_text(saved: Sequence[str], rejected: Sequence[str], unnamed: int) -> str:
    parts = [f"{len(saved)} dosya yazıldı" + (f": {', '.join(saved)}" if saved else "")]
    if rejected:
        parts.append(f"reddedilen: {', '.join(rejected)}")
    if unnamed:
        parts.append(f"adsız blok: {unnamed}")
    return " · ".join(parts)


def chars(count: int) -> str:
    return f"{count:,} karakter".replace(",", ".")


def first_edit_text(step: int, total: int) -> str:
    return f"{step}. model çağrısında (toplam {total})"


def call_count(count: int) -> str:
    return f"{count} model çağrısı"


def reread_text(ratio: float, again: int, total: int) -> str:
    """ "%26 (230 satırın 60'ı)": the share of read lines that had been read before."""
    return f"%{ratio * 100:.0f} ({thousands(total)} satırın {with_suffix(thousands(again))})"


def context_peak_text(tokens: int) -> str:
    return f"{thousands(tokens)} token"


# ======== Full-screen TUI ========

APP_NAME = "Openhood"

# --- Who is speaking ---------------------------------------------------------------------------
ROLE_USER = "Sen"
ROLE_AGENT = "Ajan"
ROLE_AGENT_ASKING = "Ajan soruyor"
ROLE_APP = APP_NAME


def role_external(sender: str) -> str:
    return f"Dışarıdan ({sender})"


# --- Panes, buttons, placeholders ---------------------------------------------------------------
EDITOR_PLACEHOLDER = "Mesaj yaz…"
BUTTON_LATEST = "↓ En alta"
FLOW_EMPTY = "Henüz görev yok"
PICKER_SEARCH = "Ara…"
KEY_PLACEHOLDER = "API anahtarı"
HISTORY_TITLE = "Geçmiş"
SHORTCUTS_TITLE = "Kısayollar"


WELCOME_EXAMPLES_TITLE = "Örnek istemler"
WELCOME_EXAMPLES = (
    "Bu projenin yapısını kısaca anlat",
    "Başarısız testleri bul ve düzelt",
    "README'ye kurulum bölümü ekle",
)
WELCOME_NO_PROVIDER = "Sağlayıcı bağlı değil · /connect"


def welcome_markup(*, connected: bool = True) -> str:
    """Opening screen: the name and the keys the footer does not show."""
    text = f"[b]{APP_NAME}[/]\n[$text-muted]@ dosya · Ctrl+J yeni satır · Shift+Tab izin kipi[/]"
    examples = "\n".join(f"[$text-muted]  {g.BULLET} {line}[/]" for line in WELCOME_EXAMPLES)
    text += f"\n\n[$text-muted]{WELCOME_EXAMPLES_TITLE}[/]\n{examples}"
    return text if connected else f"{text}\n[$warning]{WELCOME_NO_PROVIDER}[/]"


def key_dialog_title(provider: str) -> str:
    return f"{provider} bağla"


FOOTER_HINT = "/ komutlar · ? yardım"  # right side of the footer; the full list is the `?` window


# --- Key bindings (names shown by Textual's key listings) ----------------------------------------
BIND_QUIT = "Çık"
BIND_STOP = "Durdur"
BIND_INTERRUPT = "Kopyala ya da durdur"
BIND_PANEL = "Panel"
BIND_LATEST = "En alta"
BIND_THEME = "Tema"
BIND_PERMISSIONS = "İzin"
BIND_OUTPUT = "Çıktı"
BIND_HISTORY = "Geçmiş"
BIND_EDITOR = "Düzenleyici"
BIND_CLOSE = "Kapat"

# --- Shortcut window: one short phrase per key ---------------------------------------------------
SHORTCUTS_MESSAGE = "Mesaj"
SHORTCUTS_SCREEN = "Ekran"
SHORTCUTS_COMMANDS = "Komutlar"
SHORTCUT_TEXT = {
    "send": "gönder",
    "newline": "yeni satır",
    "recall": "önceki mesajlar",
    "history": "geçmişte ara",
    "editor": "düzenleyicide yaz",
    "slash": "komutlar",
    "mention": "dosya ekle",
    "paste": "yapıştır",
    "undo": "geri al",
    "stop": "durdur",
    "interrupt": "kopyala, durdur, iki kez çık",
    "output": "çıktıyı aç ya da kapat",
    "permissions": "izin kipi",
    "panel": "panel görünümü",
    "theme": "tema",
    "scroll": "oturumu kaydır",
    "latest": "en alta",
    "quit": "çık",
    "help": "kısayollar",
    "inspect": "HTML inceleme",
    "commands": "komut listesi",
}

# --- Status line ---------------------------------------------------------------------------------
COMMAND_RUNNING = "Komut çalışıyor"
ACTIVITY_WAITING_CHOICE = "Seçim bekliyor"
THOUGHT_DONE = "Düşünce"


def thought_heading(done: bool, words: int) -> str:
    label = THOUGHT_DONE if done else ACTIVITY_THINKING
    return f"{label} · {words} kelime" if words else label


def step_limit_status(steps: int) -> str:
    return f"{steps} adım doldu · sürdürmek için “devam” yaz"


# --- Session panel (before the first task) -------------------------------------------------------
SESSION_TITLE = "Oturum"
SESSION_MODEL = "Model"
SESSION_EFFORT = "Düşünme"
SESSION_PROJECT = "Proje"
SESSION_CONTEXT = "Bağlam"
SESSION_PERMISSION = "İzin"
VALUE_DEFAULT = "varsayılan"

# --- Transcript cards ----------------------------------------------------------------------------
FOLD_LESS = "daralt"
GROUP_TITLE = "Keşif"  # placeholder until tool_rows.group_title sets the real one


def fold_more(hidden_lines: int) -> str:
    return f"… +{hidden_lines} satır · aç"


def queue_header(count: int) -> str:
    return f"Sırada {count} giriş · ↑ geri al"


def queue_more(count: int) -> str:
    return f"… +{count}"


ASK_ANSWER = "Cevap"
ASK_SKIPPED = "Atlandı"


def ask_hint(has_options: bool) -> str:
    return f"{'Seç ya da yaz' if has_options else 'Yaz'} · boş Enter: atla"


def attachment_bar_item(label: str, name: str, size: str) -> str:
    return f"{label} {name} · {size}"


# --- Right panel (flow) --------------------------------------------------------------------------
FLOW_PLAN = "Plan"
FLOW_INSPECT_FAILED = "İnceleme oluşturulamadı"


def flow_task(number: int) -> str:
    return f"{TASK} {number}"


def flow_model(step: int) -> str:
    return f"Model · adım {step}"


def flow_steered(step: int) -> str:
    return f"Araya girildi · adım {step}"


# --- Permission window ---------------------------------------------------------------------------


def permission_title(tool: str, action: str) -> str:
    """ "Düzenle: src/api.py": the verb of the call and what it acts on, never the tool id."""
    verb = tool_verb(tool, "ask")
    return f"{verb}: {action}" if action else verb


def live_message_title(sender: str) -> str:
    return f"Dışarıdan mesaj: {sender}"


# --- Permission mode toast, keyed by the PermissionMode values ----------------------------------
PERM_TOASTS = {
    "default": "Yazma ve komutlar için sorulacak",
    "bypassPermissions": "Sormadan çalışıyor",
}

# --- Toasts: at most about six words, one "·" at most ---------------------------------------------
TOAST_BUSY = "Görev sürüyor"
TOAST_STEER_SENT = "Gönderildi · geri alınamaz"
TOAST_COMMAND_RUNNING = "Komut sürüyor · Esc: durdur"
TOAST_COMMAND_STOPPED = "Komut durduruldu"
TOAST_KEY_NOT_SAVED = "Anahtar kaydedilmedi"
TOAST_LOGIN_WAITING = "Tarayıcıda ChatGPT girişi bekleniyor…"
TOAST_HISTORY_EMPTY = "Geçmiş boş"
TOAST_EDITOR_MISSING = "Düzenleyici açılmadı · $EDITOR tanımla"
TOAST_NO_OUTPUT = "Açılacak çıktı yok"
TOAST_DRAFT_CLEARED = "Taslak silindi"
TOAST_QUIT_AGAIN = "Çıkmak için Ctrl+C'ye tekrar bas"
TOAST_COPY_TITLE = "Kopyala"
TOAST_CLIPBOARD_MISSING = "Panoya yazılamadı · wl-clipboard ya da xclip kur"
TOAST_INSPECT_NONE = "Henüz inceleme yok"
TOAST_INSPECT_BUILDING = "İnceleme hazırlanıyor…"


def toast_no_images(model: str) -> str:
    return f"{model} görsel almıyor. /model ile değiştir."


TOAST_QUEUED_MESSAGE = "Sırada · komut bitince gider"


def toast_queued(command: str) -> str:
    return f"Sırada: {command}"


def toast_command_failed(reason: str) -> str:
    return f"Komut çalışmadı · {reason}"


def toast_copied(characters: int) -> str:
    return f"Kopyalandı · {characters} karakter"


def toast_window_skipped(command: str) -> str:
    return f"{command} açılmadı · pencere açar, yeniden yaz"


def toast_held(count: int) -> str:
    return f"Sırada {count} giriş · yeni mesajla sürer"


def toast_panel(label: str) -> str:
    return f"Panel: {label}"


def toast_live_open(live_id: str) -> str:
    return f"Canlı kanal açık: {live_id}"


def toast_live_queued(sender: str) -> str:
    return f"Dışarıdan mesaj sırada · {sender}"


def toast_inspect_ready(path: object) -> str:
    return f"İnceleme: {path}"


def browser_url_note(url: str) -> str:
    return f"Tarayıcı açılmadı. Bu adresi yapıştır:\n\n{url}"


# --- Reasons sent back to the sender of an outside message ----------------------------------------
LIVE_BUSY = "Oturum meşgul"
LIVE_CLOSED = "Oturum kapandı"


# ======== Slash commands and headless output ========


def thousands(number: int) -> str:
    """1234567 -> "1.234.567" (Turkish grouping)."""
    return f"{number:,}".replace(",", ".")


# --- Not found: one pattern for every unknown name ----------------------------------------
def not_found(kind: str, name: str, list_command: str) -> str:
    return f"{kind} bulunamadı: `{name}` · liste: `{list_command}`"


KIND_MODEL = "Model"
KIND_EFFORT = "Düşünme seviyesi"
KIND_PROVIDER = "Sağlayıcı"
KIND_ANATOMY = "Katman paketi"
KIND_LAYER = "Katman"
ANATOMY_LAYER_USAGE = "Katman adı yaz · örnek: `/anatomy +loop_guard` ya da `/anatomy -loop_guard`"
KIND_PERMISSION = "İzin kipi"
KIND_THEME = "Tema"
KIND_PANEL = "Panel"
KIND_THINKING = "Düşünce görünümü"
KIND_STYLE = "Üslup"
KIND_SESSION = "Oturum"
KIND_COMMAND = "Komut"

# --- Commands: summaries, groups, help ----------------------------------------
GROUP_TITLES = {
    "model": "Model",
    "agent": "Ajan",
    "session": "Oturum",
    "info": "Bilgi",
    "watch": "İzleme",
    "view": "Görünüm",
}
COMMAND_SUMMARIES = {
    "/model": "Modeli değiştir",
    "/effort": "Düşünme seviyesini ayarla",
    "/connect": "Sağlayıcı bağla",
    "/disconnect": "Kayıtlı girişi sil",
    "/anatomy": "Katmanları aç ya da kapat",
    "/style": "Cevap üslubunu seç",
    "/memory": "Hafızayı aç ya da kapat",
    "/tools": "Açık araçları göster",
    "/permissions": "İzin kipini seç",
    "/skills": "Skill'leri listele",
    "/design": "Mimari doküman rehberini başlat",
    "/sessions": "Geçmiş oturumları gez",
    "/resume": "Oturuma devam et",
    "/new": "Yeni oturum başlat",
    "/undo": "Son görevin değişikliğini geri al",
    "/compact": "Oturumu özetleyip bağlamı küçült",
    "/export": "Oturumu dışa aktar",
    "/copy": "Son cevabı panoya kopyala",
    "/status": "Durumu göster",
    "/context": "Modele giden bağlamı göster",
    "/usage": "Kullanımı göster",
    "/diff": "Değişiklikleri göster",
    "/deps": "Bağımlılıkları denetle",
    "/watch": "Canlı paneli tarayıcıda aç",
    "/inspect": "Son incelemeyi aç",
    "/theme": "Renk temasını seç",
    "/panel": "Sağ paneli seç",
    "/thinking": "Düşünce görünümünü seç",
    "/help": "Komutları listele",
    "/exit": "Çık",
}
HELP_FOOTER = "Argümansız komut liste açar. `/` + Enter: tüm komutlar."

# Windows that hold a command's answer.
WINDOW_TITLES = {
    "/help": "Komutlar",
    "/status": "Durum",
    "/context": "Bağlam",
    "/tools": "Araçlar",
    "/usage": "Kullanım",
    "/diff": "Değişiklikler",
    "/deps": "Bağımlılıklar",
    "/watch": "Canlı panel",
    "/export": "Dışa aktarma",
}
WINDOW_SKILLS = "Skill'ler"

# --- Lists you pick from ----------------------------------------
PICK_COMMANDS = "Komutlar"
PICK_MODEL = "Model"
PICK_EFFORT = "Düşünme seviyesi"
PICK_CONNECT = "Sağlayıcılar"
PICK_ANATOMY = "Katmanlar"
PICK_SESSIONS = "Oturumlar"
PICK_RESUME = "Devam edilecek oturum"
PICK_PERMISSIONS = "İzin kipi"
PICK_PANEL = "Sağ panel (Ctrl+B)"
PICK_THINKING = "Düşünce görünümü"
PICK_STYLE = "Cevap üslubu"
PICK_REFINE = "Hangisi gitsin · Esc: yazdığım"
REFINE_ENGLISH = "İngilizce"
REFINE_REFINED = "Netleştirilmiş"
REFINE_ORIGINAL = "Yazdığım gibi"


def pick_provider_models(provider: str) -> str:
    return f"{provider} modelleri"


def pick_theme(custom_file: str) -> str:
    return f"Tema · kişisel tema: {custom_file}"


# --- Model and effort ----------------------------------------
MODEL_GROUP_OFFLINE = "Bağlı değil"
MODEL_UNREACHABLE = "ulaşılamadı"


def model_reconnect(provider: str) -> str:
    return f"yeniden bağlan: /connect {provider}"


EFFORT_DEFAULT = "varsayılan"  # shown for "no explicit level"
EFFORT_DEFAULT_LABEL = "Varsayılan"
EFFORT_DEFAULT_DETAIL = "Modelin kendi seçimi"
EFFORT_RECOMMENDED = "önerilen"


def session_label(model: str, effort: str | None, provider: str) -> str:
    return f"{model} · düşünme: {effort or EFFORT_DEFAULT} · {provider}"


def effort_default_detail(default_effort: str | None) -> str:
    return (
        f"{EFFORT_DEFAULT_DETAIL} ({default_effort})" if default_effort else EFFORT_DEFAULT_DETAIL
    )


def model_set(label: str) -> str:
    return f"Model: **{label}**"


def effort_set(effort: str | None) -> str:
    return f"Düşünme: **{effort or EFFORT_DEFAULT}**"


def model_list_failed(provider: str, detail: str) -> str:
    return f"Model listesi alınamadı ({provider}) · {detail}"


def provider_unavailable(provider: str, detail: str) -> str:
    return f"`{provider}` kullanılamıyor · {detail}"


def effort_unknown(model: str) -> str:
    return f"Düşünme seviyeleri bilinmiyor · `{model}`"


# --- Connect, disconnect, key, login ----------------------------------------
CONNECT_LOGGED_IN = "bağlı"
CONNECT_LOGGED_OUT_KEY = "bağlı değil · API anahtarı"
CONNECT_LOGGED_OUT_LOGIN = "bağlı değil · giriş"
LOGIN_UNAVAILABLE = "Giriş bu oturumda yok · terminalde `openhood login`"
LOGIN_OPENING = "ChatGPT girişi açılıyor…"
KEY_EMPTY = "Anahtar girilmedi"
DISCONNECT_USAGE = "Sağlayıcı adı ver: `/disconnect <ad>`"
DISCONNECT_CHATGPT_NONE = "ChatGPT girişi yok"
DISCONNECT_CHATGPT_DONE = "ChatGPT girişi silindi"
DISCONNECT_KEY_DONE = "Anahtar silindi"
DISCONNECT_KEY_NONE = "Kayıtlı anahtar yok"
AUTH_FILE_BROKEN = "auth.json bozuk · düzelt ya da sil, hiçbir şey değişmedi"


def connect_env_status(env: str) -> str:
    return f"bağlı · {env}"


def connect_local_running(provider: str) -> str:
    return f"`{provider}` çalışıyor"


def connect_local_down(provider: str, detail: str) -> str:
    return f"`{provider}` sunucusu kapalı ({detail}). Başlatıp yeniden dene."


def key_prompt(label: str, env: str) -> str:
    return f"{label} · API anahtarı ({env}) · gizli girilir"


def key_has_space(provider: str) -> str:
    return f"Anahtarda boşluk var, kaydedilmedi. `/connect {provider}` ile yeniden dene."


def key_env_wins(env: str) -> str:
    return f"Anahtar kaydedildi · {env} ortam değişkeni önceliklidir"


def key_rejected(provider: str, detail: str) -> str:
    return f"`{provider}` anahtarı kabul etmedi ({detail}). Kaydedilmedi."


def key_saved(provider: str) -> str:
    return f"`{provider}` bağlandı"


def login_done(email: str | None) -> str:
    return "ChatGPT girişi yapıldı" + (f" · {email}" if email else "")


LOGIN_REFUSED_HEAD = "ChatGPT girişi tamamlanamadı"


def login_refused(code: str) -> str:
    """OpenAI refused the login token exchange (free accounts, reused or expired code)."""
    return (
        f"{LOGIN_REFUSED_HEAD} · OpenAI izni vermedi ({code}). Bu bağlantı ücretli bir ChatGPT "
        "planı (Plus, Pro, Team) ister; ücretsiz hesapta çalışmayabilir. Ayrıca: yetkilendirme "
        "kodu tek kullanımlıktır, dönüş sayfasını yenileme ve izni birkaç dakika içinde ver."
    )


def login_failed(detail: str) -> str:
    if detail.startswith(LOGIN_REFUSED_HEAD):
        return detail  # already says it is a login failure
    return f"Giriş yapılamadı · {detail}"


def disconnect_local(provider: str) -> str:
    return f"`{provider}` yerel çalışır · silinecek anahtar yok"


def disconnect_env_still_set(env: str) -> str:
    return f" {env} hâlâ tanımlı."


# --- Layers (the /anatomy command) ----------------------------------------
GROUP_RECOMMENDED = "Önerilen"
GROUP_OPEN_LAYERS = "Açık katmanlar"
GROUP_DAILY_LAYERS = "Günlük katmanlar"
GROUP_EXPERIMENT = "Deney"
ANATOMY_DEFAULT_LABEL = "ürün varsayılanı"
ANATOMY_RECOMMENDED = "Ürün varsayılanı (önerilen)"
ANATOMY_EXPERIMENT_OPEN = "deney tabanı açık"
LAYER_TITLES = {
    "loop_guard": "Döngü koruması",
    "output_limit": "Çıktı sınırı",
    "agents_md": "AGENTS.md",
    "memory": "Hafıza",
    "test_guard": "Test koruması",
    "narrow_scope": "Dar kapsam",
    "context_prune": "Bağlam budama",
    "compaction": "Bağlam özeti",
    "environment": "Ortam bilgisi",
    "persistent_cwd": "Kalıcı klasör",
    "ask_user": "Soru sorma",
    "finish_check": "Bitiş kontrolü",
    "tool_call_fallback": "Metindeki araç çağrısı",
    "tool_guidance": "Araç yönlendirme",
    "timeout_hint": "Zaman aşımı ipucu",
    "scope_focus": "Odak",
    "skills": "Skill'ler",
    "minimal_prompt": "Asgari talimat",
    "subagents": "Alt ajanlar",
    "subagent_worktrees": "Ayrı çalışma ağacı",
    "prompt_refine": "İstek netleştirme",
    "output_spill": "Uzun çıktı dosyası",
    "hooks": "Kancalar",
    "model_roles": "Model rolleri",
    "design_guide": "Mimari rehber",
}
# One sentence per layer: what it does. Menu rows show this; the long text is under the list.
LAYER_DETAILS = {
    "loop_guard": "Tekrarlanan çağrıda uyarır, sonra durdurur",
    "output_limit": "Çok uzun araç çıktısının ortasını keser",
    "agents_md": "Proje talimat dosyasını ekler",
    "memory": "Hafıza notlarını göreve ekler",
    "test_guard": "Testten doğrulama silinirse uyarır",
    "narrow_scope": "En dar yerde düzeltmeyi ister",
    "context_prune": "Eski araç sonuçlarını nota çevirir",
    "compaction": "Dolan bağlamı özetleyip küçültür",
    "environment": "Klasör, sistem ve git durumunu bildirir",
    "persistent_cwd": "Komutlar arasında `cd` hatırlanır",
    "ask_user": "Belirsiz işte sana soru sorar",
    "finish_check": "Bitirmeden önce doğrulamayı sorar",
    "tool_call_fallback": "Metne yazılan araç çağrısını çalıştırır",
    "tool_guidance": "Okuma ve düzenleme sonucunu netleştirir",
    "timeout_hint": "Zaman aşımında daha dar komut önerir",
    "scope_focus": "İsteğin dışına çıkmamayı ister",
    "skills": "Skill listesini modele verir",
    "minimal_prompt": "Kısa deney talimatı kullanır",
    "subagents": "Başka ajanlara iş verir",
    "subagent_worktrees": "Alt ajan kendi çalışma ağacında çalışır",
    "prompt_refine": "Mesajı göndermeden netleştirir",
    "output_spill": "Uzun çıktıyı dosyaya yazar",
    "hooks": "Çağrı öncesi ve sonrası komut çalıştırır",
    "model_roles": "Yan işler kendi modelinde çalışır",
    "design_guide": "Mimari dokümanı aşama aşama yürütür",
}
LAYER_LONG = {
    "loop_guard": "Aynı araç çağrısı art arda 3 kez gelince model uyarılır, 5'te durdurulur.",
    "output_limit": "24.000 karakteri aşan araç çıktısının ortası kesilir. Kesildiği modele ve "
    "kayda yazılır.",
    "agents_md": "Projedeki AGENTS.md (yoksa CLAUDE.md) talimata eklenir.",
    "memory": "Görev başında hafıza notlarının haritası, dosyaya dokunulunca ilgili notlar "
    "talimata girer. Hafıza kuruluysa çalışır.",
    "test_guard": "Bir düzenleme görevden önce var olan bir testten doğrulama silerse model "
    "uyarılır.",
    "narrow_scope": "Talimata eklenir: en dar yerde düzelt, mevcut testler ve belgeler "
    "sözleşmedir.",
    "context_prune": "Bağlam 60 bin token'ı aşınca son 5 adım dışındaki araç sonuçları kısa "
    "nota çevrilir. Model gerekirse dosyayı yeniden okur.",
    "compaction": "Bağlam pencerenin %85'ine varınca ya da /compact ile oturumu model "
    "özetler. Geçmiş, özet ve son mesajlara iner.",
    "environment": "Çalışma klasörü, işletim sistemi, kabuk, git durumu, tarih ve model "
    "talimatın sonuna yazılır.",
    "persistent_cwd": "Bash'te `cd` sonraki komutlara taşınır, proje kökünden çıkılmaz. "
    "Kapalıyken her komut kökten başlar.",
    "ask_user": "Model belirsiz işte sana soru sorabilir. Cevap yoksa (-p) varsayım yazar.",
    "finish_check": "Model bitirirken düzenlemeden sonra komut çalışmadıysa ya da plan "
    "yarımsa bir kez sorulur.",
    "tool_call_fallback": "Model araç çağrısını metne JSON olarak yazarsa ve ad ile şema "
    "uyuyorsa çağrı yakalanıp çalıştırılır. Boş elle bitti sayılmaz.",
    "tool_guidance": "Dosya okuma satır numarasını sekmeyle ayırır, düzenleme sonucu "
    "değişen bölgeyi gösterir. Modelin satır saymasını kolaylaştırır.",
    "timeout_hint": "Eski ad. Zaman aşımı yönlendirmesi artık bash aracının içinde.",
    "scope_focus": "Talimata eklenir: kurulu ortamı yeniden kurma, isteğin dışında cila yapma.",
    "skills": "Proje ve kullanıcı skill'lerinin adı ile açıklaması talimata girer. Model "
    "gövdeyi gerektiğinde skill aracıyla yükler.",
    "minimal_prompt": "Taban talimatın yerine eski dört cümlelik metin kullanılır. Yeni "
    "tabanın etkisini ölçmek için deney kolu.",
    "subagents": "Başka ajanlara (openhood, claude) iş verme araçları açılır. openhood alt "
    "ajanının iznini rolü belirler: işçi proje dosyalarını yazar, ötekiler yalnız okur. "
    "Claude'un izinleri ayarlardan gelir.",
    "subagent_worktrees": "Alt ajanlar açıkken her alt ajan paylaşılan kökte değil, projenin "
    "aynı commit'inden açılan ayrı bir git çalışma ağacında çalışır. Süreç bitince "
    "değişiklikler ağaçla birlikte silinir. Git deposu ya da commit yoksa paylaşılan köke "
    "düşer.",
    "prompt_refine": "Mesaj ayrı bir çağrıda netleşir, hangi sürümün gideceğini sen "
    "seçersin. Seçmezsen İngilizce sürüm gider.",
    "output_spill": "24.000 karakteri aşan çıktının tamamı .openhood/tool-output/ altına "
    "yazılır. Model baş, son ve dosya yolunu görür. Ortayı kesmenin yerini alır.",
    "hooks": "Araç çağrısından önce ve sonra settings.json'daki komutlar çalışır. Öndeki "
    "komut 2 koduyla çıkarsa çağrı engellenir.",
    "model_roles": "Bağlam özeti, istek netleştirme ve alt ajan kendi modelinde çalışabilir. "
    "Güçlü, dengeli ya da ucuz kademe plan kotasına göre inip çıkar, kota dolunca ana modele "
    "dönülür. Ana model görev ortasında hiç değişmez. Hangi rolün hangi modelde "
    "çalışacağı settings.json'da yazılır.",
    "design_guide": "Mimari doküman isteğinde (ya da /design ile) harness skill'in aşamalarını "
    "yürütür: olgular, okuma, hikâye kartı, iskelet, doldurma, doğrulama, rapor. Önce soru "
    "sorması için /design --ask yazılır. "
    "Araçlar aşamaya göre kısılır. Kaynağı belli olmayan iddia etiketlenir ya da Açık soru "
    "olur. Cevap yoksa (-p) hiçbir şey uydurulmaz.",
}
PRESET_DETAILS = {
    "raw": "Araç yok, model yalnız yazar",
    "files": "Yalnız dosya araçları",
    "bash": "Dosya araçları ve komut",
    "full": "Komut, ağ ve soru sorma",
}
PRESET_DETAIL_FALLBACK = "Deney tabanı"


# --- Layer menu (the /anatomy window) -------------------------------------------------------------
LAYER_GROUPS = {
    "instructions": "Talimat",
    "context": "Bağlam",
    "tools": "Araçlar",
    "safety": "Güvenlik ağları",
    "experiment": "Deney",
}
LAYER_ON = "açık"
LAYER_OFF = "kapalı"
LAYER_DIFFERS = "varsayılandan farklı"
EFFECT_PROMPT = "Etki: talimatı ya da araç tarifini değiştirir · önbellek sıfırlanır"
EFFECT_RUNTIME = "Etki: yalnız çalışma davranışı · hemen geçerli, önbellek bozulmaz"
LAYER_NO_CHANGES = "Değişiklik yok"
LAYERS_LEGEND = f"{g.CHANGED} {LAYER_DIFFERS}"
HINT_LAYERS = "↑↓ gez · Boşluk aç/kapat · Enter uygula · Esc vazgeç"
STATUS_LAYERS_DEFAULT = "ürün varsayılanı"
STATUS_PACK = "paket"


def layers_title(pack: str, is_default: bool) -> str:
    return f"{PICK_ANATOMY} · paket: {pack}" + ("" if is_default else f" · {LAYER_DIFFERS}")


def layer_state(on: bool) -> str:
    return LAYER_ON if on else LAYER_OFF


def change_marks(added: Sequence[str], removed: Sequence[str]) -> str:
    """ "+Bağlam budama · −Hafıza": what a menu session switched on and off."""
    return " · ".join([*(f"+{t}" for t in added), *(f"−{t}" for t in removed)])


def layer_changes(added: Sequence[str], removed: Sequence[str], resets_cache: bool) -> str:
    """One line under the list while the menu is open and after it closes."""
    if not added and not removed:
        return LAYER_NO_CHANGES
    tail = "önbellek sıfırlanır" if resets_cache else "hemen geçerli"
    return f"{change_marks(added, removed)} · {tail}"


def layers_applied(added: Sequence[str], removed: Sequence[str], resets_cache: bool) -> str:
    return f"Katmanlar: {layer_changes(added, removed, resets_cache)}"


def layers_differ(added: Sequence[str], removed: Sequence[str], pack: str = "") -> str:
    """The /status row when the layers are not the product default."""
    parts = [f"{STATUS_PACK} {pack}"] if pack else []
    marks = change_marks(added, removed)
    if marks:
        parts.append(marks)
    return f"{LAYER_DIFFERS} · " + " · ".join(parts) if parts else LAYER_DIFFERS


def anatomy_set(label: str, tools: int) -> str:
    return f"Katmanlar: **{label}** · {tools} araç"


# --- Permission ----------------------------------------
PERM_BYPASS_ALIAS = "bypass"  # typed shorthand next to the internal value and the label
BYPASS_WARNING = "Sormadan çalışma açık, araçlar proje dışına erişebilir. Kapat: /permissions"
STEP_LIMIT_HINT = f"{STEP_LIMIT} · sürdürmek için “devam” yaz"


def permission_set(label: str) -> str:
    return f"İzin: **{label}** · bu oturum"


# --- Style, panel, thinking, theme ----------------------------------------
STYLE_LABELS = {"default": "Varsayılan", "concise": "Kısa", "explanatory": "Anlatan"}
STYLE_DETAILS = {
    "default": "Standart kısalıkta cevap",
    "concise": "Önce sonuç, adım anlatımı yok",
    "explanatory": "Ne yaptığını ve nedenini anlatır",
}
PANEL_DETAILS = {
    "summary": "Plan, dosyalar ve görev ölçüleri",
    "flow": "Her olay ayrı satır",
    "off": "Panel yok",
}
THINKING_DETAILS = {
    "folded": "Tek satır, tıklayınca açılır",
    "open": "Düşünce akarken görünür",
    "hidden": "Gösterilmez, kayıtta kalır",
}
# Old Turkish values (saved settings, typed names) -> internal values.
VIEW_ALIASES = {
    "ozet": "summary",
    "akis": "flow",
    "kapali": "off",
    "katli": "folded",
    "acik": "open",
    "gizli": "hidden",
}
ASCII_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
EFFORT_DEFAULT_ALIASES = ("varsayılan", "yok")


def panel_set(label: str) -> str:
    return f"Panel: **{label}**"


def thinking_set(label: str) -> str:
    return f"Düşünce: **{label}**"


def style_set(label: str) -> str:
    return f"Üslup: **{label}**"


def theme_set(label: str) -> str:
    return f"Tema: **{label}**"


# --- /status ----------------------------------------
STATUS_MODEL = "Model"
STATUS_EFFORT = "Düşünme"
STATUS_PERMISSION = "İzin"
STATUS_FOLDER = "Klasör"
STATUS_LAYERS = "Katmanlar"
STATUS_OPEN_LAYERS = "Açık katmanlar"
STATUS_CONNECTION = "Bağlantı"
STATUS_LOG = "Oturum kaydı"
STATUS_NONE = "yok"


def connection_text(ready: bool, how: str) -> str:
    """Provider state from `readiness` (no network): `bağlı · giriş yapılmış` or what is missing."""
    return f"bağlı · {how}" if ready else f"bağlı değil · {how}"


STATUS_STYLE = "Üslup"
STATUS_ROLES = "Roller"
_ROLE_NAMES = {
    "main": "Lider",
    "compact": "Bağlam özeti",
    "refine": "İstek netleştirme",
    "worker": "İşçi",
    "researcher": "Araştırmacı",
    "designer": "Tasarımcı",
    "reviewer": "Denetçi",
    "claude": "Claude Code",  # another harness: no crew role
}
# Same ids and order as core/roles.py ROLES and CREW_ROLES.
SIDE_ROLES = ("compact", "refine", "worker", "researcher", "designer", "reviewer")
CREW_ROLES = ("worker", "researcher", "designer", "reviewer")
ROLE_LABELS = {role: _ROLE_NAMES[role] for role in SIDE_ROLES}
ROLE_CREW_LABELS = {role: _ROLE_NAMES[role] for role in ("main", *CREW_ROLES)}
PART_STATE_LABELS = {
    "waiting": "Bekliyor",
    "running": "Çalışıyor",
    "done": "Bitti",
    "failed": "Takıldı",
    "stopped": "Durdu",
}
LEADER_STATE_LABELS = {
    "idle": "Bekliyor",
    "working": "Yönetiyor",
    "waiting": "Seni bekliyor",
    "done": "Bitti",
    "failed": "Takıldı",
    "stopped": "Durdu",
}


def crew_headline(state: str, parts: int, running: int, failed: int) -> str:
    """What the leader is doing, above its note."""
    if state == "waiting":
        return "Senden yanıt bekliyor"
    if state == "working":
        return f"İşi {parts} parçaya böldü, sırayı veriyor" if parts else "İşi kendisi yapıyor"
    if running:
        return f"Kendi turunu bitirdi, {running} parça arka planda sürüyor"
    if state == "failed":
        return "Görev takıldı"
    if state == "stopped":
        return "Görev durduruldu"
    if failed:
        return f"{parts} parçadan {failed} tanesi takıldı"
    return f"İş {parts} parçada bitti" if parts else DESKTOP_CREW_NOT_SPLIT


def crew_tally(counts: Mapping[str, int]) -> str:
    """The count of parts per state, as one line."""
    return " · ".join(
        f"{counts[state]} {PART_STATE_LABELS[state].lower()}"
        for state in ("done", "running", "failed", "waiting", "stopped")
        if counts.get(state)
    )


def role_name(role: str) -> str:
    return label_of(_ROLE_NAMES, role)


def crew_looked(steps: int, acted: bool) -> str:
    """The leader's line before a hand-out when it wrote nothing."""
    if not steps:
        return "Parçaları dağıttı"
    return f"{'Kendisi çalıştı' if acted else 'Projeye kendisi baktı'} · {steps} adım"


def part_step(steps: int) -> str:
    return f"{steps}. adım"


def part_note(role: str, action: str, steps: int, cost: float | None) -> str:
    """Note of a running sub-agent's tool row: who, what it does now, how far."""
    parts = [label_of(_ROLE_NAMES, role), action or PART_STATE_LABELS["running"].lower()]
    if steps:
        parts.append(part_step(steps))
    if cost is not None:
        parts.append(f"${cost:.4f}")
    return " · ".join(parts)


def part_activity(role: str, action: str) -> str:
    who = label_of(_ROLE_NAMES, role)
    return f"{who}: {action}" if action else f"{who} {PART_STATE_LABELS['running'].lower()}"


def part_line(role: str, title: str, phase: str, result: str, denials: Sequence[str]) -> str:
    """Flow/plain line of a part that started or ended."""
    state = PART_STATE_LABELS.get(phase, PART_STATE_LABELS["running"]).lower()
    parts = [f"{label_of(_ROLE_NAMES, role)} {state}", title]
    if denials:
        parts.append(f"izin verilmedi: {', '.join(dict.fromkeys(denials))}")
    if result:
        parts.append(result)
    return " · ".join(parts)


def role_note(code: str, label: str) -> str:
    """Why a role did not take its tier model."""
    notes = {
        "reviewer_differs": "denetçi işçiden farklı bir model olsun",
        "needs_image": f"{label} görsel girdi almıyor",
        "outside_harness": f"{label} kendi modeliyle çalışır, ekip için seçilen model uygulanmadı",
        "model_pinned": "`subagent_args` ayarındaki model kullanıldı, rolün modeli uygulanmadı",
        "no_provider": "lider modeli alt ajana verilemiyor, kayıtlı ana model kullanıldı",
        "quota_fallback": f"{label} kotası doldu, bu parça yedek modelle çalışıyor",
    }
    return notes.get(code, code)


CREW_LAYER_OFF = "model rolleri katmanı kapalı, parça kayıtlı ana modelle çalışır"

# Desktop crew screens (docs/tasarim/roller).
DESKTOP_CREW_DUTIES = {
    "main": "işi böler, sırayı verir",
    "worker": "kodu yazar",
    "researcher": "dış kaynakları araştırır",
    "designer": "arayüze bakar",
    "reviewer": "sonucu denetler",
}
DESKTOP_CREW_ANIMALS = {
    "main": "karga",
    "worker": "karınca",
    "researcher": "rakun",
    "designer": "bukalemun",
    "reviewer": "baykuş",
}
DESKTOP_CREW_EFFORTS = {
    "": "varsayılan",
    "none": "kapalı",
    "minimal": "en az",
    "low": "düşük",
    "medium": "orta",
    "high": "yüksek",
    "xhigh": "çok yüksek",
    "max": "en yüksek",
}
DESKTOP_CREW_THINKING = "düşünme"
DESKTOP_CREW_THINKING_LABEL = "Düşünme"
DESKTOP_CREW_PER_MONTH = "ayda ~{n} iş"
DESKTOP_CREW_UNLIMITED = "sınırsız"
DESKTOP_CREW_NO_QUOTA = "kota okunamıyor"
DESKTOP_CREW_TRAINING_TAG = "yazdıkların eğitimde kullanılır"
DESKTOP_CREW_PROPOSE = "Kadro öner"
DESKTOP_CREW_COMPARING = "Modeller karşılaştırılıyor"
DESKTOP_CREW_PROPOSAL = (
    "Bu bir öneri. Kabul edersen lider büyük işleri bu modellere dağıtır, yoksa her işi tek model "
    "yapar."
)
DESKTOP_CREW_PROPOSED_BY = "Bu kadroyu {model} önerdi"
DESKTOP_CREW_FALLBACK = "Kota biterse: {model}"
DESKTOP_CREW_PLAN_QUESTION = "{provider} planın hangisi?"
DESKTOP_CREW_PLAN_UNKNOWN = "Bilmiyorum"
DESKTOP_CREW_ACCEPT = "Kadroyu kabul et"
DESKTOP_CREW_AGAIN = "Yeniden öner"
DESKTOP_CREW_ON = "Kadro açık, sonraki görevden itibaren geçerli"
DESKTOP_CREW_TURN_OFF = "Kadroyu kapat"
DESKTOP_CREW_CHANGE = "Değiştir"
DESKTOP_CREW_CHANGE_ROLE = "modelini değiştir"
DESKTOP_CREW_LOADING = "Kadro okunuyor…"
DESKTOP_CREW_FAILED = "Kadro okunamadı."
DESKTOP_CREW_RETRY = "Yeniden oku"

DESKTOP_CREW_DRAWER_TITLES = {
    "main": "Lider için model",
    "worker": "İşçi için model",
    "researcher": "Araştırmacı için model",
    "designer": "Tasarımcı için model",
    "reviewer": "Denetçi için model",
}
DESKTOP_CREW_NOW = "Şu an"
DESKTOP_CREW_CURRENT = "şu anki"
DESKTOP_CREW_COL_MODEL = "Model"
DESKTOP_CREW_COL_INPUTS = "Ne alır"
DESKTOP_CREW_COL_QUOTA = "Kota"
DESKTOP_CREW_INPUT_KINDS = {"image": "görsel", "video": "video", "audio": "ses"}
DESKTOP_CREW_INPUT_YES = "alıyor"
DESKTOP_CREW_INPUT_NO = "almıyor"
DESKTOP_CREW_INPUT_UNKNOWN = "bilinmiyor"
DESKTOP_CREW_FITS = "Uygun"
DESKTOP_CREW_UNFIT = "Uygun değil"
DESKTOP_CREW_CONTRIBUTORS = "Katkı modelleri"
DESKTOP_CREW_NONE = "Bağlı bir sağlayıcıda model yok."
DESKTOP_CREW_CANCEL = "Vazgeç"
DESKTOP_CREW_PICK = "Bu modeli seç"
DESKTOP_CREW_UNCHANGED = "Değişiklik yok"
DESKTOP_CREW_CLOSE = "Kapat"

DESKTOP_CREW_PARTS = "Parçalar"
DESKTOP_CREW_NOT_SPLIT = "Bu görev bölünmedi"
DESKTOP_CREW_NOT_SPLIT_TEXT = "Lider işi parçalara ayırmadan kendisi yaptı."
DESKTOP_CREW_EMPTY_TITLE = "Henüz iş başında kimse yok."
DESKTOP_CREW_EMPTY_TEXT = "Bir görev yazınca lider ve parçalar burada görünür."
DESKTOP_CREW_SESSION_OFF = "Kadro kapalı, bu yüzden görev parçalara bölünmüyor."
DESKTOP_CREW_TURN_ON = "Kadroyu aç"
DESKTOP_CREW_UNCALLED = "Çağrılmadı"
DESKTOP_CREW_SO_FAR = "Şu ana kadar"
DESKTOP_CREW_TOTAL = "Toplam"
DESKTOP_CREW_MINUTES = "dk"
DESKTOP_CREW_BACKGROUND = "arka planda"
DESKTOP_CREW_DENIED = "İzin verilmedi"
DESKTOP_CREW_ANSWER = "Yanıtla"
DESKTOP_CREW_PICK_TASK = "Görev seç"
DESKTOP_CREW_FLOW = "İşin akışı"
DESKTOP_CREW_ASKED = "İstenen"
DESKTOP_CREW_REPLY = "Cevap"
DESKTOP_CREW_STEPS = "Yaptıkları"
DESKTOP_CREW_STEPS_PARTIAL = "Canlı bilgiden derlendi, bazı adımlar eksik olabilir."


def crew_steps_cut(count: int) -> str:
    return f"Daha önceki {count} adım burada yok."


def crew_files_read(count: int) -> str:
    return f"{count} dosya okudu"


DESKTOP_CREW_NO_REPLY = "Henüz cevap yok."
DESKTOP_CREW_CONCLUSION = "Sonuç"
DESKTOP_CREW_MORE = "Tamamını göster"
DESKTOP_CREW_LESS = "Kısalt"
DESKTOP_CREW_LEADER_BUSY = "Lider çalışıyor"
CREW_MAIN_REASON = "ana modeli sen seçtin"
CREW_NEEDS_IMAGE = "Görsel girdi almıyor."
CREW_IMAGE_UNKNOWN = "Görsel girdi alıp almadığı bilinmiyor."
CREW_NO_WEB = "Web arama/çekme araçları yapılandırılmamış."
CREW_SAME_AS_WORKER = "İşçiyle aynı model ailesinden, denetçi farklı olmalı."
CREW_SAME_AS_LEADER = "Liderle aynı model ailesinden, denetçi farklı olmalı."
CREW_SAME_AS_BOTH = "Liderle ve işçiyle aynı model ailesinden, denetçi farklı olmalı."
CREW_TRAINING = "Yazdıkların model eğitiminde kullanılır."
CREW_NOT_IN_PLAN = "Plan kademene dahil değil."
CREW_EXHAUSTED = "Kotası yenilenmeden 5 görevlik hakkı kalmadı."
CREW_UNKNOWN_ROLE = "Böyle bir rol yok."
CREW_BUSY = "Bu oturumda görev sürüyor. Bitince ya da durdurunca değiştirebilirsin."
CREW_PARTS_RUNNING = (
    "Arka planda ekip parçası çalışıyor. Bitince ya da durdurunca değiştirebilirsin."
)
CREW_CHANGING = "Ekip ayarı yazılıyor, görev hemen ardından başlayacak"
CREW_PINNED = "`subagent_args` ayarındaki model kullanılıyor"
CREW_PARTS_STOPPED = "Ekip parçaları durduruldu"
CREW_NO_DESIGNER = "Görsel girdi alan uygun model yok."
CREW_PICKED = "sen seçtin"
CREW_THINKING = "Model kadroyu seçiyor"
CREW_STARTED = "Kadro önerisi hazırlanıyor."
CREW_ALREADY_THINKING = "Kadro önerisi zaten hazırlanıyor."
CREW_NO_PROPOSAL = "Bekleyen bir kadro önerisi yok. Önce `/model advise` ile öneri iste."
CREW_DISMISSED = "Kadro önerisi bırakıldı, hiçbir ayar değişmedi."
CREW_OFF_DONE = "Kadro kapatıldı: model rolleri ve alt ajan katmanları artık kapalı."
CREW_NO_ELIGIBLE = "Bağlı modellerin hiçbiri lider olamıyor, bu yüzden öneri istenmedi."
CREW_PROPOSAL_TITLE = "Kadro önerisi"
CREW_PROPOSAL_HOW = (
    "Kabul et: `/model advise apply` · Kurala göre hesaplanan panel: `/model advise --rules`."
)


def crew_proposal_failed(code: str, detail: str = "") -> str:
    head = "Kadro önerisi alınamadı"
    if code == "timeout":
        return f"{head}: model süresi içinde cevap vermedi."
    if code == "invalid":
        return f"{head}: model iki denemede de kurallara uyan bir kadro vermedi."
    return f"{head}: model çağrısı başarısız ({detail})."


def crew_proposal_edited(role: str, model: str) -> str:
    return (
        f"Öneride {ROLE_CREW_LABELS[role]} {g.CURRENT} `{model}` oldu. "
        "Kabul edene kadar hiçbir ayar yazılmaz."
    )


def crew_quota(provider: str, month_pct: float | None, unlimited: bool, allowances: bool) -> str:
    if unlimited:
        return ADVISE_UNLIMITED
    if month_pct:
        return f"ayda ~{int(100 / month_pct)} görev"
    if provider == "chatgpt":
        return "kota okunamıyor"
    return "kota payı bilinmiyor" if allowances else "kullandıkça ödenir"


def crew_proposal_cost(proposal: "Proposal") -> str:
    cost = pricing.format_cost(proposal.cost_usd)
    provider = proposal.by.provider
    if proposal.cost_usd is None and plan_table.active().table.kind_of(provider) == "subscription":
        cost = SUBSCRIPTION_NOTE
    return f"Maliyet: {cost} ({proposal.input_tokens} girdi, {proposal.output_tokens} çıktı token)"


def crew_plan_unknown(providers: Sequence[str]) -> str:
    names = ", ".join(providers)
    return f"{names} plan kademen bilinmiyor; settings.json'daki `plan` ayarıyla belirtebilirsin."


def crew_plan_set(provider: str, plan: str | None) -> str:
    if plan is None:
        return f"{provider} plan bilgisi silindi."
    return f"{provider} planın `{plan}` olarak kaydedildi."


def crew_bad_plan(provider: str, plan: str) -> str:
    return f"Böyle bir plan yok: {provider} {plan}"


def crew_proposal_panel(
    proposal: "Proposal", quotas: Mapping[str, str], unknown: Sequence[str] = ()
) -> str:
    lines = [f"Öneren: `{proposal.by.label}`", ""]
    for role, label in ROLE_CREW_LABELS.items():
        pick = proposal.picks.get(role)
        if pick is None:
            lines.append(f"- {label}: {CREW_NO_DESIGNER}")
            continue
        effort = f" ({pick.target.effort})" if pick.target.effort else ""
        lines.append(f"- {label} {g.CURRENT} `{pick.target.label}`{effort} · {quotas[role]}")
        lines.append(f"  {pick.reason or CREW_PICKED}")
        if pick.fallback is not None:
            why = f" · {pick.fallback_reason}" if pick.fallback_reason else ""
            lines.append(f"  Yedek {g.CURRENT} `{pick.fallback.label}`{why}")
    lines.append("")
    if unknown:
        lines.append(crew_plan_unknown(unknown))
    lines += [crew_proposal_cost(proposal), CREW_PROPOSAL_HOW]
    return "\n".join(lines)


def crew_proposal_summary(by: str, roles: Mapping[str, str]) -> str:
    picked = ", ".join(f"{r} {m}" for r, m in roles.items())
    return f"kadro önerisi · {by} · " + (picked or "sonuç yok")


CREW_FLAGS_BROKEN = (
    "Ekip parçasının rolü eksik ya da tutarsız, parça başlatılmadı. "
    "Ayarlardaki `subagent_args` değerini denetle."
)


def crew_not_a_part(session_id: str) -> str:
    return f"{session_id} bu rolde çalışmış bir ekip parçası değil, devam ettirilmedi"


def crew_over_plan(tasks: int | None) -> str:
    return f"Plan kaldırmaz: ayda ~{tasks} iş." if tasks is not None else "Plan kaldırmaz."


def crew_bad_model(value: str) -> str:
    return f"Model tanınmadı: {value}. `sağlayıcı/model` biçiminde yaz."


def crew_not_ready(provider: str, how: str) -> str:
    return f"{provider} hazır değil: {how}"


def crew_assigned(role: str, model: str) -> str:
    return f"{label_of(_ROLE_NAMES, role)} {g.CURRENT} `{model}` olarak yazıldı"


TIER_LABELS = {"strong": "güçlü", "balanced": "dengeli", "cheap": "ucuz"}
QUOTA_SOURCES = {"provider": "sağlayıcı bildirdi", "ledger": "yerel defter, oturum içi"}
PRICE_UNKNOWN = "fiyat bilinmiyor"
QUOTA_UNKNOWN = "kota bilinmiyor (plan bildirilmedi), yalnız oturum harcaması"
ROLE_MAIN = "ana model"


def status_quota(used: float | None, source: str, window: str, session_cost: float) -> str:
    """Quota line of the Roles group: share used and where it was read from."""
    if used is None:
        return f"{QUOTA_UNKNOWN}: ${session_cost:.4f}"
    where = QUOTA_SOURCES.get(source, source)
    return f"Kota: %{used:.0f} ({where}{', ' + window if window else ''})"


def status_role(
    label: str,
    model: str | None,
    tier: str | None,
    upgrade: bool,
    why: str,
    price_known: bool,
    spent: float,
    cap: float | None,
    numbers: str = "",
) -> str:
    """One role of the Roles group: role, tier, model (↑ when above the main model), why."""
    parts = [f"{label} {g.CURRENT} `{model}`" if model else f"{label} {g.CURRENT} {ROLE_MAIN}"]
    if tier and model:
        parts.append(TIER_LABELS.get(tier, tier))
    if upgrade:
        parts.append(f"{g.UPGRADE} ana modelden pahalı")
    if not price_known:
        parts.append(PRICE_UNKNOWN)
    if cap is not None:
        parts.append(f"harcama ${spent:.4f} / ${cap:g}")
    elif spent:
        parts.append(f"harcama ${spent:.4f}")
    if numbers:
        parts.append(numbers)
    parts.append(why)
    return " · ".join(parts)


SOURCE_TAGS = {
    "measured": "ölçüm",
    "provider": "sağlayıcı",
    "docs": "belge",
    "estimate": "tahmin",
    "unknown": "bilinmiyor",
}


def tag(kind: str) -> str:
    """Where a number comes from, as a bracket: ölçüm (this session's tasks), sağlayıcı (live
    reply), belge (dated docs table), tahmin (reference task or estimate), bilinmiyor."""
    return f"[{SOURCE_TAGS[kind]}]"


def capacity_numbers(cap: gate.Capacity) -> str:
    """One task's share of the plan and how many tasks the plan holds, each with its source."""
    # A learned budget was measured in this session: say so, whatever the task cost is.
    mark = tag("measured" if cap.learned else cap.source)
    share = percent(cap.window_pct[cap.base])
    if cap.base == "ay":
        text = f"görev başı ~{share} aylık {mark}, ayda ~{cap.tasks_full:.0f} görev {mark}"
    else:
        window = WINDOW_NAMES.get(cap.base, f"{cap.base} penceresi")
        text = f"görev başı ~{share} {window} {mark}, pencerede ~{cap.tasks_full:.0f} görev {mark}"
    return f"{text} ({LEARNED_BUDGET})" if cap.learned else text


LEARNED_BUDGET = "pencere bütçesi bu oturumda öğrenildi"


GATE_PASSED = "kapıdan geçti"


def status_role_problem(text: str) -> str:
    return f"{g.WARN} ayar yok sayıldı: {text}"


# --- /tools ----------------------------------------
TOOLS_ALLOWED = "sormaz"
TOOLS_ASKS = "sorar"
TOOLS_DENIED = "kapalı"
TOOLS_NONE = "Açık araç yok"
TOOLS_NONE_SAVES_CODE = "Açık araç yok · adlı kod blokları dosyaya kaydedilir"
TOOL_DESCRIPTIONS = {
    "read_file": "Dosya okur",
    "list_dir": "Klasör listeler",
    "search": "Dosyalarda arar",
    "glob": "Dosya adı arar",
    "edit_file": "Dosya düzenler",
    "write_file": "Dosya yazar",
    "delete_file": "Dosya siler",
    "bash": "Komut çalıştırır",
    "fetch_url": "Web sayfası getirir",
    "update_plan": "Planı günceller",
    "ask_user": "Sana soru sorar",
    "skill": "Skill yükler",
    "agent": "Alt ajan çalıştırır",
    "agent_output": "Alt ajan çıktısını alır",
    "agent_stop": "Alt ajanı durdurur",
    "job_output": "Arka plan işinin çıktısını alır",
    "job_stop": "Arka plan işini durdurur",
}
TOOL_DESCRIPTION_FALLBACK = "—"

# --- /context ----------------------------------------
CONTEXT_TOTAL = "Sonraki çağrıda modele giden bağlam"
CONTEXT_COUNTED = "sağlayıcı sayımı"
CONTEXT_ESTIMATED = "tahmini"
CONTEXT_WINDOW = "pencere"
CONTEXT_FULL = "dolu"
CONTEXT_ITEM = "Kalem"
CONTEXT_TOKENS = "Tahmini token"
CONTEXT_SHARE = "Pay"
CONTEXT_INSTRUCTIONS = "Talimat"
CONTEXT_MESSAGES = "Mesajlar"
CONTEXT_NOTE = (
    "Kalemler karakter sayısından tahmin edilir. Katman ekleri talimatta `katman` satırları, "
    "araç sonuçlarına eklenen notlar mesajlardadır."
)


def context_tools(count: int) -> str:
    return f"Araç şemaları · {count} araç"


def context_users(count: int) -> str:
    return f"Senin mesajların · {count}"


def context_replies(count: int) -> str:
    return f"Modelin cevapları ve çağrıları · {count}"


def context_results(count: int) -> str:
    return f"Araç sonuçları · {count}"


# --- /design ----------------------------------------
DESIGN_OFF = "Mimari rehber katmanı kapalı · aç: `/anatomy +design_guide`"
DESIGN_TASK = "Bu projenin mimari dokümanını hazırla."
DESIGN_OFFER = (
    "Mimari doküman rehberini başlatayım mı? Projeyi paket paket okur, sana soru sormadan "
    "`docs/architecture/README.md` yazar. Kodun cevaplayamadığı konular sonda tek listede çıkar."
)
DESIGN_OFFER_OPTIONS = ("Evet", "Hayır, normal devam")
DESIGN_STORY_OPTIONS = ("Doğru", "Düzelt", "Geç")
DESIGN_STORY_FIX = "Neyin düzelmesi gerekiyor? Kısaca yaz."
DESIGN_STORY_ROW = "Hikâye kartı doğru mu?"
DESIGN_SKIP_OPTION = "Bilmiyorum / atla"
DESIGN_BLOCKED = "rehber engelledi"
# Where the meaning of an action differs from the general list (see ACTIONS).
GUIDE_ACTIONS = {
    "skip": "rehber devreden çıktı",
    "done": "rehber bitti",
    "read": "paket özeti çıkarıldı",
}


CREW_ACTIONS = {"warn": "modele hatırlatıldı", "inject": "modele iletildi"}


def action_label(layer: str, action: str) -> str:
    if layer == "subagents":
        return CREW_ACTIONS.get(action, "")
    if layer == "design_guide" and action in GUIDE_ACTIONS:
        return GUIDE_ACTIONS[action]
    return ACTIONS.get(action, action)


DESIGN_TYPES = {
    "web-service": "web servisi",
    "web-frontend": "web arayüzü",
    "full-stack": "sunucu ve arayüz birlikte",
    "cli-tool": "komut satırı aracı",
    "library": "kütüphane",
    "data-ml": "veri ve makine öğrenmesi",
    "device-agent": "cihaz ajanı",
    "game-tooling": "oyun araçları",
    "unknown": "bilinmiyor",
}


def design_type(name: str) -> str:
    return DESIGN_TYPES.get(name, name)


def design_story(view: StoryView) -> str:
    """Markdown: paragraphs apart, the card as a list (a single newline would run together)."""
    names = ", ".join(view.packages[:5]) + (" ..." if len(view.packages) > 5 else "")
    basis = (
        f"Dayanak: {len(view.packages)} paket özeti ({names}), {view.files_read} dosya okundu, "
        f"{view.modules} modül analiz edildi."
    )
    if view.unreadable:
        basis += f" Özetlenemeyen: {', '.join(view.unreadable)}."
    if view.skipped_packages:
        basis += f" Okunmayan küçük paket: {view.skipped_packages}."
    notes = [
        *(
            [
                f"Not: README koddan {view.readme_days} gün eski; yalnız ipucu olarak "
                "kullandım, koda göre yazdım."
            ]
            if view.readme_days is not None
            else []
        ),
        *([f"Çelişki: {view.conflict}"] if view.conflict else []),
    ]
    card = [
        f"- Amaç: {view.purpose}",
        f"- Kullanıcı: {view.user}",
        f"- Ana akış: {view.flow}",
        f"- En önemli kısıt: {view.constraint}",
        f"- Tür: {design_type(view.type_name)}",
    ]
    if view.proposed_type:
        card.append(
            f'- Betik "{design_type(view.type_name)}" dedi, model '
            f'"{design_type(view.proposed_type)}" önerdi.'
        )
    parts = ["Projeyi şöyle anladım:", basis, *notes, "\n".join(card)]
    return "\n\n".join([*parts, "Doğru mu? Doğruysa devam ederim, değilse düzeltebilirsin."])


DESIGN_WHY = {
    "amaç": "Neden soruluyor: kod ne yaptığını gösterir, ne için yapıldığını göstermez.",
    "paydaş": "Neden soruluyor: kimin neyi beklediği kodda yazmaz.",
    "kalite": "Neden soruluyor: hedef değer bir iş kararıdır, koddan çıkarılamaz.",
    "kısıt": "Neden soruluyor: süre, ekip ve lisans sınırları kodda görünmez.",
    "karar": "Neden soruluyor: bir kararın gerekçesi yalnız onu verenler tarafından bilinir.",
    "terim": "Neden soruluyor: terimin iş anlamı kodda yazmaz.",
}


def design_why(slot: str) -> str:
    return DESIGN_WHY.get(slot, "")


def design_report(data: ReportData) -> str:
    scope = "denetlenemedi (git yok)" if data.scope is None else ", ".join(data.scope[:5]) or "yok"
    rendered = data.render_path or f"üretilemedi ({data.render_error})"
    lines = [
        f"- Mimari doküman: {data.doc}",
        f"- Doğrulama (archdoc check): {'GEÇTİ' if data.passed else 'KALDI'}"
        + (f" · {data.check_errors} hata" if data.check_errors else ""),
        f"- Kaynak etiketi oranı: %{data.tag_percent} · Açık soru: {data.open_count} · "
        f"(kullanıcı) etiketi: {data.user_tags}",
        f"- Okuma: {data.packages} paket, {data.files_read} dosya · "
        f"{minutes(data.seconds)} · {data.model_calls} model çağrısı"
        + (f" · ~{data.tokens // 1000}k token" if data.tokens else ""),
        *(
            [f"- Yarım kaldı: {data.stop_reason}. `/design` ile kaldığı yerden devam edebilirsin."]
            if data.stop_reason
            else []
        ),
        f"- Görüşme: {data.asked} soru soruldu, {data.answered} cevaplandı.",
    ]
    if data.open_questions:
        lines.append(
            "- Açık sorular: "
            + " · ".join(f"{i}. {q}" for i, q in enumerate(data.open_questions, 1))
        )
    lines += [
        f"- Rapor: {rendered}",
        "- Dürüstlük uyarıları: " + (" | ".join(data.warnings[:5]) or "yok"),
        f"- Kapsam ihlali: {scope}",
    ]
    return "\n".join(lines)


def minutes(value: float) -> str:
    """2 dk 05 sn / 37 sn."""
    if value < 60:
        return f"{value:.0f} {UNIT_SECONDS}"
    whole, rest = divmod(int(value), 60)
    return f"{whole} {UNIT_MINUTES} {rest:02d} {UNIT_SECONDS}"


def design_open_offer(count: int, total: int) -> str:
    return (
        f"Raporda {total} açık soru var, bunlardan {count} tanesini sade dille sorabilirim. "
        "Şimdi cevaplamak ister misin?"
    )


def design_progress(index: int, total: int, name: str) -> str:
    return f"Paketler okunuyor {index}/{total}: {name} …"


DESIGN_OPEN_OPTIONS = ("Cevaplayayım", "Geç")
DESIGN_BUDGET_OPTIONS = ("Devam", "Vazgeç")
DESIGN_OVERRUN_OPTIONS = ("Devam", "Burada bitir")


def design_overrun(used: int, estimate: int, more: int) -> str:
    return (
        f"Tahmin aşıldı ({used // 1000} bin / {estimate // 1000} bin token). Devam edersem "
        f"kalan işler için yaklaşık {more // 1000} bin token daha harcanır; tahminin iki "
        f"katında ({2 * estimate // 1000} bin) yine de dururum. Burada bitirirsem yazılan kısım "
        "tutarlı kalır, kalanı açık soru olur ve `/design` ile sonra tamamlanır. "
        "Devam edeyim mi?"
    )


def design_budget(tokens: int, calls: int, sections: int) -> str:
    return (
        f"Tahmini maliyet: yaklaşık {tokens // 1000} bin token, {calls} model çağrısı "
        f"(paket okuma, kart ve {sections} bölüm). Bağlı planın kotasını bilmiyorum, bu yüzden "
        "yalnız token yazdım. Tahminin 1,3 katını aşarsam sana sorarım, iki katında ise sorusuz "
        "dururum: o ana kadar yazılan tutarlı kalır ve `/design` ile kaldığı yerden devam "
        "edersin. Başlayayım mı?"
    )


DESIGN_OPEN_WHY = "Neden soruluyor: bunu kod söylemiyor, cevabı yalnız sen biliyorsun."


DESIGN_TEXTS = GuideTexts(
    offer=DESIGN_OFFER,
    offer_options=DESIGN_OFFER_OPTIONS,
    story=design_story,
    story_options=DESIGN_STORY_OPTIONS,
    story_fix=DESIGN_STORY_FIX,
    story_row=DESIGN_STORY_ROW,
    skip_option=DESIGN_SKIP_OPTION,
    blocked_label=DESIGN_BLOCKED,
    report=design_report,
    why=design_why,
    open_offer=design_open_offer,
    open_options=DESIGN_OPEN_OPTIONS,
    open_why=DESIGN_OPEN_WHY,
    budget=design_budget,
    budget_options=DESIGN_BUDGET_OPTIONS,
    overrun=design_overrun,
    overrun_options=DESIGN_OVERRUN_OPTIONS,
    progress=design_progress,
)

# --- /skills ----------------------------------------
SKILLS_OFF = "Skill katmanı kapalı · aç: `/anatomy +skills`"
SKILLS_OFF_HINT = " Skill katmanı kapalı: `/anatomy +skills`."
SKILLS_NONE = (
    "Skill bulunamadı. Her skill, şu klasörlerden birinde `SKILL.md` içerir: "
    "`.agents/skills`, `.claude/skills`, `~/.agents/skills`, `~/.openhood/skills`."
)
SKILLS_HEADER = "| Skill | Kaynak | Açıklama |\n|---|---|---|\n"
SKILLS_PROBLEMS = "**Yüklenemedi:**"
SOURCE_LABELS = {"project": "proje", "user": "kullanıcı", "builtin": "yerleşik"}

# --- /usage ----------------------------------------
USAGE_NO_TASKS = "Henüz görev yok"
USAGE_UNREADABLE = "Kayıt okunamadı"
USAGE_TASKS = "Görev"
USAGE_MODEL_CALLS = "Model çağrısı"
USAGE_INPUT = "Girdi (token)"
USAGE_CACHED = "önbellekten"
USAGE_OUTPUT = "Çıktı (token)"
USAGE_REASONING = "düşünme"
USAGE_MODEL_TIME = "Model süresi"
USAGE_TOOL_CALLS = "Araç çağrısı"
USAGE_MEASURES = "Ölçümler"
USAGE_MEASURES_NOTE = (
    "Ajanın çabasını nereye harcadığını gösterir: aynı satırları yeniden okumak, düzenlemeye geç "
    "başlamak ve son düzenlemeden sonra çok çağrı yapmak maliyeti artırır."
)
USAGE_INTERVENTIONS = "Katman müdahalesi"
USAGE_AT_LEAST = "en az"
USAGE_UNKNOWN = "—"


def usage_errors(count: int) -> str:
    return f"{count} {FAILED.lower()}"


# --- Sessions ----------------------------------------
SESSION_NONE = "Kayıtlı oturum yok"
SESSION_GROUPS = {"today": "Bugün", "yesterday": "Dün", "week": "Bu hafta", "older": "Daha eski"}
SESSION_ACTION_RESUME = "Devam et"
SESSION_ACTION_WATCH = "Panelde aç"
SESSION_ACTION_EXPORT = "Dışa aktar"
SESSION_LAST = "son"
RESUME_NONE = "Devam edilecek oturum yok · yenisi açıldı"


SESSION_FAILED = "başarısız"


def session_detail(
    when: str, tasks: int, model: str | None, last: str | None, failed: bool = False
) -> str:
    parts = [when, f"{tasks} görev"]
    if failed:
        parts.append(SESSION_FAILED)
    if model:
        parts.append(model)
    if last:
        parts.append(f"{SESSION_LAST}: {last}")
    return " · ".join(parts)


def new_session(label: str) -> str:
    return f"Yeni oturum · {label}"


def parts_left(count: int) -> str:
    """The conversation was left while its sub-agents still ran."""
    return (
        f"Çalışan {count} ekip parçası durduruldu. Yarım kalan dosya değişikliklerini `/undo` "
        "geri almaz, dosyalara kendin bak."
    )


def resumed(first_task: str, label: str) -> str:
    return f"Devam: {first_task} · {label}" if first_task else f"Devam · {label}"


RESUME_FORKED = "\n\nOturum başka pencerede açık: kopyasından devam ediliyor."


def resume_unreadable(detail: str) -> str:
    return f"Oturum okunamadı · {detail}"


def anatomy_mismatch(was: Sequence[str], now: str) -> str:
    return f"\n\nKatmanlar farklı: oturum `{', '.join(was)}`, şimdi `{now}`."


# --- Copy, export, memory, undo, diff, watch, deps ----------------------------------------
COPY_NONE = "Kopyalanacak cevap yok"
EXPORT_NONE = "Dışa aktarılacak görev yok"
MEMORY_OFF = "Hafıza kapalı"
MEMORY_ON = "Hafıza açık"
MEMORY_NO_CTX = "`ctx` yok"
MEMORY_NO_CONFIG = "`context.yaml` yok · `ctx bootstrap --project <ad>`"
UNDO_CHAT_ONLY = "Geri alma yalnız oturumda var"
UNDO_NONE = "Geri alınacak değişiklik yok"
UNDO_PARTS_RUNNING = (
    "Ekip parçası hâlâ dosyalara yazıyor olabilir. Bitince ya da durdurunca geri alabilirsin."
)
UNDO_SKIP_REASONS = {
    "occupied": "yerinde başka içerik var, silinmedi",
    "target_missing": "bağlantının hedefi artık yok",
    "blocked": "okunamıyor ya da bağlantının arkasında",
    "in_use": "başka bir programda açık olabilir, kapatınca yeniden denenebilir",
    "link_lost": "bağlı bir klasör kayıp, tek kopya olabilir, silinmedi",
    "rules_lost": "yok sayma dosyası geri gelmedi, silinmedi",
}
DIFF_NO_REPO = "Git deposu değil ya da commit yok"
DIFF_CLEAN = "Değişiklik yok"
DIFF_NEW_FILES = "Yeni dosyalar: "
DIFF_CUT = "\n… (kesildi)"
DEPS_SCANNING = "Bağımlılıklar taranıyor"
DEPS_NONE = "Bağımlılık dosyası yok"


def copy_done(chars: int) -> str:
    return f"Panoya kopyalandı · {chars} karakter"


def export_done(target: object) -> str:
    return f"Dışa aktarıldı: `{target}`"


def export_target_exists(target: object) -> str:
    return f"Hedef zaten var: `{target}`"


def export_same_as_log() -> str:
    return "Hedef oturum kaydı olamaz"


def write_failed(detail: str) -> str:
    return f"Yazılamadı · {detail}"


def memory_on(problems: Sequence[str]) -> str:
    return MEMORY_ON + (f", ama çalışmaz: {', '.join(problems)}" if problems else "")


def undo_disabled(reason: str) -> str:
    return f"Geri alma kapalı · {reason}"


def undo_failed(detail: str) -> str:
    return f"Geri alınamadı · {detail}"


def undo_done(files: Sequence[str], remaining: int) -> str:
    shown = ", ".join(f"`{p}`" for p in files[:20])
    if len(files) > 20:
        shown += f" … +{len(files) - 20}"
    more = f"\n\nDaha geri: `/undo` ({remaining} görev)" if remaining else ""
    return f"Geri alındı: {shown}{more}"


def undo_skipped(paths: Sequence[tuple[str, str]]) -> str:
    """The (path, reason) pairs an undo or restore left as they are, and what to do next."""
    return (
        f"Geri alınamayanlar: {_skipped_paths(paths)}. "
        "Engeli kaldırıp yeniden dene, yalnız bunlar denenir."
    )


def undo_dropped(paths: Sequence[tuple[str, str]]) -> str:
    """The second try of a partial undo changed nothing: its task is given up."""
    what = (
        f"Yeniden denendi, yine geri alınamadı: {_skipped_paths(paths)}."
        if paths
        else "Önceki geri almadan kalan bir şey yok."
    )
    return f"{what} Görev listeden çıktı, sonraki geri alma bir önceki göreve geçer."


def _skipped_paths(paths: Sequence[tuple[str, str]]) -> str:
    shown = ", ".join(f"`{p}` ({label_of(UNDO_SKIP_REASONS, why)})" for p, why in paths[:20])
    return shown + (f" … +{len(paths) - 20}" if len(paths) > 20 else "")


def undo_uncovered(folders: Sequence[str]) -> str:
    """Folders whose files undo cannot see: links that lead out of the project, unreadable ones."""
    shown = ", ".join(f"`{p}`" for p in folders[:5])
    if len(folders) > 5:
        shown += f" … +{len(folders) - 5}"
    return f"Geri alma bağlı ya da okunamayan klasörlerin içini kapsamaz: {shown}"


def undo_note(label: str, shown: str) -> str:
    """Note for the model on its next turn (appended to the next task); English, keep stable."""
    return (
        f'[harness] The user undid the file changes made after the request "{label}" '
        f"with /undo. These files are back to their state before that request: {shown}. "
        "Do not assume you remember their contents; read them again if needed."
    )


def diff_failed(detail: str) -> str:
    return f"git çalışmadı · {detail}"


def deps_linked(folders: Sequence[str]) -> str:
    shown = ", ".join(f"`{f}`" for f in folders[:5])
    more = f" … +{len(folders) - 5}" if len(folders) > 5 else ""
    return f"Bağlı klasörler taranmadı: {shown}{more}"


def deps_none(unparsed: Sequence[str]) -> str:
    return DEPS_NONE + (f" · okunamayan: {', '.join(unparsed)}" if unparsed else "")


def watch_open(url: str) -> str:
    return f"Panel açık: {url}"


def watch_failed(detail: str) -> str:
    return f"Panel açılamadı · {detail}"


# --- /compact (counts are formatted here) ----------------------------------------
COMPACT_NONE = "Toplanacak eski araç sonucu yok"
COMPACT_BUSY = "Görev sürüyor · bitmesini bekle"
COMPACT_NO_CHAT = "Özetlenecek bir şey yok"
COMPACT_PROGRESS = "Bağlam özetleniyor"
COMPACT_CACHE_NOTE = "Önbellek bir sonraki çağrıda yenilenir."
COMPACT_TRIGGERS = {"auto": "otomatik", "manual": "elle", "overflow": "pencere dolunca"}
COMPACT_FOCUS = "Odak"
COMPACT_CALL = "Özet çağrısı"


def compaction_text(before: int, after: int, trigger: str) -> str:
    """The "context summarized" line every front end prints (token counts in thousands)."""
    return (
        f"Bağlam özetlendi · {approx_tokens(before)} → {approx_tokens(after)} token"
        f" · {label_of(COMPACT_TRIGGERS, trigger)}"
    )


def compaction_title(summary: str, step: int) -> str:
    return f"{summary} · adım {step}"


def compaction_history(kept_user_messages: int) -> str:
    return f"Yeni geçmiş: özet + {kept_user_messages} kullanıcı mesajı"


def compaction_call(input_tokens: int, output_tokens: int, duration: str) -> str:
    return f"{COMPACT_CALL}: {input_tokens} girdi / {output_tokens} çıktı token · {duration}"


def approx_tokens(count: int) -> str:
    return f"~{count // 1000}k" if count >= 1000 else f"~{count}"


def compact_done(results: int, before: int, after: int) -> str:
    return (
        f"{results} eski araç sonucu bağlamdan çıkarıldı "
        f"· ~{thousands(before)} → ~{thousands(after)} token"
    )


def compact_log(results: int, chars: int, before: int, after: int) -> str:
    return (
        f"/compact · {results} sonuç · {thousands(chars)} karakter "
        f"· ~{thousands(before)} → ~{thousands(after)} token"
    )


# --- Unknown command ----------------------------------------
def unknown_command(name: str, skills_off: bool) -> str:
    return not_found(KIND_COMMAND, name, "/help") + (SKILLS_OFF_HINT if skills_off else "")


# --- Headless ----------------------------------------
HEADLESS_CUT = "Görev bitiş olayı yazılmadan kesildi"


# ======== Command line and plain flow ========

# --- --help: app, options, arguments ---------------------------------------------------------
HELP_APP = "Openhood: içi görünen kodlama ajanı"
HELP_OPT_MODEL = "Model: sağlayıcı/ad (ör. opencode-go/glm-5.3)"
HELP_OPT_EFFORT = "Düşünme seviyesi"
HELP_OPT_PLAIN = "Tam ekran yerine sade akış"
HELP_OPT_CONTINUE = "Projenin son oturumuna devam et"
HELP_OPT_RESUME = "Geçmiş oturumlardan birini seç"
HELP_OPT_ALLOW = "Sormadan çalışacak araç (tekrarlanabilir, all: hepsi)"
HELP_OPT_PRINT = (
    "Tek görev çalıştır, yalnız cevabı yaz · çıkış kodu: 0 bitti, 1 hata, 3 adım sınırı, "
    "4 izin reddedildi, 130 durduruldu"
)
HELP_OPT_AUTO = "Düşünme seviyesini ve katman paketini görevden seç (yalnız -p)"
HELP_OPT_OUTPUT_FORMAT_PRINT = "-p çıktı biçimi: text, json ya da stream-json"
HELP_OPT_SESSION = "-p ile bu oturuma devam et (json çıktısındaki oturum kimliği)"
HELP_OPT_IMAGE = "-p görevine görsel ekle (tekrarlanabilir: PNG, JPEG, GIF, WebP)"
HELP_OPT_VERSION = "Sürümü göster"
HELP_OPT_MAX_STEPS = "Görev başına adım sınırı"
HELP_OPT_ONLY_LIVE = "Canlı oturumları listele"
HELP_OPT_NO_WAIT = "Cevabı bekleme"
HELP_OPT_OUTPUT_FORMAT_SEND = "Çıktı biçimi: text ya da json"
HELP_OPT_SENDER = "Gönderen adı"
HELP_OPT_DEMO_DELAY = f"Olaylar arası bekleme ({UNIT_SECONDS})"
HELP_OPT_DEMO_TUI = "Tam ekranda çalıştır"
HELP_OPT_EVAL_MODEL = "Model: sağlayıcı/ad (tekrarlanabilir)"
HELP_OPT_EVAL_REPEAT = "Tekrar sayısı"
HELP_OPT_EVAL_MAX_STEPS = "Koşu başına adım sınırı"
HELP_OPT_EVAL_ONLY = "Yalnız adı bununla başlayan görevler"
HELP_OPT_EVAL_REPORT = "Koşmadan var olan deneyin özetini göster"
HELP_OPT_EVAL_WATCH = "Koşuları tarayıcıdaki panelde izle"
HELP_OPT_EVAL_HEADROOM = (
    "Koşmadan, var olan results.jsonl dosyalarından model yönlendirme payını hesapla "
    "(hücre geçti = tekrarların en az yarısı geçti)"
)
HELP_OPT_WATCH_EVALS = "Deney kayıtlarını izle"
HELP_OPT_WATCH_PORT = "Yerel port (0: otomatik)"
HELP_OPT_WATCH_OPEN = "Tarayıcıda aç"
HELP_OPT_HOST = "Adres"
HELP_OPT_PORT = "Port"
HELP_OPT_WEB_DEMO = "Sahte modelle dene (giriş gerekmez)"
HELP_OPT_OLLAMA = "Eski ad: -m ollama/<model> ile aynı"
HELP_OPT_TITLE = "Pencere başlığı"
HELP_OPT_INSPECT_OUTPUT = "HTML çıktı dosyası (var olan ezilmez)"
HELP_OPT_INSPECT_OPEN = "Tarayıcıda aç"
HELP_ARG_PROVIDER = "Sağlayıcı (varsayılan: kayıtlı olan)"
HELP_ARG_QUESTION = "Soru"
HELP_ARG_LIVE_ID = "Oturum kimliği ya da öneki (sessions --live)"
HELP_ARG_MESSAGE = "Mesaj"
HELP_ARG_LOG = "Oturum kaydı (.jsonl)"
HELP_ARG_TASKS_DIR = "Görev klasörü (alt klasörde task.md, repo/, tests/)"
HELP_ARG_WATCH_FOLDER = "Kayıt klasörü ya da .jsonl kaydı (varsayılan: bu projenin oturumları)"

HELP_CMD_CHAT = "Eski ad: komutsuz openhood ile aynı"
HELP_CMD_ASK = "Eski ad: openhood -p ile aynı"
HELP_CMD_MODELS = "Sağlayıcının modelleri ve düşünme seviyeleri"
HELP_CMD_SESSIONS = "Bu projenin oturumlarını listele"
HELP_CMD_SCORECARD = "Modellerin açık kodlama benchmark karnesi (sayfa metniyle doğrulanır)"
HELP_OPT_SCORECARD_REFRESH = "Önbelleğe bakmadan benchmark sayfalarını yeniden oku"
HELP_CMD_SEND = "Açık oturuma mesaj yolla"
HELP_CMD_LOGIN = "ChatGPT hesabıyla giriş yap"
HELP_CMD_LOGOUT = "ChatGPT girişini sil"
HELP_CMD_TRUST_HOOKS = "Proje kancalarına izin ver"
HELP_CMD_DEMO = "Hazır senaryoyu sahte modelle çalıştır"
HELP_CMD_REPLAY = "Oturum kaydını yeniden oynat"
HELP_CMD_EVAL = "Görevleri model ve katman paketi varyantlarıyla koş, gizli testlerle puanla"
HELP_CMD_EVAL_EPILOG = (
    "Örnek: openhood eval -m opencode-go/glm-5.3 --anatomy files --anatomy bash -n 3"
)
HELP_CMD_WATCH = "Oturum kayıtlarını tarayıcıda canlı izle"
HELP_CMD_SERVE = "Oturumu tarayıcıda aç"
HELP_CMD_INSPECT = "Oturum kaydından inceleme sayfası üret"

# Texts Typer prints itself (help screen, parse errors). Typer looks the first group up with
# gettext by English message id; cli/localize.py swaps them in. Placeholders stay as they are.
CLI_FRAMEWORK_TEXTS = {
    "Options": "Seçenekler",
    "Arguments": "Argümanlar",
    "Commands": "Komutlar",
    "Error": "Hata",
    "Aborted!": "İptal edildi.",
    "Aborted.": "İptal edildi.",
    "Try [blue]'{command_path} {help_option}'[/] for help.": (
        "Yardım için [blue]'{command_path} {help_option}'[/] yaz."
    ),
    "[default: {}]": "[varsayılan: {}]",
    "[env var: {}]": "[ortam değişkeni: {}]",
    "[required]": "[zorunlu]",
    "(deprecated) ": "(kalkıyor) ",
    "default: {default}": "varsayılan: {default}",
    "env var: {var}": "ortam değişkeni: {var}",
    "required": "zorunlu",
    "(dynamic)": "(dinamik)",
    "Missing command.": "Komut eksik.",
    "No such command {name!r}.": "Böyle bir komut yok: {name!r}.",
}
CLI_USAGE_PREFIX = "Kullanım: "
CLI_USAGE_PIECES = {"[OPTIONS]": "[SEÇENEKLER]", "COMMAND [ARGS]...": "KOMUT [ARGÜMANLAR]..."}
CLI_HELP_OPTION = "Bu yardımı göster ve çık."
# Typer's bundled Click has fixed English messages; these patterns (named groups) rewrite them.
CLI_ERROR_PATTERNS = (
    (r"^Missing argument (?P<hint>.+)\.$", "Eksik argüman {hint}."),
    (r"^Missing option (?P<hint>.+)\.$", "Eksik seçenek {hint}."),
    (r"^Missing parameter (?P<hint>.+)\.$", "Eksik parametre {hint}."),
    (r"^Missing parameter: (?P<hint>.+)$", "Eksik parametre: {hint}"),
    (r"^Invalid value for (?P<hint>.+?): (?P<rest>.+)$", "{hint} için geçersiz değer: {rest}"),
    (r"^Invalid value: (?P<rest>.+)$", "Geçersiz değer: {rest}"),
    (r"^No such option: (?P<name>[^ ]+)$", "Böyle bir seçenek yok: {name}"),
    (
        r"^No such option: (?P<name>[^ ]+) \(Possible options: (?P<possible>.+)\)$",
        "Böyle bir seçenek yok: {name} (Olası seçenekler: {possible})",
    ),
    (r"^Option (?P<name>.+) does not take a value\.$", "{name} seçeneği değer almaz."),
    (r"^Option (?P<name>.+) requires an argument\.$", "{name} seçeneği bir değer ister."),
    (r"^Option (?P<name>.+) requires (?P<n>\d+) arguments\.$", "{name} seçeneği {n} değer ister."),
    (r"^Got unexpected extra argument\(s\) \((?P<args>.+)\)$", "Fazladan argüman verildi: {args}"),
    (r"^(?P<value>.+) is not a valid UUID\.$", "{value} geçerli bir UUID değil."),
    (
        r"^(?P<value>.+) is not a valid boolean\. Recognized values: (?P<states>.+)$",
        "{value} evet ya da hayır değil. Kabul edilenler: {states}",
    ),
    (r"^(?P<value>.+) is not in the range (?P<range>.+)\.$", "{value} aralığın dışında: {range}."),
    (
        r"^(?P<value>.+) does not match the formats? (?P<formats>.+)\.$",
        "{value} şu biçime uymuyor: {formats}.",
    ),
    (
        r"^(?P<n>\d+) values are required, but (?P<m>\d+) given\.$",
        "{n} değer gerekir, {m} değer verildi.",
    ),
    (r"^Takes (?P<n>\d+) values but (?P<m>\d+) given\.$", "{n} değer gerekir, {m} değer verildi."),
    # Last: the type name is looked up in CLI_TYPE_NAMES.
    (r"^(?P<value>.+) is not a valid (?P<kind>[^.]+)\.$", "{value} geçerli bir {kind} değil."),
)
# Value type names (typer's bundled Click) shown as `<str>` and in "is not a valid {kind}".
CLI_TYPE_NAMES = {
    "str": "metin",
    "int": "tam sayı",
    "int range": "tam sayı",
    "integer": "tam sayı",
    "integer range": "tam sayı",
    "float": "ondalıklı sayı",
    "float range": "ondalıklı sayı",
    "path": "yol",
    "file": "dosya",
    "directory": "klasör",
    "filename": "dosya",
}
# `[x>=1]` after a number option: how a range reads.
CLI_RANGE_PATTERNS = (
    (r"^x>=(?P<low>.+)$", "en az {low}"),
    (r"^x<=(?P<high>.+)$", "en çok {high}"),
    (r"^(?P<low>.+)<=x<=(?P<high>.+)$", "{low} ile {high} arası"),
)
# Argument names in the usage line and the argument panel.
META_QUESTION = "SORU"
META_PROVIDER = "SAĞLAYICI"
META_LIVE_ID = "OTURUM"
META_MESSAGE = "MESAJ"
META_LOG = "KAYIT"
META_TASKS_DIR = "GÖREV_KLASÖRÜ"
META_FOLDER = "KLASÖR"
CLI_COMPLETION_HELP = {
    "Install completion for the current shell.": "Kabuk tamamlamasını bu kabuğa kur.",
    "Show completion for the current shell, to copy it or customize the installation.": (
        "Kabuk tamamlama betiğini göster, kopyalamak ya da kurulumu özelleştirmek için."
    ),
}


def help_opt_anatomy(presets: Iterable[str]) -> str:
    return f"Katman paketi: {', '.join(presets)}. Katman eklemek için `+ad`: bash+loop_guard"


def help_opt_eval_anatomy(presets: Iterable[str]) -> str:
    return (
        f"Katman paketi (tekrarlanabilir): {', '.join(presets)}. "
        "Katman eklemek için `+ad`: bash+loop_guard"
    )


def help_opt_permission_mode(modes: dict[str, str]) -> str:
    """`modes`: value -> display label, e.g. {"default": "Her yazmayı sor"}."""
    return "İzin kipi: " + ", ".join(f"{mode} ({label.lower()})" for mode, label in modes.items())


def help_opt_skip_permissions(mode: str) -> str:
    return f"{PERM_BYPASS} (--permission-mode {mode})"


# --- Invalid input (typer.BadParameter) ---------------------------------------------------------
HINT_PROVIDER = "sağlayıcı"
HINT_TASKS_DIR = "görev klasörü"
HINT_LOG = "kayıt"
ONLY_WITH_PRINT = "yalnız -p ile kullanılır"


def choose_one(values: Iterable[str]) -> str:
    return f"Şunlardan biri olmalı: {', '.join(values)}"


def invalid_choice(name: str, values: Iterable[str]) -> str:
    return f"'{name}' geçersiz. {choose_one(values)}"


def conflicts_with(flag: str) -> str:
    return f"{flag} ile birlikte kullanılamaz"


def settings_file_missing(path: object) -> str:
    return f"Talimat dosyası bulunamadı: {path}"


def tool_unknown(name: str, available: Iterable[str]) -> str:
    return f"Araç yok: {name} · var olanlar: {', '.join(available) or '—'}"


def session_missing(session_id: str) -> str:
    return f"Oturum bulunamadı: {session_id}"


def not_a_folder(path: object) -> str:
    return f"Klasör değil: {path}"


def no_tasks(path: object) -> str:
    return f"Görev yok: {path} altında task.md bulunamadı"


def not_a_log(path: object) -> str:
    return f"Oturum kaydı (.jsonl) değil: {path}"


# --- Lines shared by several commands ------------------------------------------------------------
EMPTY_VALUE = "—"
CLI_DEFAULT_VALUE = "varsayılan"
SESSION_LOG_LABEL = "Oturum kaydı"
REPORT_LABEL = "İnceleme"


def failure_line(error: BaseException | str) -> str:
    """One classified line for stderr: "Hata: Bağlantı kurulamadı (host)"."""
    return f"{FAILED}: {error_text(error)}"


LOG_BROKEN = "Kayıt biçimi bozuk"


def log_error_text(error: BaseException) -> str:
    """Why a log or result file could not be read: the file problem, else a broken format."""
    if isinstance(error, ValueError | TypeError) and not isinstance(error, OSError):
        return LOG_BROKEN
    return error_text(error)


def report_failed(error: BaseException | str) -> str:
    reason = log_error_text(error) if isinstance(error, BaseException) else error_text(error)
    return f"{REPORT_LABEL} oluşturulamadı: {reason}"


REPLAY_EMPTY = "Kayıtta oynatılacak olay yok"


def replay_failed(error: BaseException) -> str:
    return f"Kayıt oynatılamadı: {log_error_text(error)}"


def report_line(path: object) -> str:
    return f"{REPORT_LABEL}: {path}"


def session_log_line(path: object) -> str:
    return f"{SESSION_LOG_LABEL}: {path}"


def open_browser_failed(url: str) -> str:
    return f"Tarayıcı açılmadı. Bu adresi yapıştır:\n{url}"


def provider_not_ready(provider: str, why: str) -> str:
    return f"{provider} hazır değil · {why}"


def run_label(provider: str, model: str, effort: str | None) -> str:
    """Header of a run: "provider · model" plus the effort only when one is set."""
    return " · ".join(part for part in (provider, model, effort) if part)


HOME_FOLDER_REFUSED = "Ev klasöründe çalışmaz. Bir proje klasörüne geç ve yeniden başlat"


def start_line(label: str, root: object) -> str:
    return f"{label} · {root}"


def start_label_demo(label: str) -> str:
    return f"{label} · sahte model"


LABEL_WEB = "web"
LABEL_DESKTOP = "masaüstü"
VERSION_UNKNOWN = "openhood (sürüm bilinmiyor)"


def home_move_failed(error: BaseException | str) -> str:
    return f"Eski ayar klasörü taşınamadı · {error_text(error)}"


COMPLEXITY_LABELS = {"simple": "basit", "medium": "orta", "complex": "karmaşık"}


def auto_choice(complexity: str, effort: str | None, anatomy: str) -> str:
    """--auto result on stderr: "Otomatik: karmaşık · düşünme: high · katmanlar: full+..."."""
    return f"Otomatik: {complexity} · düşünme: {effort or CLI_DEFAULT_VALUE} · katmanlar: {anatomy}"


# --- Plain flow ----------------------------------------------------------------------------------
PLAIN_INTRO = "/help komutlar · /exit çıkış"
PLAIN_SENSITIVE = "Kayıt ve rapor, istemleri ve dosya içeriğini içerir"
PLAIN_ROLE_USER = "Sen"  # transcript roles produced by commands.py
PLAIN_FINAL_REPLY = "Yanıtın tamamı:"
PLAIN_PARTIAL = "yarım"
PLAIN_PARTIAL_NOTE = "Yanıt yarım kaldı"
PLAIN_NO_REPORT = "Henüz inceleme yok"
PLAIN_COMMAND_RUNNING = "Komut çalışıyor…"
PLAIN_KEY_PROMPT = "Anahtar (boş: vazgeç): "
PLAIN_PICK_PROMPT = "Numara (boş: vazgeç): "
PLAIN_PICK_UNKNOWN = "Numara listede yok"
PLAIN_REFINE_HINT = "numara · Enter: 1"
PLAIN_CLIPBOARD_FAILED = "Panoya yazılamadı · metin aşağıda:"
PLAIN_OUTSIDE_DENIED = DENIED
PLAIN_SESSION_CLOSED = "Oturum kapandı"
PLAIN_NO_MODELS = "Demoda model seçilemez"


def plain_ask_hint(has_options: bool) -> str:
    return "seç ya da yaz · boş: atla" if has_options else "boş: atla"


def plain_live_channel(live_id: str) -> str:
    return f"Canlı kanal açık: {live_id}"


def plain_outside_waiting(sender: str) -> str:
    return f"{OUTSIDE_MESSAGE} ({sender}) · Enter: gör"


def plain_outside_role(sender: str) -> str:
    return f"Dışarıdan ({sender})"


def print_mode_command(name: str) -> str:
    return f"{name} komutu -p kipinde çalışmaz · oturumda yaz"


def plain_permission_denied(tool: str) -> str:
    """-p cannot ask: the call is denied and the line says how to allow it."""
    return f"{DENIED}: {tool_verb(tool, 'ask')} · izin ver: --allow {tool}"


def plain_replay_partial(step: int) -> str:
    return f"{plain_reply_label(step)} · {PLAIN_PARTIAL}"


# --- login / logout ------------------------------------------------------------------------------
LOGIN_BROWSER_OPENING = "Tarayıcıda ChatGPT girişi açılıyor…"
LOGOUT_DONE = "Çıkış yapıldı"
LOGOUT_NONE = "Giriş yok"

TRUST_HOOKS_DONE = "Proje kancalarına izin verildi"
TRUST_HOOKS_NONE = "Projede kanca yok"
TRUST_HOOKS_SCRIPTS = "Kancaların çağırdığı betik dosyaları bu izne dahil değil, onlara ayrıca bak"


def login_error(error: BaseException | str) -> str:
    return login_failed(error_text(error))


def login_succeeded(email: str | None) -> str:
    return f"Giriş yapıldı · {email}" if email else "Giriş yapıldı"


# --- models / sessions / send -------------------------------------------------------------------
MODELS_COLUMNS = ("Model", "Ad", "Düşünme")
MODELS_NOTE_COLUMN = "Not"
SESSIONS_LIVE_NONE = "Canlı oturum yok"
SESSIONS_LIVE_TITLE = "Canlı oturumlar"
SESSIONS_LIVE_COLUMNS = ("Kimlik", "Durum", "Proje", "Model", "Oturum")
SESSIONS_LIVE_BUSY = "meşgul"
SESSIONS_LIVE_IDLE = "boşta"
SESSIONS_LIVE_SEND_HINT = 'Mesaj yolla: openhood send <kimlik> "mesaj"'
SESSIONS_NONE = "Kayıtlı oturum yok"
SESSIONS_COLUMNS = ("No", "Son kullanım", "Görev", "İlk mesaj")
SESSIONS_HINT = "Devam: openhood -c · inceleme: openhood inspect <kayıt>"
SEND_QUEUED = "Sıraya alındı"
SEND_ACCEPTED = "Kabul edildi"


def models_title(provider: str) -> str:
    return f"{provider} modelleri"


def sessions_live_state(busy: bool, waiting: int) -> str:
    state = SESSIONS_LIVE_BUSY if busy else SESSIONS_LIVE_IDLE
    return f"{state} · {waiting} sırada" if waiting else state


def sessions_title(root: object) -> str:
    return f"Oturumlar · {root}"


def send_failed(label: str, detail: str) -> str:
    return f"{label}: {detail or EMPTY_VALUE}"


# --- demo ----------------------------------------------------------------------------------------
DEMO_TASK = "Bu proje hangi Python sürümünü istiyor, bağımlılıkları neler?"
DEMO_PROVIDER_LABEL = "Sahte model"
DEMO_REPLY_FIRST = "Önce proje ayarlarına bakayım."
DEMO_REPLY_RETRY = "Dosya yok. Python projelerinde ayar dosyası pyproject.toml olur."
DEMO_REPLY_FINAL = (
    'Proje Python 3.12 veya üstünü istiyor (requires-python = ">=3.12"). '
    "Çalışma bağımlılıkları: httpx (HTTP), pydantic (veri doğrulama), "
    "rich (terminal çıktısı) ve typer (komut satırı)."
)


# --- eval ----------------------------------------------------------------------------------------
EVAL_INTERRUPTED = f"{STOPPED} · biten koşular kayıtlı"


def eval_unreadable(error: BaseException | str) -> str:
    reason = log_error_text(error) if isinstance(error, BaseException) else error_text(error)
    return f"Deney okunamadı · {reason}"


def eval_plan(tasks: int, variants: int, repeat: int, total: int) -> str:
    return f"{tasks} görev × {variants} varyant × {repeat} tekrar = {total} koşu"


def eval_results(out_dir: object) -> str:
    return f"Sonuçlar: {out_dir} · özet: openhood eval --report <klasör>"


# --- watch ---------------------------------------------------------------------------------------
def panel_open_line(url: str) -> str:
    return f"Panel açık: {url}"


def watch_following(target: object) -> str:
    return f"İzlenen: {target} · kapat: Ctrl+C"


def panel_open_failed(error: BaseException | str) -> str:
    return f"Panel açılamadı · {error_text(error)}"


# --- serve ---------------------------------------------------------------------------------------
def serve_open(url: str) -> str:
    return f"Tarayıcıda aç: {url}"


def serve_open_network(host: str) -> str:
    return (
        f"Uyarı: {host} yerel makine dışına açık. Adresi bilen herkes bu makinede komut "
        "çalıştırabilir; yalnız güvendiğin bir ağda kullan."
    )


# ======== Dependencies, eval, desktop window, attachments, live channel ========

# --- /deps ---------------------------------------------------------------------------------------
# Display names keyed by the internal status / group / severity values.
DEPS_STATUS_LABELS = {
    "major": "büyük güncelleme",
    "minor": "küçük güncelleme",
    "patch": "yama",
    "unlocked": "kurulu sürüm yok",
    "not-found": "katalogda yok",
    "unknown": "sorulamadı",
    "ahead": "kurulu sürüm daha yeni",
    "current": "güncel",
}
DEPS_GROUP_LABELS = {"dev": "geliştirme", "indirect": "dolaylı", "tooling": "araç"}
DEPS_RUNTIME = "çalışma zamanı"
DEPS_SEVERITY_LABELS = {
    "critical": "kritik",
    "high": "yüksek",
    "moderate": "orta",
    "medium": "orta",
}
DEPS_SEVERITY_UNKNOWN = "önem bilinmiyor"

DEPS_UNKNOWN_STATUS = DEPS_STATUS_LABELS["unknown"]
DEPS_NOT_COUNTED = "sayılmadı"
DEPS_FOOTER_SUMMARY = "`/deps all` tüm liste · `/deps <ad>` ayrıntı · `/deps refresh` yenile"
DEPS_FOOTER_TABLE = "Kaynak: ecosyste.ms (1 gün önbellek) · `/deps refresh` yenile"
DEPS_UNUSED_NOTE = "Import eden dosya yok. CLI aracı ya da eklentiyse normal."
DEPS_UNUSED_ZERO = "**0** dosya · CLI aracı ya da eklentiyse normal"

DEPS_COLUMNS_RISKY = ("Paket", "Kurulu → düzeltme", "Önem", "Açık")
DEPS_COLUMNS_MAJOR = ("Paket", "Kurulu", "Son")
DEPS_COLUMNS_FULL = ("Paket", "Açıklama", "Kullanan dosya", "Kurulu", "Son", "Durum")

DEPS_FACT_LATEST = "Son sürüm"
DEPS_FACT_USAGE = "Kullanım"
DEPS_FACT_STATE = "Durum"
DEPS_FILES_TITLE = "Dosyalar"


def deps_more(count: int) -> str:
    return f"… +{count} daha"


def deps_head(total: int, risky: int, updates: int, major: int) -> str:
    """Bold first line: package count, then security and update facts (a zero says "yok")."""
    security = f"{risky} pakette güvenlik açığı" if risky else "güvenlik açığı yok"
    update = f"{updates} güncelleme ({major} büyük)" if updates else "güncelleme yok"
    return f"**{total} bağımlılık** · {security} · {update}"


def deps_head_unused(count: int) -> str:
    return f" · {count} kullanılmıyor olabilir" if count else ""


def deps_section_risky(count: int) -> str:
    return f"Güvenlik açığı ({count})"


def deps_section_major(count: int, runtime: int) -> str:
    note = f" · {DEPS_RUNTIME} {runtime}" if 0 < runtime < count else ""
    return f"Büyük güncelleme ({count}){note}"


def deps_section_unused(count: int) -> str:
    return f"Kullanılmıyor olabilir ({count})"


def deps_advisory_count(count: int) -> str:
    return f"{count} açık"


def deps_advisory_more(count: int) -> str:
    return f"+{count} açık daha"


def deps_fixed_by(version: str) -> str:
    return f"{version} düzeltir"


def deps_missing(count: int, names: str) -> str:
    return f"Katalogda yok ({count}): {names}"


def deps_unparsed(files: str) -> str:
    return f"Okunamayan dosyalar: {files}"


def deps_broken(count: int, files: str) -> str:
    return f"Bozuk dosyalar ({count}): {files}"


def deps_counts(minor_patch: int, current: int, unlocked: int, unknown: int) -> str:
    """Quiet-status line of the summary; zero counts are left out."""
    parts = [
        ("küçük/yama", minor_patch),
        ("güncel", current),
        (DEPS_STATUS_LABELS["unlocked"], unlocked),
        (DEPS_UNKNOWN_STATUS, unknown),
    ]
    line = " · ".join(f"{label} {n}" for label, n in parts if n)
    return line[:1].upper() + line[1:]


def deps_not_found(query: str, close: list[str]) -> str:
    near = f" Yakın adlar: {', '.join(f'`{n}`' for n in close)}." if close else ""
    return f"`{query}` bulunamadı.{near} Tüm liste: `/deps all`"


def deps_used_in(count: int) -> str:
    return f"{count} dosya"


def deps_declared_installed(declared: str, installed: str) -> str:
    return f"tanımlı {declared} · kurulu {installed}"


def deps_advisories_title(count: int) -> str:
    return f"Güvenlik açıkları ({count})"


def deps_notice(risky: int, major: int) -> str:
    parts = [
        *([f"{risky} bağımlılıkta güvenlik açığı"] if risky else []),
        *([f"{major} büyük güncelleme"] if major else []),
    ]
    return f"{', '.join(parts)} · /deps"


# --- `eval` tables -------------------------------------------------------------------------------
EVAL_PASSED = "Geçti"
EVAL_FAILED = "Kaldı"
EVAL_NO_VALUE = "—"
EVAL_SUMMARY_TITLE = "Varyant özeti"
EVAL_TASK_TITLE = "Görev × varyant (geçen/koşu)"
EVAL_SUMMARY_CAPTION = (
    "Adım, süre, token: koşu başına ortalama · aralıklar örtüşüyorsa fark kanıtsız"
)
# Column headers of the variant summary, in order (the first is the variant, the rest are numbers).
EVAL_COLUMNS = (
    "Varyant",
    EVAL_PASSED,
    "%95 aralık",
    DONE,
    "Adım",
    "Süre",
    "Girdi",
    "Çıktı",
    "Önbellek",
    "Araç hatası",
    ITEM_INTERVENTIONS,
    ITEM_REREAD,
    "Soru sorulan",
)
EVAL_COLUMN_TASK = TASK
EVAL_COST_TITLE = "Model başına maliyet (toplam, USD)"
EVAL_COST_COLUMNS = ("Varyant", "Model", "Maliyet")
HEADROOM_TITLE = "Yönlendirme payı (her görev için en ucuz geçen varyant)"
HEADROOM_ROWS = (
    "Karşılaştırılan görev",
    "En az tekrar (hücre başına)",
    "En iyi tek varyant",
    "Geçme oranı: en iyi tek varyant",
    "Geçme oranı: görev başına en iyi seçim",
    "Maliyet: en iyi tek varyant",
    "Maliyet: görev başına en iyi seçim",
    "Geçme kazancı (puan)",
    "Geçme kazancı aralığı (puan)",
    "Maliyet tasarrufu",
    "Karşılaştırmadan çıkan görev",
)
HEADROOM_CAPTION = (
    "Seçim tekrarların bir yarısında, ölçüm öbüründe yapılır (iki yönde ortalama) · bir "
    "hücre, yarısındaki tekrarların en az yarısı geçtiyse geçmiş sayılır · maliyet ortalama · "
    "yalnız her varyantın koştuğu görevler · aralık görevler üzerinden bootstrap"
)
HEADROOM_JUSTIFIED = "Karar: yönlendirme yatırımı değebilir, eşik aşıldı, aralık sıfırın üstünde"
HEADROOM_NOT_JUSTIFIED = (
    "Karar: yönlendirme yatırımı haklı değil, kazanç 10 puanın ve maliyet tasarrufu %30'un "
    "altında, ya da aralık sıfırı içeriyor"
)
HEADROOM_NOTHING = "Karşılaştırılacak veri yok: her varyantın koştuğu ortak görev bulunamadı"
HEADROOM_COST_UNKNOWN = "Maliyet bilinmiyor: yalnız geçme kazancına bakıldı"


def headroom_insufficient(repeats: int) -> str:
    return (
        f"Yetersiz veri: en az bir görev-varyant hücresi {repeats} tekrarla koşmuş; seçimi ve "
        "ölçümü ayırmak için her hücrede en az 2 tekrar gerekir, karar verilmedi"
    )


def headroom_mixed_arms(label: str) -> str:
    return (
        f"“{label}” adı altında farklı ayarlarla koşmuş sonuçlar var (parmak izi farklı); "
        "kollar birleştirilmez. Sonuç dosyalarını ayrı ver ya da kolları yeniden adlandır"
    )


def headroom_interval(low: float, high: float) -> str:
    return f"{low:+.0f} ile {high:+.0f} (%95 aralık)"


def headroom_dropped(tasks: Sequence[str]) -> str:
    return ", ".join(tasks) if tasks else EVAL_NO_VALUE


def headroom_unreadable(path: Path, error: Exception) -> str:
    return f"{path} okunamadı: {error_text(error)}"


def eval_run_head(task_id: str, variant: str, repeat: int) -> str:
    return f"{task_id} · {variant} · tekrar {repeat}"


def eval_steps(count: int) -> str:
    return f"{count} adım"


def eval_seconds(seconds: float) -> str:
    return f"{seconds:.0f} {UNIT_SECONDS}"


def eval_tokens(amount: str) -> str:
    return f"{amount} token"


def eval_stop_reason(reason: str) -> str:
    """Why a run did not finish: the shared ending label, not the internal reason value."""
    return label_of(FINISH_LABELS, reason)


# --- Desktop window ------------------------------------------------------------------------------
NATIVE_PLACEHOLDER = "Mesaj yaz…"
NATIVE_SEND = "Gönder"
NATIVE_STOP = "Durdur"
NATIVE_PERMISSION_TITLE = "İzin"
NATIVE_NO_ANSWER = "Atlandı"


def native_status_idle(label: str) -> str:
    return f"Openhood · {label}"


def native_task_heading(number: int) -> str:
    return f"{TASK} {number}"


# Crew matters in a task's record; core gives the code, the words are here.
CREW_NOTES = {
    "worker_read_only": "Bu oturum dosya yazamıyor, işçi de yazamaz. Yalnız okuyup rapor verir.",
    "worker_hooked": "Kancaların dosya yazmayı denetliyor ve ekip parçalarında çalışmıyor. "
    "Bu yüzden işçi dosya yazamaz.",
    "worker_refused": "Bu görevde bir dosya değişikliğini reddettin. Görev bitene kadar işçiler "
    "dosya yazamaz, yalnız okur.",
    "worktree_skipped": "İşçiler ayrı çalışma ağacında değil, projenin kendisinde yazar. Böylece "
    "değişiklikleri görür ve geri alabilirsin.",
    "parts_open": "Lider bitirmek üzereydi ama açık parçalar vardı, bir kez hatırlatıldı.",
    "late_results": "Önceki görevin geç biten parçalarının sonucu lidere iletildi.",
}


def crew_note(code: str | None, role: str | None, summary: str) -> str:
    """One line on the crew view saying why the crew did not work as it was set up."""
    text = CREW_NOTES.get(code or "", summary)
    return f"{label_of(_ROLE_NAMES, role)}: {text}" if role else text


def intervention_text(layer: str, summary: str, data: Mapping[str, Any] | None) -> str:
    """What a harness layer did: the catalog's words for a crew matter, else its own summary."""
    code = str((data or {}).get("code", ""))
    return CREW_NOTES.get(code, summary) if layer == "subagents" else summary


def handover_summary(from_label: str, to_label: str) -> str:
    """The running leader's quota ran out and the stored spare took over the same history."""
    return f"{from_label} kullanım sınırı doldu · aynı görev lider {to_label} ile sürüyor"


FALLBACK_POLICY_HINT = (
    "açmak için settings.json fallback_policy ayarı açık olmalı "
    "(enabled, allow_metered, allow_cross_provider_data, max_cost_usd)"
)


def handover_skip_summary(reason: str, *, hint: str = "") -> str:
    text = f"lider devri atlandı · {reason}"
    return f"{text} · {hint}" if hint else text


def handover_build_failed(label: str, error: object) -> str:
    return f"{label} istemcisi kurulamadı: {error}"


def handover_unknown_provider(provider: str) -> str:
    return f"{provider} için sağlayıcı tanımı yok"


def handover_failed_reason(error: object) -> str:
    return f"lider devri başarısız: {error}"


def handover_budget_stopped(error: object) -> str:
    return f"maliyet tavanı: {error}"


def native_intervention(layer: str, summary: str) -> str:
    return f"{label_of(LAYER_NAMES, layer)} · {summary}"


def native_finished_status(reason: str, error: str | None) -> str:
    """Status line when a task ends: the shared label, or the classified error."""
    if reason == "error":
        return error_text(error) if error else FAILED
    return label_of(FINISH_LABELS, reason)


# --- Desktop app (cli/desktop): sidebar, home, workspace --------------------------------------
DESKTOP_NAV_HOME = "Ana sayfa"
DESKTOP_NAV_WORKSPACE = "Çalışma alanı"
DESKTOP_RECENT = "Son oturumlar"
DESKTOP_SIDE_GROUPS = {
    "pinned": "Sabitlenenler",
    "waiting": "Seni bekliyor",
    "running": "Şimdi",
    "idle": "Boşta",
    "recent": "Son",
}
DESKTOP_SIDE_SEARCH = "Oturumlarda ara"
DESKTOP_SIDE_NO_MATCH = "Eşleşen oturum yok."
DESKTOP_PIN = "Sabitle"
DESKTOP_UNPIN = "Sabitlemeyi kaldır"


def desktop_session_row(glyph: str, title: str, changed: int, project: str) -> str:
    changes = f"  +{changed}" if changed else ""
    where = f"  ·  {project}" if project else ""
    return f"{glyph} {title}{changes}{where}"


DESKTOP_RECENT_NONE = "Bu projede henüz oturum yok."
DESKTOP_HOME_PLACEHOLDER = "Bu klasörde yapılacak işi yaz"
DESKTOP_START = "Başlat"
DESKTOP_NEW_SESSION = "Yeni görev"
DESKTOP_NAV_REVIEW = "İnceleme"
DESKTOP_NAV_TASKS = "Görevler"
DESKTOP_NAV_SETTINGS = "Ayarlar"
DESKTOP_NAV_TERMINAL = "Terminal"
DESKTOP_NAV_MEMORY = "Hafıza"
DESKTOP_NAV_CUSTOM = "Özelleştirme"
DESKTOP_NAV_FILES = "Dosyalar"
DESKTOP_CUSTOM_TITLE = "Özelleştirme"
DESKTOP_CUSTOM_NOTE = (
    "Ajanı bu projede şekillendiren dosyalar. Burada yalnız okunur, düzenleme dosyadan yapılır."
)
DESKTOP_CUSTOM_SKILLS = "Skill'ler"
DESKTOP_CUSTOM_SKILLS_NONE = "Bu projede skill bulunamadı."
DESKTOP_CUSTOM_SKILL_SOURCES = {"project": "proje", "user": "kullanıcı", "builtin": "yerleşik"}
DESKTOP_CUSTOM_INSTRUCTIONS = "Talimatlar"
DESKTOP_CUSTOM_INSTRUCTIONS_NONE = "AGENTS.md ya da CLAUDE.md yok."
DESKTOP_CUSTOM_INSTRUCTION_KINDS = {"user": "Kullanıcı talimatı", "project": "Proje talimatı"}
DESKTOP_CUSTOM_HOOKS = "Kancalar"
DESKTOP_CUSTOM_HOOKS_NONE = "Tanımlı kanca yok."
DESKTOP_CUSTOM_HOOK_EVENTS = {"pre": "Araçtan önce", "post": "Araçtan sonra"}
DESKTOP_CUSTOM_ALL_TOOLS = "her araç"
DESKTOP_TREE_TITLE = "Dosyalar"
DESKTOP_TREE_NOTE = "Projenin klasörü ve git geçmişi. Burada yalnız okunur."
DESKTOP_TREE_TAB_TREE = "Dosyalar"
DESKTOP_TREE_TAB_LOG = "Git geçmişi"
DESKTOP_TREE_PICK = "Soldan bir dosya seç."
DESKTOP_TREE_BINARY = "Bu dosya metin değil, gösterilmiyor."
DESKTOP_TOKEN_MISSING = "Jeton gerekli: OPENHOOD_SIDECAR_TOKEN ortam değişkenini ver."
DESKTOP_TREE_SECRET = "Bu dosya gizli bilgi taşıyabilir, gösterilmiyor."
DESKTOP_TREE_NO_GIT = "Bu klasör bir git deposu değil, geçmiş yok."
DESKTOP_TREE_NO_COMMITS = "Henüz commit yok."
DESKTOP_PROJECT_PICK = "Çalışma klasörünü seç"
DESKTOP_PROJECT_REMOVE_TIP = "Klasör silinmez, yalnız listeden çıkar"
DESKTOP_PROJECT_MISSING = "Klasör bulunamadı"
DESKTOP_PROJECT_FAILED_TITLE = "Klasör açılamadı"
DESKTOP_PROJECT_FAILED = "Bu klasör açılamadı. Var olan bir klasör seçtiğinden emin ol."
DESKTOP_SECTION_WORK = "Çalışma"
DESKTOP_SECTION_DEV = "Geliştirme"
DESKTOP_SECTION_KNOWLEDGE = "Bilgi"
DESKTOP_SECTION_PREFS = "Tercihler"
DESKTOP_SIDEBAR_COLLAPSE = "Kenar çubuğunu daralt"
DESKTOP_SIDEBAR_EXPAND = "Kenar çubuğunu genişlet"
DESKTOP_SIDE_OPEN = "Açık oturumlar"
DESKTOP_PANEL_HIDE = "Paneli gizle"
DESKTOP_PANEL_SHOW = "Paneli göster"
DESKTOP_STATUS_TITLE = "Durum"
DESKTOP_CURRENT_TASK = "Şu anki görev"
DESKTOP_CURRENT_TASK_NONE = "Henüz görev yok."
DESKTOP_GIT_TITLE = "Git değişiklikleri"
DESKTOP_GIT_CLEAN = "Değişiklik yok"
DESKTOP_GIT_DETACHED = "dal yok"
DESKTOP_MODEL_TIP = "Modeli Ayarlar'dan değiştirebilirsin"
DESKTOP_CHANGED_FILES = "Değişen dosyalar"
DESKTOP_MEMORY_TITLE = "Hafıza"
DESKTOP_MEMORY_NOTE = "Projenin .memory klasöründeki notlar. Buradan yalnız okunur."
DESKTOP_MEMORY_NONE = "Bu projede hafıza klasörü yok. ctx ile oluşturulur."
DESKTOP_MEMORY_EMPTY = "Hafıza klasöründe not yok."
DESKTOP_MEMORY_SEARCH = "Notlarda ara"
DESKTOP_MEMORY_NO_MATCH = "Eşleşen not yok."
DESKTOP_MEMORY_PICK = "Soldan bir not seç."
DESKTOP_MEMORY_LAYER_ON = "Hafıza katmanı açık"
DESKTOP_MEMORY_LAYER_OFF = "Hafıza katmanı kapalı. Katmanlar'dan açılır."
DESKTOP_MEMORY_NO_CTX = "ctx kurulu değil, katman çalışmaz. Notlar yine okunur."
DESKTOP_MEMORY_NO_CONFIG = "context.yaml yok, katman çalışmaz."
DESKTOP_MEMORY_FOLDERS = {
    "facts": "Bilgiler",
    "decisions": "Kararlar",
    "pitfalls": "Tuzaklar",
    "tasks": "Görevler",
    "sessions": "Oturumlar",
}
DESKTOP_MEMORY_TOP = "Genel"
DESKTOP_MEMORY_ALL = "Tümü"
DESKTOP_TERMINAL_TITLE = "Terminal"
DESKTOP_TERMINAL_NOTE = (
    "Ajanın bu oturumda çalıştırdığı komutlar ve senin yazdıkların. "
    "Senin komutların izin sorulmadan proje klasöründe çalışır, ajan çıktılarını görmez. "
    "Dosya değiştirirsen İnceleme'de ajanın değişikliğiyle birlikte görünür."
)
DESKTOP_TERMINAL_YOURS = "Senin komutların"
DESKTOP_TERMINAL_INPUT = "Komut yaz, Enter ile çalıştır"
DESKTOP_TERMINAL_RUN = "Çalıştır"
DESKTOP_TERMINAL_BUSY_TASK = "Görev sürerken komut yazılmaz."
DESKTOP_TERMINAL_BUSY_COMMAND = (
    "Önceki komut bitince yazabilirsin. Uzun işleri Arka planda düğmesiyle başlat."
)
DESKTOP_TERMINAL_BACKGROUND = "Arka planda"
DESKTOP_TERMINAL_TOO_MANY = "Çok fazla arka plan işi çalışıyor, önce birini durdur."
DESKTOP_TERMINAL_TIMEOUT = "zaman aşımı"
DESKTOP_TERMINAL_COMMANDS = "Komutlar"
DESKTOP_TERMINAL_JOBS = "Arka plan işleri"
DESKTOP_TERMINAL_NONE = "Bu oturumda henüz komut çalışmadı."
DESKTOP_TERMINAL_PICK = "Soldan bir komut seç."
DESKTOP_TERMINAL_NO_OUTPUT = "Çıktı yok."
DESKTOP_TERMINAL_STOP = "İşi durdur"
DESKTOP_TERMINAL_STOP_TITLE = "İşi durdur"
DESKTOP_TERMINAL_STOP_YES = "Durdur"
DESKTOP_TERMINAL_STOPPED = "İş durduruldu."
DESKTOP_TERMINAL_DELETE = "Sil"
DESKTOP_TERMINAL_DELETE_TIP = "Komut çıktısıyla birlikte listeden silinir"
DESKTOP_TERMINAL_DELETE_ALL = "Bitenleri sil"
DESKTOP_TERMINAL_DELETE_ALL_TIP = "Biten komutların hepsi çıktılarıyla silinir, çalışanlar kalır"
DESKTOP_TERMINAL_STATE = {"running": "çalışıyor", "ok": "bitti"}
DESKTOP_SETTINGS_TITLE = "Ayarlar"
DESKTOP_SETTINGS_CATEGORIES = {
    "crew": "Kadro",
    "look": "Görünüm",
    "permission": "İzinler",
    "connections": "Bağlantılar",
}
DESKTOP_SETTINGS_SCOPE = "Seçimler öndeki oturum için geçerli. Yeni oturumlar da bunları kullanır."
DESKTOP_SETTINGS_BUSY = "Görev sürerken ayar değişmez. Görev bitince burada."
DESKTOP_SETTINGS_LOADING = "Yükleniyor…"
DESKTOP_SETTINGS_THEME = "Görünüm"
DESKTOP_SETTINGS_THEME_NOTE = "Masaüstünün renk teması. Terminaldeki temayı etkilemez."
DESKTOP_SETTINGS_PERMISSION = "İzinler"
DESKTOP_SETTINGS_PERMISSION_TEXT = (
    "Her yazmayı sor. Dosya değişikliği önce sana gösterilir, sen izin verince yapılır. "
    "Masaüstünde bu kapatılamaz."
)
DESKTOP_SETTINGS_CONNECTIONS = "Bağlantılar"
DESKTOP_SETTINGS_CONNECTIONS_NOTE = (
    "Anahtarlar yalnız bu bilgisayarda saklanır ve burada hiç gösterilmez."
)
DESKTOP_CONN_KIND = {
    "login": "Tarayıcıyla giriş",
    "key": "API anahtarı",
    "local": "Yerel sunucu",
}
DESKTOP_CONN_SOURCE = {
    "login": "Giriş yapıldı",
    "file": "Anahtar kayıtlı",
    "env": "Ortam değişkeninden geliyor",
    "local": "Kendiliğinden bulunur",
    "": "Bağlı değil",
}
DESKTOP_CONN_LOGIN = "Giriş yap"
DESKTOP_CONN_LOGIN_WAITING = (
    "Tarayıcıda giriş yapıyorsun. Bitince burası kendiliğinden güncellenir."
)
DESKTOP_CONN_LOGIN_URL = "Tarayıcı açılmadıysa bu adresi kendin aç"
DESKTOP_CONN_CONNECT = "Bağlan"
DESKTOP_CONN_MANAGE = "Yönet"
DESKTOP_CONN_GROUPS = {"login": "Hesapla giriş", "key": "API anahtarı", "local": "Yerel"}
DESKTOP_CONN_NAMES = {
    "chatgpt": "ChatGPT",
    "openai": "OpenAI API",
    "anthropic": "Anthropic",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek",
    "opencode": "OpenCode Zen",
    "opencode-go": "OpenCode Go",
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
}
DESKTOP_CONN_BLURBS = {
    "chatgpt": "Ücretli ChatGPT planınla tarayıcıdan giriş yaparsın.",
    "openai": "OpenAI modelleri, kendi API anahtarınla.",
    "anthropic": "Claude modelleri, kendi API anahtarınla.",
    "openrouter": "Tek anahtarla birçok sağlayıcının modelleri.",
    "deepseek": "DeepSeek modelleri, API anahtarıyla.",
    "opencode": "GPT, Claude, Kimi, GLM gibi modeller, kullandıkça öde.",
    "opencode-go": "OpenCode'un aylık abonelik planı.",
    "ollama": "Bilgisayarında çalışan Ollama sunucusu.",
    "lmstudio": "Bilgisayarında çalışan LM Studio sunucusu.",
}
DESKTOP_CONN_CHANGE_KEY = "Anahtarı değiştir"
DESKTOP_CONN_KEY_LABEL = "API anahtarı"
DESKTOP_CONN_KEY_PLACEHOLDER = "Anahtarı yapıştır"
DESKTOP_CONN_KEY_SAVE = "Kaydet"
DESKTOP_CONN_KEY_CANCEL = "Vazgeç"
DESKTOP_CONN_KEY_EMPTY = "Anahtar boş. Yapıştırıp tekrar dene."
DESKTOP_CONN_KEY_SPACE = "Anahtarda boşluk var, kaydedilmedi. Yalnız anahtarı yapıştır."
DESKTOP_CONN_DISCONNECT = "Bağlantıyı kes"
DESKTOP_CONN_DIALOG_TITLE = "Sağlayıcı girişi"
DESKTOP_CONN_DIALOG_TEXT = (
    "Ajanın çalışması için bir model sağlayıcısına bağlan. Sonra Ayarlar'dan değiştirebilirsin."
)
DESKTOP_CONN_DIALOG_OPEN = "Sağlayıcı bağla"
DESKTOP_CONN_DIALOG_CLOSE = "Kapat"
DESKTOP_CONN_CHECK = "Kontrol et"
DESKTOP_CONN_BUSY = "İşlem sürüyor, bitince tekrar dene."
DESKTOP_CONN_UNKNOWN = "Bu sağlayıcıyı tanımıyorum."
DESKTOP_CONNECTED = "bağlı"
DESKTOP_NOT_CONNECTED = "bağlı değil"
DESKTOP_TASKS_NONE = "Bu klasörde henüz biten görev yok."
DESKTOP_TASKS_OPEN = "Süren ve seni bekleyen"
DESKTOP_TASKS_DONE = "Bu klasörde bitenler"
DESKTOP_TASKS_LEGEND = "çizgi adım, uzun çizgi harness"
DESKTOP_TASKS_MORE = "Hepsini göster"
DESKTOP_TASKS_LESS = "Yalnız sonuncuları göster"
DESKTOP_TASK_STATES = {
    "run": "Çalışıyor",
    "ask": "Sana soruyor",
    "review": "Bakmanı bekliyor",
    "done": "Bitti",
    "stopped": "Durduruldu",
    "problem": "Yarıda kaldı",
}
DESKTOP_FOLDER_CHANGE = "Klasör değiştir"
DESKTOP_FOLDER_SHOW = "Dosya yöneticisinde aç"
DESKTOP_FOLDER_SHOW_FAILED = "Klasör dosya yöneticisinde açılamadı."
DESKTOP_FOLDER_OTHERS = "Diğer klasörler"
DESKTOP_FOLDER_GO = "Bu klasöre geç"
DESKTOP_PERMISSION_TIP = "İzin kipini Ayarlar'dan değiştirebilirsin"
DESKTOP_LAYERS_TIP = "Katmanları aç, kapat"
DESKTOP_NAV_LAYERS = "Katmanlar"
DESKTOP_LAYERS_LEAD = "Harness'ın her parçası sökülür. Aç, kapat, farkı ölç."
DESKTOP_LAYERS_BUSY = "Görev sürerken katman değişmez. Görev bitince burada."
DESKTOP_LAYERS_PACK = "Araç paketi"
DESKTOP_LAYERS_RESET = "Ürün varsayılanına dön"
DESKTOP_LAYERS_DIFFERS = "Ürün varsayılanından farklı"
DESKTOP_LAYERS_SELECTED = "Seçili katman"
DESKTOP_LAYERS_NONE = "Seçili katman yok."
DESKTOP_LAYERS_NONE_TEXT = (
    "Soldan bir satıra tıkla. O katmanın ne yaptığı, ne zaman devreye girdiği ve ölçülen etkisi "
    "burada durur."
)
DESKTOP_LAYERS_STATE = {"on": "açık", "off": "kapalı"}
DESKTOP_LAYERS_ARMS = {"on": "Açık", "off": "Kapalı"}
DESKTOP_LAYERS_EFFECT = {
    "prompt": "değişince önbellek sıfırlanır",
    "runtime": "değişiklik hemen geçerli",
}
DESKTOP_LAYERS_CHANGES = "değişiklik"
DESKTOP_LAYERS_PENDING = {
    "prompt": "önbellek sıfırlanır, sıradaki görevde geçerli",
    "runtime": "hemen geçerli",
}
DESKTOP_LAYERS_APPLY = "Uygula"
DESKTOP_LAYERS_CANCEL = "Vazgeç"
DESKTOP_LAYERS_SUCCESS = "Açıkken ve kapalıyken başarı"
DESKTOP_LAYERS_PAIR = "Aynı görev, iki koşu"
DESKTOP_LAYERS_UNMEASURED = (
    "Bu katman için henüz karşılaştırma koşusu yok. Aynı görevleri katman açıkken ve kapalıyken "
    "koş, fark burada görünür."
)
DESKTOP_LAYERS_COMMAND = "Terminalde ölç"
DESKTOP_LAYERS_COMMAND_NOTE = (
    "Her görev katman açıkken ve kapalıyken üçer kez koşar. Model kotandan ya da bakiyenden harcar."
)
DESKTOP_LAYERS_STAGES = "Aşamalar ve yürüten"
# The stages of core/design_guide.py: code, name, who runs it, what happens.
LAYER_GUIDE_STAGES = (
    ("S0", "Olgular", "harness", "Kod tabanının yapısı ve olguları çıkarılır"),
    ("S1", "Okuma", "model", "Paketler tek tek okunur, hikâye kartı yazılır"),
    ("S2", "Kart", "harness", "Hikâye kartı sana gösterilir"),
    ("S3", "İskelet", "harness", "Dokümanın bölümleri boş olarak yazılır"),
    ("S4", "Doldurma", "model", "Bölümler yazılır, her iddia kaynağıyla"),
    ("S5", "Doğrulama", "harness, model", "Çizimler ve kaynaklar kodda var mı bakılır"),
    ("S6", "Rapor", "harness", "Dokümanın raporu üretilir"),
)
DESKTOP_LAYER_GROUP_NOTES = {
    "instructions": "modele baştan ne söylenir",
    "context": "pencerede ne kalır, ne çıkar",
    "tools": "model neyi yapabilir",
    "safety": "model ne zaman durdurulur",
    "experiment": "yalnız ölçüm için",
}
DESKTOP_LAYER_PACKS = {
    "raw": "Seviye 0 · araç yok, ham model",
    "files": "Seviye 1 · dosya araçları ve plan",
    "bash": "Seviye 2 · komut çalıştırma",
    "full": "Seviye 3 · web erişimi",
}
DESKTOP_TAB_STATE = {
    "idle": "Boşta",
    "running": "Çalışıyor",
    "waiting": "Seni bekliyor",
}
DESKTOP_REVIEW_TITLE = "Değişiklikler"
DESKTOP_REVIEW_NONE = "İncelenecek değişiklik yok."
DESKTOP_REVIEW_EMPTY_TEXT = (
    "Ajan dosya değiştirince burada listelenir. Geri aldıkların aşağıda kalır."
)
DESKTOP_REVIEW_REFRESH = "Yenile"
DESKTOP_REVIEW_ASK = "İnceleme görevi ver"
DESKTOP_REVIEW_PROMPT = (
    "Son değişiklikleri incele: hataları, eksik testleri ve sadeleştirilecek yerleri listele."
)
DESKTOP_REVIEW_HISTORY = "Geri alınanlar"
DESKTOP_REVIEW_STATES = {
    "kept": "kalıyor",
    "some": "bir kısmı kalıyor",
    "open": "karar bekliyor",
}
DESKTOP_REVIEW_WHAT = "Ne değişti"
DESKTOP_REVIEW_SHARE = "Harness'ın payı"
DESKTOP_REVIEW_COMPARE = "Bu katmanlar kapalı olsaydı"
DESKTOP_REVIEW_FOOT = "Geri aldığın değişiklik diskte görev öncesi hâline döner."
DESKTOP_REVIEW_DECISIONS = {
    "accepted": "Kabul edildi",
    "rejected": "Geri alındı",
    "part": "Bir parçası geri alındı",
}
DESKTOP_REVIEW_OFF = "Bu oturumda değişiklikler izlenmiyor (geri alma noktası kapalı)."
DESKTOP_REVIEW_RUNNING = "Görev sürerken inceleme yapılmaz. Görev bitince değişiklikler burada."
DESKTOP_REVIEW_REVERTING = "Bir dosya geri alınıyor. Bitince görevi yeniden başlat."
DESKTOP_ACCEPT = "Kalsın"
DESKTOP_ACCEPT_ALL = "Hepsi kalsın"
DESKTOP_ACCEPT_FILE = "Dosya kalsın"
DESKTOP_REJECT = "Geri al"
DESKTOP_REJECT_REST = "Hepsini geri al"
DESKTOP_REJECT_REST_YES = "Dosyaları geri al"
DESKTOP_REJECT_TITLE = "Değişikliği geri al"
DESKTOP_REJECT_YES = "Dosyayı geri al"
DESKTOP_REJECT_HUNK_TITLE = "Parçayı geri al"
DESKTOP_REJECT_STALE = "dosya bu arada değişmiş. Yeni hâline bakıp tekrar dene."
DESKTOP_REJECT_LINKED = "dosya bir bağlantının arkasında, yalnız bütün olarak geri alınır."
DESKTOP_CHANGE_STATUS = {"A": "yeni", "M": "değişti", "D": "silindi"}
DESKTOP_CHANGE_NOTES = {
    "binary": "İkili dosya, içeriği gösterilmiyor.",
    "large": "Dosya çok büyük, içeriği gösterilmiyor.",
    "long": "Fark çok uzun, tamamı gösterilmiyor.",
    "nested": "Bu dosya iç depoya dönüştü. Geri alınamaz.",
}
DESKTOP_LABEL_PROJECT = "Çalışma klasörü"
DESKTOP_LABEL_MODEL = "Model"
# Sabit sözlük (docs/tasarim/masaustu/DESIGN.md, bölüm 3).
# Ekranlar bu terimleri buradan alır, başka yazım yok.
DESKTOP_TERM_MODE_SADE = "Sade"
DESKTOP_TERM_MODE_HOOD = "Kaput açık"
DESKTOP_MODE_TIP = "Sade / Kaput açık (Ctrl+K)"
DESKTOP_TERM_STEP_STRIP = "Adım şeridi"
DESKTOP_TERM_HARNESS_DID = "Harness neye karıştı"
DESKTOP_TERM_MODEL_SAW = "Model ne gördü"
DESKTOP_TERM_COMMIT = "Depoya işle"
DESKTOP_TERM_RESTORE = "Buraya dön"
DESKTOP_TERM_OUTPUTS = "Çıktılar"
DESKTOP_TERM_LAYER_SELECTED = "Seçili katman"
DESKTOP_TERM_ASK_EVERY_WRITE = "Her yazmayı sor"
DESKTOP_TERM_NO_ASKING = "Sormadan çalış"
DESKTOP_TERM_DENY = "Verme"
# Work area, Sade mode (shell, conversation rows, side list).
DESKTOP_PLATE_TIP = "Çalışma klasörünü değiştir"
DESKTOP_PLATE_CAP = "Çalışma klasörü"
DESKTOP_TAB_REVIEW = "İnceleme"
DESKTOP_TASK_VIEW = "Görev görünümü"
DESKTOP_RAY_EMPTY = "Harness henüz araya girmedi. Girince burada tek satırla görünür."
DESKTOP_RAY_TIMES = "kez"
DESKTOP_RAY_START = "baş"
DESKTOP_STRIP_LIVE = "Canlıya dön"
DESKTOP_STRIP_END = "Sona dön"


DESKTOP_STRIP_TIME = "Model süresi"
DESKTOP_STRIP_TOOLS = "Araç"
DESKTOP_STRIP_CONTEXT = "Bağlam"
DESKTOP_STRIP_MODEL = "model"
DESKTOP_STRIP_HARNESS = "harness"
DESKTOP_MODE_GROUP = "Görünüm kipi"
DESKTOP_HOOD_CONTEXT = "Bağlam penceresi"
DESKTOP_HOOD_MODELS = "Modeller"
DESKTOP_HOOD_COST = "Maliyet ve kota"
DESKTOP_HOOD_UNDO = "Geri alma noktaları"
DESKTOP_HOOD_UNDO_BUSY = "Görev bitince noktalar burada listelenir."
DESKTOP_HOOD_UNDO_NONE = "Henüz geri alma noktası yok."
DESKTOP_HOOD_FILES = "dosya"
DESKTOP_CONTEXT_MARKS = {"context_prune": "budama", "compaction": "özet"}


def desktop_step_label(
    step: int, layers: list[str], seconds: float | None = None, context: int | None = None
) -> str:
    """One notch of the step strip in words: which step, how long the model took, how full the
    window was, and which layers stepped in at it."""
    parts = [f"Adım {step}" if step else "Görevin başı"]
    if seconds is not None:
        parts.append(f"model {seconds:.1f} sn".replace(".", ","))
    if context is not None:
        parts.append(f"bağlam {desktop_context_short(context, None)} token")
    name = " · ".join(parts)
    if not layers:
        return name
    return f"{name}, harness {len(layers)} kez araya girdi: {', '.join(dict.fromkeys(layers))}"


# What a harness row says once opened: the event's own word for what it did, and the facts of a
# summary. Only what the events carry is shown, nothing is guessed.
DESKTOP_IV_STEP = "Adım"
DESKTOP_IV_ACTIONS = {
    "warn": "Çağrı çalıştı, sonuca bir not eklendi.",
    "block": "Çağrı çalıştırılmadı.",
    "truncate": "Sonucun ortası kesildi, modele söylendi.",
}
DESKTOP_IV_FACT_WHEN = "Ne zaman"
DESKTOP_IV_WHEN = {
    "auto": "Pencere dolmaya yaklaşınca kendiliğinden",
    "manual": "Sen istedin",
    "overflow": "Bağlam pencereye sığmadı",
}
DESKTOP_IV_FACT_CONTEXT = "Bağlam"
DESKTOP_IV_FACT_MODEL = "Özeti yazan"
DESKTOP_IV_FACT_COST = "Tutar"
DESKTOP_IV_FACT_TIME = "Süre"
# The four gauges under the list and the window each one opens.
DESKTOP_GAUGE_CONTEXT = "Bağlam"
DESKTOP_GAUGE_MODEL = "Model"
DESKTOP_GAUGE_COST = "Tutar"
DESKTOP_GAUGE_UNDO = "Geri alma"
DESKTOP_GAUGE_NONE = "yok"
DESKTOP_GAUGE_CLOSE = "Kapat"
DESKTOP_GAUGE_CONTEXT_USED = "kullanıldı"
DESKTOP_GAUGE_CONTEXT_SPENT = "Bu oturumda giden"
DESKTOP_GAUGE_MODELS_EMPTY = "Henüz model cevabı yok."
DESKTOP_GAUGE_CALLS = "çağrı"
DESKTOP_GAUGE_CREW = "Kadro"
DESKTOP_GAUGE_COST_EMPTY = "Fiyat bilinmiyor ya da henüz model cevabı yok."
DESKTOP_GAUGE_LIMITS = "Plan limiti"
DESKTOP_GAUGE_UNDO_COUNT = "Kaydedilen geri alma noktası"
DESKTOP_GAUGE_UNDO_HOW = (
    "Her görev başlamadan önce klasörün hâli kaydedilir. İnceleme sekmesinde dosyaları"
    " tek tek geri alabilirsin."
)
DESKTOP_HEAD_STEP = "adım"
DESKTOP_HEAD_FILES_CHANGED = "dosya değişti"
DESKTOP_COMPOSER_PLACEHOLDER = "Araya gir ya da sıradaki işi yaz"
DESKTOP_TOOL_VERBS = {
    "read": "Oku",
    "search": "Ara",
    "write": "Düzenle",
    "exec": "Çalıştır",
    "network": "Getir",
    "plan": "Plan",
    "agent": "Alt ajan",
    "other": "Araç",
}
DESKTOP_TOOL_VERBS_RUNNING = {
    "read": "Okuyor",
    "search": "Arıyor",
    "write": "Düzenliyor",
    "exec": "Çalıştırıyor",
    "network": "Getiriyor",
    "plan": "Plan",
    "agent": "Alt ajan",
    "other": "Araç",
}
DESKTOP_TOOL_DISCOVERY = "Keşif"
DESKTOP_ROW_REWRITTEN = "Dosya baştan yazıldı. Burada yeni hâli var."
DESKTOP_ROW_CUT_START = "Çıktı uzun, burada yalnız sonu var."
DESKTOP_ROW_CUT_END = "Uzun olduğu için burada yalnız başı var."
DESKTOP_ROW_FAILED = "Ayrıntı alınamadı. Satırı kapatıp yeniden aç."


def desktop_row_places(count: int) -> str:
    """An opened edit that replaced every occurrence: the diff shows one of them."""
    return f"Aynı değişiklik {count} yerde yapıldı. Burada ilki var."


DESKTOP_TOOL_FILES_READ = "dosya okundu"
DESKTOP_TOOL_SEARCHES = "arama"
DESKTOP_STAGES_TITLE = "Aşamalar"
DESKTOP_STAGES_NONE = "Görev başlayınca aşamalar burada görünür."
DESKTOP_PLAN_TITLE = "Plan"
DESKTOP_PLAN_NONE = "Ajan henüz plan yazmadı."
DESKTOP_PLAN_STATES = {"completed": "Bitti", "in_progress": "Şimdi", "pending": "Sırada"}


def desktop_plan_done(done: int, total: int) -> str:
    """The plan row's one line: how much of the plan is behind."""
    return f"{total} işin hepsi bitti" if done == total else f"{done} / {total} iş bitti"


DESKTOP_SESSION_MEMORY_NONE = "Bu oturumda hafıza notu kullanılmadı."
DESKTOP_MEMORY_ACTIONS = {"inject": "Not haritası", "recall": "Not anıldı", "skip": "Kapalı"}
DESKTOP_FILES_TITLE = "Dokunulan dosyalar"
DESKTOP_FILES_NONE = "Henüz bir dosyaya dokunulmadı."
DESKTOP_USAGE_TITLE = "Kullanım"
DESKTOP_USAGE_NONE = "Henüz model cevabı yok."
DESKTOP_STAGE_LABELS = {
    "analyze": "Analiz",
    "plan": "Planlama",
    "read": "Dosya okuma",
    "write": "Kod yazma",
    "exec": "Komut çalıştırma",
    "network": "Ağ erişimi",
    "done": "Bitti",
}
DESKTOP_FLOW_TITLE = "Akış"
DESKTOP_FLOW_NONE = "Görev başlayınca adımlar burada sırayla görünür."
DESKTOP_FLOW_NOW = "şimdi"
DESKTOP_FLOW_SECONDS = "sn"
DESKTOP_FLOW_DONE = {
    "read": "Okudu",
    "search": "Aradı",
    "write": "Dosyayı değiştirdi",
    "exec": "Komut çalıştırdı",
    "network": "Ağdan istedi",
    "plan": "Plan yazdı",
    "ask": "Soru sordu",
    "other": "Araç kullandı",
}
DESKTOP_FLOW_RUNNING = {
    "read": "Okuyor",
    "search": "Arıyor",
    "write": "Dosyayı değiştiriyor",
    "exec": "Komut çalıştırıyor",
    "network": "Ağdan istiyor",
    "plan": "Plan yazıyor",
    "ask": "Soru soruyor",
    "other": "Araç kullanıyor",
}
DESKTOP_FILE_MARKS = {"r": "okundu", "e": "düzenlendi", "w": "yazıldı", "d": "silindi"}
DESKTOP_RESUMED = "Oturum açıldı. Yeni mesajla devam edebilirsin."
DESKTOP_SHARED_FOLDER = "Aynı klasörde başka bir oturum da çalışıyor. Dosyalar çakışabilir."
DESKTOP_CLOSE_TITLE = "Oturumu kapat"
DESKTOP_CLOSE_RUNNING = "Bu oturumda bir görev sürüyor. Kapatırsan görev durur."
DESKTOP_CLOSE_YES = "Kapat ve durdur"
DESKTOP_CLOSE_NO = "Vazgeç"
DESKTOP_TAB_NEW = "Yeni oturum aç"
DESKTOP_VIEW_WORK = "Çalışma"
DESKTOP_VIEW_CREW = "İş başında"
DESKTOP_VIEW_INSIDE = "Kaput"
DESKTOP_COMPARE_TITLE = "Katman denemesi"
DESKTOP_COMPARE_NOTE = (
    "Aynı görevi iki katman ayarıyla, projenin iki ayrı kopyasında çalıştırır. "
    "Projenin kendisine dokunulmaz. Tek koşu bir şey kanıtlamaz, "
    "sayılar yalnız bu sefer ne olduğunu gösterir."
)
DESKTOP_COMPARE_TASK = "Görev"
DESKTOP_COMPARE_LAYERS_B = "B kolunda açık olacak katmanlar"
DESKTOP_COMPARE_CHECK = "Kontrol komutu (isteğe bağlı)"
DESKTOP_COMPARE_CHECK_HINT = (
    "Örnek: pytest -q. Her kopyada çalışır, çıkış kodu 0 ise geçti sayılır."
)
DESKTOP_COMPARE_START = "Karşılaştır"
DESKTOP_COMPARE_STOP = "Durdur"
DESKTOP_COMPARE_CLOSE = "Kapat ve kopyaları sil"
DESKTOP_COMPARE_SAME = "İki kolun katmanları aynı. En az bir katmanı değiştir."
DESKTOP_COMPARE_CONFIRM_TITLE = "Karşılaştırma başlasın mı?"
DESKTOP_COMPARE_CONFIRM_TEXT = (
    "Model görevi iki kez çalıştırır, maliyet iki katına çıkar. "
    "İki kol da kopyalarda izin sormadan çalışır. Komutlar kopya klasörde başlar "
    "ama bilgisayarının başka yerlerine de erişebilir. Yalnız güvendiğin görevlerde kullan."
)
DESKTOP_COMPARE_CONFIRM_YES = "Başlat"
DESKTOP_COMPARE_ONE_RUN = "Tek koşu kanıt sayılmaz. Sayılar yalnız bu sefer ne olduğunu gösterir."
DESKTOP_COMPARE_SETUP_SAME = "İki kolun talimatı ve araç şeması aynı"
DESKTOP_COMPARE_SETUP_DIFF = "İki kolun talimatı ve araç şeması farklı"
DESKTOP_COMPARE_BETTER = "Bu satırda daha iyi"
DESKTOP_COMPARE_ARM_A = "A · şimdiki ayar"
DESKTOP_COMPARE_ARM_B = "B · değiştirilen ayar"
DESKTOP_COMPARE_ONLY_A = "Yalnız A'da açık"
DESKTOP_COMPARE_ONLY_B = "Yalnız B'de açık"
DESKTOP_COMPARE_STATES = {
    "waiting": "Hazırlanıyor",
    "running": "Çalışıyor",
    "done": "Bitti",
    "stopped": "Durduruldu",
    "error": "Başlamadı",
}
DESKTOP_COMPARE_ROWS = {
    "steps": "Model çağrısı",
    "tools": "Araç çağrısı",
    "tokens": "Token",
    "cost": "Maliyet",
    "seconds": "Süre (sn)",
    "files": "Değişen dosya",
    "check": "Kontrol",
}
DESKTOP_COMPARE_CHECK_PASSED = "Geçti"
DESKTOP_COMPARE_CHECK_FAILED = "Kaldı"
DESKTOP_COMPARE_CHECK_TIMEOUT = "Kontrol zamanında bitmedi"
DESKTOP_COMPARE_ANSWER = "Son cevap"
DESKTOP_COMPARE_FILES = "Değişen dosyalar"
DESKTOP_COMPARE_TOO_LARGE = (
    "Proje kopyalanamayacak kadar büyük (100 MB üstü, derleme klasörleri sayılmaz)"
)
DESKTOP_COMPARE_BUSY = "Başka bir karşılaştırma sürüyor"
DESKTOP_COMPARE_TASK_RUNNING = "Oturumda görev sürerken karşılaştırma başlamaz"
DESKTOP_COMPARE_UNAVAILABLE = "Bu pencerede karşılaştırma kullanılamıyor"
DESKTOP_COMPARE_NO_TASK = "Görev boş"
DESKTOP_COMPARE_UNKNOWN_LAYER = "Bilinmeyen katman"
DESKTOP_PALETTE_PLACEHOLDER = "Oturum, sayfa ya da işlem ara"
DESKTOP_PALETTE_TITLE = "Komut paleti"
DESKTOP_PALETTE_TIP = "Komut paleti (Ctrl+P)"
DESKTOP_SETTINGS_TIP = "Ayarlar (Ctrl+,)"
DESKTOP_PALETTE_EMPTY = "Sonuç yok"
DESKTOP_PALETTE_ACTIONS = "İşlemler"
DESKTOP_PALETTE_PAGES = "Sayfalar"
DESKTOP_PALETTE_VIEWS = "Bu oturumda"
DESKTOP_PALETTE_SESSIONS = "Oturumlar"
DESKTOP_NOTIFY_TITLE = "Bildirimler"
DESKTOP_NOTIFY_NOTE = (
    "Pencere arkadayken görev bitince ya da izin beklerken masaüstü bildirimi gelir."
)
DESKTOP_NOTIFY_ON = "Bildirim gönder"
DESKTOP_NOTIFY_DONE = "Bitti"
DESKTOP_NOTIFY_WAITING = "Seni bekliyor"
DESKTOP_SPLIT_OPEN = "Yan yana göster"
DESKTOP_SPLIT_CLOSE = "Yan paneli kapat"
DESKTOP_SPLIT_PICK = "Yan panel"
DESKTOP_VIEW_TIMELINE = "Çizelge"
DESKTOP_TIMELINE_TITLE = "Oturumun görevleri"
DESKTOP_TIMELINE_NOTE = (
    "Her görevden önce klasörün anlık görüntüsü alınır. Bir göreve dönersen klasör o görev "
    "başlamadan önceki hâline gelir, o görev ve sonrakiler çizelgeden kalkar."
)
DESKTOP_TIMELINE_EMPTY = "Çizelge boş"
DESKTOP_TIMELINE_EMPTY_TEXT = "Bir görev başlatınca burada görünür."
DESKTOP_TIMELINE_OFF = "Bu oturumda geri alma kapalı"
DESKTOP_TIMELINE_NO_FILES = "Dosyaya dokunmadı"
DESKTOP_TIMELINE_LATEST = "Son görev"
DESKTOP_TIMELINE_RESTORE = "Bu görevden önceki hâle dön"
DESKTOP_TIMELINE_RESTORE_YES = "Geri dön"
DESKTOP_TIMELINE_RESTORE_TITLE = "Klasör geri dönsün mü?"
DESKTOP_TIMELINE_RESTORE_PROBLEMS = {
    "missing": "Bu oturumun önceki çizelgesi bulunamadı, yeni görevlerden başlıyor.",
    "corrupt": "Önceki çizelge okunamadı, yeni görevlerden başlıyor.",
    "partial": "Önceki çizelgenin bazı görevleri kontrol deposunda yok, onlar atlandı.",
}
DESKTOP_TIMELINE_NOTHING = "Bu görev dosyaya dokunmamıştı, yalnız çizelgeden kalktı."
DESKTOP_TOKEN_UNIT = "token"
DESKTOP_METER_CONTEXT = "Bağlam"
DESKTOP_METER_TIP = (
    "Bağlam doluluğu, token, maliyet ve plan limiti. Ayrıntı için Kaput sekmesini aç."
)
DESKTOP_STEPS_TITLE = "Adım adım maliyet"
DESKTOP_STEPS_LAST = "Son adım"
DESKTOP_STEPS_NONE = "Henüz adım maliyeti yok. Sağlayıcı sayı verince burada görünür."
DESKTOP_STEPS_TOKENS_NOTE = "Fiyat bilinmiyor, çizgi token sayısına göre."
DESKTOP_STEPS_PEAK = {"cost": "En pahalı adım", "tokens": "En çok token giden adım"}
DESKTOP_STEPS_BASIS = {"cost": "", "tokens": "token sayısı"}


def desktop_step_n(n: int) -> str:
    return f"{n}. adım"


def desktop_peak_text(basis: str, n: int, text: str) -> str:
    return f"{label_of(DESKTOP_STEPS_PEAK, basis)}: {desktop_step_n(n)} ({text})"


def desktop_ring_text(percent: float) -> str:
    share = "%1'den az" if 0 < percent < 1 else f"%{round(percent)}"
    return f"Ajanın aynı anda aklında tutabildiği yer: {share} dolu."


def desktop_context_short(used: int, window: int | None) -> str:
    """The context gauge in thousands of tokens: `47 / 200 bin`."""

    def thousands(tokens: int) -> str:
        if tokens < 10_000:
            return f"{tokens / 1000:.1f}".replace(".", ",").removesuffix(",0")
        return f"{round(tokens / 1000):,}".replace(",", ".")

    return f"{thousands(used)} / {thousands(window)} bin" if window else f"{thousands(used)} bin"


DESKTOP_INSIDE_TITLE = "Modele giden her şey"
DESKTOP_INSIDE_NOTE = (
    "Model her adımda bu talimat bölümlerini ve araç listesini görür. "
    "Token sayıları tahmindir (karakter sayısı bölü 4), sağlayıcının sayımı değildir."
)
DESKTOP_INSIDE_FIXED = "Sabit yük"
DESKTOP_INSIDE_FIXED_NOTE = "Talimat ve araç şemaları her adımda yeniden gider."
DESKTOP_INSIDE_CONTEXT = "Bağlam penceresi"
DESKTOP_INSIDE_CONTEXT_UNKNOWN = "Pencere boyutu bilinmiyor"
DESKTOP_INSIDE_ESTIMATED = "Sağlayıcı henüz saymadı, değer tahmindir."
DESKTOP_INSIDE_SECTIONS = "Talimat bölümleri"
DESKTOP_INSIDE_LAYERS = "Katmanlar"
DESKTOP_INSIDE_LAYERS_NOTE = (
    "Bir katmanı kapatınca onun talimatı ve araçları çıkar, sabit yük hemen değişir."
)
DESKTOP_INSIDE_TOOLS = "Araçlar"
DESKTOP_INSIDE_BUSY = "Görev sürerken katmanlar kilitli."
DESKTOP_LINK_CONNECTING = "Bağlanıyor…"
DESKTOP_LINK_LOST = "Bağlantı koptu. Uygulamayı yeniden aç."
DESKTOP_COMPOSER_HINT = "Enter gönderir, Shift+Enter yeni satır açar."
DESKTOP_QUEUED = "Sırada"
DESKTOP_QUEUED_TIP = "Ajan bunu sonraki adımında okur"
DESKTOP_QUEUED_HELD = "Gönderilmedi"
DESKTOP_QUEUED_HELD_TIP = "Görev yarıda kaldığı için bekliyor. Sonraki görevin ardından gider."
DESKTOP_QUEUED_EDIT = "Düzenle"
DESKTOP_QUEUED_EDIT_TIP = "Yazma kutusuna geri alır"
DESKTOP_QUESTION_PLACEHOLDER = "Cevabını yaz"
DESKTOP_ANSWER_SEND = "Cevapla"
DESKTOP_SESSION_GONE = "Bu oturum artık açık değil."
DESKTOP_SESSION_EMPTY_TITLE = "Yeni oturum"
DESKTOP_SESSION_EMPTY_TEXT = (
    "Ajana ne yapmasını istediğini yaz. Önce planı, sonra yaptıklarını burada görürsün."
)
DESKTOP_FOLDER_UP = "Üst klasör"
DESKTOP_PANEL_CONTEXT = "Bağlam"


def desktop_terminal_stop_text(command: str) -> str:
    return f"`{command}` durdurulur. Ajan işin çıktısını okumaya devam edebilir."


def desktop_job_state(running: bool, exit_code: int | None) -> str:
    if running:
        return DESKTOP_TERMINAL_STATE["running"]
    return f"çıkış kodu {exit_code}" if exit_code else DESKTOP_TERMINAL_STATE["ok"]


def desktop_memory_count(shown: int, total: int, truncated: bool) -> str:
    text = f"{total} not" if shown == total else f"{shown} / {total} not"
    return text + (" · ilk bin not gösteriliyor" if truncated else "")


def desktop_review_nav(count: int) -> str:
    return f"{DESKTOP_NAV_REVIEW} ({count})" if count else DESKTOP_NAV_REVIEW


def desktop_review_broken(reason: str) -> str:
    return f"Değişiklikler okunamadı: {reason}"


def desktop_reject_text(path: str) -> str:
    return f"`{path}` görevden önceki hâline döner. Bu işlem geri alınamaz."


def desktop_reject_hunk_text(path: str) -> str:
    return (
        f"`{path}` içindeki bu parça görevden önceki hâline döner. "
        "Dosyanın kalanına dokunulmaz. Bu işlem geri alınamaz."
    )


def desktop_reject_existed(path: str) -> str:
    return f"`{path}` silinmedi: görevden önce de vardı, yalnız yok sayılıyordu."


def desktop_reject_failed(reason: str) -> str:
    return f"Geri alınamadı: {reason}"


def desktop_files_count(count: int) -> str:
    return f"{count} dosya"


def desktop_tool_count(count: int) -> str:
    return f"{count} çağrı"


def desktop_file_marks(codes: str) -> str:
    return ", ".join(DESKTOP_FILE_MARKS[c] for c in codes if c in DESKTOP_FILE_MARKS)


def desktop_plan_progress(done: int, total: int) -> str:
    return f"{done}/{total} adım tamam"


def clock_suffix(clock: str, kind: str = "locative") -> str:
    """ "14:30" -> "14:30'da", "15:00" -> "15:00'te": the ending follows how the time is read
    (the minutes, or the hour on the hour)."""
    hour, _, minute = clock.partition(":")
    spoken = hour if not minute or int(minute) == 0 else minute
    return clock + number_suffix(str(int(spoken)), kind)


def desktop_resets(when: str) -> str:
    return f"{clock_suffix(when)} sıfırlanır"


def desktop_memory_line(action: str, summary: str) -> str:
    return f"{label_of(DESKTOP_MEMORY_ACTIONS, action)} · {summary}"


def desktop_restore_text(label: str, later: int) -> str:
    after = f" Sonrasındaki {later} görev de çizelgeden kalkar." if later else ""
    return (
        f"Klasör “{label}” görevi başlamadan önceki hâline döner.{after} "
        "Elle yaptığın değişiklikler de geri alınır."
    )


def desktop_restore_partial(label: str, files: int) -> str:
    return f"Klasör “{label}” görevinden önceki hâline tam dönmedi ({files} dosya döndü)."


def desktop_restore_done(label: str, files: int) -> str:
    return f"Klasör “{label}” görevinden önceki hâline döndü ({files} dosya)."


def not_restored_note(paths: Sequence[str]) -> str:
    """Added to `undo_note` and `restore_note` for the model; English, keep stable."""
    shown = ", ".join(f"`{p}`" for p in paths[:20])
    return f" These paths could NOT be put back and are unchanged: {shown}."


def restore_note(label: str, shown: str) -> str:
    """Note for the model on its next turn (appended to the next task); English, keep stable."""
    return (
        "[harness] The user rolled the project folder back to its state before the request "
        f'"{label}". '
        f"Every later change is gone. These files changed back: {shown}. "
        "Do not assume you remember their contents; read them again if needed."
    )


def desktop_tokens(count: int) -> str:
    return f"{count:,} token".replace(",", ".")


def desktop_head_breakdown(leader: int, crew: int) -> str:
    return f"Lider {leader} adım · Kadro {crew} adım"


def desktop_session_meta(when: str, turns: int) -> str:
    return f"{when} · {turns} görev"


# --- Editor chips and attachments ----------------------------------------------------------------
# One place for the chip shape: the regex matches exactly what the two functions produce.
CHIP_IMAGE = "Görsel"
CHIP_PASTE = "Yapıştırılan metin"
CHIP_PATTERN = rf"\[(?:{CHIP_IMAGE} \d+|{CHIP_PASTE} #\d+ · \d+ satır)\]"
ATTACH_FAILED_TITLE = "Görsel eklenemedi"


def chip_image(number: int) -> str:
    return f"[{CHIP_IMAGE} {number}]"


def chip_paste(number: int, lines: int) -> str:
    return f"[{CHIP_PASTE} #{number} · {lines} satır]"


def clipboard_image_name(number: int) -> str:
    return f"pano-{number}"


def attach_unsupported(name: str) -> str:
    return f"{name}: PNG, JPEG, GIF ya da WebP olmalı"


def attach_too_big(name: str, size: str, limit: str) -> str:
    return f"{name}: {size} · sınır {limit}"


def attach_unreadable(name: str) -> str:
    return f"{name}: okunamadı"


# --- Live channel (other processes talk to this session) -----------------------------------------
LIVE_OPEN_FAILED = "Canlı kanal açılamadı"
LIVE_BAD_TOKEN = "Geçersiz belirteç"
LIVE_BAD_REQUEST = "Geçersiz istek"
LIVE_UNKNOWN_REQUEST = "Bilinmeyen istek"
LIVE_EMPTY_MESSAGE = "Mesaj boş"
LIVE_UNKNOWN_SENDER = "bilinmeyen"

# --- Watch server (plain-text answers a browser may show) ----------------------------------------
WATCH_NO_LOG = "Kayıt yok"
WATCH_NOT_FOUND = "Bulunamadı"


# --- /model advise ----------------------------------------
ADVISE_TITLE = "Model kanıt paneli"
ADVISE_USAGE = (
    "Kullanım: `/model advise` kanıt panelini gösterir. "
    "Taslak: `/model advise draft <rol> <sağlayıcı/model[#efor]>`, "
    "`/model advise draft clear`, `/model advise draft reset`, `/model advise compare`. "
    "Yazma: `/model advise apply` yalnız yan rolleri yazar. Ana model için "
    "`/model advise apply main`. "
    "LLM taslağı yalnız açık istekle: `/model advise --propose`. "
    "`--rules` aynı panelin diğer adıdır. `--yenile` benchmark karnesini tazeler."
)
ADVISE_ONLY_MAIN = (
    "Taslakta ana modelden başka rol yok. Düz `apply` ana modeli değiştirmez. "
    "Ana model için `/model advise apply main` kullan."
)
ADVISE_MAIN_NOT_SWITCHED = (
    "Ana model değişmedi. Ana modeli de yazmak için `/model advise apply main` kullan."
)
ADVISE_NO_DRAFT = (
    "Seçilmiş taslak yok. Önce `/model advise draft ...` ya da "
    "`/model advise draft reset` ile taslak oluştur."
)
ADVISE_EMPTY_DRAFT = (
    "Taslak boş. Önce `/model advise draft <rol> <sağlayıcı/model[#efor]>` ile rol ekle."
)
ADVISE_MAIN_NOT_SELECTED = (
    "Taslakta ana model yok. `/model advise draft main <sağlayıcı/model>` ile ekle."
)
ADVISE_STALE_PREVIEW = (
    "Girdiler ya da taslak değişti. Taze önizleme aşağıda, yazmak için yeniden uygula."
)
ADVISE_PANEL_NOTE = (
    "Ölçülen rol uyumu 0-100 puandır ve görev başarısı garantisi değildir. "
    "Bilinmeyen kanıt sıfır sayılmaz, bilinmeyen maliyet ücretsiz sayılmaz, "
    "okunamayan kota sınırsız ya da tükenmiş sayılmaz."
)
ADVISE_DRAFT_NOTE = "LLM taslağı yalnız taslaktır. Gerekçe ölçülmüş kanıt gibi sunulmaz."
ADVISE_STALE_LLM_DRAFT = (
    "Bu taslak önceki bir LLM çağrısından, yeni taslak çağrısı sonuç vermedi, bayat olabilir."
)
ADVISE_NO_LLM = "Bu panel LLM çağırmadı."
ADVISE_NO_LLM_RESULT = "Bu panel LLM sonucu kullanmadı, deterministik kanıt paneli gösteriliyor."
ADVISE_CHECK_LABELS = {
    "no_crew": "kayıtlı kadro yok",
    "check_passed": "check sorun bildirmedi",
    "incomplete": "taslak eksik, doğrulanamadı",
    "unverified": "kanıt eksik, doğrulanamadı",
    "policy_problems": "check sorun bildirdi",
}
ADVISE_ONLY_WARNINGS = "engel yok, denetçi için uyarı var"
ADVISE_SOURCE_LABELS = {
    "user": "kullanıcı taslağı",
    "current": "mevcut kadro",
    "llm": "LLM taslağı",
    "empty": "boş taslak",
}
ADVISE_ROLE_FACTS = {
    "training": "eğitimde kullanır",
    "not_included": "plan kademesinde yok",
    "exhausted": "kota yetersiz",
    "image_unknown": "görsel girdi bilinmiyor",
    "needs_image": "görsel girdi almıyor",
    "no_web": "web aracı yapılandırılmamış",
    "unavailable": "kullanılamıyor",
    "availability_unknown": "kullanılabilirlik bilinmiyor",
}
ADVISE_DEPENDENCY_LABELS = {
    "reviewer_family_same_as_leader": "denetçi liderle aynı aileden",
    "reviewer_family_same_as_worker": "denetçi işçiyle aynı aileden",
    "reviewer_family_same_as_leader_and_worker": "denetçi liderle ve işçiyle aynı aileden",
    "reviewer_family_independent": "denetçi ailesi bağımsız",
    "reviewer_missing": "denetçi seçilmedi",
    "main_fallback_missing": "ana model için başka sağlayıcıdan yedek yok",
    "fallback_required": "kota okunamıyor, başka sağlayıcıdan yedek gerekli",
    "fallback_same_provider": "yedek aynı sağlayıcıdan olamaz",
    "fallback_unknown": "yedek model bu anlık görüntüde yok",
    "fallback_invalid": "yedek adı geçersiz",
    "fallback_from_other_provider": "yedek başka sağlayıcıdan",
    "designer_unavailable": "görsel girdi alan tasarımcı adayı yok",
}
ADVISE_NOTHING_PANEL = "Bağlı sağlayıcı yok. `/connect` ile bir plan ya da anahtar ekle."
ADVISE_NOTHING = "Bağlı sağlayıcı yok. `/connect` ile bir plan ya da anahtar ekle."
ADVISE_NO_LEADER = "Lider için uygun model yok."
ADVISE_NO_SIDE = "Yan işler için uygun model yok."
ADVISE_HEAD_ROLES = "Öneri"
ADVISE_HEAD_HARD = "Zor iş için elle seç"
ADVISE_HEAD_EXCLUDED = "Önerilmedi"
ADVISE_HOW = (
    "Uygula: `/model advise --rules apply` (roller ve katmanları) · "
    "`/model advise --rules apply main` (ana model dahil)."
)
ADVISE_LAYER_OFF = (
    "Model rolleri ya da alt ajan katmanı kapalı, roller çalışmaz. "
    "`/model advise --rules apply` ikisini de açar."
)
ADVISE_LAYERS_FAILED = "Katmanlar açılamadı, hiçbir ayar yazılmadı"
ADVISE_HEAD_TRAINING = "İstemleri eğitimde kullanır, önerilmedi"
ADVISE_TRAINING_NOTE = "gönderdiklerin model eğitiminde kullanılır, istersen elle seç"
ADVISE_LIMITED_REGIONS = "her bölgede sunulmuyor"
ADVISE_UNLIMITED = "kota sınırı yok"
ADVISE_NOT_INCLUDED_NOTE = "plan kademene dahil değil"
ADVISE_MAIN_NO_LEADER = "Ana model değişmedi: lider için uygun model yok."
ADVISE_ROLE_LABELS = {"main": _ROLE_NAMES["main"], **ROLE_LABELS}
ADVISE_HEAD_UNPLANNED = "Planı bilinmeyen sağlayıcılar"
ADVISE_ORDER_SOURCES = {
    "settings": "senin ayarın",
    "plans_file": "senin plans.toml dosyan",
    "default": "varsayılan",
}
ADVISE_LOCAL_NOTE = "yerel model: maliyetsiz, kota yok"
ADVISE_PROBLEMS_HEAD = "Ayar sorunları (yok sayıldı)"
ADVISE_HEAD_UNVERIFIED = "Kotası bilinmiyor, önerilmedi"
ADVISE_UNVERIFIED_NOTE = "kota payı bilinmiyor, istersen elle seç"


def advise_order_note(order: tuple[str, ...], source: str) -> str:
    where = ADVISE_ORDER_SOURCES.get(source, source)
    return f"lider sırası: {' > '.join(order)} ({where})"


def advise_unplanned(item: "Unplanned") -> str:
    how = {
        "no_list": (
            f"kademe bilinmiyor · liste alınamadı, kademeleri `plans.toml` içinde "
            f"`{item.key}` ile tanımla"
        ),
        "no_prices": (
            f"sunduğu modellerin fiyatı katalogda yok, kademeleri `plans.toml` içinde "
            f"`{item.key}` ile tanımla"
        ),
        "local_off": f"yerel sağlayıcı, yan rollere kapalı, açmak için ayarlarda `{item.key}`",
    }[item.reason]
    return f"- `{item.provider}` · {how}"


def advise_stale(note: "StaleNote") -> str:
    age = "" if note.age_days is None else f" ({note.age_days} gün eski)"
    why = f" [{note.problem}]" if note.problem else ""
    if note.source == "cache":
        return f"fiyat ve bağlam verisi eski{age}: katalog alınamadı, son önbellek kullanıldı{why}"
    return f"fiyat verisi yerleşik yedek tablodan{age}: katalog hiç alınamadı{why}"


WINDOW_NAMES = {"5 saat": "5 saatlik pencere", "hafta": "haftalık pencere", "ay": "aylık pencere"}
WINDOW_OF = {
    "5 saat": "5 saatlik pencerenin",
    "hafta": "haftalık pencerenin",
    "ay": "aylık pencerenin",
}
QUOTA_UNKNOWN_SHORT = "kota bilinmiyor"
QUOTA_UNKNOWN_CHATGPT = "kota bilinmiyor: ChatGPT girişi plan kotasını bildirmiyor"
GATE_NOT_APPLIED = "kapı uygulanmadı: plan kapasitesi bilinmiyor"
GATE_MARK_REFUSED = "kapıdan geçmezdi"
ADVISE_APPLY_NOTHING = "Uygulanacak öneri yok."
ADVISE_SAVE_FAILED = "Ayar yazılamadı"
ADVISE_SWITCH_FAILED = "Ana model değişmedi, hiçbir ayar yazılmadı"
LIST_PRICE_NOTE = "liste fiyatı"
SUBSCRIPTION_NOTE = "abonelikte faturalanmaz"
CHATGPT_PLAN_SOURCES = {"settings": "ayar", "token": "giriş belirteci"}


def advise_sources(date: str) -> str:
    return (
        f"Kaynak etiketleri: ölçüm (bu oturumun görevleri), sağlayıcı (canlı yanıt), "
        f"belge (OpenCode Go belgeleri, models.dev, DeepSeek fiyat sayfası, {date}), "
        f"tahmin (referans görev), bilinmiyor."
    )


def _window_name(label: str) -> str:
    return WINDOW_NAMES.get(label, f"{label} penceresi")


def _ratio(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else decimal(value)


def _stamp(moment: datetime) -> str:
    """Local time with the UTC time beside it: rules like DeepSeek's peak hours are in UTC."""
    local = moment.astimezone()
    utc = moment.astimezone(UTC)
    return f"{local:%H:%M} (UTC {utc:%H:%M})"


def advise_reason(reason: gate.Reason, verdict: gate.Verdict, *, lead: bool = True) -> str:
    cap = verdict.capacity
    match reason.kind:
        case "window":
            month = ""
            if lead and cap is not None and cap.month_pct is not None:
                month = f"tek görev ≈ aylık {percent(cap.month_pct)} {tag(cap.source)}, "
            elif lead:
                month = "tek görev "
            area = WINDOW_OF.get(reason.window, f"{reason.window} penceresinin")
            return (
                f"{month}{area} {with_suffix(percent(reason.value))} (eşik {percent(reason.limit)})"
            )
        case "unknown":
            return (
                f"kota bilinmiyor ve tek görev ≈ aylık {percent(reason.value)} "
                f"(bilinmeyende en çok {percent(reason.limit)})"
            )
        case "leader":
            return (
                f"ay sonuna ~{reason.value:.0f} görev kalır (lider için en az {reason.limit:.0f})"
            )
        case "deprecated":
            return "kullanımdan kalkmış"
        case "superseded":
            what = "kota payı" if cap else "fiyatı"
            return (
                f"aynı hatta daha yeni {reason.by} var ({reason.released}), "
                f"{what} ~{_ratio(reason.ratio)}× daha düşük {tag('docs')}"
            )


def reasons_text(verdict: gate.Verdict) -> str:
    parts: list[str] = []
    seen_window = False
    for r in verdict.reasons:
        parts.append(advise_reason(r, verdict, lead=not seen_window))
        seen_window = seen_window or r.kind == "window"
    return ", ".join(parts)


def gate_refused(label: str, verdict: gate.Verdict) -> str:
    """Role reason when the gate keeps a tier model out."""
    return f"{label} kapıdan geçmedi: {reasons_text(verdict)}"


def gate_marks(verdict: gate.Verdict) -> str:
    """Numbers next to an explicit choice; what the gate would have said."""
    parts: list[str] = []
    if verdict.capacity is not None:
        parts.append(capacity_numbers(verdict.capacity))
    if verdict.quota_unknown:
        parts.append(f"{QUOTA_UNKNOWN_SHORT} {tag('unknown')}")
    if verdict.reasons:
        parts.append(f"{GATE_MARK_REFUSED}: {reasons_text(verdict)}")
    return " · ".join(parts)


def advise_why(item: "RoleAdvice", plan: tuple[str, str] | None = None) -> str:
    cap = item.verdict.capacity
    parts: list[str] = []
    if item.free:
        return ADVISE_LOCAL_NOTE
    if cap is not None:
        parts.append(capacity_numbers(cap))
    elif item.list_usd is not None:
        note = (
            f"{LIST_PRICE_NOTE}, {SUBSCRIPTION_NOTE}"
            if item.target.provider == "chatgpt"
            else LIST_PRICE_NOTE
        )
        parts.append(f"referans görev ≈ ${item.list_usd:.2f} {tag('estimate')} ({note})")
    if item.peak:
        parts.append(f"zirve saati {item.factor:g}× fiyat {tag('docs')}")
    if item.used is not None:
        parts.append(f"{_window_name(item.used_label)} %{item.used:.0f} dolu {tag('provider')}")
    else:
        chatgpt = item.target.provider == "chatgpt"
        unknown = QUOTA_UNKNOWN_CHATGPT if chatgpt else QUOTA_UNKNOWN_SHORT
        parts.append(f"{unknown} {tag('unknown')}")
    if item.verdict.capacity is None and item.role == "main":
        parts.append(GATE_NOT_APPLIED)
    if item.unlimited:
        parts.append(f"{ADVISE_UNLIMITED} {tag('provider')}")
    if item.limited_regions:
        parts.append(f"{ADVISE_LIMITED_REGIONS} {tag('provider')}")
    if plan is not None and item.target.provider == "chatgpt":
        kind = CHATGPT_PLAN_SOURCES.get(plan[1], plan[1])
        parts.append(f"ChatGPT {plan[0].capitalize()} planı ({kind})")
    return " · ".join(parts)


def advise_panel(advice: "Advice", when: datetime, layer_on: bool) -> str:
    lines = [
        f"{when.astimezone():%d.%m} {_stamp(when)}",
        "",
        f"**{ADVISE_HEAD_ROLES}**",
    ]
    if advice.limited:
        lines[:0] = [advise_limited_note(i) for i in advice.limited] + [""]
    if not layer_on:
        lines[:0] = [f"{g.WARN} {ADVISE_LAYER_OFF}", ""]
    rows: list[tuple[str, RoleAdvice | None]] = [("main", advice.leader)]
    rows += [(role, advice.roles.get(role)) for role in SIDE_ROLES]
    for role, item in rows:
        label = ADVISE_ROLE_LABELS[role]
        if item is None:
            missing = ADVISE_NO_LEADER if role == "main" else ADVISE_NO_SIDE
            if role == "designer":
                missing = CREW_NO_DESIGNER
            lines.append(f"- {label}: {missing}")
        else:
            why = advise_why(item, advice.chatgpt_plan)
            if role == "main" and advice.leader_order:
                why += f" · {advise_order_note(advice.leader_order, advice.leader_order_source)}"
            lines.append(f"- {label} {g.CURRENT} `{item.label}` · {why}")
    if advice.peak is not None:
        flash = pricing.price_of("deepseek", "deepseek-flash")
        end = f"{_stamp(advice.peak.ends)} saatine kadar " if advice.peak.ends else ""
        prices = (
            f": flash ${flash.input * advice.peak.multiplier:.2f}/"
            f"${flash.output * advice.peak.multiplier:.2f} {tag('docs')}"
            if flash
            else ""
        )
        lines += [
            "",
            f"{g.WARN} DeepSeek API {end}zirve fiyatında{prices}, normalin "
            f"{advice.peak.multiplier:g} katı.",
        ]
    if advice.hard:
        lines += ["", f"**{ADVISE_HEAD_HARD}**"]
        lines += [f"- `{h.label}` · {advise_why(h, advice.chatgpt_plan)}" for h in advice.hard]
    if advice.excluded or advice.limited:
        lines += ["", f"**{ADVISE_HEAD_EXCLUDED}**"]
        lines += [f"- `{i.provider}` · {limit_held_line(i)}" for i in advice.limited]
        lines += [f"- `{v.label}` · {reasons_text(v)}" for v in advice.excluded]
    if advice.unplanned:
        lines += ["", f"**{ADVISE_HEAD_UNPLANNED}**"]
        lines += [advise_unplanned(u) for u in advice.unplanned]
    if advice.unverified:
        lines += ["", f"**{ADVISE_HEAD_UNVERIFIED}**"]
        notes = {"unknown": ADVISE_UNVERIFIED_NOTE, "not_included": ADVISE_NOT_INCLUDED_NOTE}
        lines += [f"- `{u.provider}/{u.model}` · {notes[u.reason]}" for u in advice.unverified]
    if advice.training:
        lines += ["", f"**{ADVISE_HEAD_TRAINING}**"]
        lines += [f"- `{label}` · {ADVISE_TRAINING_NOTE}" for label in advice.training]
    if advice.table_problems:
        lines += ["", f"**{ADVISE_PROBLEMS_HEAD}**"]
        lines += [f"- {p}" for p in advice.table_problems]
    lines += ["", advise_sources(str(advice.inputs["tables_dated"]))]
    if advice.stale is not None:
        lines.append(f"{g.WARN} {advise_stale(advice.stale)}")
    if advice.live_age is not None:
        lines.append(f"{g.WARN} {advise_live_stale(advice.live_age, advice.live_expired)}")
    lines.append(ADVISE_HOW)
    return "\n".join(lines)


def _advise_role(role: str) -> str:
    return ADVISE_ROLE_LABELS.get(role, role)


def _advise_fit(score: float | None) -> str:
    return "—" if score is None else f"{score:.0f}"


def _advise_cost_text(cost: Any) -> str:
    if cost.status != "known":
        return "bilinmiyor"
    band = cost.band if cost.band and cost.band != "unknown" else "fiyat biliniyor"
    if cost.band == "free":
        return "ücretsiz (yerel)" if cost.reference_task_usd == 0 else "ücretsiz"
    usd = cost.reference_task_usd
    price = f" (${usd:.2f}/referans görev)" if usd is not None else ""
    plan = f" · plan {cost.plan}" if cost.plan else ""
    return f"{band}{price}{plan}"


def _advise_quota_text(quota: Any) -> str:
    if quota.status == "unreadable":
        return "okunamıyor"
    if quota.status != "readable":
        return "bilinmiyor"
    if quota.unlimited is True:
        return "kota sınırı yok"
    parts: list[str] = []
    readable = [w for w in quota.windows if w.percent is not None]
    if readable:
        parts += [f"{w.label} %{w.percent:.0f} dolu" for w in readable]
    if quota.tasks_left:
        parts += [f"{k} ~{v} iş" for k, v in quota.tasks_left.items()]
    if quota.month_share_pct is not None:
        parts.append(f"görev başı ~%{quota.month_share_pct:g} pay")
    return ", ".join(parts) if parts else "okunabilir"


def _advise_fact_words(codes: Sequence[str]) -> str:
    return ", ".join(ADVISE_ROLE_FACTS.get(code, code) for code in codes)


def _advise_dependency_word(code: str) -> str:
    return ADVISE_DEPENDENCY_LABELS.get(code, code)


def advise_blocked(status: str, blockers: Sequence[str]) -> str:
    head = ADVISE_CHECK_LABELS.get(status, "bu taslak doğrulanamadı")
    details: list[str] = []
    for blocker in blockers:
        if blocker == "empty_draft":
            details.append("taslak boş")
        elif blocker == "draft_not_selected":
            details.append(
                "seçilmiş taslak yok, bu yalnız önizleme, yazmak için önce "
                "`/model advise draft ...` ya da `/model advise draft reset`"
            )
        elif blocker == "main_not_selected":
            details.append("ana model taslakta yok")
        elif blocker == "main_not_in_plain_apply":
            details.append(
                "taslakta yalnız ana model var; düz `apply` ana modeli yazmaz, "
                "`/model advise apply main` kullan"
            )
        else:
            details.append(blocker)
    return "\n".join([f"Yazılmadı: {head}.", *[f"- {d}" for d in details]])


def advise_tradeoff(item: Any) -> str:
    role = _advise_role(item.role)
    if item.kind == "role_fit":
        if not item.comparable:
            return f"{role}: role-fit karşılaştırılamıyor, kanıt eksik ya da kapsamlar farklı"
        delta = item.delta or 0.0
        word = "daha yüksek" if delta > 0 else "daha düşük" if delta < 0 else "aynı"
        scope = "model düzeyi" if item.scope == "model-level" else "efor düzeyi"
        sign = f"{delta:+g}"
        return (
            f"{role}: ölçülmüş role-fit {sign} puan {word} "
            f"({scope}, 0-100, görev başarısı garantisi değil)"
        )
    if item.kind == "cost":
        if not item.comparable:
            return f"{role}: maliyet bilinmiyor, ücretsiz sayılmaz"
        delta = item.delta or 0.0
        word = "daha yüksek" if delta > 0 else "daha düşük" if delta < 0 else "aynı"
        return f"{role}: maliyet {delta:+.2f}$ {word} (referans görev, garanti değil)"
    if item.kind == "quota":
        if not item.comparable:
            return f"{role}: kota okunamıyor, sınırsız ya da tükenmiş sayılmaz"
        delta = item.delta or 0.0
        word = "daha yüksek" if delta > 0 else "daha düşük" if delta < 0 else "aynı"
        return f"{role}: okunmuş kota kullanımı {delta:+g} puan {word}"
    if item.kind == "effort":
        return f"{role}: efor {item.before or 'varsayılan'} → {item.after or 'varsayılan'}"
    if item.kind == "family":
        return f"{role}: model ailesi {item.before} → {item.after}"
    return f"{role}: taslak üyeliği değişti"


def _advise_current_section(report: Any) -> list[str]:
    current = report.current
    lines = ["**Mevcut kadro**"]
    if not current.crew_exists():
        lines.append("- Kayıtlı kadro yok. Taslak boş başlar, roller kendiliğinden doldurulmaz.")
    shown = 0
    for role in ("main", "worker", "researcher", "designer", "reviewer"):
        label = current.roles.get(role)
        if not label:
            continue
        if role == "main" and not current.crew_exists():
            lines.append(f"- Ana model: `{label}`")
            shown += 1
            continue
        shown += 1
        spare = current.fallbacks.get(role)
        tail = f" · yedek `{spare}`" if spare else ""
        lines.append(f"- {_advise_role(role)}: `{label}`{tail}")
    if current.crew_exists() and shown == 0:
        lines.append("- Rol yok.")
    on = [label_of(LAYER_TITLES, layer) for layer, value in sorted(current.layers.items()) if value]
    lines.append(f"- Katmanlar: {', '.join(on) if on else 'kapalı'}")
    check = report.current_check
    lines.append(f"- check: {ADVISE_CHECK_LABELS.get(check.status, check.status)}")
    lines += [f"  - {problem}" for problem in check.problems]
    return lines


def _advise_alternatives_section(report: Any) -> list[str]:
    lines = ["", "**Rol alternatifleri**"]
    for role in ("main", "worker", "researcher", "designer", "reviewer"):
        evidence = report.roles.get(role)
        lines.append(f"**{_advise_role(role)}**")
        if evidence is None or not evidence.alternatives:
            lines.append("- Bağlı model yok.")
            continue
        for alt in evidence.alternatives:
            fit = _advise_fit(alt.role_fit)
            scope = {
                "model-level": "model düzeyi",
                "effort": "efor düzeyi",
                "missing": "kanıt yok",
            }.get(alt.effort_scope, alt.effort_scope)
            proof = f"ölçülmüş ({scope})" if alt.evidence_status == "measured" else "kanıt yok"
            if alt.effort_scope == "model-level":
                proof = "ölçülmüş, model düzeyi"
            efforts = ", ".join(alt.efforts) if alt.efforts else "yok"
            bits = [
                f"uyum {fit}",
                proof,
                f"maliyet {_advise_cost_text(alt.cost)}",
                f"kota {_advise_quota_text(alt.quota)}",
                f"efor {efforts}",
            ]
            if alt.core_score is not None:
                bits.append(f"çekirdek {alt.core_score:.0f}")
            if alt.availability != "available":
                word = "kullanılamıyor" if alt.availability == "unavailable" else "durum bilinmiyor"
                code = f" ({alt.availability_code})" if alt.availability_code else ""
                bits.append(f"{word}{code}")
            notes: list[str] = []
            if alt.refusal_code:
                notes.append(f"rol engeli: {_advise_fact_words([alt.refusal_code])}")
            if alt.role_facts and not alt.refusal_code:
                notes.append(_advise_fact_words(alt.role_facts))
            if alt.training:
                notes.append("eğitimde kullanır")
            if alt.limited_regions:
                notes.append("her bölgede yok")
            if alt.inputs is None:
                notes.append("girdi bilinmiyor")
            elif "image" in alt.inputs:
                notes.append("görsel alır")
            if alt.dependencies:
                notes += [_advise_dependency_word(d.code) for d in alt.dependencies]
            marker = " · şu an" if evidence.current == alt.label else ""
            tail = f" · {' · '.join(notes)}" if notes else ""
            lines.append(f"- `{alt.label}` · {' · '.join(bits)}{marker}{tail}")
    lines += ["", ADVISE_PANEL_NOTE]
    return lines


def _advise_draft_section(
    evaluation: Any, draft: Any, selected: bool, *, error: str = ""
) -> list[str]:
    lines = ["", "**Taslak değerlendirmesi**"]
    source = ADVISE_SOURCE_LABELS.get(draft.source, draft.source)
    state = "seçilmiş taslak" if selected else "henüz seçilmedi, önizleme"
    lines.append(f"- Kaynak: {source} · {state}")
    if draft.source == "llm":
        lines.append(f"- {ADVISE_DRAFT_NOTE}")
        if error:
            lines.append(f"- {ADVISE_STALE_LLM_DRAFT}")
    if not draft.roles:
        lines.append("- Taslak boş. Rol eklemek için `draft <rol> <sağlayıcı/model[#efor]>`.")
    for role in ("main", "worker", "researcher", "designer", "reviewer"):
        chosen = evaluation.roles.get(role)
        if chosen is None:
            continue
        scope = {
            "model-level": "model düzeyi",
            "effort": "efor düzeyi",
            "missing": "kanıt yok",
        }.get(chosen.effort_scope, chosen.effort_scope)
        proof = f"ölçülmüş, {scope}" if chosen.role_fit is not None else "kanıt yok"
        parts = [
            f"uyum {_advise_fit(chosen.role_fit)}",
            proof,
            f"maliyet {_advise_cost_text(chosen.cost)}",
            f"kota {_advise_quota_text(chosen.quota)}",
        ]
        if chosen.target.effort and not chosen.effort_measured:
            parts.append("efor ölçümü ayrı değil")
        if chosen.role_facts:
            parts.append(f"rol engeli: {_advise_fact_words(chosen.role_facts)}")
        lines.append(f"- {_advise_role(role)}: `{chosen.target.label}` · " + " · ".join(parts))
    if not draft.roles:
        pass
    else:
        omitted = [
            _advise_role(role) for role in evaluation.missing_roles if role not in draft.roles
        ]
        if omitted:
            lines.append(f"- Seçilmemiş roller: {', '.join(omitted)}")
    check, warnings = evaluation.check, evaluation.preview.warnings
    blocking = [problem for problem in check.problems if problem not in warnings]
    if warnings and not blocking:
        lines.append(f"- check: {ADVISE_ONLY_WARNINGS}")
    else:
        lines.append(f"- check: {ADVISE_CHECK_LABELS.get(check.status, check.status)}")
    lines += [f"  - {problem}" for problem in blocking]
    if warnings:
        lines.append(f"- {DESKTOP_ADVISE_HEADS_UP}:")
        lines += [f"  - {advise_warning(problem)[2]}" for problem in warnings]
    changed = [change for change in evaluation.diff.changes if change.kind != "unchanged"]
    if changed:
        lines.append("- Değişen roller:")
        for change in changed:
            before = f"`{change.before}`" if change.before else "yok"
            after = f"`{change.after}`" if change.after else "yok"
            word = {"added": "eklendi", "removed": "çıkarıldı", "changed": "değişti"}[change.kind]
            lines.append(f"  - {_advise_role(change.role)}: {before} → {after} ({word})")
    else:
        lines.append("- Mevcut kadroyla rol farkı yok.")
    fb_changed = [
        change for change in evaluation.diff.fallback_changes if change.kind != "unchanged"
    ]
    if fb_changed:
        lines.append("- Değişen yedekler:")
        for change in fb_changed:
            before = f"`{change.before}`" if change.before else "yok"
            after = f"`{change.after}`" if change.after else "yok"
            lines.append(f"  - {_advise_role(change.role)}: {before} → {after}")
    for tradeoff in evaluation.tradeoffs:
        lines.append(f"- {advise_tradeoff(tradeoff)}")
    if evaluation.dependencies:
        lines.append("- Kadrolar arası bağımlılıklar:")
        lines += [
            f"  - {_advise_role(dep.role)}: {_advise_dependency_word(dep.code)}"
            for dep in evaluation.dependencies
        ]
    return lines


def _advise_preview_section(evaluation: Any, selected: bool) -> list[str]:
    preview = evaluation.preview
    lines = ["", "**Uygulama önizlemesi**"]
    if preview.selected_roles:
        roles = ", ".join(
            f"{_advise_role(role)} `{label}`" for role, label in preview.selected_roles.items()
        )
    else:
        roles = "rol yok"
    lines.append(f"- Yazılacak roller: {roles}")
    if preview.main:
        lines.append(f"- Ana model (`apply main`): `{preview.main}`")
    elif preview.draft_main:
        lines.append(
            f"- Ana model: taslakta `{preview.draft_main}` var; düz `apply` ana modeli "
            "değiştirmez, `apply main` yazar."
        )
    else:
        lines.append("- Ana model: değişmiyor")
    if preview.fallbacks:
        spares = ", ".join(
            f"{_advise_role(role)} `{label}`" for role, label in preview.fallbacks.items()
        )
    else:
        spares = "yedek yok"
    lines.append(f"- Yedekler: {spares}")
    if preview.layers_to_open:
        opened = ", ".join(label_of(LAYER_TITLES, layer) for layer in preview.layers_to_open)
    else:
        opened = "yeni katman yok"
    lines.append(f"- Açılacak katmanlar: {opened}")
    if preview.can_apply and selected:
        lines.append("- Durum: uygulanabilir, yazmak için `/model advise apply`.")
    else:
        blockers = preview.blockers or ("draft_not_selected",)
        lines.append(f"- Durum: {advise_blocked(evaluation.check.status, blockers)}")
    return lines


def advise_evidence_panel(
    report: Any,
    draft: Any,
    evaluation: Any,
    *,
    selected: bool = False,
    error: str = "",
    llm_attempted: bool = False,
) -> str:
    """Four-section deterministic evidence panel (current, alternatives, draft, preview)."""
    lines: list[str] = [f"**{ADVISE_TITLE}**"]
    if error:
        lines += ["", f"{g.WARN} {error}"]
    meta = report.metadata
    source_bits = [
        f"kanıt {meta.capability_source or 'bilinmiyor'}",
        meta.capability_version or "sürüm bilinmiyor",
        meta.capability_date or "tarih bilinmiyor",
        f"fiyat {meta.price_source or 'bilinmiyor'}",
        meta.price_date or "tarih bilinmiyor",
    ]
    lines += ["", "Kaynak: " + " · ".join(source_bits)]
    lines += [""]
    lines += _advise_current_section(report)
    lines += _advise_alternatives_section(report)
    lines += _advise_draft_section(evaluation, draft, selected, error=error)
    lines += _advise_preview_section(evaluation, selected)
    if draft.source != "llm" or (llm_attempted and error):
        lines += ["", ADVISE_NO_LLM_RESULT if llm_attempted else ADVISE_NO_LLM]
    return "\n".join(lines)


# Kadro page: who has which job, the measured alternatives, and a draft to apply.
DESKTOP_ADVISE_ALONE = "Kadro yok. Şu an her işi lider tek başına yapıyor."
DESKTOP_ADVISE_SAVED = "Kayıtlı kadron kapalı. Şu an her işi lider tek başına yapıyor."
DESKTOP_ADVISE_HOW = "Bir rol seç, modelleri karşılaştır, istediğini taslağa koy."
DESKTOP_ADVISE_READING = "Modeller ve kotalar okunuyor"
DESKTOP_ADVISE_ROLES = "Kim ne yapıyor"
DESKTOP_ADVISE_NOBODY = "kimse yok, işi lider yapıyor"
DESKTOP_ADVISE_CLOSED = "kadro kapalı"
DESKTOP_ADVISE_SHARED = "yan işlerin ortak modeli"
DESKTOP_ADVISE_REMOVED = "kadrodan çıkıyor"
DESKTOP_ADVISE_SLOT = "Ne seçiyorsun"
DESKTOP_ADVISE_SLOT_MODEL = "Asıl model"
DESKTOP_ADVISE_SLOT_SPARE = "Kota biterse"
DESKTOP_ADVISE_SPARE_FIRST = "Önce bu role bir model seç, sonra yedeğini seçebilirsin."
DESKTOP_ADVISE_SPARE_NOTE = "Yedek başka bir sağlayıcıdan olur, yalnız kota bitince devreye girer."
DESKTOP_ADVISE_SPARE_NONE = "Başka sağlayıcıda bağlı model yok."
DESKTOP_ADVISE_COLUMNS = {
    "fit": "Ölçülen uyum",
    "cost": "Örnek iş",
    "quota": "Kota",
    "context": "Bağlam",
}
DESKTOP_ADVISE_COLUMN_TIPS = {
    "fit": "Bu role yakın ölçümlerden 0-100 puan. Görev başarısı garantisi değildir.",
    "cost": "Örnek bir işin liste fiyatı. Senin işin daha az ya da daha çok tutabilir.",
    "quota": "Sağlayıcıdan okunan plan kullanımı. İş başına pay, ayın planından bir işin aldığı.",
    "context": "Modelin bir seferde okuyabildiği token sayısı.",
}
DESKTOP_ADVISE_NOTE = (
    "Ölçülen uyum görev başarısı garantisi değildir. Sıra öneri değildir, seçim senin."
)
DESKTOP_ADVISE_IN_DRAFT = "taslakta"
DESKTOP_ADVISE_SHOW_UNFIT = "Uygun olmayanları göster"
DESKTOP_ADVISE_HIDE_UNFIT = "Uygun olmayanları gizle"
DESKTOP_ADVISE_REMOVE = "Kadrodan çıkar"
DESKTOP_ADVISE_REMOVE_SPARE = "Yedeği kaldır"
DESKTOP_ADVISE_DRAFT = "Taslak"
DESKTOP_ADVISE_DRAFT_NOTE = "Henüz hiçbir ayar yazılmadı."
DESKTOP_ADVISE_PROBLEMS = "Uygulamadan önce çözmen gerekenler"
DESKTOP_ADVISE_HEADS_UP = "Bilmen iyi olur, engel değil"
DESKTOP_ADVISE_WARNINGS = "Kadro kuralları bu lider için şunu söylüyor"
DESKTOP_ADVISE_WITH_MAIN = "Lideri de değiştir"
DESKTOP_ADVISE_MAIN_STAYS = "İşaretlemezsen lider aynı kalır."
DESKTOP_ADVISE_APPLY = "Kadroyu uygula"
DESKTOP_ADVISE_APPLY_MAIN = "Lideri değiştir"
DESKTOP_ADVISE_DISCARD = "Taslağı sil"
DESKTOP_ADVISE_FRESH = "Baştan kur"
DESKTOP_ADVISE_FRESH_TIP = "Taslakta yalnız şu anki lider kalır, diğer rolleri sen seçersin."
DESKTOP_ADVISE_ASK = "İstersen kadroyu bir modele de önertebilirsin. Bu, kotandan bir çağrı harcar."
DESKTOP_ADVISE_STALE = (
    "Kotalar ya da modeller bu arada değişti, bu yüzden hiçbir ayar yazılmadı. "
    "Güncel hali burada, uygunsa yeniden uygula."
)
DESKTOP_ADVISE_BLOCKED = "Hiçbir ayar yazılmadı. Önce taslaktaki sorunları çöz."
DESKTOP_ADVISE_EMPTY = "Taslak boş. Önce bir role model seç."
DESKTOP_ADVISE_UNKNOWN = "bilinmiyor"
DESKTOP_ADVISE_UNMEASURED = "ölçülmemiş"
DESKTOP_ADVISE_UNREADABLE = "okunamıyor"

_ADVISE_REFUSALS = (  # how the verifier says it -> the role fact it means
    ("not part of the user's plan", "not_included"),
    ("under ", "exhausted"),
    ("trains on prompts", "training"),
    ("no image input", "needs_image"),
    ("image input unknown", "image_unknown"),
    ("no web", "no_web"),
)


def _advise_usd(value: float) -> str:
    text = f"{value:.2f}" if value >= 0.01 or value == 0 else f"{value:.4f}"
    return "$" + text.replace(".", ",")


def desktop_advise_cost(cost: Mapping[str, Any]) -> str:
    if cost["status"] != "known" or cost["reference_task_usd"] is None:
        return DESKTOP_ADVISE_UNKNOWN
    return "ücretsiz" if cost["band"] == "free" else _advise_usd(cost["reference_task_usd"])


def desktop_advise_share(quota: Mapping[str, Any]) -> str:
    """What one task takes from the month's plan; empty when nobody says."""
    share = quota["month_share_pct"]
    return f"iş başına ~%{decimal(share, 1 if share >= 1 else 2)}" if share else ""


def desktop_advise_quota(quota: Mapping[str, Any]) -> tuple[str, str]:
    """(the word in the column, everything that was read)."""
    if quota["status"] == "unreadable":
        return DESKTOP_ADVISE_UNREADABLE, ""
    if quota["status"] != "readable":
        return DESKTOP_ADVISE_UNKNOWN, ""
    if quota["unlimited"] is True:
        return "sınır yok", ""
    full = [(w["label"], w["percent"]) for w in quota["windows"] if w["percent"] is not None]
    known = [f"{label} %{percent:.0f} dolu" for label, percent in full]
    left = sorted(quota["tasks_left"].items(), key=lambda item: item[1])
    known += [f"{label} ~{count} iş" for label, count in left]
    if left:
        short = f"~{left[0][1]} iş kaldı"
    elif full:
        short = f"%{max(percent for _, percent in full):.0f} dolu"
    else:
        short = DESKTOP_ADVISE_UNKNOWN
    return short, " · ".join(known)


def desktop_advise_context(tokens: int | None) -> str:
    if tokens is None:
        return DESKTOP_ADVISE_UNKNOWN
    if tokens >= 1_000_000:
        return f"{decimal(tokens / 1_000_000).removesuffix(',0')}M"
    return f"{tokens // 1000}K"


def desktop_advise_notes(
    facts: Sequence[str], dependencies: Sequence[str], *, regions: bool
) -> list[str]:
    """What speaks against a candidate, in the words of the evidence panel."""
    return [
        *(ADVISE_ROLE_FACTS.get(code, code) for code in facts),
        *(_advise_dependency_word(code) for code in dependencies),
        *(["her bölgede yok"] if regions else []),
    ]


def desktop_advise_delta(item: Mapping[str, Any]) -> str:
    """One difference to the model that has the role now; empty for what the page shows anyway."""
    before, after = item["before"], item["after"]
    if item["comparable"] and before == after:
        return ""
    match item["kind"]:
        case "role_fit":
            if not item["comparable"]:
                return "ölçülen uyum karşılaştırılamıyor"
            return f"ölçülen uyum {before:.0f} → {after:.0f}"
        case "cost":
            if not item["comparable"]:
                return "maliyet karşılaştırılamıyor"
            return f"örnek iş {_advise_usd(before)} → {_advise_usd(after)}"
        case "quota":
            if not item["comparable"]:
                return "kota karşılaştırılamıyor"
            return f"plan doluluğu %{before:.0f} → %{after:.0f}"
        case "effort":
            words = DESKTOP_CREW_EFFORTS
            old, new = (words.get(level or "", level) for level in (before, after))
            return f"düşünme {old} → {new}"
        case _:
            return ""


def advise_warning(problem: str) -> tuple[str, str, str]:
    """(role, "model" or "spare", sentence) for what the verifier holds against a reviewer the
    user may still choose."""
    head, _, rest = problem.partition(": ")
    spare = head.endswith(" fallback")
    role = head.removesuffix(" fallback")
    name = (
        f"{ROLE_CREW_LABELS.get(role, role)} yedeği" if spare else ROLE_CREW_LABELS.get(role, role)
    )
    still = "Yine de seçebilirsin."
    if rest.startswith("must be another model family"):
        if "leader and worker" in rest:
            whose = "liderin ya da işçinin ailesinden"
        else:
            whose = "liderle aynı aileden" if "leader" in rest else "işçiyle aynı aileden"
        text = f"{whose}, aynı hatayı ikisi de kaçırabilir. {still}"
    elif rest.startswith("reviewer is much weaker"):
        text = f"bu model işçiden zayıf görünüyor. {still}"
    elif rest.startswith("has no verified benchmark score"):
        text = f"bu modelin ölçümü yok, ne kadar iyi denetlediği bilinmiyor. {still}"
    else:
        text = "bu lider ve işçiyle bütün kurallara uyan bir aday yok."
    return role, "spare" if spare else "model", f"{name}: {text}"


def desktop_advise_problem(problem: str) -> tuple[str, str, str]:
    """(role, "model" or "spare": which choice solves it, sentence) for a problem the verifier
    names; its own words when it is a new one."""
    head, colon, rest = problem.partition(": ")
    role = head.removesuffix(" fallback").removesuffix(" yedeği")
    if not colon or role not in ROLE_CREW_LABELS:
        return "", "model", problem
    spare = head != role
    slot = "spare" if spare or "a fallback" in rest else "model"
    who = ROLE_CREW_LABELS[role]
    name = f"{who} yedeği" if spare else who
    model = re.search(r"[\w.-]+/[^\s')]+", rest)
    which = model.group(0).rstrip(":,") if model else ""
    if rest == "missing":
        text = "model seçilmedi"
    elif "is not an id from the list" in rest:
        text = f"{which} bağlı sağlayıcıların listesinde yok"
    elif "is not allowed" in rest:
        why = rest.partition("(")[2]
        fact = next((code for start, code in _ADVISE_REFUSALS if why.startswith(start)), "")
        text = f"{which} bu işe uygun değil" + (f", {ADVISE_ROLE_FACTS[fact]}" if fact else "")
    elif rest.startswith("effort of "):
        text = f"{which} seçtiğin düşünme düzeyini desteklemiyor"
    elif rest.startswith("a fallback from another provider"):
        text = "kota biterse yerine geçecek, başka sağlayıcıdan bir yedek seç"
    elif rest.startswith("a fallback is required"):
        text = "kotası okunamıyor, başka sağlayıcıdan bir yedek seç"
    elif rest.startswith("must be from another provider"):
        text = "asıl modelle aynı sağlayıcıdan olamaz"
    elif rest.startswith("must be another model family"):
        both = "leader and worker" in rest
        than = "liderden ve işçiden" if both else "liderden" if "leader" in rest else "işçiden"
        text = f"{than} farklı bir model ailesinden olmalı"
    elif rest.startswith("leader is weaker than worker"):
        text = "ortak ölçümlerde işçiden zayıf kalıyor"
    elif rest.startswith("leader is too far below"):
        text = "ortak ölçümü adaylardaki en yüksek ölçümün çok altında"
    elif "no verified benchmark score" in rest:
        text = "bu modelin ölçümü yok, ölçülmüş adaylar var"
    elif rest.startswith("a same-cost candidate"):
        text = f"aynı maliyette ölçülen uyumu daha yüksek bir aday var ({which})"
    elif rest.startswith("takes half the work"):
        text = f"işin yarısını yapar, uyumu yakın ve daha ucuz bir aday var ({which})"
    elif rest.startswith("reviewer is much weaker"):
        text = "ortak ölçümlerde işçiden çok zayıf kalıyor"
    elif rest.startswith("for your chosen leader and worker"):
        text = (
            "bu lider ve işçiyle uygun, bağımsız bir aday yok, "
            "denetçiyi çıkar ya da onları değiştir"
        )
    elif "kullanılabilirlik bilinmiyor" in rest:
        text = f"{which} şu an kullanılabilir mi bilinmiyor"
    elif "kullanılamıyor" in rest:
        text = f"{which} şu an kullanılamıyor"
    else:
        text = rest
    return role, slot, f"{name}: {text}."


def split_warning(text: str) -> tuple[str, str]:
    """Splits a leading warning line (`! ...`) off a window text so a front end can color it."""
    first, _, rest = text.partition("\n")
    if first.startswith(f"{g.WARN} "):
        return first, rest.lstrip("\n")
    return "", text


def advise_applied(roles: Mapping[str, str], main: str | None) -> str:
    done = ", ".join(f"{ADVISE_ROLE_LABELS[r]} {g.CURRENT} `{m}`" for r, m in roles.items())
    return f"Roller yazıldı: {done}" + (f". Ana model {g.CURRENT} `{main}`" if main else "")


def advise_live_stale(days: int, expired: bool) -> str:
    text = f"sağlayıcının plan verisi {days} gün önce alındı: liste yenilenemedi"
    return f"{text}, eski fiyatlar kullanılmadı" if expired else text


def advise_layers_opened(titles: Sequence[str]) -> str:
    return f"Katmanlar açıldı: {', '.join(titles)}"


def advise_summary(choice: str, leader: str, roles: Mapping[str, str]) -> str:
    """Log line of an advice: what was done, the leader and each role's model."""
    return f"öneri {choice} · lider {leader} · " + ", ".join(f"{r} {m}" for r, m in roles.items())


# --- /model advise --yenile (model scorecard) ----------------------------------------
SCORECARD_TITLE = "Model karnesi"
SCORECARD_FETCHING = "Benchmark sayfaları okunuyor"
SCORECARD_EXTRACTING = "Model karneyi çıkarıyor"
SCORECARD_VERIFYING = "Satırlar sayfa metniyle doğrulanıyor"
SCORECARD_EMPTY = "Doğrulanmış satır yok: sayfalarda adaylar bulunamadı."
SCORECARD_NO_CANDIDATES = "Karne için aday model yok. `/connect` ile bir sağlayıcı ekle."
SCORECARD_OFFLINE = "Sayfalar okunamadı, kayıtlı karne gösteriliyor"
SCORECARD_NO_CARD = "Sayfalar okunamadı ve kayıtlı karne yok"
SCORECARD_MODEL_FAILED = "Model karneyi çıkaramadı"
SCORECARD_MODEL_FAILED_NO_CARD = "Model karneyi çıkaramadı ve kayıtlı karne yok"
SCORECARD_NONE = "Kayıtlı karne yok. `openhood scorecard --refresh` ile oluştur."
SCORECARD_STALE = "Karne eski ya da eksik, `--refresh` ile tazele"
SCORECARD_HOW = "Karne danışmanın fiyat ve kota kararına girmez, yalnız kanıt olarak gösterilir."
SCORECARD_GENERAL = "genel endeks, kodlamaya özgü değil"
SCORECARD_UNVERIFIED = "model adı ya da skor sayfada birlikte geçmediği için atıldı"
SCORECARD_SKIPPED = "okunmadı"
SCORECARD_FAILED = "okunamadı"
SCORECARD_WHY_NOT = {
    "swe-bench": "4 MB'lık tek dosyada tüm tablo varyantları, en yeni kayıt 2026-02",
    "livecodebench": "tabloyu JavaScript çiziyor, ham veri soru başına ve 2025-04'te bitiyor",
    "aa-coding-agent-index": "grafiği JavaScript çiziyor, sayfa metninde model başına sayı yok",
}
SCORECARD_NO_MATCH = "adayların hiçbiri yok"
SCORECARD_NO_ROWS = "kayıtlı veri yok"


def _scorecard_value(score: "Score") -> str:
    shown = decimal(score.score, 2 if score.score != round(score.score, 1) else 1)
    return f"%{shown}" if score.unit == "percent" else shown


def _scorecard_note(score: "Score") -> str:
    parts = [score.agent] if score.agent else []
    parts.append(score.as_of if score.as_of_kind == "entry" else f"okundu {score.as_of}")
    if score.domain == "general":
        parts.append(SCORECARD_GENERAL)
    return ", ".join(parts)


def scorecard_panel(card: "Scorecard", notice: str = "") -> str:
    when = card.generated_at
    lines = [f"**{SCORECARD_TITLE}** · {when.astimezone():%d.%m} {_stamp(when)}"]
    if notice:
        lines += ["", f"{g.WARN} {notice}"]
    lines.append("")
    for label in card.candidates:
        provider, _, model = label.partition("/")
        found = card.lookup(provider, model)
        if not found:
            lines.append(f"- `{label}` · {SCORECARD_NO_ROWS}")
            continue
        shown = " · ".join(
            f"{s.benchmark} {_scorecard_value(s)} ({_scorecard_note(s)})" for s in found
        )
        lines.append(f"- `{label}` · {shown}")
    lines += ["", "**Kaynaklar**"]
    for src in card.sources:
        state = {
            "ok": f"{src.excerpt_chars} karakter okundu",
            "no_candidates": SCORECARD_NO_MATCH,
            "skipped": f"{SCORECARD_SKIPPED}: {SCORECARD_WHY_NOT.get(src.id, src.detail)}",
            "failed": f"{SCORECARD_FAILED}: {src.detail}",
        }.get(src.status, src.status)
        lines.append(f"- {src.id} · {state}")
    if card.dropped_total:
        lines += ["", f"{g.WARN} {card.dropped_total} satır doğrulanamadı: {SCORECARD_UNVERIFIED}."]
    lines += ["", SCORECARD_HOW]
    return "\n".join(lines)


def scorecard_notice(done: "Refresh") -> str:
    """The warning line above a card that is not the fresh result of this run."""
    if not done.error:
        return ""
    if done.failed == "model":
        return f"{SCORECARD_MODEL_FAILED}, kayıtlı karne gösteriliyor: {done.error}"
    if done.from_cache:
        return f"{SCORECARD_OFFLINE}: {done.error}"
    return done.error


def scorecard_failure(done: "Refresh") -> str:
    head = SCORECARD_MODEL_FAILED_NO_CARD if done.failed == "model" else SCORECARD_NO_CARD
    return f"{head}: {done.error}" if done.error else SCORECARD_EMPTY


def scorecard_cost(refresh: "Refresh") -> str:
    usage = refresh.usage
    tokens = (
        f"{usage.input_tokens or 0} girdi, {usage.output_tokens or 0} çıktı token"
        if usage
        else "çağrı yok"
    )
    cost = pricing.format_cost(refresh.cost_usd)
    if refresh.cost_usd is None:
        provider = str(refresh.event.get("extractor") or "").partition("/")[0]
        if plan_table.active().table.kind_of(provider) == "subscription":
            cost = SUBSCRIPTION_NOTE
    return f"Maliyet: {cost} ({tokens})"


def scorecard_summary(event: Mapping[str, Any]) -> str:
    return (
        f"karne yenilendi · {event.get('rows_verified', 0)} doğrulandı, "
        f"{event.get('rows_dropped', 0)} atıldı"
    )


def desktop_model_chip(label: str) -> str:
    return f"Model: {label}"


_MONTHS = (
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
)


def desktop_day(when: datetime, now: datetime | None = None) -> str:
    """bugün, dün, 12 Aralık; another year is named too."""
    now = now or datetime.now()
    days = (now.date() - when.date()).days
    if days in (0, 1):
        return "dün" if days else "bugün"
    year = f" {when.year}" if when.year != now.year else ""
    return f"{when.day} {_MONTHS[when.month - 1]}{year}"


def desktop_task_sub(reason: str | None, when: datetime, steps: int, files: int) -> str:
    """The second line of a task that ended: the day, then how it went."""
    if reason == "done":
        how = f"{files} dosya düzenlendi" if files else ""
    elif reason == "cancelled":
        how = f"{steps}. adımda sen durdurdun" if steps else "sen durdurdun"
    elif reason == "step_limit":
        how = "adım sınırına takıldı"
    else:
        how = "hatayla bitti" if reason == "error" else "yarım kaldı"
    return " · ".join(part for part in (desktop_day(when), how) if part)


def desktop_task_line(steps: int, harness: int, failed: int) -> str:
    """The step line of a task in words."""
    parts = [f"{steps} adım"]
    if harness:
        parts.append(f"harness {harness} adımda araya girdi")
    if failed:
        parts.append(f"{failed} adımda hata çıktı")
    return ", ".join(parts)


def desktop_step_now(step: int, status: str) -> str:
    return " · ".join(part for part in (f"adım {step}" if step else "", status) if part)


def desktop_waits_review(files: int) -> str:
    return f"{files} dosya bakmanı bekliyor"


def desktop_layers_on(count: int) -> str:
    return f"{count} katman açık"


def desktop_layers_now(count: int, added: Sequence[str], removed: Sequence[str], pack: str) -> str:
    """The sentence under the page title: how many are open and what differs from the product."""
    parts = [f"{STATUS_PACK} {pack}"] if pack else []
    parts += [*(f"+ {t}" for t in added), *(f"− {t}" for t in removed)]
    now = f"Şu an {desktop_layers_on(count)}"
    if not parts:
        return f"{now}, ürün varsayılanı."
    return f"{now}, ürün varsayılanından farkı: {', '.join(parts)}."


def desktop_layer_seen(tasks: int, hit: int, times: int) -> str:
    """How often a layer stepped in lately; "" when it never did (some layers leave no event)."""
    if not hit:
        return ""
    if tasks == 1:
        return "son görevde araya girdi"
    if hit == tasks:
        return f"son {tasks} görevin hepsinde araya girdi"
    return f"son {tasks} görevde {times} kez araya girdi"


def desktop_measured_line(tasks: int, runs: int, model: str) -> str:
    return f"{tasks} görev · kol başına {runs} koşu · {model} · %95 Wilson aralığı"


def desktop_measured_verdict(overlap: bool, better: bool) -> tuple[str, str]:
    """What the two ranges allow to say, and nothing more."""
    if overlap:
        return (
            "Başarı farkı kesin değil.",
            "İki aralık örtüşüyor, bu kadar koşuyla biri daha başarılı denemez.",
        )
    arm = "açıkken" if better else "kapalıyken"
    return ("Fark belirgin.", f"Aralıklar örtüşmüyor, katman {arm} daha çok görev geçti.")


DESKTOP_MEASURE_STEPS = "Ortalama adım"
DESKTOP_MEASURE_COST = "Görev başı maliyet"
DESKTOP_MEASURE_LIMIT = "Adım sınırına takılan koşu"


def desktop_run_outcome(passed: bool, reason: str, steps: int) -> str:
    said = "geçti" if passed else ("adım sınırı" if reason == "step_limit" else "kaldı")
    return f"{said}, {steps} adım"


def desktop_folder_meta(tasks: int, last: datetime | None) -> str:
    return f"{tasks} görev · son {desktop_day(last)}" if last else "henüz görev yok"


def desktop_git_line(branch: str, changed: int) -> str:
    shown = branch or DESKTOP_GIT_DETACHED
    return f"{shown} · {f'{changed} dosya değişti' if changed else DESKTOP_GIT_CLEAN}"


def desktop_more_files(count: int) -> str:
    return f"ve {count} dosya daha"


def desktop_decision(path: str, verdict: str, when: str) -> str:
    return f"{path}  ·  {label_of(DESKTOP_REVIEW_DECISIONS, verdict)} · {when}"


def desktop_diff_cut(shown: int, hidden: int) -> str:
    return f"Fark çok uzun: ilk {shown} satır gösteriliyor (+{hidden} satır)."


def desktop_review_decided(files: int, kept: int) -> str:
    """The foot of the review: how many of the changed files stay."""
    if kept == files:
        return f"{files} dosyanın hepsi kalıyor" if files > 1 else "Dosya kalıyor"
    if not kept:
        return f"{files} dosya karar bekliyor"
    return f"{files} dosyadan {kept} tanesi kalıyor"


def desktop_reject_rest_text(files: int, kept: int) -> str:
    safe = " Kalsın dediklerine dokunulmaz." if kept else ""
    return f"{files} dosya görevden önceki hâline döner.{safe} Bu işlem geri alınamaz."


def desktop_review_commands(ran: int, failed: int) -> str:
    """The commands of the last task by exit code; what they checked is not guessed."""
    if not failed:
        return f"{ran} komut çalıştı, hata yok"
    return f"{ran} komut çalıştı, {failed} tanesi hata koduyla bitti"


def desktop_harness_share(steps: int, touched: int) -> str:
    if not touched:
        return "Son görevde yalnız başta araya girdi."
    return f"Son görevin {steps} adımından {touched} tanesinde araya girdi."


def desktop_tokens_saved(tokens: int) -> str:
    return f"−{desktop_context_short(tokens, None)} token"


def desktop_custom_count(title: str, count: int) -> str:
    return f"{title} ({count})"


def desktop_custom_problems(count: int) -> str:
    return f"{count} kayıt okunamadı"


def desktop_instruction_size(name: str, chars: int) -> str:
    return f"{name} · {chars:,} karakter".replace(",", ".")


def desktop_hook_matcher(matcher: str) -> str:
    return matcher if matcher not in ("", "*") else DESKTOP_CUSTOM_ALL_TOOLS


def desktop_files_hidden(count: int) -> str:
    return f"… {count} dosya daha"


def desktop_commit(short: str, subject: str, author: str, when: str) -> str:
    return f"{short}  {subject}\n{author} · {when}"


def desktop_diff_toggle(open_now: bool, count: int) -> str:
    if open_now:
        return "Değişiklikleri gizle"
    return f"Değişiklikler ({count})" if count else "Değişiklikler"
