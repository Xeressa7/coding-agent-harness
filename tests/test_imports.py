"""Paketteki her modül hatasız import edilebiliyor mu?"""

import importlib
import importlib.util
import pkgutil

import openhood

# Masaüstü arayüzünün Qt modülleri isteğe bağlı bağımlılığa (`--extra desktop`) ihtiyaç duyar.
QT_MODULES = {
    "openhood.cli.desktop.pages",
    "openhood.cli.desktop.widgets",
    "openhood.cli.desktop.window",
}


def test_every_module_imports() -> None:
    qt_missing = (
        importlib.util.find_spec("PySide6") is None or importlib.util.find_spec("qasync") is None
    )
    for module in pkgutil.walk_packages(openhood.__path__, prefix="openhood."):
        if qt_missing and module.name in QT_MODULES:
            continue
        importlib.import_module(module.name)
