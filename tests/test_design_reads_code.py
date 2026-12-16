"""design_guide reads the code: package-by-package reading, the card from summaries, no questions
by default, the open-question list at the end (scripted model, synthetic monorepo)."""

import json
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from design_support import (
    MonorepoModel,
    ReactiveLLM,
    agent_for,
    call,
    drive,
    make_monorepo,
    say,
    use,
)

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core import design_entry as de
from openhood.core import design_guide as dg
from openhood.core.events import Event, HarnessIntervened, QuestionAsked, TaskFinished, ToolFinished
from openhood.messages import ToolResult, UserMessage
from openhood.tools import skill as skill_module

pytestmark = pytest.mark.anyio

TASK = "Bu projenin mimari dokümanını hazırla."


@pytest.fixture(autouse=True)
def builtin_skills(monkeypatch: pytest.MonkeyPatch, skills_home: Path) -> None:
    real = Path(skill_module.__file__).resolve().parent.parent / "skills"
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", real)


@pytest.fixture(autouse=True)
def state_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path_factory.mktemp("guide-state")
    monkeypatch.setattr(dg, "STATE_HOME", home)
    return home


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_monorepo(tmp_path)  # no README


def notes(events: list[Event], action: str) -> list[HarnessIntervened]:
    return [
        e
        for e in events
        if isinstance(e, HarnessIntervened) and e.layer == "design_guide" and e.action == action
    ]


def state_of(root: Path) -> dict[str, Any]:
    return json.loads((dg.state_dir_for(root) / "state.json").read_text(encoding="utf-8"))


def prompts_of(model: MonorepoModel) -> list[str]:
    return [h[-1].text for h in model.received if isinstance(h[-1], UserMessage)]


