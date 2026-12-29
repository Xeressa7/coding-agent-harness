"""Ortak test ayarı: hiçbir test gerçek ~/.harness klasörüne kayıt ya da ayar yazmaz/okumaz."""

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from openhood.cli import app as cli
from openhood.cli import commands, history, themes
from openhood.core import checkpoints
from openhood.core.config import Settings, load_settings, save_settings
from openhood.core.roles import activate_plan_table
from openhood.environments import worktrees
from openhood.llm import catalog, credentials, live_plans, plan_table, providers


@pytest.fixture(autouse=True)
def plan_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Plan table, price catalog and learned budgets: no test reads the real home or the net;
    every test starts on the built-in tables and leaves them so."""

    async def offline(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(cli, "PLANS_FILE", tmp_path / "plans.toml")
    monkeypatch.setattr(cli, "CATALOG_FILE", tmp_path / "catalog.json")
    monkeypatch.setattr(cli, "LIVE_PLANS_FILE", tmp_path / "live-plans.json")
    monkeypatch.setattr(cli, "LEARNED_BUDGETS_FILE", tmp_path / "learned_budgets.json")
    monkeypatch.setattr(cli, "refresh_catalog", offline)
    yield
    live_plans.reset()
    catalog.reset()
    activate_plan_table(plan_table.Loaded(plan_table.load_builtin()))


CLASSIC_PLANS = """
[providers.opencode-go.tiers]
strong = "glm-5.3"
balanced = "deepseek-v4.1-flash"
cheap = "deepseek-v4.1-flash"
[providers.chatgpt.tiers]
strong = "gpt-6.3-astra"
balanced = "gpt-6.2-sol"
cheap = "gpt-6-luna"
[providers.openai.tiers]
strong = "gpt-6.3-astra"
balanced = "gpt-6.2-sol"
cheap = "gpt-6-luna"
[providers.anthropic.tiers]
strong = "claude-opus-5-5"
balanced = "claude-sonnet-5-5"
cheap = "claude-haiku-5-5"
[providers.deepseek.tiers]
strong = "deepseek-v4-pro"
balanced = "deepseek-flash"
cheap = "deepseek-flash"
"""


@pytest.fixture
def classic_world(tmp_path: Path) -> None:
    """Tier profiles pinned by hand (what plans.toml corrections can do), for tests that
    describe the role router on a known set of models; derivation has its own tests."""
    user = tmp_path / "classic-plans.toml"
    user.write_text(CLASSIC_PLANS, encoding="utf-8")
    activate_plan_table(plan_table.load(user))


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


@pytest.fixture
def dir_link() -> Callable[[Path, Path], None]:
    """`dir_link(target, link)`: a junction on Windows (needs no privilege), else a symlink."""

    def make(target: Path, link: Path) -> None:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)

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
def scorecard_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Capability caches read the real home unless redirected; tests never depend on them."""
    from openhood.core import capability, model_scorecard

    monkeypatch.setattr(model_scorecard, "CACHE_FILE", tmp_path / "scorecard.json")
    monkeypatch.setattr(capability, "CACHE_FILE", tmp_path / "openrouter.json")
    return tmp_path / "openrouter.json"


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
def mark_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[Callable[..., None]]:
    """Pretends the model already read files, so edit_file accepts them.

    Directly built tools share the per-root tracker; session registries get their own tracker,
    which this fixture seeds only inside tests that ask for it.
    """
    from openhood.tools.base import ToolRegistry
    from openhood.tools.file_state import FileTracker

    held: list[FileTracker] = []
    marked: set[Path] = set()
    original_for_session = FileTracker.for_session.__func__

    def session_for_root(cls: type[FileTracker], root: Path) -> FileTracker:
        tracker = original_for_session(cls, root)
        held.append(tracker)
        for path in marked:
            tracker.record(path)
        return tracker

    monkeypatch.setattr(FileTracker, "for_session", classmethod(session_for_root))

    def seed(tracker: FileTracker) -> None:
        held.append(tracker)
        for path in marked:
            tracker.record(path)

    def seed_registries(value: object) -> None:
        if isinstance(value, ToolRegistry):
            for tool in value._tools.values():
                tracker = getattr(tool, "_tracker", None)
                if isinstance(tracker, FileTracker):
                    seed(tracker)
        elif isinstance(getattr(value, "tools", None), ToolRegistry):
            seed_registries(value.tools)

    def mark(*names: str, root: Path | None = None) -> None:
        base = root or tmp_path
        tracker = FileTracker.for_root(base)
        for name in names:
            path = (base / name).resolve()
            marked.add(path)
            tracker.record(path)
        held.append(tracker)
        for value in request.node.funcargs.values():
            seed_registries(value)

    yield mark
