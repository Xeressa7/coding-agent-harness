"""The layers page: its data, what an experiment measured about one layer, and applying a change."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop import layers as layers_data
from openhood.cli.desktop.experiments import measured_layers
from openhood.cli.desktop.service import DesktopService
from openhood.cli.desktop.tasks import TaskRecord
from openhood.cli.layer_menu import build_menu, layer_names
from openhood.core.anatomy import DEFAULT_PRESET, get_preset
from openhood.llm.base import ModelInfo
from openhood.llm.providers import Provider, get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage

DEFAULT = get_preset(DEFAULT_PRESET)
BOTH = (f"openai/luna · {DEFAULT_PRESET}-loop_guard", f"openai/luna · {DEFAULT_PRESET}")


def row(variant: str, task: str, passed: bool, **more: object) -> str:
    made = {"task_id": task, "variant": variant, "passed": passed, "reason": "done", "steps": 4}
    return json.dumps({**made, "fingerprint": variant[-6:], **more}) + "\n"


def experiment(evals: Path, name: str, *lines: str) -> Path:
    folder = evals / name
    folder.mkdir(parents=True)
    (folder / "results.jsonl").write_text("".join(lines), encoding="utf-8")
    return folder


def test_two_arms_that_differ_in_one_layer_measure_that_layer(tmp_path: Path) -> None:
    off, on = BOTH
    lines = [
        *(row(off, f"t{i}", i > 7, steps=20, reason="step_limit", cost_usd=0.4) for i in range(10)),
        *(row(on, f"t{i}", True, steps=8, cost_usd=0.2) for i in range(10)),
        row(on, "t99", False),  # the other arm was stopped before this one: not counted
        row(f"openai/sol · {DEFAULT_PRESET}+memory", "t1", True),  # another model
        row(f"openai/luna · {DEFAULT_PRESET}-loop_guard-skills", "t1", True),  # 1 and 2 layers off
        row("elle yazılmış ad", "t1", True),
    ]
    experiment(tmp_path, "20261201", *lines)
    found = measured_layers(tmp_path)
    assert set(found) == {"loop_guard", "skills"}
    item = found["loop_guard"]
    assert (item.off.passed, item.on.passed, item.on.runs, item.tasks) == (2, 10, 10, 10)
    assert not item.overlap and [r.passed for r in item.pair] == [False, True]
    shown = layers_data.measured(item)
    assert shown["verdict"] == "Fark belirgin." and "açıkken" in shown["why"]
    assert shown["rows"] == [
        (copy.DESKTOP_MEASURE_STEPS, "20,0", "8,0"),
        (copy.DESKTOP_MEASURE_COST, "$0.40", "$0.20"),
        (copy.DESKTOP_MEASURE_LIMIT, "10", "0"),
    ]
    assert shown["pair"]["off"]["outcome"] == "adım sınırı, 20 adım"


def test_ranges_that_overlap_say_no_arm_is_better_and_the_newest_experiment_counts(
    tmp_path: Path,
) -> None:
    off, on = BOTH
    experiment(tmp_path, "20261201", *(row(a, f"t{i}", True) for a in BOTH for i in range(5)))
    experiment(tmp_path, "20261202", row(off, "yeni", False), row(on, "yeni", True))
    (tmp_path / "20261203").mkdir()  # an experiment that has no result yet
    experiment(tmp_path, "20261204", "{bozuk\n", row(on, "t", True))
    item = measured_layers(tmp_path)["loop_guard"]
    assert item.pair[0].task_id == "yeni" and item.overlap
    assert layers_data.measured(item)["verdict"] == "Başarı farkı kesin değil."
    assert measured_layers(tmp_path / "yok") == {}


def test_a_run_shows_its_steps_only_from_a_log_inside_the_experiment(tmp_path: Path) -> None:
    off, on = BOTH
    folder = experiment(
        tmp_path / "evals",
        "20261201",
        row(off, "t", False, log="C:\\eski\\evals\\20261201\\runs\\kol\\t-r1.jsonl"),
        row(on, "t", True, log="/x/runs/../../disarida.jsonl"),
    )
    log = folder / "runs" / "kol" / "t-r1.jsonl"
    log.parent.mkdir(parents=True)
    events = [
        {"kind": "task_started", "task": "t"},
        {"kind": "harness_intervened", "step": 2, "layer": "loop_guard"},
        {"kind": "task_finished", "reason": "done", "steps": 4},
    ]
    log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (tmp_path / "disarida.jsonl").write_text(json.dumps(events[0]) + "\n", encoding="utf-8")
    pair = layers_data.measured(measured_layers(tmp_path / "evals")["loop_guard"])["pair"]
    assert pair["off"]["harness"] == [2] and pair["on"]["harness"] == []


def test_the_page_lists_every_layer_and_how_often_it_stepped_in(tmp_path: Path) -> None:
    def task(**layers: int) -> TaskRecord:
        found = tuple(layers.items())
        return TaskRecord(tmp_path, "iş", "done", 1, 1.0, None, datetime.now(), layers=found)

    tasks = [task(loop_guard=2, skills=1), task(skills=1), *[task(skills=1)] * 28, task(memory=9)]
    page = layers_data.page(get_preset(DEFAULT_PRESET + "+memory-skills"), tasks)
    rows = {r["name"]: r for g in page["groups"] for r in g["rows"]}
    assert set(rows) == layer_names()
    assert [g["key"] for g in page["groups"]][:2] == ["instructions", "context"]
    assert page["now"].endswith("ürün varsayılanından farkı: + Hafıza, − Skill'ler.")
    assert rows["loop_guard"]["seen"] == "son 30 görevde 2 kez araya girdi"
    assert rows["skills"]["seen"] == "son 30 görevin hepsinde araya girdi"
    assert rows["memory"]["seen"] == ""  # the 31st task is not counted
    assert not rows["design_guide"]["command"] and "`" not in rows["persistent_cwd"]["detail"]
    assert layers_data.page(DEFAULT, [])["now"].endswith("ürün varsayılanı.")


@pytest.mark.parametrize("layer", sorted(layer_names() - {"design_guide"}))
def test_the_command_compares_the_default_with_one_layer_the_other_way(layer: str) -> None:
    words = layers_data.measure_command(layer).split()
    one, other = (get_preset(words[i + 1]) for i, w in enumerate(words) if w == "--anatomy")
    assert one == DEFAULT
    assert build_menu(one).on ^ build_menu(other).on == {layer}


async def no_models(provider: Provider) -> list[ModelInfo]:
    return []


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[DesktopService]:
    root = tmp_path / "proje"
    root.mkdir()

    def make() -> ChatSession:
        return ChatSession(
            provider=get_provider("openai"),
            model="gpt-6-luna",
            effort=None,
            anatomy=DEFAULT,
            make_llm=lambda provider, model, effort: ScriptedLLM([AssistantMessage(text="selam")]),
            load_models=no_models,
            load_prompt=lambda anatomy: "Sen bir test ajanısın.",
            root=root,
            sessions_dir=tmp_path / "logs",
            save_choice=saved.append,
        )

    service = DesktopService(make(), make, evals_dir=tmp_path / "evals")
    yield service
    await service.aclose()


saved: list[ChatSession] = []


@pytest.mark.anyio
async def test_a_change_reaches_the_next_task_and_is_saved_once(service: DesktopService) -> None:
    session_id = service.start("selam")
    assert session_id is not None
    tab = service.opened[0].tab
    assert (await service.layers(session_id))["busy"] is True
    refused = await service.set_layers(session_id, [], None)
    assert refused == {"ok": False, "text": copy.DESKTOP_LAYERS_BUSY}
    while tab.working:
        await asyncio.sleep(0.01)

    saved.clear()
    wanted = sorted(build_menu(DEFAULT).on - {"skills"})
    assert (await service.set_layers(session_id, wanted, None))["ok"] is True
    assert saved == [tab.session]  # the others follow without writing the settings again
    page = await service.layers()  # no session: what the next task runs with
    assert "− Skill'ler" in page["now"] and page["pack"] == "bash"
    assert service.home()["layers"] == copy.desktop_layers_on(len(wanted))

    assert (await service.set_layers(None, wanted, "full"))["ok"] is True
    page = await service.layers()
    assert page["pack"] == "full" and "paket full" in page["now"]
    assert sorted(r["name"] for g in page["groups"] for r in g["rows"] if r["on"]) == wanted


@pytest.mark.anyio
async def test_an_unknown_layer_or_pack_changes_nothing(service: DesktopService) -> None:
    before = await service.layers()
    assert (await service.set_layers(None, ["yok"], None))["ok"] is False
    assert (await service.set_layers(None, [], "yok"))["ok"] is False
    assert await service.layers() == before
