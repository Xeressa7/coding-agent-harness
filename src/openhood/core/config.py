"""Yapılandırma: model, adım limiti, token bütçesi, çalışma dizini (rapor Bölüm 6).

Değerler komut satırından ya da yapılandırma dosyasından gelir. API anahtarları
ayrı dosyadadır (llm/credentials.py); bu dosyada sır yoktur.
"""

import contextlib
import hashlib
import json
import os
import re
import warnings
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, ValidationError

from openhood.core.anatomy import normalize_anatomy

OPENHOOD_HOME = Path.home() / ".openhood"
# Ürünün eski adı harness'tı; ayarlar, anahtarlar ve oturumlar ilk açılışta buradan taşınır.
LEGACY_HOME = Path.home() / ".harness"
DEFAULT_SETTINGS_PATH = OPENHOOD_HOME / "settings.json"
PLANS_FILE = OPENHOOD_HOME / "plans.toml"  # the user's corrections to the plan table
# Plan fields of the last model lists (llm/live_plans.py), for runs without the network.
LIVE_PLANS_FILE = OPENHOOD_HOME / "cache" / "live-plans.json"
CATALOG_FILE = OPENHOOD_HOME / "catalog.json"  # cached price/context catalog (0600)
LEARNED_BUDGETS_FILE = OPENHOOD_HOME / "learned_budgets.json"  # window budgets learned (0600)
PROVIDER_LIMITS_FILE = OPENHOOD_HOME / "provider_limits.json"  # used-up providers (0600)
# Oturum kayıtları ajanın çalıştığı projeye değil buraya yazılır: harness misafirdir.
DEFAULT_SESSIONS_HOME = OPENHOOD_HOME / "sessions"
# Settings written before this revision may hold a former product default as `anatomy`; it is
# read as "no choice" (see `load_settings`). Bump when `DEFAULT_PRESET` changes again.
SETTINGS_REVISION = 2


class SettingsWarning(UserWarning):
    """The settings file could not be read; the defaults are used (the file is kept aside)."""


