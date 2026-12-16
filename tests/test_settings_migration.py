"""A saved anatomy that is only a former product default must not pin the old default."""

import json
from pathlib import Path

import pytest

from openhood.core.anatomy import (
    DEFAULT_PRESET,
    LEGACY_DEFAULTS,
    get_preset,
    is_product_default,
    normalize_anatomy,
)
from openhood.core.config import SETTINGS_REVISION, Settings, load_settings, save_settings


def write(path: Path, **fields: object) -> str:
    path.write_text(json.dumps({"provider": "opencode-go", **fields}), encoding="utf-8")
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("saved", LEGACY_DEFAULTS)
def test_former_defaults_read_as_no_choice(tmp_path: Path, saved: str) -> None:
    path = tmp_path / "settings.json"
    write(path, anatomy=saved)

    settings = load_settings(path)

    assert settings.anatomy is None and settings.revision == SETTINGS_REVISION
    assert settings.provider == "opencode-go"


def test_the_users_real_shape_is_migrated_and_the_file_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    before = write(
        path, anatomy="bash+tool_guidance+skills+timeout_hint+context_prune", effort="max"
    )

    settings = load_settings(path)

    assert settings.anatomy is None and settings.effort == "max"
    assert path.read_text(encoding="utf-8") == before  # migration happens in memory only
    assert is_product_default(get_preset(DEFAULT_PRESET))


def test_layer_order_does_not_hide_a_former_default() -> None:
    assert normalize_anatomy("bash+skills+tool_guidance") is None


@pytest.mark.parametrize(
    "custom", ["files", "bash+loop_guard", "full", "bash+tool_guidance+skills+finish_check"]
)
def test_a_deliberate_anatomy_is_kept(tmp_path: Path, custom: str) -> None:
    path = tmp_path / "settings.json"
    write(path, anatomy=custom)

    assert load_settings(path).anatomy == custom


def test_unknown_names_pass_through_so_the_caller_can_report_them() -> None:
    assert normalize_anatomy("uydurma") == "uydurma"
    assert normalize_anatomy(None) is None


def test_a_bash_chosen_after_the_migration_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    write(path, anatomy="bash")
    save_settings(load_settings(path).model_copy(update={"anatomy": "bash"}), path)

    assert json.loads(path.read_text(encoding="utf-8"))["revision"] == SETTINGS_REVISION
    assert load_settings(path).anatomy == "bash"  # the experiment base, chosen on purpose


def test_new_settings_start_at_the_current_revision() -> None:
    assert Settings().revision == SETTINGS_REVISION and Settings().anatomy is None


def test_a_bash_chosen_on_purpose_after_revision_one_survives_revision_two(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"anatomy": "bash", "revision": 1}), encoding="utf-8")
    assert load_settings(path).anatomy == "bash"
    path.write_text(json.dumps({"anatomy": "bash"}), encoding="utf-8")  # no revision: old default
    assert load_settings(path).anatomy is None


def test_a_revision_one_default_is_still_reset(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    old = "bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction"
    path.write_text(json.dumps({"anatomy": old, "revision": 1}), encoding="utf-8")
    assert load_settings(path).anatomy is None


def test_unknown_settings_fields_survive_a_save(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"revision": 2, "future_key": {"x": 1}, "model": "m"}), encoding="utf-8"
    )
    save_settings(load_settings(path), path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["future_key"] == {"x": 1} and saved["model"] == "m"
