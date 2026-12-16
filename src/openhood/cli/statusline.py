"""The two quiet lines around the chat: top (project) and footer (model, context and cost).

Pure functions (tested without the TUI). Output is Textual content markup: colors are theme
variables (`$success`, `$warning`, `$error`, `$text-muted`), so every theme maps them; no
color code here.

    top:     folder, branch
    footer:  model · effort · context bar %24 · $0.42 · limit %12      / commands · ? help

A section without data is not shown (no "—" placeholder). The permission mode shows as a badge
only when it is not the default. Drop order on narrow terminals: limit, cost, the key hint;
context and badge go last.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from textual.content import Content

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.llm.limits import LimitWindow

if TYPE_CHECKING:
    from openhood.core.provider_limits import ProviderLimit

BAR_CELLS = 8
CONTEXT_PRIORITY = 80  # segments below this drop first on a narrow line
WARN_AT = 60.0  # bu yüzdeden sonra uyarı rengi
DANGER_AT = 85.0  # bu yüzdeden sonra hata rengi
CONTEXT_WARN_AT = 70.0  # context fullness: warning color above, error color above the next
CONTEXT_DANGER_AT = 90.0
MUTED = "$text-muted"
DOT = Content.assemble(" ", ("·", MUTED), " ")
MODEL_MAX = 28  # the model label is cut beyond this many cells
SHOW_RESET_AT = 80.0  # limit bu yüzdeyi geçince sıfırlanma saati de yazılır


@dataclass(frozen=True)
class Segment:
    priority: int  # büyük = daha önemli; sığmazsa küçükten başlayarak düşer
    content: Content
    width: int  # görünen karakter sayısı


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
        return f"{copy.decimal(tokens / 1_000_000)}M".replace(",0M", "M")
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
        return Segment(80, Content.assemble((text, MUTED)), len(text))
    percent = 100 * used / window
    shown = f"%{percent:.0f}" if percent >= 1 else "%<1"
    color = context_level(percent)
    if color == "$success":
        color = "$text-muted"  # quiet until the context fills up
    text = f"{copy.ROW_CONTEXT} {bar(percent)} {shown}"
    content = Content.assemble((copy.ROW_CONTEXT, MUTED), " ", (f"{bar(percent)} {shown}", color))
    return Segment(80, content, len(text))


def limit_segment(windows: list[LimitWindow], now: datetime | None = None) -> Segment | None:
    """İlk iki limit penceresi; eşik aşılınca sıfırlanma saati de."""
    parts: list[tuple[str, Content]] = []  # (plain text, styled)
    for window in windows[:2]:
        if window.percent is None:
            if window.detail:
                plain = f"{window.label} {window.detail}"
                parts.append((plain, Content.assemble((window.label, MUTED), " ", window.detail)))
            continue
        color = level(window.percent)
        value = f"%{window.percent:.0f}"
        plain = f"{window.label} {value}"
        content = Content.assemble((window.label, MUTED), " ", (value, color))
        if window.percent >= SHOW_RESET_AT and window.resets_at is not None:
            when = window.resets_at.astimezone(now.tzinfo if now else None).strftime("%H:%M")
            plain += f" → {when}"
            content += Content.assemble(" ", (f"→ {when}", MUTED))
        parts.append((plain, content))
    if not parts:
        return None
    plain = " · ".join(p for p, _ in parts)
    return Segment(30, DOT.join(c for _, c in parts), len(plain))


def limit_hit_segment(item: "ProviderLimit") -> Segment:
    """The main provider refused for a used-up allowance or balance: shown until it is open."""
    text = copy.statusline_limit(item)
    return Segment(90, Content.assemble((text, "$error")), len(text))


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
    return Segment(70, Content.assemble((text, MUTED)), len(text))


def top_line(*, folder: str, branch: str | None, width: int) -> Content:
    """Project and branch; the branch drops when the line does not fit."""
    branch_text = f" {g.BRANCH} {branch}" if branch else ""
    if branch_text and 1 + len(folder) + len(branch_text) > width:
        branch_text = ""
    return Content.assemble(" ", folder, (branch_text, MUTED))


def model_segment(model: str, effort: str | None) -> Segment:
    """Model and effort at the start of the footer; a long name is cut with an ellipsis."""
    text = model + (f" · {effort}" if effort else "")
    if len(text) > MODEL_MAX:
        text = text[: MODEL_MAX - 1] + g.ELLIPSIS
    return Segment(90, Content.assemble((text, MUTED)), len(text))


def footer_line(left: list[Segment], hint_width: int, width: int) -> tuple[Content, bool]:
    """Quiet footer sections joined by dots, and whether the key hint (on the right) fits.

    Segments with a lower priority than the context drop first, then the hint, then the rest."""
    kept = list(left)

    def body() -> int:
        return 2 + sum(s.width for s in kept) + 3 * max(len(kept) - 1, 0)

    for segment in sorted((s for s in kept if s.priority < CONTEXT_PRIORITY), key=_priority):
        if body() + hint_width + 2 <= width:
            break
        kept.remove(segment)
    show_hint = body() + hint_width + 2 <= width
    while kept and body() > width:
        kept.remove(min(kept, key=_priority))
    return " " + DOT.join(s.content for s in left if s in kept), show_hint


def _priority(segment: Segment) -> int:
    return segment.priority


def badge_segment() -> Segment:
    """The permission mode when it is not the default: it must stay visible."""
    return Segment(
        95,
        Content.assemble((f" {copy.PERM_BYPASS} ", "b $background on $warning")),
        len(copy.PERM_BYPASS) + 2,
    )