async def test_every_main_package_is_summarised_and_the_card_uses_them(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"
    state = state_of(repo)
    packages = [p["id"] for p in state["packages"]]
    assert {"server/app/api", "server/app/services", "server/app", "client/src"} <= set(packages)
    assert all(p["known"] and p["files"] for p in state["packages"])
    assert model.summaries == packages  # one reading job per package, in order
    card_prompt = next(p for p in prompts_of(model) if p.startswith("[design_guide S1/7 · story]"))
    assert all(f"- {package}:" in card_prompt for package in packages)
    assert "Entry points:" in card_prompt and "server/app/main.py (web-app)" in card_prompt
    assert "API endpoints: 3" in card_prompt and "Order (sqlalchemy)" in card_prompt
    assert "Dependencies of server: fastapi" in card_prompt
    assert "README" not in card_prompt.split("Structure analysis")[0].split("Your summaries")[0]


async def test_the_basis_line_counts_summaries_files_and_modules(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    [story] = [e for e in events if isinstance(e, QuestionAsked)]
    state = state_of(repo)
    n = len(state["packages"])
    files = len({f for p in state["packages"] for f in p["files"]})
    assert story.call_id == "design_guide:story"
    assert story.question.startswith("Projeyi şöyle anladım:\nDayanak: ")
    assert f"Dayanak: {n} paket özeti (" in story.question
    assert f"), {files} dosya okundu, 28 modül analiz edildi." in story.question
    assert "app/services" in story.question  # short names
    assert story.options == copy.DESIGN_STORY_OPTIONS


async def test_the_default_run_asks_the_user_nothing_but_the_card(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    tools = [e for e in events if isinstance(e, ToolFinished)]
    assert not [t for t in tools if t.call.name == "ask_user"]
    assert [q.call_id for q in events if isinstance(q, QuestionAsked)] == ["design_guide:story"]
    state = state_of(repo)
    assert state["stage"] == "done" and state["asked"] == 1
    assert {e["status"] for e in state["ledger"][1:]} == {"open"}  # the gaps wait as open
    doc = (repo / dc.DOC).read_text(encoding="utf-8")
    assert doc.count("Açık soru:") >= 5


async def test_progress_and_sources_are_visible_as_events(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    progress = [n.summary for n in notes(events, "stage") if n.summary.startswith("Paketler")]
    total = len(state_of(repo)["packages"])
    assert progress[0].startswith(f"Paketler okunuyor 1/{total}: ")
    assert progress[-1].startswith(f"Paketler okunuyor {total}/{total}: ")
    reads = notes(events, "read")
    assert len(reads) == total
    for read in reads:
        assert read.data is not None and read.data["files"] and read.data["does"]
        assert all((repo / f).is_file() for f in read.data["files"])  # real sources
    closing = [h[-1].text for h in model.received if isinstance(h[-1], UserMessage)][-1]
    assert "Okuma: " in closing and f"{total} paket" in closing and "model çağrısı" in closing


async def test_open_questions_come_as_one_list_and_answers_go_into_the_document(
    repo: Path,
) -> None:
    model = MonorepoModel(repo)
    answers = ["Evet", "Doğru", "Cevaplayayım", "Sipariş çalışanları ve muhasebe"]

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        answers,
    )

    asked = [q for q in events if isinstance(q, QuestionAsked)]
    ids = [q.call_id for q in asked]
    assert ids[:3] == ["design_guide:offer", "design_guide:story", "design_guide:open_list"]
    assert set(ids[3:]) == {"design_guide:open_answer"} and 1 <= len(ids[3:]) <= dc.QUESTION_BUDGET
    for question in asked[3:]:
        assert question.why and "Neden soruluyor" in question.why  # product language, with a why
        assert not dc.code_names(question.question)
    state = state_of(repo)
    answered = [e for e in state["ledger"] if e["status"] == "answered"]
    assert [e["answer"] for e in answered[1:]] == ["Sipariş çalışanları ve muhasebe"]
    doc = (repo / dc.DOC).read_text(encoding="utf-8")
    number = state["ledger"].index(answered[1]) + 1
    assert (
        f"Sipariş çalışanları ve muhasebe (kullanıcı #{number}, {date.today().isoformat()})" in doc
    )
    assert "Okuma:" in [h[-1].text for h in model.received if isinstance(h[-1], UserMessage)][-1]


async def test_skipping_the_open_list_leaves_the_document_as_it_is(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Doğru", "Geç"],
    )

    assert [q.call_id for q in events if isinstance(q, QuestionAsked)][
        -1
    ] == "design_guide:open_list"
    assert not notes(events, "skip") or any("geçti" in n.summary for n in notes(events, "skip"))
    assert "(kullanıcı #" not in dc.strip_generated((repo / dc.DOC).read_text(encoding="utf-8"))


async def test_the_interview_flag_brings_the_questions_back(repo: Path) -> None:
    model = MonorepoModel(repo)
    agent = agent_for(repo, model, unattended=False, max_steps=200, ask=True)  # type: ignore[arg-type]

    assert agent.design_ask_next is True
    events = await drive(agent, TASK, ["Evet", "Doğru"])

    assert any(q.call_id == "design_guide:story" for q in events if isinstance(q, QuestionAsked))
    assert agent.design_ask_next is False  # one task only


async def test_a_package_without_reads_is_sent_back_once(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    summary = (
        "PAKET ÖZETİ\nPaket: x\nNe yapar: Bir şey yapar.\nKavramlar: a\nArayüz: b\n"
        "Bağımlılık: yok\nOkunan: -"
    )
    plan = de.reading_plan(json.loads(_structure(tmp_path)))
    count = len(plan.packages)
    script = [say(summary)]  # no file read at all
    llm = ReactiveLLM(script)

    agent = agent_for(tmp_path, llm, max_steps=200)
    with pytest.raises(AssertionError):  # the scripted model runs out after the reprompt
        await drive(agent, TASK)

    prompts = [h[-1].text for h in llm.received if isinstance(h[-1], UserMessage)]
    assert prompts[0].startswith("[design_guide S1/7 · read 1/")
    assert prompts[1].startswith("[design_guide S1] The summary of")
    assert "you read no file of this package" in prompts[1] and count >= 3


def _structure(root: Path) -> str:
    script = (
        Path(skill_module.__file__).resolve().parent.parent / "skills/architecture-docs/scripts"
    )
    done = subprocess.run(
        ["python3", str(script / "archdoc.py"), "structure", str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout


async def test_reads_past_the_package_budget_are_refused(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    reads = [
        use(call("read_file", f"r{i}", path="server/app/main.py")) for i in range(de.MAX_READS + 1)
    ]
    llm = ReactiveLLM([*reads])

    with pytest.raises(AssertionError):
        await drive(agent_for(tmp_path, llm, max_steps=200), TASK)

    refused = [
        m
        for h in llm.received[-1:]
        for m in h
        if getattr(m, "role", "") == "tool" and "read budget" in getattr(m, "content", "")
    ]
    assert len(refused) == 1


async def test_a_stale_readme_is_noted_on_the_card_and_in_the_prompt(tmp_path: Path) -> None:
    root = make_monorepo(tmp_path, readme="# Eski\n\nEski bir açıklama.\n")
    old = "2024-01-01T10:00:00"
    env = {"GIT_AUTHOR_DATE": old, "GIT_COMMITTER_DATE": old}
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "readme"], cwd=root, check=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "code"], cwd=root, check=True)
    model = MonorepoModel(root)

    events = await drive(agent_for(root, model, max_steps=200), TASK)  # type: ignore[arg-type]

    [story] = [q for q in events if isinstance(q, QuestionAsked)]
    assert "Not: README koddan " in story.question and "gün eski" in story.question
    card_prompt = next(p for p in prompts_of(model) if p.startswith("[design_guide S1/7 · story]"))
    assert "days older than the latest code change" in card_prompt
    assert state_of(root)["readme_days"] > 600


async def test_a_fresh_readme_adds_no_note(tmp_path: Path) -> None:
    root = make_monorepo(tmp_path, readme="# Güncel\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "all"], cwd=root, check=True)
    model = MonorepoModel(root)

    events = await drive(agent_for(root, model, max_steps=200), TASK)  # type: ignore[arg-type]

    [story] = [q for q in events if isinstance(q, QuestionAsked)]
    assert "README koddan" not in story.question and state_of(root)["readme_days"] is None


async def test_a_card_with_code_names_in_its_user_lines_is_sent_back(repo: Path) -> None:
    technical = (
        "HİKÂYE KARTI\nAmaç: `orders.py` siparişleri alır (çıkarım: server/app/api/orders.py)\n"
        "Kullanıcı: Çalışanlar (çıkarım: client/src/main.tsx)\n"
        "Ana akış: Çalışan Service.open çağırır (çıkarım: server/app/main.py)\n"
        "Kısıt: Tek veritabanı (çıkarım: server/app/models.py)\nTür: full-stack (kod)\n"
    )
    model = MonorepoModel(repo, card=technical)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    [reprompt] = notes(events, "reprompt")[-1:]
    assert "product language" in str(reprompt.data) and "Amaç" in str(reprompt.data)
    [story] = [q for q in events if isinstance(q, QuestionAsked)]
    assert "orders.py" not in story.question and "Service.open" not in story.question


async def test_the_entry_points_reach_the_reading_plan_for_js_and_java(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    structure = json.loads(_structure(tmp_path))

    ranked = [
        p.relative_to(tmp_path).as_posix() for p in de.entry_candidates(tmp_path, "", structure)
    ]

    assert set(ranked[:2]) == {"server/app/main.py", "client/api/server.js"}
    assert "client/src/main.tsx" in ranked


async def test_node_bin_and_spring_boot_entries_are_candidates(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"bin": {"x": "src/cli.ts"}}', encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/cli.ts").write_text("export const run = 1;\n", encoding="utf-8")
    java = tmp_path / "svc/src/main/java/com/acme"
    java.mkdir(parents=True)
    (tmp_path / "svc/pom.xml").write_text("<project/>", encoding="utf-8")
    (java / "App.java").write_text(
        "package com.acme;\n@SpringBootApplication\npublic class App {}\n", encoding="utf-8"
    )
    structure = json.loads(_structure(tmp_path))

    ranked = [
        p.relative_to(tmp_path).as_posix() for p in de.entry_candidates(tmp_path, "", structure)
    ]

    assert ranked == ["svc/src/main/java/com/acme/App.java", "src/cli.ts"]


def test_a_tools_package_is_product_code_but_a_scripts_folder_is_not(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    pkg = tmp_path / "src/openhood/tools"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts").mkdir()

    assert not de.helper_path(tmp_path, "src/openhood/tools/base.py")
    assert de.helper_path(tmp_path, "scripts/seed.py")
    assert de.helper_path(tmp_path, "tools/seed.py")


async def test_the_step_limit_during_reading_still_leaves_a_document(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.core.agent.GUIDE_MIN_STEPS", 4)
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=4), TASK)  # type: ignore[arg-type]

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"
    assert (repo / dc.DOC).is_file()
    assert any("adım sınırı" in n.summary for n in notes(events, "stage"))


async def test_skipping_the_list_costs_no_model_call_and_print_mode_never_offers(
    repo: Path,
) -> None:
    attended = MonorepoModel(repo)
    await drive(
        agent_for(repo, attended, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Doğru", "Geç"],
    )
    closing_calls = len(attended.received)
    assert "[design_guide · done] Give the user" in str(prompts_of(attended)[-1])  # the report
    assert closing_calls == len(attended.received)  # no END prompt after "Geç"

    other = repo.parent / "p"
    other.mkdir()
    make_monorepo(other)
    unattended = MonorepoModel(other)
    events = await drive(agent_for(other, unattended, max_steps=200), TASK)  # type: ignore[arg-type]
    assert "design_guide:open_list" not in [
        q.call_id for q in events if isinstance(q, QuestionAsked)
    ]


async def test_finished_reading_is_replaced_by_a_short_note_in_the_history(repo: Path) -> None:
    model = MonorepoModel(repo)

    await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    final = model.received[-1]
    reads = [
        m
        for m in final
        if isinstance(m, ToolResult) and m.tool_call_id.startswith("r") and m.tool_call_id != "rd"
    ]
    assert reads and all(len(m.content) < 400 for m in reads)
    assert any(m.content.startswith("[package ") for m in reads)
    first_seen = model.received[1]  # the model saw the real file text before its summary
    assert any(isinstance(m, ToolResult) and "1  " in m.content for m in first_seen)


def test_the_read_budget_counts_successful_reads_only(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    skill = dg.builtin_skill()
    assert skill is not None
    guide = dg.DesignGuide(tmp_path, request=TASK, skill=skill, ask_tool=True)
    guide.stage = "read"

    def read(n: int) -> Any:
        return call("read_file", f"c{n}", path="server/app/main.py")

    for n in range(30):  # failed reads (a wrong range, a missing file) cost nothing
        assert guide.allows(read(n)) is None
        guide.saw(read(n), ToolResult(tool_call_id=f"c{n}", content="x", is_error=True), {})
    for n in range(100, 100 + de.MAX_READS):
        assert guide.allows(read(n)) is None
        guide.saw(read(n), ToolResult(tool_call_id=f"c{n}", content="ok"), {})

    refusal = guide.allows(read(999))

    assert refusal is not None and "read budget" in refusal


def test_a_ledger_gap_with_a_code_name_stays_in_the_document_only(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    skill = dg.builtin_skill()
    assert skill is not None
    guide = dg.DesignGuide(tmp_path, request=TASK, skill=skill, ask_tool=True)
    guide.ledger = [
        dg.LedgerEntry("karar", "`advisory_lock` kararının nedeni nedir?", None, "open", "d"),
        dg.LedgerEntry("terim", "OkunamadiSatiri terimi ne anlama geliyor?", None, "open", "d"),
        dg.LedgerEntry("amaç", "Sistemin amacı nedir?", None, "open", "d"),
    ]

    items = guide._collect_open_items()

    assert [i.question for i in items] == ["Sistemin amacı nedir?"]


async def test_the_prompt_gives_a_long_file_its_outline_and_asks_for_end_line(
    tmp_path: Path,
) -> None:
    make_monorepo(tmp_path)
    big = "\n".join(f"def work{i}():\n    return {i}\n" for i in range(150))
    (tmp_path / "server/app/services/big.py").write_text(
        "from app.models import Order\n" + big, encoding="utf-8"
    )
    model = MonorepoModel(tmp_path)

    await drive(agent_for(tmp_path, model, max_steps=200), TASK)  # type: ignore[arg-type]

    first = prompts_of(model)[0]
    services = next(p for p in prompts_of(model) if "app/services (python" in p)
    assert "`start_line` and `end_line`" in first and "`limit`" not in first
    assert "Outline of server/app/services/big.py: L2 def work0" in services


def test_each_readme_of_a_monorepo_is_compared_with_its_own_subtree(tmp_path: Path) -> None:
    root = make_monorepo(tmp_path)
    (root / "server/README.md").write_text("# server\n", encoding="utf-8")
    (root / "client/README.md").write_text("# client\n", encoding="utf-8")
    old = "2024-01-01T10:00:00"
    env = {"GIT_AUTHOR_DATE": old, "GIT_COMMITTER_DATE": old}
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "all"], cwd=root, check=True, env=env)
    (root / "server/app/new.py").write_text("x = 1\n", encoding="utf-8")  # only server moves on
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "server"], cwd=root, check=True)

    assert de.readme_age(root) is None  # no root README
    assert de.readme_age(root, ("client",)) is None  # client did not change
    assert (de.readme_age(root, ("server", "client")) or 0) > 600
