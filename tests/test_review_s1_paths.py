"""S1 review guards: spill writes stay inside the root, design reads stay in the project."""

import os
import stat
import sys
import time
from pathlib import Path

import pytest

from openhood.core import design_entry as de
from openhood.core import design_guide as dg
from openhood.core import secure_fs
from openhood.core.context import spill_output
from openhood.core.project_context import load_instructions

OUTPUT = "BAŞ" * 3_000 + "ORTA" * 20_000 + "SON" * 3_000
dir_fd_only = pytest.mark.skipif(
    not secure_fs.DIR_FD, reason="dir_fd/O_NOFOLLOW are not available on this platform"
)


def symlink_or_skip(target: Path, link: Path) -> None:
    if sys.platform == "win32" and target.is_dir():
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks are not available here: {exc}")


# --- spill_output -------------------------------------------------------------------------


def test_spill_refuses_a_target_symlink_and_keeps_the_outside_file(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-secret.txt"
    outside.write_text("SECRET", encoding="utf-8")
    folder = tmp_path / ".openhood" / "tool-output"
    folder.mkdir(parents=True)
    symlink_or_skip(outside, folder / "c1.txt")

    with pytest.raises(OSError):
        spill_output(OUTPUT, tmp_path, "c1")

    assert outside.read_text(encoding="utf-8") == "SECRET"


def test_spill_refuses_a_folder_symlink_leaving_the_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-dir"
    outside.mkdir()
    (tmp_path / ".openhood").mkdir()
    symlink_or_skip(outside, tmp_path / ".openhood" / "tool-output")

    with pytest.raises(OSError):
        spill_output(OUTPUT, tmp_path, "c1")

    assert list(outside.iterdir()) == []


def test_spill_refuses_a_gitignore_symlink_and_keeps_the_outside_file(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-gitignore"
    outside.write_text("KEEP", encoding="utf-8")
    folder = tmp_path / ".openhood" / "tool-output"
    folder.mkdir(parents=True)
    symlink_or_skip(outside, folder / ".gitignore")

    with pytest.raises(OSError):
        spill_output(OUTPUT, tmp_path, "c1")

    assert outside.read_text(encoding="utf-8") == "KEEP"
    assert not (folder / "c1.txt").exists()


@dir_fd_only
def test_spill_does_not_overwrite_a_hard_link_outside_the_project(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-hardlink.txt"
    outside.write_text("SECRET", encoding="utf-8")
    folder = tmp_path / ".openhood" / "tool-output"
    folder.mkdir(parents=True)
    try:
        os.link(outside, folder / "c1.txt")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links are not available here: {exc}")

    spill_output(OUTPUT, tmp_path, "c1")

    assert outside.read_text(encoding="utf-8") == "SECRET"
    target = folder / "c1.txt"
    assert target.read_text(encoding="utf-8") == OUTPUT
    assert not target.samefile(outside)


@dir_fd_only
def test_spill_refuses_a_fifo_target_without_blocking(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo is not available on this platform")
    folder = tmp_path / ".openhood" / "tool-output"
    folder.mkdir(parents=True)
    fifo = folder / "c1.txt"
    os.mkfifo(fifo)
    began = time.monotonic()

    with pytest.raises(OSError):
        spill_output(OUTPUT, tmp_path, "c1")

    assert time.monotonic() - began < 1.0
    assert stat.S_ISFIFO(fifo.stat().st_mode)


def test_a_normal_spill_still_writes_the_file_and_gitignore(tmp_path: Path) -> None:
    shown = spill_output(OUTPUT, tmp_path, "c1")

    assert shown is not None and ".openhood/tool-output/c1.txt" in shown
    folder = tmp_path / ".openhood" / "tool-output"
    assert (folder / "c1.txt").read_text(encoding="utf-8") == OUTPUT
    assert (folder / ".gitignore").read_text(encoding="utf-8").strip() == "*"
    assert not (folder / "c1.txt").is_symlink() and not (folder / ".gitignore").is_symlink()


# --- skim and _pick_reading ---------------------------------------------------------------


def test_skim_refuses_an_outside_symlink_and_an_absolute_path(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.md"
    outside.write_text("SECRET\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "README.md")
    (root / "ok.md").write_text("MERHABA\n", encoding="utf-8")

    assert de.skim(root, "README.md") == ("", 0)
    assert de.skim(root, str(outside)) == ("", 0)
    assert de.skim(root, "../" + outside.name) == ("", 0)
    shown, total = de.skim(root, "ok.md")
    assert "MERHABA" in shown and total == 2


def test_skim_refuses_a_directory_and_a_fifo(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    assert de.skim(root, "sub") == ("", 0)
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo is not available on this platform")
    fifo = root / "pipe.md"
    os.mkfifo(fifo)

    assert de.skim(root, "pipe.md") == ("", 0)


def test_pick_reading_skips_an_outside_symlink_and_keeps_normal_files(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-readme.md"
    outside.write_text("# SECRET\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "README.md")
    (root / "AGENTS.md").write_text("Kural.\n", encoding="utf-8")
    guide = object.__new__(dg.DesignGuide)
    guide.root = root
    guide.agents_md_loaded = False
    guide.facts = ""

    reading = guide._pick_reading()

    assert "README.md" not in reading
    assert "AGENTS.md" in reading


def test_pick_reading_skips_an_outside_entry_symlink(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-main.py"
    outside.write_text("print('SECRET')\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "main.py")
    guide = object.__new__(dg.DesignGuide)
    guide.root = root
    guide.agents_md_loaded = True
    guide.facts = ""

    assert "main.py" not in guide._pick_reading()


# --- load_instructions --------------------------------------------------------------------


def test_agents_md_symlink_outside_the_project_is_not_loaded(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-agents.md"
    outside.write_text("SIR\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "AGENTS.md")

    assert load_instructions(root) is None


def test_claude_md_symlink_outside_the_project_is_not_loaded(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-claude.md"
    outside.write_text("SIR\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "CLAUDE.md")

    assert load_instructions(root) is None


def test_a_normal_agents_md_and_its_include_are_still_loaded(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "extra.md").write_text("Ek kural.\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("Ana kural.\n@extra.md\n", encoding="utf-8")

    found = load_instructions(root)

    assert found is not None and found.source == "AGENTS.md → extra.md"
    assert "Ana kural." in found.text and "Ek kural." in found.text


def test_agents_md_include_symlink_outside_the_project_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-include.md"
    outside.write_text("SIR\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    symlink_or_skip(outside, root / "extra.md")
    (root / "AGENTS.md").write_text("Ana kural.\n@extra.md\n", encoding="utf-8")

    found = load_instructions(root)

    assert found is not None and "SIR" not in found.text


# --- TOCTOU: a component swapped to a symlink after the check -----------------------------


@dir_fd_only
def test_spill_refuses_a_component_swapped_to_a_symlink_before_the_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-race"
    outside.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    real_open = os.open
    swapped = False

    def racing_open(
        path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fspath(path) == "tool-output":  # type: ignore[arg-type]
            folder = root / ".openhood" / "tool-output"
            if folder.is_dir() and not folder.is_symlink():
                folder.rmdir()
                symlink_or_skip(outside, folder)
                swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", racing_open)

    with pytest.raises(OSError):
        spill_output(OUTPUT, root, "c1")

    assert list(outside.iterdir()) == []


@dir_fd_only
def test_skim_refuses_an_intermediate_directory_swapped_to_an_outside_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-sub"
    outside.mkdir()
    (outside / "code.py").write_text("SECRET\n", encoding="utf-8")
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "code.py").write_text("public\n", encoding="utf-8")
    real_open = os.open
    swapped = False

    def racing_open(
        path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fspath(path) == "sub":  # type: ignore[arg-type]
            target = root / "sub"
            target.rename(root / "moved")
            symlink_or_skip(outside, target)
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", racing_open)

    assert de.skim(root, "sub/code.py") == ("", 0)


@dir_fd_only
def test_load_instructions_refuses_agents_md_swapped_to_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-swap.md"
    outside.write_text("SIR\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    (root / "AGENTS.md").write_text("Ana kural.\n", encoding="utf-8")
    real_open = os.open
    swapped = False

    def racing_open(
        path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fspath(path) == "AGENTS.md":  # type: ignore[arg-type]
            (root / "AGENTS.md").unlink()
            symlink_or_skip(outside, root / "AGENTS.md")
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", racing_open)

    assert load_instructions(root) is None


@dir_fd_only
def test_load_instructions_refuses_an_include_swapped_to_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside-swap-include.md"
    outside.write_text("SIR\n", encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    (root / "extra.md").write_text("Ek kural.\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("Ana kural.\n@extra.md\n", encoding="utf-8")
    real_open = os.open
    swapped = False

    def racing_open(
        path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        nonlocal swapped
        if not swapped and dir_fd is not None and os.fspath(path) == "extra.md":  # type: ignore[arg-type]
            (root / "extra.md").unlink()
            symlink_or_skip(outside, root / "extra.md")
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", racing_open)

    found = load_instructions(root)

    assert found is not None and "SIR" not in found.text
    assert found.source == "AGENTS.md"
