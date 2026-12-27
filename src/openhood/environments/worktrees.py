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

import contextlib
import os
import shutil
import subprocess
import time
import uuid
from hashlib import sha256
from pathlib import Path

from openhood.environments.git import git_environment, git_program, safe_git_args

WORKTREES_HOME = Path.home() / ".openhood" / "worktrees"
WORKTREE_TIMEOUT_SECONDS = 30
# Çökmüş/öldürülmüş bir koşunun bıraktığı worktree bir hafta sonra süpürülür: canlı bir alt
# ajan dakikalarla ölçülür, haftalık yaşta bir klasör kesinlikle sahipsizdir.
STALE_AFTER_SECONDS = 7 * 24 * 3600
# core/checkpoints.py ile aynı bayraklar: bakım/CRLF dönüşümü araya girmesin.
_GIT_CONFIG = (
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.safecrlf=false",
    "-c",
    "gc.auto=0",
)


def _git(root: Path, *args: str) -> str | None:
    """root'ta bir git komutu çalıştırır; başarısızlıkta (git yok, zaman aşımı, hata çıkışı)
    None döner. stdout'u döner (başarıda)."""
    try:
        done = subprocess.run(
            [git_program(), *safe_git_args(root), *_GIT_CONFIG, *args],
            cwd=root,
            env=git_environment(),
            capture_output=True,
            timeout=WORKTREE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "replace")


def _private_dir(path: Path) -> None:
    """0700: worktree'de projenin kaynak kodu durur, umask 0755 bırakmasın."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):  # POSIX modu olmayan dosya sistemi
        path.chmod(0o700)


def _sweep_stale(root: Path, folder: Path) -> None:
    """Sahipsiz worktree klasörlerini süpürür, sonra git'e kalan kayıtları unutturur.

    `git worktree prune` yalnız *eksik dizinlerin* kaydını siler; çökmüş bir koşunun
    bıraktığı dolu klasörü asla silmez. Bu yüzden yaşlı klasörler burada silinir.
    """
    cutoff = time.time() - STALE_AFTER_SECONDS
    if folder.is_dir():
        for entry in folder.iterdir():
            try:
                if entry.is_dir() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue
    _git(root, "worktree", "prune")


def create_worktree(root: Path) -> Path | None:
    """root gerçek bir git deposuysa HEAD'in ayrı (detached) bir worktree'sini açar ve
    yolunu döner; depo değilse, henüz commit yoksa ya da bir git hatası olursa None döner."""
    root = root.resolve()
    if not (root / ".git").exists():
        return None
    # checkpoints/config ile aynı kural: Windows'ta harf duyarsız, POSIX'te birebir.
    key = sha256(os.path.normcase(str(root)).encode()).hexdigest()[:16]
    folder = WORKTREES_HOME / key
    try:
        _private_dir(WORKTREES_HOME)
        _private_dir(folder)
    except OSError:
        return None
    _sweep_stale(root, folder)
    head = _git(root, "rev-parse", "HEAD")
    if head is None:
        return None
    target = folder / uuid.uuid4().hex[:8]
    if _git(root, "worktree", "add", "--detach", str(target), head.strip()) is None:
        return None
    with contextlib.suppress(OSError):
        target.chmod(0o700)  # üst klasör 0700 olsa da worktree'nin kendisi de özel kalsın
    return target


def remove_worktree(root: Path, worktree: Path) -> None:
    """En iyi çaba temizlik: worktree'yi (içindeki değişikliklerle, --force) kaldırır.
    Asla raise etmez."""
    _git(root.resolve(), "worktree", "remove", "--force", str(worktree))
    _git(root.resolve(), "worktree", "prune")
