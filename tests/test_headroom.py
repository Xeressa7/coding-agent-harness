"""`eval --headroom`: oracle routing gain from existing results, and the stop rule."""

import json
import random
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli import copy
from openhood.cli.app import app
from openhood.core.evaluation import TaskResult, read_results, summarize
from openhood.core.headroom import (
    MIN_COST_SAVING,
    MIN_PASS_GAIN,
    MixedArms,
    check_arms,
    headroom,
)


def row(task: str, variant: str, passed: bool, cost: float | None, repeat: int = 1) -> TaskResult:
    return TaskResult(
        task_id=task,
        passed=passed,
        reason="done",
        steps=3,
        duration_seconds=1.0,
        input_tokens=10,
        output_tokens=5,
        detail="",
        variant=variant,
        repeat=repeat,
        cost_usd=cost,
        model_costs={} if cost is None else {variant: cost},
    )


def twice(results: list[TaskResult]) -> list[TaskResult]:
    """Every run as two repeats: the oracle needs separate runs to choose and to score."""
    return [replace(r, repeat=n) for r in results for n in (1, 2)]


def test_oracle_takes_the_cheapest_passing_variant_per_task() -> None:
    results = [
        row("t1", "big", True, 1.0), row("t1", "small", True, 0.1),
        row("t2", "big", True, 1.0), row("t2", "small", False, 0.1),
        row("t3", "big", True, 1.0), row("t3", "small", True, 0.1),
        row("t4", "big", True, 1.0), row("t4", "small", True, 0.1),
    ]  # fmt: skip
    found = headroom(twice(results))
    assert found is not None and found.best_variant == "big" and found.tasks == 4
    assert (found.best_pass, found.oracle_pass, found.pass_gain) == (100, 100, 0)
    assert found.best_cost == 4.0
    assert (
        found.oracle_cost is not None and abs(found.oracle_cost - 1.3) < 1e-9
    )  # small where it passes, big for t2
    assert found.cost_saving is not None and abs(found.cost_saving - 0.675) < 1e-9
    assert found.repeats == 2 and found.gain_low <= found.pass_gain <= found.gain_high


def test_a_clear_saving_over_many_tasks_is_justified() -> None:
    results = [
        row(f"t{i}", v, v == "big" or i > 0, c)
        for i in range(12)
        for v, c in (("big", 1.0), ("s", 0.1))
    ]  # the cheap arm fails one task, so the best single arm is the expensive one
    found = headroom(twice(results))
    assert found is not None and found.justified
    assert found.saving_low is not None and found.saving_low > 0.3


def test_one_repeat_gives_no_verdict() -> None:
    found = headroom([row("a", "x", True, 1.0), row("a", "y", False, 0.1)])
    assert found is not None and found.insufficient and not found.justified
    result = CliRunner().invoke(app, ["eval", "--headroom", str(_write(row("a", "x", True, 1.0)))])
    assert result.exit_code == 1 and "Yetersiz veri" in result.output


def test_identical_arms_are_rarely_worth_routing() -> None:
    """Pure noise (4 identical arms, p=0.5, 20 tasks) used to read 'worth it' 200/200 times."""
    rng = random.Random(1)
    wrong = 0
    for _ in range(100):
        results = [
            replace(row(f"t{t}", f"v{v}", rng.random() < 0.5, 1.0), repeat=r)
            for t in range(20)
            for v in range(4)
            for r in (1, 2)
        ]
        found = headroom(results)
        assert found is not None
        wrong += found.justified
    assert wrong <= 10


