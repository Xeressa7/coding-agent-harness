"""Footer line: its sections, their colors, and which drops first when it does not fit.

Pure functions (tested without the TUI). Output is Textual content markup: colors are theme
variables (`$success`, `$warning`, `$error`, `$text-muted`), so every theme maps them; no
color code here.

    model · effort | context bar %24 | $0.42 | limit %12 | folder branch

A section without data is not shown (no "—" placeholder). The permission mode shows as a badge
only when it is not the default. Drop order on narrow terminals: limit, project/branch, cost;
model, context and badge go last.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from textual.markup import escape

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.llm.limits import LimitWindow

BAR_CELLS = 8
WARN_AT = 60.0  # bu yüzdeden sonra uyarı rengi
DANGER_AT = 85.0  # bu yüzdeden sonra hata rengi
CONTEXT_WARN_AT = 70.0  # context fullness: warning color above, error color above the next
CONTEXT_DANGER_AT = 90.0
SHOW_RESET_AT = 80.0  # limit bu yüzdeyi geçince sıfırlanma saati de yazılır


@dataclass(frozen=True)
class Segment:
    priority: int  # büyük = daha önemli; sığmazsa küçükten başlayarak düşer
    markup: str
    width: int  # görünen karakter sayısı (işaretleme hariç)


def level(percent: float) -> str:
    """Yüzdenin renk değişkeni."""
    if percent >= DANGER_AT:
        return "$error"
    if percent >= WARN_AT:
        return "$warning"
    return "$success"


def context_level(percent: float) -> str:
    if percent > CONTEXT_DANGER_AT:
        return "$error"
    if percent > CONTEXT_WARN_AT:
        return "$warning"
    return "$success"


def compact(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}M".replace(".0M", "M")
    if tokens >= 1000:
        return f"{round(tokens / 1000)}k"
    return str(tokens)


def bar(percent: float) -> str:
    filled = min(BAR_CELLS, max(0, round(percent / 100 * BAR_CELLS)))
    return g.BAR_FULL * filled + g.BAR_EMPTY * (BAR_CELLS - filled)


def context_segment(used: int | None, window: int | None) -> Segment | None:
    """Bağlam doluluğu: pencere biliniyorsa çubuk + yüzde, bilinmiyorsa yalnız token."""
    if not used:
        return None
    if not window:
        text = f"{copy.ROW_CONTEXT} {compact(used)}"
        return Segment(80, f"[$text-muted]{copy.ROW_CONTEXT}[/] {compact(used)}", len(text))
    percent = 100 * used / window
    shown = f"%{percent:.0f}" if percent >= 1 else "%<1"
    color = context_level(percent)
    text = f"{copy.ROW_CONTEXT} {bar(percent)} {shown}"
    markup = f"[$text-muted]{copy.ROW_CONTEXT}[/] [{color}]{bar(percent)}[/] [{color}]{shown}[/]"
    return Segment(80, markup, len(text))


def limit_segment(windows: list[LimitWindow], now: datetime | None = None) -> Segment | None:
    """İlk iki limit penceresi; eşik aşılınca sıfırlanma saati de."""
    parts: list[tuple[str, str]] = []  # (düz metin, işaretleme)
    for window in windows[:2]:
        if window.percent is None:
            if window.detail:
                plain = f"{window.label} {window.detail}"
                parts.append((plain, f"[$text-muted]{window.label}[/] {escape(window.detail)}"))
            continue
        color = level(window.percent)
        value = f"%{window.percent:.0f}"
        plain = f"{window.label} {value}"
        markup = f"[$text-muted]{window.label}[/] [{color}]{value}[/]"
        if window.percent >= SHOW_RESET_AT and window.resets_at is not None:
            when = window.resets_at.astimezone(now.tzinfo if now else None).strftime("%H:%M")
            plain += f" → {when}"
            markup += f" [$text-muted]→ {when}[/]"
        parts.append((plain, markup))
    if not parts:
        return None
    plain = " · ".join(p for p, _ in parts)
    return Segment(30, " [$text-muted]·[/] ".join(m for _, m in parts), len(plain))


def git_branch(root: Path) -> str | None:
    """Projenin git dalı (alt süreç açmadan, .git/HEAD'den); dal yoksa ya da git yoksa None."""
    dot_git = root / ".git"
    try:
        if dot_git.is_file():  # worktree: "gitdir: <yol>"
            target = dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
            dot_git = (root / target).resolve()
        head = (dot_git / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    return head[len(prefix) :] if head.startswith(prefix) else None


def cost_segment(cost: float | None) -> Segment | None:
    """Session cost; hidden while no price is known."""
    if cost is None:
        return None
    text = f"${cost:.2f}" if cost >= 0.01 else f"${cost:.4f}"
    return Segment(70, f"[$text-muted]{text}[/]", len(text))


def segments(
    *,
    model: str,
    effort: str | None,
    folder: str,
    branch: str | None,
    context: Segment | None,
    limits: Segment | None,
    cost: Segment | None = None,
    bypass: bool = False,
) -> list[Segment]:
    model_text = model + (f" · {effort}" if effort else "")
    found: list[Segment] = []
    if bypass:  # a badge, only when the mode is not the default; it must stay visible
        found.append(
            Segment(
                95, f"[b $background on $warning] {copy.PERM_BYPASS} [/]", len(copy.PERM_BYPASS) + 2
            )
        )
    found.append(Segment(90, escape(model_text), len(model_text)))
    if context is not None:
        found.append(context)
    if cost is not None:
        found.append(cost)
    if limits is not None:
        found.append(limits)
    place = folder + (f" {g.BRANCH} {branch}" if branch else "")
    found.append(
        Segment(
            40,
            f"{escape(folder)}"
            + (f" [$text-muted]{g.BRANCH} {escape(branch)}[/]" if branch else ""),
            len(place),
        )
    )
    return found


def fit(found: list[Segment], width: int) -> tuple[str, int]:
    """Sığan bölümler sırasını koruyarak ayraçla birleşir → (işaretleme, görünen genişlik)."""
    separator = f" [$text-muted]{g.SEPARATOR}[/] "
    kept = list(found)

    def total(items: list[Segment]) -> int:
        return sum(s.width for s in items) + 3 * max(len(items) - 1, 0) + 1

    while kept and total(kept) > width:
        kept.remove(min(kept, key=lambda s: s.priority))
    return " " + separator.join(s.markup for s in kept), total(kept)
