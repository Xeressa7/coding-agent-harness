"""Alt ajan için git worktree izolasyonu: `subagent_worktrees` katmanı açıkken her alt ajan
projenin köküyle aynı çalışma dizini yerine, aynı commit'ten açılmış ayrı bir worktree'de
çalışır — eşzamanlı alt ajanlar birbirinin dosyasına dokunmaz.

Projenin gerçek `.git`'i kullanılır (core/checkpoints.py'nin aksine: orada gölge bir depo
vardır, çünkü amaç projenin deposuna hiç dokunmadan anlık görüntü almaktır; burada amacın
kendisi gerçek commit geçmişinden bir çalışma ağacı açmak olduğu için gölge depo işe yaramaz).

Worktree'nin içindeki değişiklikler ana ağaca taşınmaz: alt ajan süreci bitince
`remove_worktree` worktree'yi değişiklikleriyle birlikte siler, geriye yalnız alt ajanın
metin cevabı kalır (bkz. `tools/subagent.py`'deki `AgentTool` dokümanı: zaten "cevap döner").

Her şey en iyi çaba: git yok, proje depo değil, henüz commit yoksa ya da herhangi bir git
hatası/zaman aşımı olursa `create_worktree` sessizce `None` döner, çağıran paylaşılan köke
düşer; `remove_worktree` hiçbir durumda raise etmez (alt ajanın arka plan toplayıcı
thread'inden çağrılır, orayı asla düşürmemeli)."""

import subprocess
import uuid
from hashlib import sha256
from pathlib import Path

WORKTREES_HOME = Path.home() / ".openhood" / "worktrees"
WORKTREE_TIMEOUT_SECONDS = 30
# core/checkpoints.py ile aynı bayraklar: bakım/CRLF dönüşümü araya girmesin.
_GIT_CONFIG = ("-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "-c", "gc.auto=0")


def _git(root: Path, *args: str) -> str | None:
    """root'ta bir git komutu çalıştırır; başarısızlıkta (git yok, zaman aşımı, hata çıkışı)
    None döner. stdout'u döner (başarıda)."""
    try:
        done = subprocess.run(
            ["git", *_GIT_CONFIG, *args],
            cwd=root,
            capture_output=True,
            timeout=WORKTREE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "replace")


def create_worktree(root: Path) -> Path | None:
    """root gerçek bir git deposuysa HEAD'in ayrı (detached) bir worktree'sini açar ve
    yolunu döner; depo değilse, henüz commit yoksa ya da bir git hatası olursa None döner."""
    root = root.resolve()
    if not (root / ".git").exists():
        return None
    _git(root, "worktree", "prune")  # önceki çökmeden kalan kayıtları temizle
    head = _git(root, "rev-parse", "HEAD")
    if head is None:
        return None
    key = sha256(str(root).lower().encode()).hexdigest()[:16]
    target = WORKTREES_HOME / key / uuid.uuid4().hex[:8]
    target.parent.mkdir(parents=True, exist_ok=True)
    if _git(root, "worktree", "add", "--detach", str(target), head.strip()) is None:
        return None
    return target


def remove_worktree(root: Path, worktree: Path) -> None:
    """En iyi çaba temizlik: worktree'yi (içindeki değişikliklerle, --force) kaldırır.
    Asla raise etmez."""
    _git(root.resolve(), "worktree", "remove", "--force", str(worktree))
    _git(root.resolve(), "worktree", "prune")