def test_arms_with_the_same_label_but_another_fingerprint_are_refused(tmp_path: Path) -> None:
    mixed = [
        replace(row("a", "x", True, 1.0), fingerprint="aaa"),
        replace(row("a", "x", True, 1.0), fingerprint="bbb"),
    ]
    with pytest.raises(MixedArms):
        check_arms(mixed)
    path = tmp_path / "r.jsonl"
    path.write_text("\n".join(json.dumps(asdict(r)) for r in mixed), encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", "--headroom", str(path)])
    assert result.exit_code == 1 and "parmak izi" in result.output
    check_arms([row("a", "x", True, 1.0), replace(row("a", "x", True, 1.0), fingerprint="b")])


def test_old_round_results_and_a_torn_last_line_are_read(tmp_path: Path) -> None:
    old = {"task": "T6", "arm": "h", "rep": 1, "wall_s": 3.5, "input": 10, "output": 5,
           "model_calls": 7, "reason": "done", "grade": {"passed": True}, "odd": 1}  # fmt: skip
    path = tmp_path / "results.jsonl"
    path.write_text(json.dumps(old) + "\n" + json.dumps(old)[:30], encoding="utf-8")
    (result,) = read_results(path)
    assert (result.task_id, result.variant, result.repeat, result.passed) == ("T6", "h", 1, True)
    assert (result.steps, result.input_tokens, result.duration_seconds) == (7, 10, 3.5)
    new = {**asdict(row("a", "v", True, None)), "from_the_future": 1}
    path.write_text(json.dumps(new) + "\n", encoding="utf-8")
    assert read_results(path)[0].task_id == "a"
    path.write_text("not json\n" + json.dumps(new) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_results(path)


def test_oracle_can_pass_tasks_no_single_variant_passes() -> None:
    results = [
        row("a", "x", True, 1.0), row("a", "y", False, 0.5),
        row("b", "x", False, 1.0), row("b", "y", True, 0.5),
    ]  # fmt: skip
    found = headroom(twice(results))
    assert found is not None
    assert (found.best_pass, found.oracle_pass, found.pass_gain) == (50, 100, 50)


def test_stop_rule_fires_when_gain_and_saving_are_both_small() -> None:
    results = [
        row(f"t{i}", v, True, cost) for i in range(10) for v, cost in (("big", 1.0), ("small", 0.9))
    ]  # the cheaper variant saves 10% only
    found = headroom(twice(results))
    assert found is not None
    assert found.pass_gain < MIN_PASS_GAIN and (found.cost_saving or 0) < MIN_COST_SAVING
    assert not found.justified


def test_repeats_make_a_cell_pass_by_majority_and_average_the_cost() -> None:
    results = [
        row("t", "v", True, 1.0, 1), row("t", "v", True, 3.0, 2), row("t", "v", False, 2.0, 3),
    ]  # fmt: skip
    found = headroom(results)
    # halves: repeats 1+3 (passes on a tie, mean 1.5) and repeat 2 (3.0); both directions averaged
    assert found is not None and found.best_pass == 100 and found.best_cost == 2.25


def test_only_tasks_every_variant_ran_are_compared() -> None:
    results = [row("a", "x", True, 1.0), row("a", "y", True, 1.0), row("b", "x", True, 9.0)]
    found = headroom(twice(results))
    assert found is not None and found.tasks == 1
    assert headroom([row("a", "x", True, 1.0), row("b", "y", True, 1.0)]) is None
    assert headroom([]) is None


def test_unknown_cost_leaves_only_the_pass_gain() -> None:
    found = headroom(twice([row("a", "x", True, None), row("a", "y", True, None)]))
    assert found is not None and found.cost_saving is None and not found.justified


def test_summary_carries_cost_and_the_split_by_model() -> None:
    first = row("a", "v", True, 1.0)
    second = TaskResult(
        **{**asdict(row("b", "v", True, 3.0)), "model_costs": {"p/m": 2.0, "p/n": 1.0}}
    )
    (summary,) = summarize([first, second])
    assert summary.mean_cost_usd == 2.0
    assert summary.cost_by_model == {"v": 1.0, "p/m": 2.0, "p/n": 1.0}


def test_old_results_without_cost_fields_still_load(tmp_path: Path) -> None:
    from openhood.core.evaluation import read_results

    old = asdict(row("a", "v", True, None))
    del old["cost_usd"], old["model_costs"]
    path = tmp_path / "results.jsonl"
    path.write_text(json.dumps(old) + "\n", encoding="utf-8")
    assert read_results(path)[0].cost_usd is None


def test_eval_headroom_prints_the_table_and_the_verdict_without_model_calls(
    tmp_path: Path,
) -> None:
    rows = [
        row(f"t{i}", v, v == "x" or i > 0, c)
        for i in range(12)
        for v, c in (("x", 1.0), ("y", 0.1))
    ]
    rows = [replace(r, repeat=n) for r in rows for n in (1, 2)]
    path = tmp_path / "results.jsonl"
    path.write_text("\n".join(json.dumps(asdict(r)) for r in rows) + "\n", encoding="utf-8")
    other = tmp_path / "more.jsonl"
    other.write_text(json.dumps(asdict(row("c", "x", True, 1.0))) + "\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", "--headroom", str(path), "--headroom", str(other)])
    assert result.exit_code == 0, result.output
    assert "Yönlendirme payı" in result.output and copy.HEADROOM_JUSTIFIED in result.output
    missing = CliRunner().invoke(app, ["eval", "--headroom", str(tmp_path / "nope.jsonl")])
    assert missing.exit_code == 1


def test_verdict_text_names_the_real_thresholds() -> None:
    assert f"{MIN_PASS_GAIN:.0f} puan" in copy.HEADROOM_NOT_JUSTIFIED
    assert f"%{MIN_COST_SAVING * 100:.0f}" in copy.HEADROOM_NOT_JUSTIFIED


def test_a_free_best_variant_saves_nothing_and_dropped_tasks_are_reported() -> None:
    results = [row("a", "x", True, 0.0), row("a", "y", True, 0.0), row("b", "x", True, 0.0)]
    found = headroom(twice(results))
    assert found is not None and found.best_cost == 0.0 and found.cost_saving == 0.0
    assert found.dropped == ("b",)  # only variant x ran it


def test_output_documents_the_pass_rule_and_lists_dropped_tasks(tmp_path: Path) -> None:
    rows = twice([row("a", "x", True, 1.0), row("a", "y", True, 0.1), row("b", "x", True, 1.0)])
    path = tmp_path / "results.jsonl"
    path.write_text("\n".join(json.dumps(asdict(r)) for r in rows) + "\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", "--headroom", str(path)])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "bootstrap" in flat and "Karşılaştırmadan çıkan" in flat


def _write(*rows: TaskResult) -> Path:
    import tempfile

    path = Path(tempfile.mkdtemp()) / "results.jsonl"
    path.write_text("\n".join(json.dumps(asdict(r)) for r in rows) + "\n", encoding="utf-8")
    return path
