"""Yapılandırma: model, adım limiti, token bütçesi, çalışma dizini (rapor Bölüm 6).

Değerler komut satırından ya da yapılandırma dosyasından gelir. API anahtarları
ayrı dosyadadır (llm/credentials.py); bu dosyada sır yoktur.
"""

import json
import re
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel

from openhood.core.anatomy import normalize_anatomy

OPENHOOD_HOME = Path.home() / ".openhood"
# Ürünün eski adı harness'tı; ayarlar, anahtarlar ve oturumlar ilk açılışta buradan taşınır.
LEGACY_HOME = Path.home() / ".harness"
DEFAULT_SETTINGS_PATH = OPENHOOD_HOME / "settings.json"
# Oturum kayıtları ajanın çalıştığı projeye değil buraya yazılır: harness misafirdir.
DEFAULT_SESSIONS_HOME = OPENHOOD_HOME / "sessions"
# Settings written before this revision may hold a former product default as `anatomy`; it is
# read as "no choice" (see `load_settings`). Bump when `DEFAULT_PRESET` changes again.
SETTINGS_REVISION = 1


def migrate_home(home: Path = OPENHOOD_HOME, legacy: Path = LEGACY_HOME) -> str | None:
    """Eski `~/.openhood` klasörünü yeni ada taşır; yerinde yeniye giden bağ bırakır.

    Kopyalanmaz (oturumlar GB'larca olabilir): klasör yeniden adlandırılır. Bağ, eski commit'le
    çalışan deney betiklerinin aynı ayar ve anahtarları görmesi içindir; bağ kurulamazsa
    (Windows izinleri) taşıma yine geçerlidir. Taşınacak bir şey yoksa None.
    """
    if home.exists() or home.is_symlink() or not legacy.is_dir() or legacy.is_symlink():
        return None
    legacy.rename(home)
    try:
        legacy.symlink_to(home, target_is_directory=True)
    except OSError:
        return f"Ayarlar {legacy} → {home} taşındı."
    return f"Ayarlar {legacy} → {home} taşındı (eski yol yeniye bağlı)."


class Settings(BaseModel):
    """Kullanıcının kalıcı seçimleri; sohbette /model, /effort, /anatomy, /theme ile değişir."""

    provider: str = "chatgpt"
    model: str = "gpt-6-luna"
    effort: str | None = None  # None: modelin kendi varsayılanı
    # None: ürün varsayılanı. Yalnız kullanıcının açıkça seçtiği farklı anatomi yazılır.
    anatomy: str | None = None
    revision: int = SETTINGS_REVISION  # dosyada yoksa eski sürümden gelmiştir
    theme: str | None = None  # None: varsayılan renk teması (cli/themes.py)
    panel: str | None = None  # None: varsayılan sağ panel görünümü (cli/commands.py)
    thinking: str | None = None  # None: varsayılan düşünce görünümü (cli/commands.py)
    # Ajanın cevap dili (ör. "Turkish"); talimata sabit satır olarak girer. None: kullanıcının
    # son mesajının dili. Deney koşuları (-p, eval) bunu okumaz: kayıt kişisel ayara bağlı olmasın.
    language: str | None = None
    # "default" | "bypassPermissions"; None: default. Never written by the app.
    permission_mode: str | None = None
    style: str | None = None  # cevap üslubu (core/instructions.py STYLES); None: default
    # Paketteki taban talimatın (prompts/system.md) yerine kullanıcının dosyası. None: paketinki.
    system_prompt_file: str | None = None
    # Extra CLI flags per harness for sub-agents (they run non-interactively), e.g.
    # {"claude": ["--permission-mode", "acceptEdits"]}. Empty: read-only sub-agents.
    subagent_args: dict[str, list[str]] = {}
    # PreToolUse/PostToolUse hooks (core/hooks.py), Claude Code's JSON shape. Held here only
    # so saving other settings does not drop the user's hooks.
    hooks: dict[str, Any] = {}


def load_settings(path: Path = DEFAULT_SETTINGS_PATH) -> Settings:
    """Reads the settings; the file itself is never rewritten here.

    A file from before `SETTINGS_REVISION` that names a former product default as anatomy
    (`bash`, `bash+tool_guidance`, ...) would pin the old default silently: it is read as no
    choice, so the current default applies. The next save writes the new revision, after which
    a deliberately chosen `bash` is kept."""
    if not path.exists():
        return Settings()
    text = path.read_text(encoding="utf-8")
    settings = Settings.model_validate_json(text)
    raw = cast(dict[str, Any], json.loads(text))
    revision: Any = raw.get("revision", 0)
    if not isinstance(revision, int) or revision >= SETTINGS_REVISION:
        return settings
    return settings.model_copy(
        update={"anatomy": normalize_anatomy(settings.anatomy), "revision": SETTINGS_REVISION}
    )


def save_settings(settings: Settings, path: Path = DEFAULT_SETTINGS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings.model_dump_json(indent=2), encoding="utf-8")


def find_project_root(start: Path, home: Path | None = None) -> Path:
    """Ajanın çalışacağı klasör: start'tan yukarı çıkarak bulunan ilk git deposunun kökü.

    Kullanıcı projenin bir alt klasöründeyken de ajan bütün projeyi görür (git'in
    kendisi de böyle davranır). Git deposu yoksa start'ın kendisi kullanılır.
    Ev klasörü depo olsa bile proje sayılmaz: ajan kullanıcının bütün dosyalarını
    görmesin.
    """
    start = start.resolve()
    home = (home or Path.home()).resolve()
    for folder in (start, *start.parents):
        if folder == home:
            break
        if (folder / ".git").exists():
            return folder
    return start


def project_sessions_dir(root: Path, home: Path = DEFAULT_SESSIONS_HOME) -> Path:
    r"""Bir projenin kayıt klasörü: proje yolu tek klasör adına çevrilir.

    C:\Users\ali\proje -> C--Users-ali-proje. Ad okunabilir kalır ve aynı adlı iki
    proje (farklı yerlerde) karışmaz.
    """
    return home / re.sub(r"[^A-Za-z0-9_.-]", "-", str(root.resolve())).strip("-")
