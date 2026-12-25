# -*- mode: python ; coding: utf-8 -*-
"""The Python side of the Electron desktop shell: `openhood sidecar` (the desktop service behind a loopback API) as a folder program.

Usage (from the repo root):
    uv run pyinstaller packaging/Sidecar.spec --noconfirm

Output: ./dist/openhood-sidecar/ (the shell copies it next to itself as `resources/sidecar`).
A folder program, not a single file: a single file unpacks itself into a temp folder at every
start, which would slow every window opening. No Qt: the window is the shell's, not ours.
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 (PyInstaller's spec environment)
SRC = ROOT / "src" / "openhood"

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "sidecar_entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(SRC / "prompts"), "openhood/prompts"),
        (str(SRC / "llm" / "data"), "openhood/llm/data"),
        (str(SRC / "cli" / "native_assets"), "openhood/cli/native_assets"),
        (str(SRC / "cli" / "web_static"), "openhood/cli/web_static"),
        (str(SRC / "skills"), "openhood/skills"),
    ],
    excludes=["pytest", "_pytest", "tkinter", "PySide6", "shiboken6", "qasync"],
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="openhood-sidecar",
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, name="openhood-sidecar")  # noqa: F821
