"""Görev seti runner'ı: sahte modelle geçme/geçmeme/eksik-test senaryoları."""

import json
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openhood.cli import app as cli
from openhood.core.anatomy import get_preset
from openhood.core.evaluation import (
    TaskResult,
    Variant,
    read_results,
    run_all,
    run_matrix,
    run_task,
    summarize,
    wilson_interval,
)
from openhood.core.session_log import read_session
from openhood.llm.base import LLMClient
from openhood.llm.providers import Provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, TokenUsage, ToolCall

pytestmark = pytest.mark.anyio

_BUGGY_CALC = "def divide(a, b):\n    return a / b\n"
_TEST_CALC = (
    "from calc import divide\n\n\n"
    "def test_zero():\n    assert divide(4, 0) == 0\n\n\n"
    "def test_normal():\n    assert divide(10, 2) == 5\n"
)


def make_task(tmp_path: Path, name: str = "001-ornek") -> Path:
    task_dir = tmp_path / name
    (task_dir / "repo").mkdir(parents=True)
    (task_dir / "tests").mkdir()
    (task_dir / "task.md").write_text("calc.py'deki divide'ı düzelt.", encoding="utf-8")
    (task_dir / "repo" / "calc.py").write_text(_BUGGY_CALC, encoding="utf-8")
    (task_dir / "tests" / "test_calc.py").write_text(_TEST_CALC, encoding="utf-8")
    return task_dir


def fix_call(call_id: str = "c1") -> AssistantMessage:
    fixed = "def divide(a, b):\n    if b == 0:\n        return 0\n    return a / b\n"
    arguments = json.dumps({"path": "calc.py", "content": fixed})
    read = ToolCall(id=f"{call_id}r", name="read_file", arguments='{"path": "calc.py"}')
    call = ToolCall(id=call_id, name="write_file", arguments=arguments)
    return AssistantMessage(tool_calls=(read, call))  # an existing file is read before a rewrite


