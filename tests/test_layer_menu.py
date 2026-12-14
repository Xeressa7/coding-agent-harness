"""Layer menu data: every layer is grouped and explained, the marks follow the product default."""

from openhood.cli import copy
from openhood.cli.layer_menu import (
    GROUPS,
    HIDDEN,
    PROMPT_LAYERS,
    build_menu,
    layer_changes,
    layer_names,
    status_text,
)
from openhood.core.anatomy import DEFAULT_PRESET, LAYERS, get_preset


def test_every_layer_is_in_exactly_one_group_and_has_its_texts() -> None:
    grouped = [name for _, names in GROUPS for name in names]
    assert len(grouped) == len(set(grouped))  # one group each
    assert set(grouped) | HIDDEN == set(LAYERS)  # a new layer must be grouped (or hidden)
    for name in grouped:
        assert name in copy.LAYER_TITLES and name in copy.LAYER_DETAILS, name
        assert name in copy.LAYER_LONG, name
        assert len(copy.LAYER_DETAILS[name]) <= 48, name  # one short sentence
    assert {group for group, _ in GROUPS} == set(copy.LAYER_GROUPS)
    assert set(grouped) >= PROMPT_LAYERS
    assert layer_names() == set(grouped)


def test_product_default_has_no_marks_and_a_change_shows_as_different() -> None:
    menu = build_menu(get_preset(DEFAULT_PRESET))
    assert menu.is_default and not any(row.differs for row in menu.rows)
    assert menu.base == "bash"
    assert status_text(get_preset(DEFAULT_PRESET)) == copy.STATUS_LAYERS_DEFAULT

    changed = get_preset(DEFAULT_PRESET + "-loop_guard-compaction")
    menu = build_menu(changed)
    assert not menu.is_default
    assert {row.name for row in menu.rows if row.differs} == {"loop_guard", "compaction"}
    loop = next(row for row in menu.rows if row.name == "loop_guard")
    assert not loop.on and loop.default_on and loop.group == "safety"
    text = status_text(changed)
    assert text.startswith(copy.LAYER_DIFFERS)
    assert "−Döngü koruması" in text and "−Bağlam özeti" in text


def test_a_different_pack_is_named_in_the_status_row() -> None:
    text = status_text(get_preset("files"))
    assert f"{copy.STATUS_PACK} files" in text


def test_change_effect_says_whether_the_prompt_cache_resets() -> None:
    base = frozenset({"agents_md", "compaction"})
    added, removed, resets = layer_changes(base, base | {"loop_guard"})
    assert (added, removed, resets) == (["Döngü koruması"], [], False)  # behavior only
    assert copy.layer_changes(added, removed, resets).endswith("hemen geçerli")

    added, removed, resets = layer_changes(base, (base - {"agents_md"}) | {"memory"})
    assert (added, removed, resets) == (["Hafıza"], ["AGENTS.md"], True)  # instruction text
    assert copy.layer_changes(added, removed, resets).endswith("önbellek sıfırlanır")
    assert copy.layer_changes([], [], False) == copy.LAYER_NO_CHANGES


def test_layer_voice_has_no_internal_names_or_semicolons() -> None:
    for text in [*copy.LAYER_DETAILS.values(), *copy.LAYER_LONG.values()]:
        assert ";" not in text and "_" not in text, text
