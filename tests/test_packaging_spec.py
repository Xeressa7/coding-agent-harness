"""Sidecar.spec veri listesi: kaynakta olan çalışma zamanı verisi pakete girer."""

import ast
from pathlib import Path

import pytest

from openhood.core import design_guide
from openhood.tools import skill as skill_module

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "openhood"
SPEC = ROOT / "packaging" / "Sidecar.spec"


def _source_parts(node: ast.expr) -> tuple[str, ...]:
    """`str(SRC / "a" / "b")` ifadesinin SRC altındaki parçaları."""
    assert isinstance(node, ast.Call) and ast.unparse(node.func) == "str"
    assert len(node.args) == 1
    parts: list[str] = []
    current = node.args[0]
    while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
        assert isinstance(current.right, ast.Constant) and isinstance(current.right.value, str)
        parts.append(current.right.value)
        current = current.left
    assert isinstance(current, ast.Name) and current.id == "SRC"
    return tuple(reversed(parts))


def _datas() -> dict[str, tuple[str, ...]]:
    """Sidecar.spec'teki `Analysis(...).datas` girdileri: hedef -> SRC göreli kaynak."""
    tree = ast.parse(SPEC.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Analysis"
        ):
            datas = next((kw.value for kw in node.keywords if kw.arg == "datas"), None)
            assert isinstance(datas, ast.List), "Analysis(.datas=...) bir liste olmalı"
            entries: dict[str, tuple[str, ...]] = {}
            for item in datas.elts:
                assert isinstance(item, ast.Tuple) and len(item.elts) == 2
                dest = ast.literal_eval(item.elts[1])
                assert isinstance(dest, str)
                entries[dest] = _source_parts(item.elts[0])
            return entries
    raise AssertionError("Sidecar.spec içinde Analysis(...) bulunamadı")


def test_sidecar_spec_bundles_the_builtin_skills_folder() -> None:
    entries = _datas()

    assert entries.get("openhood/skills") == ("skills",)
    assert (SRC / "skills").is_dir()


def test_every_sidecar_data_source_exists_in_the_repository() -> None:
    for dest, parts in _datas().items():
        assert (SRC.joinpath(*parts)).exists(), f"{dest}: kaynak yok ({SRC.joinpath(*parts)})"


def test_design_guide_builtin_skill_path_exists_in_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = SRC / "skills" / design_guide.SKILL_NAME / skill_module.SKILL_FILE
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", SRC / "skills")  # conftest points it at tmp

    assert expected.is_file()
    found = design_guide.builtin_skill()
    assert found is not None
    assert found.path == expected