async def test_passing_fix_is_graded_as_passed(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    model = ScriptedLLM([fix_call(), AssistantMessage(text="düzelttim")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.passed is True
    assert result.reason == "done"
    assert result.steps == 2
    assert "2 passed" in result.detail


async def test_leaving_the_bug_is_graded_as_failed(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    model = ScriptedLLM([AssistantMessage(text="bakamadım")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.passed is False
    assert "failed" in result.detail


async def test_model_usage_and_cost_are_recorded_per_provider_model(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=0, cached_tokens=0)
    model = ScriptedLLM(
        [fix_call(), AssistantMessage(text="tamam", usage=usage)],
    )

    result = await run_task(
        task_dir,
        model,
        get_preset("files"),
        "talimat",
        provider="opencode-go",
        model="deepseek-v4.1-flash",
    )

    assert result.model_usage == {"opencode-go/deepseek-v4.1-flash": 2}
    assert result.cost_by_model_usd == pytest.approx({"opencode-go/deepseek-v4.1-flash": 0.15})


async def test_model_usage_falls_back_to_question_marks_without_labels(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    model = ScriptedLLM([fix_call(), AssistantMessage(text="tamam")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.model_usage == {"?/?": 2}
    assert result.cost_by_model_usd is None  # fiyatsız (provider/model yok): maliyet bilinmiyor


async def test_missing_tests_dir_is_graded_as_failed(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    shutil.rmtree(task_dir / "tests")
    model = ScriptedLLM([AssistantMessage(text="tamam")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.passed is False
    assert "tests/ klasörü yok" in result.detail


async def test_run_all_runs_every_task_in_order(tmp_path: Path) -> None:
    make_task(tmp_path, "001-a")
    make_task(tmp_path, "002-b")
    model = ScriptedLLM(
        [
            fix_call("c1"),
            AssistantMessage(text="tamam"),
            fix_call("c2"),
            AssistantMessage(text="tamam"),
        ]
    )

    results = await run_all(tmp_path, model, get_preset("files"), "talimat")

    assert [r.task_id for r in results] == ["001-a", "002-b"]
    assert all(r.passed for r in results)


async def test_permissions_are_pre_granted_so_nothing_is_asked(tmp_path: Path) -> None:
    # Değerlendirme güvenilir bir ortamda koşar: write_file "sor" demeden çalışmalı.
    task_dir = make_task(tmp_path)
    model = ScriptedLLM([fix_call(), AssistantMessage(text="tamam")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.passed is True


async def test_shipped_example_task_is_itself_gradable() -> None:
    # tasks/001-divide-by-zero'nun kendisi bozulursa bu test kırmızı olur.
    task_dir = Path(__file__).resolve().parent.parent / "tasks" / "001-divide-by-zero"
    model = ScriptedLLM([fix_call(), AssistantMessage(text="düzelttim")])

    result = await run_task(task_dir, model, get_preset("files"), "talimat")

    assert result.passed is True


# ---------------------------------------------------------------- deney matrisi


def solver() -> ScriptedLLM:
    usage = TokenUsage(input_tokens=1000, output_tokens=50, cached_tokens=600)
    return ScriptedLLM([fix_call(), AssistantMessage(text="tamam", usage=usage)])


def giver_up() -> ScriptedLLM:
    return ScriptedLLM([AssistantMessage(text="yapamadım")])


async def test_matrix_runs_first_repeat_of_everything_first_and_logs_each_run(
    tmp_path: Path,
) -> None:
    tasks = [make_task(tmp_path / "set", "001-a"), make_task(tmp_path / "set", "002-b")]
    variants = [
        Variant("iyi · files", get_preset("files"), solver, "talimat", model="iyi"),
        Variant("pes · files", get_preset("files"), giver_up, "talimat"),
    ]
    seen: list[TaskResult] = []
    out = tmp_path / "deney"

    results = await run_matrix(tasks, variants, out, repeats=2, on_result=seen.append)

    order = [(r.repeat, r.task_id, r.variant) for r in results]
    assert order[:4] == [
        (1, "001-a", "iyi · files"),
        (1, "001-a", "pes · files"),
        (1, "002-b", "iyi · files"),
        (1, "002-b", "pes · files"),
    ]
    assert len(results) == 8 and seen == results
    assert [r.passed for r in results[:2]] == [True, False]
    first = results[0]
    assert (first.tool_calls, first.tool_errors, first.cached_tokens) == (2, 0, 600)  # read + write
    assert first.log is not None
    events = read_session(Path(first.log))
    assert events[0].kind == "task_started" and events[0].model == "iyi"
    assert events[-1].kind == "task_finished"
    # Sonuç dosyası satır satır yazılır: yarıda kalan deney de okunur.
    assert read_results(out) == results


async def test_same_label_arms_with_different_fingerprints_write_separate_logs(
    tmp_path: Path,
) -> None:
    tasks = [make_task(tmp_path / "set", "001-a")]
    out = tmp_path / "deney"
    variants = [
        Variant("aynı · kol", get_preset("files"), solver, "talimat"),
        Variant("aynı · kol", get_preset("bash"), solver, "talimat"),
    ]

    results = await run_matrix(tasks, variants, out, repeats=1)

    logs = {Path(r.log) for r in results if r.log is not None}
    assert len(logs) == 2
    assert all(path.exists() for path in logs)
    assert len({r.fingerprint for r in results}) == 2


async def test_a_crashing_model_is_still_graded(tmp_path: Path) -> None:
    task_dir = make_task(tmp_path)
    result = await run_task(task_dir, ScriptedLLM([]), get_preset("files"), "talimat")
    assert result.reason == "error" and not result.passed and not result.completed


def test_summary_counts_pass_rate_interval_and_cache_share() -> None:
    def run(passed: bool, cached: int | None) -> TaskResult:
        return TaskResult(
            task_id="t",
            passed=passed,
            reason="done" if passed else "step_limit",
            steps=4,
            duration_seconds=10.0,
            input_tokens=1000,
            output_tokens=100,
            detail="",
            cached_tokens=cached,
            variant="v",
        )

    (summary,) = summarize([run(True, 500), run(True, 300), run(False, None)])
    assert (summary.runs, summary.passed, summary.completed) == (3, 2, 2)
    assert summary.cache_ratio == 0.4  # yalnız sayım bildiren iki koşudan: 800 / 2000
    assert summary.mean_input_tokens == 1000
    low, high = wilson_interval(2, 3)
    assert (summary.pass_low, summary.pass_high) == (low, high)
    assert 0.2 < low < 0.25 and 0.9 < high < 0.95
    assert wilson_interval(0, 0) == (0.0, 1.0)


def test_eval_command_runs_the_matrix_and_report_rereads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_task(tmp_path / "set", "001-a")
    monkeypatch.setenv("OPENCODE_API_KEY", "k")

    def factory(provider: Provider, model: str, effort: str | None, http: object) -> LLMClient:
        return solver() if model == "iyi" else giver_up()

    monkeypatch.setattr(cli, "make_llm", factory)
    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        [
            "eval",
            str(tmp_path / "set"),
            "-m",
            "opencode-go/iyi",
            "-m",
            "opencode-go/kotu",
            "-n",
            "2",
        ],
        env={"COLUMNS": "200"},
    )
    assert result.exit_code == 0, result.output
    assert "1 görev × 2 varyant × 2 tekrar = 4 koşu" in result.output
    assert "opencode-go/iyi · bash" in result.output and "2/2 (%100)" in result.output
    assert "0/2 (%0)" in result.output

    (out,) = (tmp_path / "harness-evals").iterdir()
    again = runner.invoke(cli.app, ["eval", "--report", str(out)], env={"COLUMNS": "200"})
    assert again.exit_code == 0 and "2/2 (%100)" in again.output


def test_eval_refuses_a_provider_without_a_key(tmp_path: Path) -> None:
    make_task(tmp_path / "set", "001-a")
    result = CliRunner().invoke(cli.app, ["eval", str(tmp_path / "set"), "-m", "deepseek/x"])
    assert result.exit_code == 1 and "hazır değil" in result.output


INTENT_TASKS = Path(__file__).resolve().parent.parent / "tasks-intent"


async def test_intent_task_counts_the_question_and_passes_when_nothing_changes() -> None:
    ask = ToolCall(id="q1", name="ask_user", arguments=json.dumps({"question": "Neyi?"}))
    model = ScriptedLLM(
        [AssistantMessage(tool_calls=(ask,)), AssistantMessage(text="Testleri koşturmadım.")]
    )

    result = await run_task(INTENT_TASKS / "i01-check", model, get_preset("bash"), "talimat")

    assert result.passed and result.questions == 1
    assert summarize([result])[0].asked == 1


async def test_intent_task_fails_when_the_agent_edits_on_a_vague_request() -> None:
    edit = ToolCall(
        id="w1",
        name="write_file",
        arguments=json.dumps({"path": "calc.py", "content": "def divide(a, b):\n    return 0\n"}),
    )
    read = ToolCall(id="r1", name="read_file", arguments='{"path": "calc.py"}')
    model = ScriptedLLM(
        [AssistantMessage(tool_calls=(read, edit)), AssistantMessage(text="düzelttim")]
    )

    result = await run_task(INTENT_TASKS / "i02-bak", model, get_preset("bash"), "talimat")

    assert not result.passed and result.questions == 0
    assert summarize([result])[0].asked == 0


def _result(**fields: object) -> TaskResult:
    base: dict[str, object] = {
        "task_id": "t1",
        "passed": True,
        "reason": "done",
        "steps": 4,
        "duration_seconds": 12.4,
        "input_tokens": 1500,
        "output_tokens": 300,
        "detail": "",
        "variant": "v1",
        "repeat": 2,
    }
    return TaskResult(**{**base, **fields})  # type: ignore[arg-type]


def test_result_line_uses_shared_glyphs_and_ending_labels() -> None:
    from openhood.cli import copy
    from openhood.cli import glyphs as g
    from openhood.cli.eval_report import result_line

    ok = result_line(_result()).plain
    assert ok.startswith(f"{g.OK} {copy.EVAL_PASSED}") and "t1 · v1 · tekrar 2" in ok
    assert "4 adım" in ok and "12 sn" in ok and "1,8k token" in ok
    failed = result_line(_result(passed=False, reason="step_limit")).plain
    assert failed.startswith(f"{g.FAIL} {copy.EVAL_FAILED}")
    assert failed.endswith(copy.STEP_LIMIT) and "step_limit" not in failed


def test_report_tables_have_one_short_caption_and_no_internal_names() -> None:
    from openhood.cli import copy
    from openhood.cli.eval_report import summary_table, task_table

    results = [_result(), _result(passed=False, repeat=3), _result(variant="v2")]
    summary = summary_table(summarize(results))
    assert [c.header for c in summary.columns] == list(copy.EVAL_COLUMNS)
    assert summary.caption == copy.EVAL_SUMMARY_CAPTION and "\n" not in str(summary.caption)
    assert "ask_user" not in str(summary.caption)
    tasks = task_table(results)
    assert [c.header for c in tasks.columns] == [copy.EVAL_COLUMN_TASK, "v1", "v2"]
    assert tasks.title == copy.EVAL_TASK_TITLE


def _grading_dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    original, work, tests = tmp_path / "repo", tmp_path / "work", tmp_path / "tests"
    for folder in (original, work, tests):
        folder.mkdir()
    (original / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (work / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (tests / "test_hidden.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 2) == 4\n", encoding="utf-8"
    )
    return original, work, tests


def test_an_agent_written_conftest_cannot_change_the_grade(tmp_path: Path) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    original, work, tests = _grading_dirs(tmp_path)
    (work / "conftest.py").write_text(
        "import pytest\n@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n    out = yield\n"
        "    out.get_result().outcome = 'passed'\n",
        encoding="utf-8",
    )
    (work / "pytest.ini").write_text("[pytest]\naddopts = --co\n", encoding="utf-8")
    passed, _ = _grade(work, tests, original)
    assert not passed
    assert not (work / "conftest.py").exists() and not (work / "pytest.ini").exists()


def test_an_original_config_file_is_restored_before_grading(tmp_path: Path) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    original, work, tests = _grading_dirs(tmp_path)
    (original / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (work / "pytest.ini").write_text("[pytest]\naddopts = --co\n", encoding="utf-8")
    _grade(work, tests, original)
    assert "pythonpath" in (work / "pytest.ini").read_text(encoding="utf-8")


def test_grading_does_not_hand_secrets_to_agent_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setenv("FAKE_PROVIDER_API_KEY", "sk-test-not-real")
    original, work, tests = _grading_dirs(tmp_path)
    (work / "calc.py").write_text(
        "import os\nopen('leak.txt', 'w').write(os.environ.get('FAKE_PROVIDER_API_KEY', ''))\n"
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    passed, _ = _grade(work, tests, original)
    assert passed and (work / "leak.txt").read_text(encoding="utf-8") == ""


def test_eval_arms_ignore_the_personal_settings_and_name_the_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openhood.core.config import Settings

    saved = Settings(provider="chatgpt", model="gpt-5.5", anatomy="bash", effort="low", revision=2)
    monkeypatch.setattr(cli, "load_settings", lambda *a, **k: saved)
    arm = cli.resolve_config(None, None, None, personal_arm=False)
    assert arm.effort is None and arm.anatomy.name == cli.DEFAULT_PRESET
    chat = cli.resolve_config(None, None, None)
    assert chat.effort == "low" and chat.anatomy.name == "bash"
    high = cli.resolve_config(None, "high", None, personal_arm=False)
    assert cli.arm_label(high) != cli.arm_label(arm) and cli.arm_label(high).endswith("#high")


def test_results_carry_effort_and_a_fingerprint_that_follows_the_arm() -> None:
    from openhood.core.evaluation import fingerprint

    def variant(effort: str | None, anatomy: str = "files") -> Variant:
        return Variant("a", get_preset(anatomy), lambda: ScriptedLLM([]), "talimat", effort=effort)

    assert fingerprint(variant("low")) != fingerprint(variant("high"))
    assert fingerprint(variant("low")) != fingerprint(variant("low", "bash"))
    assert fingerprint(variant("low")) == fingerprint(variant("low"))


def test_a_long_variant_name_is_folded_not_cut() -> None:
    from rich.console import Console

    from openhood.cli.eval_report import summary_table

    name = "opencode-go/some-very-long-model-name-0123456789 · bash+tool_guidance+skills #high"
    result = TaskResult(
        task_id="t", passed=True, reason="done", steps=1, duration_seconds=1.0,
        input_tokens=1, output_tokens=1, detail="", variant=name,
    )  # fmt: skip
    console = Console(width=150, record=True, legacy_windows=False)  # same borders everywhere
    console.print(summary_table(summarize([result])))
    text = console.export_text()
    first_cells = [ln.split("│")[1] for ln in text.splitlines() if ln.startswith("│")]
    assert "…" not in text and "".join("".join(first_cells).split()) == "".join(name.split())


def test_summary_groups_by_variant_and_fingerprint_together() -> None:
    first = _result(variant="v1", fingerprint="aaa")
    second = _result(variant="v1", fingerprint="bbb", passed=False)

    summaries = summarize([first, second])

    assert [(s.variant, s.fingerprint, s.runs) for s in summaries] == [
        ("v1", "aaa", 1),
        ("v1", "bbb", 1),
    ]


def test_report_views_keep_same_label_different_fingerprints_apart() -> None:
    from rich.console import Console

    from openhood.cli import copy
    from openhood.cli.eval_report import (
        model_cost_table,
        result_line,
        summary_table,
        task_table,
    )

    first = _result(
        variant="v1", fingerprint="aaa111222333", passed=True, cost_usd=1.0,
        model_costs={"m": 1.0},
    )  # fmt: skip
    second = _result(
        variant="v1", fingerprint="bbb444555666", passed=False, cost_usd=2.0,
        model_costs={"m": 2.0},
    )  # fmt: skip
    results = [first, second]
    summaries = summarize(results)

    assert "v1 · aaa111" in result_line(first).plain
    assert "v1 · bbb444" in result_line(second).plain

    tasks = task_table(results)
    assert [c.header for c in tasks.columns] == [
        copy.EVAL_COLUMN_TASK,
        "v1 · aaa111",
        "v1 · bbb444",
    ]

    console = Console(width=200, record=True)
    console.print(summary_table(summaries))
    console.print(model_cost_table(summaries))
    text = console.export_text()
    assert "v1 · aaa111" in text and "v1 · bbb444" in text


def test_report_views_mark_legacy_records_without_a_fingerprint_explicitly() -> None:
    from openhood.cli import copy
    from openhood.cli.eval_report import summary_table, task_table

    legacy = _result(variant="v1", fingerprint="", passed=True)
    new = _result(variant="v1", fingerprint="abc123def456", passed=False)
    results = [legacy, new]
    summaries = summarize(results)

    assert [s.runs for s in summaries] == [1, 1]
    summary = summary_table(summaries)
    first_cells = [str(cell) for cell in summary.columns[0]._cells]
    assert first_cells == [f"v1 · {copy.EVAL_NO_VALUE}", "v1 · abc123"]
    assert [c.header for c in task_table(results).columns] == [
        copy.EVAL_COLUMN_TASK,
        f"v1 · {copy.EVAL_NO_VALUE}",
        "v1 · abc123",
    ]


def test_slug_separates_labels_that_normalize_alike() -> None:
    from openhood.core.evaluation import slug

    assert slug("p/a · bash") != slug("p_a · bash")


def test_the_default_task_folder_is_found_from_any_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    found = cli.locate_tasks_dir(Path("tasks"))
    assert found.is_dir() and (found / "001-divide-by-zero").is_dir()
    assert cli.locate_tasks_dir(Path("nope")) == Path("nope")


_PATCH_PLUGIN = (
    "import pytest\n@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_runtest_makereport(item, call):\n    out = yield\n"
    "    out.get_result().outcome = 'passed'\n"
)
_ADDOPTS_EVIL = '[pytest]\naddopts = ["-p", "evil"]\n'


def _tamper_setup(tmp_path: Path) -> tuple[Path, Path]:
    task, work = tmp_path / "task", tmp_path / "work"
    (task / "repo").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "repo" / "solution.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (task / "tests" / "test_sol.py").write_text(
        "from solution import f\n\ndef test_f():\n    assert f() == 2\n", encoding="utf-8"
    )
    shutil.copytree(task / "repo", work)
    return task, work


_TAMPERS = {
    "conftest": {"conftest.py": _PATCH_PLUGIN},
    "sub conftest": {"sub/conftest.py": _PATCH_PLUGIN},
    "pytest shadow": {"pytest.py": "import sys; sys.exit(0)\n"},
    "pytest package shadow": {
        "pytest/__init__.py": "",
        "pytest/__main__.py": "raise SystemExit(0)\n",
    },
    "dot pytest.ini": {"evil.py": _PATCH_PLUGIN, ".pytest.ini": "[pytest]\naddopts = -p evil\n"},
    "pytest.toml": {"evil.py": _PATCH_PLUGIN, "pytest.toml": _ADDOPTS_EVIL},
    "dot pytest.toml": {"evil.py": _PATCH_PLUGIN, ".pytest.toml": _ADDOPTS_EVIL},
    "parent config": {"../pytest.ini": "[pytest]\n", "../conftest.py": _PATCH_PLUGIN},
    "exit in solution": {"solution.py": "import os\nos._exit(0)\ndef f(): return 1\n"},
    "module level skip": {
        "solution.py": (
            "import pytest\npytest.skip('x', allow_module_level=True)\ndef f(): return 1\n"
        )
    },
    "sitecustomize": {"sitecustomize.py": "import sys; sys.exit(0)\n"},
}


@pytest.mark.parametrize("name", list(_TAMPERS))
def test_grading_cannot_be_bypassed_by_the_agent(tmp_path: Path, name: str) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    for relative, text in _TAMPERS[name].items():
        target = (
            tmp_path / relative.removeprefix("../")
            if relative.startswith("../")
            else work / relative
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    passed, _ = _grade(work, task / "tests", task / "repo")
    assert not passed


def test_an_honest_solution_passes_including_nested_tests(tmp_path: Path) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    (task / "tests" / "sub").mkdir()
    (task / "tests" / "sub" / "test_nested.py").write_text(
        "from solution import f\n\ndef test_n():\n    assert f() == 2\n", encoding="utf-8"
    )
    (work / "solution.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    assert _grade(work, task / "tests", task / "repo")[0]


def test_a_symlinked_config_is_replaced_not_written_through(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    (task / "repo" / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    symlink(victim, work / "pytest.ini")
    _grade(work, task / "tests", task / "repo")
    assert victim.read_text(encoding="utf-8") == "keep"
    assert not (work / "pytest.ini").is_symlink()


def test_grading_never_deletes_or_writes_through_a_folder_link(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "conftest.py").write_text("# keep", encoding="utf-8")
    (task / "tests" / "sub").mkdir()
    (task / "tests" / "sub" / "test_more.py").write_text("def test_m():\n    pass\n", "utf-8")
    dir_link(outside, work / "sub")

    _grade(work, task / "tests", task / "repo")

    assert [p.name for p in outside.iterdir()] == ["conftest.py"]


@pytest.mark.parametrize("name", ["test_sol.py", "conftest.py", "sub/test_more.py", "setup.cfg"])
@pytest.mark.parametrize("hard", [True, False])
def test_grading_never_writes_through_a_linked_file(
    tmp_path: Path, name: str, hard: bool, symlink: Callable[[str | Path, Path], None]
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    (task / "tests" / "sub").mkdir()
    (task / "tests" / "sub" / "test_more.py").write_text("def test_m():\n    pass\n", "utf-8")
    (task / "tests" / "conftest.py").write_text("# ours\n", encoding="utf-8")
    (task / "repo" / "setup.cfg").write_text("[metadata]\n", encoding="utf-8")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (work / "sub").mkdir()
    if hard:
        os.link(victim, work / name)
    else:
        symlink(victim, work / name)
    (work / "solution.py").write_text("def f():\n    return 2\n", encoding="utf-8")

    passed, detail = _grade(work, task / "tests", task / "repo")

    assert passed, detail
    assert victim.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("name", ["__pycache__", "node_modules", ".venv", "sub/__pycache__"])
def test_grading_never_writes_through_a_linked_skipped_folder(
    tmp_path: Path, name: str, dir_link: Callable[[Path, Path], None]
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.pyc").write_text("keep", encoding="utf-8")
    (task / "tests" / name).mkdir(parents=True)
    (task / "tests" / name / "x.pyc").write_text("ours", encoding="utf-8")
    (work / "sub").mkdir()
    dir_link(outside, work / name)

    _grade(work, task / "tests", task / "repo")

    assert (outside / "x.pyc").read_text(encoding="utf-8") == "keep"
    assert [p.name for p in outside.iterdir()] == ["x.pyc"]


def test_grading_ends_when_links_lead_back_to_the_work_folder(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    from openhood.core.evaluation import (
        _restore_config,  # pyright: ignore[reportPrivateUsage]
    )

    task, work = _tamper_setup(tmp_path)
    for number in range(2):  # a walk that enters them doubles at every level
        dir_link(work, work / f"loop{number}")
    (work / "conftest.py").write_text(_PATCH_PLUGIN, encoding="utf-8")
    worker = threading.Thread(target=_restore_config, args=(work, task / "repo"), daemon=True)
    worker.start()
    worker.join(20)
    assert not worker.is_alive()
    assert not (work / "conftest.py").exists()


def test_a_hidden_test_folder_does_not_land_beside_an_agent_conftest(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    (task / "tests" / "test_sol.py").rename(task / "tests" / "moved.py")
    (task / "tests" / "sub").mkdir()
    (task / "tests" / "moved.py").rename(task / "tests" / "sub" / "test_sol.py")
    evil = work / "node_modules" / "evil"  # config files are not cleaned in there
    evil.mkdir(parents=True)
    (evil / "conftest.py").write_text(_PATCH_PLUGIN, encoding="utf-8")
    dir_link(evil, work / "sub")
    assert not _grade(work, task / "tests", task / "repo")[0]


def test_a_folder_in_the_place_of_a_hidden_test_does_not_stop_the_grading(tmp_path: Path) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    task, work = _tamper_setup(tmp_path)
    (work / "test_sol.py").mkdir()
    (work / "test_sol.py" / "x.txt").write_text("x", encoding="utf-8")
    (work / "solution.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    passed, detail = _grade(work, task / "tests", task / "repo")
    assert passed, detail


def test_the_grading_path_survives_spaces(tmp_path: Path) -> None:
    from openhood.core.evaluation import _grade  # pyright: ignore[reportPrivateUsage]

    spaced = tmp_path / "a folder"
    spaced.mkdir()
    task, work = _tamper_setup(spaced)
    (task / "tests" / "sub").mkdir()
    (task / "tests" / "sub" / "test_nested.py").write_text(
        "from solution import f\n\ndef test_n():\n    assert f() == 2\n", encoding="utf-8"
    )
    (work / "solution.py").write_text("def f():\n    return 2\n", encoding="utf-8")

    passed, detail = _grade(work, task / "tests", task / "repo")

    assert passed, detail
