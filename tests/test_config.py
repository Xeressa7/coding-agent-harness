"""Çalışma dizini: alt klasörden çalıştırılsa da ajan bütün projeyi görür, fazlasını görmez."""

from pathlib import Path

from openhood.core.config import find_project_root


def test_finds_git_root_from_a_subfolder(tmp_path: Path) -> None:
    (tmp_path / "proje" / ".git").mkdir(parents=True)
    subfolder = tmp_path / "proje" / "src" / "harness"
    subfolder.mkdir(parents=True)

    assert find_project_root(subfolder, home=tmp_path) == (tmp_path / "proje").resolve()


def test_without_git_uses_the_starting_folder(tmp_path: Path) -> None:
    folder = tmp_path / "klasor"
    folder.mkdir()

    assert find_project_root(folder, home=tmp_path) == folder.resolve()


def test_home_folder_is_never_the_project_even_if_it_is_a_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()  # ev klasörü depo
    folder = tmp_path / "Desktop" / "notlar"
    folder.mkdir(parents=True)

    assert find_project_root(folder, home=tmp_path) == folder.resolve()


def test_legacy_home_is_moved_once_and_linked(tmp_path: Path) -> None:
    from openhood.core.config import migrate_home

    legacy, home = tmp_path / ".harness", tmp_path / ".openhood"
    (legacy / "sessions").mkdir(parents=True)
    (legacy / "settings.json").write_text("{}", encoding="utf-8")

    message = migrate_home(home, legacy)

    assert message is not None and "taşındı" in message
    assert (home / "settings.json").is_file() and (home / "sessions").is_dir()
    assert legacy.is_symlink() and (legacy / "settings.json").is_file()
    assert migrate_home(home, legacy) is None  # ikinci açılışta bir şey yapmaz
    assert migrate_home(tmp_path / "yeni", tmp_path / "yok") is None


def test_default_homes_point_to_the_old_and_new_names() -> None:
    from openhood.core.config import LEGACY_HOME, OPENHOOD_HOME

    assert (LEGACY_HOME.name, OPENHOOD_HOME.name) == (".harness", ".openhood")
    assert LEGACY_HOME.parent == OPENHOOD_HOME.parent
