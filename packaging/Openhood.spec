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

# Masaüstü yalnız QtCore/QtGui/QtWidgets kullanır (saf PySide6; WebEngine yok). PySide6 kurulumu
# WebEngine, PDF, QML, 3D gibi onlarca MB'lık modül de getirir; paketlenmesinler.
QT_UNUSED = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtBluetooth",
    "PySide6.QtNetwork",
    "PySide6.QtOpenGL",
    "PySide6.QtSvg",
]
# `pytest` çalışma-zamanı bağımlılığı olarak listelenmiş ama src/ onu import etmez.
UNUSED = ["pytest", "_pytest", "tkinter", *QT_UNUSED]

# PyInstaller'ın PySide6 kancası, kullanılmayan modüllerin kitaplıklarını ve eklentilerini de
# toplar (yazılım OpenGL'i 20 MB, Quick/Qml/PDF/sanal klavye). Pencere yalnız Widgets + raster
# çizim kullanır; bunlar dosya adından ayıklanır.
QT_DROP = (
    "opengl32sw",
    "Qt6Pdf",
    "Qt6Quick",
    "Qt6Qml",
    "Qt6VirtualKeyboard",
    "qpdf",
    "qtvirtualkeyboardplugin",
)

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 — PyInstaller'ın spec-exec ortamına özgü
SRC = ROOT / "src" / "openhood"

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(SRC / "prompts"), "openhood/prompts"),
        (str(SRC / "cli" / "native_assets"), "openhood/cli/native_assets"),
    ],
    excludes=UNUSED,
)
a.binaries = [b for b in a.binaries if not any(n in Path(b[0]).name for n in QT_DROP)]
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