def _link_dir(link: Path, target: Path) -> bool:
    """Directory link: a symlink, else (Windows without the privilege) a junction."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        if os.name != "nt":
            return False
    try:
        import _winapi  # Windows only

        _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]
    except (ImportError, AttributeError, OSError):
        return False
    return True


def migrate_home(home: Path = OPENHOOD_HOME, legacy: Path = LEGACY_HOME) -> str | None:
    """Eski `~/.openhood` klasörünü yeni ada taşır; yerinde yeniye giden bağ bırakır.

    Kopyalanmaz (oturumlar GB'larca olabilir): klasör yeniden adlandırılır. Bağ, eski commit'le
    çalışan deney betiklerinin aynı ayar ve anahtarları görmesi içindir; bağ kurulamazsa
    (Windows izinleri) taşıma yine geçerlidir. Taşınacak bir şey yoksa None.
    """
    if home.exists() or home.is_symlink() or not legacy.is_dir() or legacy.is_symlink():
        return None
    legacy.rename(home)
    if not _link_dir(legacy, home):
        return f"Ayarlar {legacy} → {home} taşındı."
    return f"Ayarlar {legacy} → {home} taşındı (eski yol yeniye bağlı)."


class Settings(BaseModel):
    """Kullanıcının kalıcı seçimleri; sohbette /model, /effort, /anatomy, /theme ile değişir."""

    # Fields this build does not know (a newer build or another front end wrote them) survive a
    # save.
    model_config = ConfigDict(extra="allow")

    provider: str = "chatgpt"
    model: str = "gpt-6-luna"
    effort: str | None = None  # None: modelin kendi varsayılanı
    # None: ürün varsayılanı. Yalnız kullanıcının açıkça seçtiği farklı anatomi yazılır.
    anatomy: str | None = None
    revision: int = SETTINGS_REVISION  # dosyada yoksa eski sürümden gelmiştir
    theme: str | None = None  # None: varsayılan renk teması (cli/themes.py)
    # Masaüstü uygulamasının teması; terminal sohbetinin `theme`inden ayrı (ikisi ayrı arayüzler).
    # None: masaüstünün kendi varsayılanı (mor).
    desktop_theme: str | None = None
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
    # `model_roles` layer (core/roles.py): role -> tier ("strong" | "balanced" | "cheap") or
    # "provider/model#effort"; per-role session caps; the plan's window and pacing thresholds.
    # Checked by `parse_config`: a bad entry is reported and ignored, not a broken file.
    # Typed `Any` on purpose: a wrong entry must not make the whole file unreadable.
    roles: Any = {}
    role_budgets: Any = {}
    plan: Any = {}
    # Who stands in when a role's provider runs out: role -> "provider/model#effort" (also
    # `main`, the leader). Written when a crew proposal is accepted.
    role_fallbacks: Any = {}
    # Explicit consent for automatic running-leader handover (`FallbackPolicy`): off by
    # default. Keys: enabled, allow_metered, allow_cross_provider_data, max_cost_usd.
    fallback_policy: Any = {}
    # `/model advise` (core/advisor.py): {"leader_order": [...], "local_side": bool}. Checked by
    # `parse_advisor_config`; typed `Any` so a wrong entry cannot make the file unreadable.
    advisor: Any = {}


def load_settings(path: Path = DEFAULT_SETTINGS_PATH) -> Settings:
    """Reads the settings; the file itself is never rewritten here.

    A file from before `SETTINGS_REVISION` that names a former product default as anatomy
    (`bash`, `bash+tool_guidance`, ...) would pin the old default silently: it is read as no
    choice, so the current default applies. The next save writes the new revision, after which
    a deliberately chosen `bash` is kept."""
    if not path.exists():
        return Settings()
    try:
        text = path.read_text(encoding="utf-8")
        settings = Settings.model_validate_json(text)
        raw = cast(dict[str, Any], json.loads(text))
    except (OSError, ValidationError, ValueError) as exc:  # torn, unreadable or hand-broken
        return _unreadable(path, exc)
    revision: Any = raw.get("revision", 0)
    if not isinstance(revision, int) or revision >= SETTINGS_REVISION:
        return settings
    return settings.model_copy(
        update={
            "anatomy": normalize_anatomy(settings.anatomy, revision),
            "revision": SETTINGS_REVISION,
        }
    )


def _unreadable(path: Path, error: Exception) -> Settings:
    """Defaults for a file that does not parse. The file moves to a fresh `<name>.corrupt` path
    (`.corrupt`, `.corrupt.2`, ...) so an earlier broken file is never overwritten."""
    kept = ""
    number = 1
    while True:
        aside = path.with_name(path.name + (".corrupt" if number == 1 else f".corrupt.{number}"))
        try:
            descriptor = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            number += 1
            continue
        except OSError:
            break
        os.close(descriptor)
        try:
            os.replace(path, aside)
        except OSError:
            with contextlib.suppress(OSError):
                aside.unlink()
            break
        kept = f"; the file was kept as {aside}"
        break
    warnings.warn(
        f"Settings file {path} is unreadable ({type(error).__name__}); defaults are used{kept}.",
        SettingsWarning,
        stacklevel=3,
    )
    return Settings()


def save_settings(settings: Settings, path: Path = DEFAULT_SETTINGS_PATH) -> None:
    """Writes to a temp file next to the target, then renames: a crash or a second process
    never leaves a half-written file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


class HomeFolderError(Exception):
    """The agent was started directly in the user's home folder."""


def is_unsafe_root(path: Path, home: Path | None = None) -> bool:
    """True for the home folder and every folder above it (`/`, `/home`): the agent must not
    work there, its files would reach every user file."""
    resolved = path.resolve()
    home = (home or Path.home()).resolve()
    return resolved == home or home.is_relative_to(resolved)


def find_project_root(start: Path, home: Path | None = None) -> Path:
    """Ajanın çalışacağı klasör: start'tan yukarı çıkarak bulunan ilk git deposunun kökü.

    Kullanıcı projenin bir alt klasöründeyken de ajan bütün projeyi görür (git'in
    kendisi de böyle davranır). Git deposu yoksa start'ın kendisi kullanılır.
    Ev klasörü depo olsa bile proje sayılmaz: ajan kullanıcının bütün dosyalarını
    görmesin. Doğrudan ev klasöründe başlatmak HomeFolderError verir.
    """
    start = start.resolve()
    home = (home or Path.home()).resolve()
    if is_unsafe_root(start, home):
        raise HomeFolderError(str(start))
    for folder in (start, *start.parents):
        if folder == home:
            break
        if (folder / ".git").exists():
            return folder
    return start


_SLUG_LIMIT = 80


def project_sessions_dir(root: Path, home: Path = DEFAULT_SESSIONS_HOME) -> Path:
    r"""Bir projenin kayıt klasörü: okunabilir ad + yolun kısa özeti.

    C:\Users\ali\proje -> C--Users-ali-proje-1a2b3c4d. Kısa özet şart: ad yalnız harf,
    rakam ve `.` `_` `-` tutar; `/` ile `-` aynı çıktıya düşer ve `a/b` ile `a-b` gibi
    yollar (ya da `proje` adlı iki ayrı proje) tek klasörü paylaşırdı. Eski kurulumun
    özet sonekli olmayan klasörü ilk kullanımda yerinde yeniden adlandırılır.
    """
    resolved = str(root.resolve())
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", resolved).strip("-")
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:8]
    path = home / f"{slug}-{digest}"
    legacy = home / slug
    used = len(slug) <= 246 and any(path.glob("*.jsonl"))  # a long folder in use is kept
    # Windows refuses paths past 260 characters; elsewhere only one name has a limit.
    if len(slug) > (_SLUG_LIMIT if os.name == "nt" else 246) and not used:
        path = home / f"{slug[-_SLUG_LIMIT:].lstrip('-.')}-{digest}"
    if not path.exists() and len(slug) <= 255 and legacy.is_dir() and not legacy.is_symlink():
        try:
            legacy.rename(path)
        except OSError:  # açık dosya (Windows) ya da izin: eski klasör yerinde kalır
            return path
    return path
