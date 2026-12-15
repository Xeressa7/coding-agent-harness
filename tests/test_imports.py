"""Paketteki her modül hatasız import edilebiliyor mu?"""

import importlib
import pkgutil

import openhood


def test_every_module_imports() -> None:
    for module in pkgutil.walk_packages(openhood.__path__, prefix="openhood."):
        importlib.import_module(module.name)
