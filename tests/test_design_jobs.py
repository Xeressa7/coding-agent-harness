"""Isolated guide jobs: their own conversation, tool gate, read cap, quota errors; section merge."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from design_support import ReactiveLLM, call, say, use

from openhood.cli import copy
from openhood.core import design_sections as sections
from openhood.core.design_guide import StoryView
from openhood.core.design_jobs import READ_TOOLS, Job, run_job
from openhood.llm.base import UsageLimitError
from openhood.messages import ToolResult, UserMessage
from openhood.tools.base import ToolRegistry
from openhood.tools.read_file import ReadFile

pytestmark = pytest.mark.anyio


def registry(root: Path) -> ToolRegistry:
    return ToolRegistry([ReadFile(root)])


def job(**extra: Any) -> Job:
    return Job(id="j", kind="package", label="p", system="sys", prompt="[p] go", **extra)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in "abcdefgh":
        (tmp_path / f"{name}.py").write_text(f"x = '{name}'\n", encoding="utf-8")
    return tmp_path


async def test_a_job_has_its_own_conversation_and_returns_text_files_and_usage(root: Path) -> None:
    llm = ReactiveLLM([use(call("read_file", "r", path="a.py")), say("özet")])

    result = await run_job(llm, registry(root), job())

    assert result.text == "özet" and result.files == ["a.py"] and result.calls == 2
    first, second = llm.received
    assert [type(m).__name__ for m in first] == ["SystemMessage", "UserMessage"]
    assert any(isinstance(m, ToolResult) and "x = 'a'" in m.content for m in second)


async def test_only_read_tools_run_and_reads_stop_at_the_cap(root: Path) -> None:
    calls = [call("read_file", f"r{i}", path=f"{n}.py") for i, n in enumerate("abcd")]
    llm = ReactiveLLM([use(call("bash", "b", command="ls"), *calls), say("tamam")])

    result = await run_job(llm, registry(root), job(read_cap=2))

    answers = {m.tool_call_id: m for m in llm.received[1] if isinstance(m, ToolResult)}
    assert answers["b"].is_error and "not available" in answers["b"].content
    assert result.files == ["a.py", "b.py"]  # the third and fourth hit the budget
    assert "Read budget" in answers["r2"].content and answers["r2"].is_error


async def test_a_problem_with_the_answer_is_pointed_out_once(root: Path) -> None:
    llm = ReactiveLLM([say("kötü"), say("hâlâ kötü")])

    def check(text: str, result: Any) -> str | None:
        return "fix it" if text != "iyi" else None

    result = await run_job(llm, registry(root), job(check=check))

    assert result.text == "hâlâ kötü" and result.calls == 2  # asked once more, then accepted
    assert isinstance(llm.received[1][-1], UserMessage) and llm.received[1][-1].text == "fix it"


async def test_out_of_steps_forces_an_answer_without_tools(root: Path) -> None:
    reads = [use(call("read_file", f"r{i}", path="a.py")) for i in range(2)]
    llm = ReactiveLLM([*reads, say("zorla")])

    result = await run_job(llm, registry(root), job(max_steps=2))

    assert result.text == "zorla"
    assert "Stop reading" in str(llm.received[-1][-1])


async def test_a_provider_failure_is_a_result_and_a_quota_one_is_named(root: Path) -> None:
    class Failing:
        async def complete(self, history: Sequence[Any], tools: Sequence[Any] = ()) -> Any:
            raise UsageLimitError("quota", "subscription_sharing_usage_limit_exceeded", "later")

    result = await run_job(Failing(), registry(root), job())  # type: ignore[arg-type]

    assert result.error.startswith("UsageLimitError") and result.quota and not result.text


async def test_the_budget_can_stop_a_job_before_its_first_call(root: Path) -> None:
    llm = ReactiveLLM([say("never")])

    result = await run_job(llm, registry(root), job(), stop=lambda: "token sınırı")

    assert result.stopped == "token sınırı" and result.calls == 0 and not llm.received


def test_read_tools_are_the_four_file_readers() -> None:
    assert {"read_file", "list_dir", "search", "glob"} == READ_TOOLS


# --- sections ---------------------------------------------------------------------------------

DOC = (
    "# T\n\n## 1. A\n\n<!-- gen:x -->\nGEN\n<!-- /gen:x -->\n\n(doldur)\n\n"
    "## 2. B\n\nöylesine\n\n## 3. C\n"
)


def test_a_section_is_masked_filled_and_merged_back_with_its_generated_block() -> None:
    section = sections.find(DOC, "1. A")
    assert section is not None
    masked, blocks = sections.mask(sections.body_of(DOC, section))
    assert "<<gen:x>>" in masked and "GEN" not in masked and "x" in blocks

    merged = sections.merge(DOC, "1. A", "Yazı.\n\n<<gen:x>>\n\nSon.")

    assert merged is not None
    assert "## 1. A\n\nYazı.\n\n<!-- gen:x -->\nGEN\n<!-- /gen:x -->\n\nSon.\n\n## 2. B" in merged
    assert "(doldur)" not in merged and "öylesine" in merged  # the other sections stay


def test_a_dropped_block_returns_and_a_forged_one_goes() -> None:
    merged = sections.merge(
        DOC, "1. A", "```markdown\n## 1. A\nYalnız yazı.\n<!-- gen:evil -->x<!-- /gen:evil -->\n```"
    )

    assert merged is not None
    assert "GEN" in merged and "evil" not in merged and "Yalnız yazı." in merged


def test_a_model_that_runs_into_the_next_section_is_cut_off() -> None:
    merged = sections.merge(DOC, "2. B", "Yeni.\n\n## 3. C\nsızdı")

    assert merged is not None and "sızdı" not in merged and "Yeni." in merged


def test_lines_and_check_errors_find_their_sections() -> None:
    assert sections.section_of_line(DOC, 4) == "1. A"
    assert sections.section_of_line(DOC, 12) == "2. B"
    assert sections.section_of_check_error(DOC, "2. bölüm: boş") == "2. B"
    assert sections.section_of_check_error(DOC, "yer tutucu") is None


def test_an_empty_answer_changes_nothing() -> None:
    assert sections.merge(DOC, "1. A", "  \n") is None
    assert sections.merge(DOC, "9. yok", "x") is None


# --- card text ----------------------------------------------------------------------------------


def test_the_card_is_markdown_with_paragraphs_a_list_and_turkish_type_names() -> None:
    view = StoryView("Amaç x", "Kullanıcı y", "Akış z", "Kısıt w", "unknown", "web-service")

    text = copy.design_story(view)

    assert text.startswith("Projeyi şöyle anladım:\n\nDayanak: ")
    assert "\n\n- Amaç: Amaç x\n- Kullanıcı: Kullanıcı y\n- Ana akış: Akış z\n" in text
    assert "- Tür: bilinmiyor" in text and "unknown" not in text.replace("web-service", "")
    assert 'model "web servisi" önerdi' in text


# --- open questions, diagrams, generated blocks ---------------------------------------------------

QUESTIONS = (
    "## 1. A\n\nAçık soru: Kim kullanır?\n\n| Rol | Not |\n|---|---|\n"
    "| a | Açık soru: İletişim kanalı nedir? |\n| b | Açık soru: İletişim kanalı nedir? |\n\n"
    "## 2. B\n\nAçık soru: Kim kullanır?\n\n"
    "Açık soru: Birinci?\nAçık soru: İkinci?\nAçık soru: Üçüncü?\n"
    "Açık soru: Dördüncü?\nAçık soru: Beşinci?\n"
    "\n<!-- gen:g -->\nAçık soru: Üretilen?\n<!-- /gen:g -->\n"
)


def test_repeated_and_too_many_open_questions_are_trimmed_not_the_owned_ones() -> None:
    doc, removed = sections.trim_open(QUESTIONS, protect=[{"dorduncu"}])

    assert doc.count("Kim kullanır") == 1  # the repeat in section 2 is gone
    assert doc.count("İletişim kanalı") == 1 and "| b | — |" in doc  # a cell becomes a dash
    assert "Birinci" in doc and "Dördüncü" in doc  # a ledger-owned question stays past the cap
    assert "Beşinci" not in doc and "Üçüncü" in doc  # 3 per section, the rest goes
    assert "Üretilen" in doc  # generated text is untouched
    assert removed == 3  # the repeat, the cell, and the fifth


def test_an_arrow_the_check_refused_takes_its_diagram_with_it() -> None:
    doc = (
        "## 6. Akış\n\n```mermaid\nsequenceDiagram\n    A->>B: gizli\n```\n\n"
        "```mermaid\nflowchart LR\n    X-->Y\n```\n"
    )
    errors = ["diyagram: `A->>B: gizli`: `a` ile `b` arasında import yok"]

    new, dropped = sections.drop_diagrams(doc, errors)

    assert dropped == 1 and "gizli" not in new and "X-->Y" in new
    assert sections.DIAGRAM_GAP in new
    assert sections.section_of_check_error(doc, errors[0]) == "6. Akış"


def test_text_replaced_outside_generated_blocks_only() -> None:
    doc = "a (doldur)\n<!-- gen:x -->\n(doldur)\n<!-- /gen:x -->\nb (doldur)"

    new = sections.replace_outside_gen(doc, "(doldur)", "BOŞ")

    assert new == "a BOŞ\n<!-- gen:x -->\n(doldur)\n<!-- /gen:x -->\nb BOŞ"


def test_an_unpaired_generated_comment_of_a_model_is_dropped() -> None:
    doc = "## 1. A\n\n<!-- gen:x -->\nGEN\n<!-- /gen:x -->\n\n## 2. B\n\nmetin\n"

    merged = sections.merge(doc, "1. A", "Yazı.\n<!-- gen:y -->\nMetin\n<!-- /gen:z -->\nSon.")

    assert merged is not None
    assert "gen:y" not in merged and "gen:z" not in merged
    assert "Yazı." in merged and "Son." in merged and "## 2. B\n\nmetin" in merged
    assert "GEN" in merged  # the block it owns came back


async def test_a_used_up_plan_is_found_by_the_error_class_not_by_words(root: Path) -> None:
    class Words:
        async def complete(self, history: Sequence[Any], tools: Sequence[Any] = ()) -> Any:
            raise RuntimeError("quota billing usage_limit exceeded your plan")  # only words

    result = await run_job(Words(), registry(root), job())  # type: ignore[arg-type]

    assert result.error and not result.quota  # not a plan error: the guide must not stop on it


def test_a_reason_is_asked_in_section_nine_only_and_repeats_across_sections_go() -> None:
    doc = (
        "## 4. Strateji\n\nAçık soru: Katmanlı yapı neden seçildi? (tahmin: x)\n\n"
        "## 9. Kararlar\n\nAçık soru: Katmanlı yapı neden seçildi?\n\n"
        "Açık soru: Bu dokümanın üretildiği commit nedir?\n\n"
        "- test yolu: Açık soru: Test dosyaları nerede? (çıkarım)\n\n"
        "Açık soru: Paydaşlarla iletişim kanalı nedir?\n"
    )

    new, removed = sections.trim_open(doc, protect=[])

    assert new.count("Katmanlı yapı") == 1 and "## 9. Kararlar\n\nAçık soru: Katmanlı" in new
    assert "commit" not in new and "Test dosyaları" not in new
    assert "- test yolu: —" in new  # an inline question becomes a dash, the line stays
    assert "Paydaşlarla" in new and removed == 3
