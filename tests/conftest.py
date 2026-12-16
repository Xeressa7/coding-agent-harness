"""Ortak test ayarı: hiçbir test gerçek ~/.harness klasörüne kayıt ya da ayar yazmaz/okumaz."""

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from openhood.cli import app as cli
from openhood.cli import commands, history, themes
from openhood.core import checkpoints
from openhood.core.config import Settings, load_settings, save_settings
from openhood.environments import worktrees
from openhood.llm import credentials, providers


@pytest.fixture
def symlink() -> Callable[[str | Path, Path], None]:
    """`symlink(target, link)`; skips the test where links need a privilege (Windows)."""

    def make(target: str | Path, link: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=Path(link.parent, target).is_dir())
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                pytest.skip("symlinks need a privilege on this Windows account")
            raise

    return make


@pytest.fixture(autouse=True)
def sessions_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "harness-sessions"
    monkeypatch.setattr(cli, "SESSIONS_HOME", home)
    monkeypatch.setattr(cli, "EVALS_HOME", tmp_path / "harness-evals")
    monkeypatch.setattr(cli, "DEMO_ROOT", tmp_path / "demo-project")
    return home


@pytest.fixture(autouse=True)
def history_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Prompt history goes to a temp folder, never to the real ~/.openhood."""
    home = tmp_path / "prompt-history"
    monkeypatch.setattr(history, "HISTORY_HOME", home)
    return home


@pytest.fixture(autouse=True)
def checkpoints_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Gölge görüntü deposu geçici klasörde; çalışma dizininin (tmp_path) dışında durur."""
    home = tmp_path_factory.mktemp("checkpoints")
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_HOME", home)
    return home


@pytest.fixture(autouse=True)
def worktrees_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Alt ajan worktree'leri geçici klasörde; gerçek ~/.openhood/worktrees'e hiç yazılmaz."""
    home = tmp_path_factory.mktemp("worktrees")
    monkeypatch.setattr(worktrees, "WORKTREES_HOME", home)
    return home


@pytest.fixture(autouse=True)
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """CLI kalıcı seçimleri geçici bir dosyadan okur ve oraya yazar."""
    path = tmp_path / "settings.json"

    def save(settings: Settings) -> None:
        save_settings(settings, path)

    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(path))
    monkeypatch.setattr(cli, "save_settings", save)
    return path


@pytest.fixture(autouse=True)
def auth_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Kayıtlı anahtarlar ve ChatGPT girişi geçici klasörde; gerçekleri okunmaz, silinmez.

    Makinede tanımlı anahtar ortam değişkenleri de silinir: testin sonucu kimin
    bilgisayarında koştuğuna bağlı olmasın.
    """
    folder = tmp_path / "auth"
    for name in {p.api_key_env for p in providers.PROVIDERS.values() if p.api_key_env}:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(credentials, "AUTH_PATH", folder / "auth.json")
    monkeypatch.setattr(providers, "CHATGPT_CREDENTIALS", folder / "chatgpt.json")
    monkeypatch.setattr(commands, "CHATGPT_CREDENTIALS", folder / "chatgpt.json")
    return folder


@pytest.fixture(autouse=True)
def theme_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Kişisel tema dosyası geçici klasörde; makinedeki ~/.harness/theme.toml okunmaz."""
    path = tmp_path / "theme.toml"
    monkeypatch.setattr(themes, "THEME_FILE", path)
    return path


@pytest.fixture(autouse=True)
def skills_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Kullanıcının gerçek ~/.agents/skills klasörü testlere sızmasın."""
    from openhood.tools import skill

    home = tmp_path / "skills-home"
    monkeypatch.setattr(skill, "HOME", home)
    monkeypatch.setattr(skill, "BUILTIN_DIR", tmp_path / "builtin-skills")  # ayrı testte gerçeği
    return home


@pytest.fixture(autouse=True)
def packages_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Bağımlılık sürüm önbelleği gerçek ~/.harness/cache'e yazılmasın."""
    from openhood.core import dependency_lookup

    path = tmp_path / "packages.json"
    monkeypatch.setattr(dependency_lookup, "CACHE_PATH", path)
    return path


@pytest.fixture(autouse=True)
def run_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Live-session registry in a temp folder; the real ~/.openhood/run is never written."""
    from openhood.environments import live_client

    path = tmp_path / "run"
    monkeypatch.setattr(live_client, "RUN_DIR", path)
    return path


@pytest.fixture(autouse=True)
def permission_guard_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests answer a permission block at once; the keystroke guard has its own test."""
    from openhood.cli.tui.permission import PermissionBlock

    monkeypatch.setattr(PermissionBlock, "GUARD_SECONDS", 0.0)


@pytest.fixture
def mark_read(tmp_path: Path) -> Iterator[Callable[..., None]]:
    """Pretends the model already read files, so edit_file accepts them.

    The trackers are shared weakly per root; the fixture keeps them alive for the test."""
    from openhood.tools.file_state import FileTracker

    held: list[FileTracker] = []

    def mark(*names: str, root: Path | None = None) -> None:
        base = root or tmp_path
        tracker = FileTracker.for_root(base)
        held.append(tracker)
        for name in names:
            tracker.record((base / name).resolve())

    yield mark
