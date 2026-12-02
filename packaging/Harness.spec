# -*- mode: python ; coding: utf-8 -*-
"""`harness desktop`'ı tek dosyalık, konsolsuz bir .exe'ye paketler.

Kullanım (repo kökünden):
    uv sync --extra desktop --extra exe
    uv run pyinstaller packaging/Harness.spec --noconfirm

Çıktı: ./dist/Harness.exe (Python/uv kurulu olmayan bir makinede de çalışır).

`prompts/` ve `native_assets/` PyInstaller'ın otomatik tespit edemediği
Python-dışı veri dosyaları olduğu için `datas`'a elle eklendi — eksik
bırakılırsa `harness desktop` açılışta `FileNotFoundError` ile çöker.
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 — PyInstaller'ın spec-exec ortamına özgü
SRC = ROOT / "src" / "harness"

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(SRC / "prompts"), "harness/prompts"),
        (str(SRC / "cli" / "native_assets"), "harness/cli/native_assets"),
    ],
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Harness",
    console=False,
    # a.binaries/a.datas doğrudan EXE()'e verilince (COLLECT() olmadan) tek-dosya
    # (onefile) modu oluşur — PyInstaller'da ayrı bir "onefile" anahtarı yok.
    icon=str(SRC / "cli" / "native_assets" / "icon.ico"),
)
