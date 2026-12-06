# -*- mode: python ; coding: utf-8 -*-
"""`openhood desktop`'ı tek dosyalık, konsolsuz bir .exe'ye paketler.

Kullanım (repo kökünden):
    uv sync --extra desktop --extra exe
    uv run pyinstaller packaging/Openhood.spec --noconfirm

Çıktı: ./dist/Openhood.exe (Python/uv kurulu olmayan bir makinede de çalışır).

`prompts/` ve `native_assets/` PyInstaller'ın otomatik tespit edemediği
Python-dışı veri dosyaları olduğu için `datas`'a elle eklendi — eksik
bırakılırsa `openhood desktop` açılışta `FileNotFoundError` ile çöker.
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 — PyInstaller'ın spec-exec ortamına özgü
SRC = ROOT / "src" / "openhood"

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(SRC / "prompts"), "openhood/prompts"),
        (str(SRC / "cli" / "native_assets"), "openhood/cli/native_assets"),
    ],
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Openhood",
    console=False,
    # a.binaries/a.datas doğrudan EXE()'e verilince (COLLECT() olmadan) tek-dosya
    # (onefile) modu oluşur — PyInstaller'da ayrı bir "onefile" anahtarı yok.
    icon=str(SRC / "cli" / "native_assets" / "icon.ico"),
)
