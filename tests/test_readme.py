"""The README's layer table follows the product: same groups, same order, same defaults."""

from pathlib import Path

from openhood.cli import copy
from openhood.cli.layer_menu import GROUPS
from openhood.core.anatomy import DEFAULT_PRESET, get_preset

README = Path(__file__).resolve().parent.parent / "README.md"


def readme_rows() -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    group = ""
    for line in README.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not cells[1].startswith("`"):
            continue
        group = cells[0] or group
        rows.append((group, cells[1].strip("`"), cells[2]))
    return [r for r in rows if r[1] in copy.LAYER_TITLES]


def test_layer_table_has_the_menu_groups_and_order() -> None:
    expected = [(copy.LAYER_GROUPS[key], layer) for key, layers in GROUPS for layer in layers]
    assert [(g, n) for g, n, _ in readme_rows()] == [
        (g, n) for g, n in expected if n != "timeout_hint"
    ]


def test_layer_table_defaults_match_the_product_default() -> None:
    anatomy = get_preset(DEFAULT_PRESET)
    for _, layer, state in readme_rows():
        assert (state == "açık") == bool(getattr(anatomy, layer)), layer


def test_readme_names_the_real_default_anatomy() -> None:
    assert DEFAULT_PRESET in README.read_text(encoding="utf-8")
