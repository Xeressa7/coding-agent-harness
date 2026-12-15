"""Paketteki her modül hatasız import edilebiliyor mu?"""

import importlib
import importlib.util
import pkgutil
import re

import openhood

# Masaüstü arayüzünün Qt modülleri isteğe bağlı bağımlılığa (`--extra desktop`) ihtiyaç duyar:
# kaynağında en üst düzeyde PySide6/qasync import eden her modül.
QT_IMPORT = re.compile(r"^(?:from|import) (?:PySide6|qasync)\b", re.MULTILINE)


def needs_qt(module: pkgutil.ModuleInfo) -> bool:
    spec = importlib.util.find_spec(module.name)
    if spec is None or spec.origin is None or not spec.origin.endswith(".py"):
        return False
    with open(spec.origin, encoding="utf-8") as source:
        return QT_IMPORT.search(source.read()) is not None


def test_every_module_imports() -> None:
    qt_missing = (
        importlib.util.find_spec("PySide6") is None or importlib.util.find_spec("qasync") is None
    )
    for module in pkgutil.walk_packages(openhood.__path__, prefix="openhood."):
        if qt_missing and needs_qt(module):
            continue
        importlib.import_module(module.name)
