"""design_guide reads the code: package-by-package reading, the card from summaries, no questions
by default, the open-question list at the end (scripted model, synthetic monorepo)."""

import asyncio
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
    drive,
    make_monorepo,
    say,
)

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core import design_entry as de
from openhood.core import design_guide as dg
from openhood.core.events import Event, HarnessIntervened, QuestionAsked, TaskFinished, ToolFinished
from openhood.messages import SystemMessage, TokenUsage, ToolResult, UserMessage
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
    assert story.question.startswith("Projeyi şöyle anladım:\n\nDayanak: ")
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
    answers = ["Evet", "Devam", "Doğru", "Cevaplayayım", "Sipariş çalışanları ve muhasebe"]

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        answers,
    )

    asked = [q for q in events if isinstance(q, QuestionAsked)]
    ids = [q.call_id for q in asked]
    assert ids[:4] == [
        "design_guide:offer",
        "design_guide:budget",
        "design_guide:story",
        "design_guide:open_list",
    ]
    assert set(ids[4:]) == {"design_guide:open_answer"} and 1 <= len(ids[4:]) <= dc.QUESTION_BUDGET
    for question in asked[4:]:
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
        ["Evet", "Devam", "Doğru", "Geç"],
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
    events = await drive(agent, TASK, ["Evet", "Devam", "Doğru"])

    assert any(q.call_id == "design_guide:story" for q in events if isinstance(q, QuestionAsked))
    assert agent.design_ask_next is False  # one task only


async def test_a_summary_without_its_main_line_is_sent_back_once(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    plan = de.reading_plan(json.loads(_structure(tmp_path)))
    llm = ReactiveLLM([say("PAKET ÖZETİ\nPaket: x\nKavramlar: a"), say("hâlâ yok")])

    agent = agent_for(tmp_path, llm, max_steps=200)
    with pytest.raises(AssertionError):  # the scripted model runs out after the first package
        await drive(agent, TASK)

    prompts = [h[-1].text for h in llm.received if isinstance(h[-1], UserMessage)]
    assert prompts[0].startswith("[design_guide S1/7 · read 1/")
    assert prompts[1].startswith("[design_guide S1] The summary of")
    assert "Ne yapar: missing" in prompts[1] and len(plan.packages) >= 3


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


async def test_skipping_the_list_costs_no_model_call_and_print_mode_never_offers(
    repo: Path,
) -> None:
    attended = MonorepoModel(repo)
    await drive(
        agent_for(repo, attended, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Devam", "Doğru", "Geç"],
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


def is_job(history: tuple[Any, ...]) -> bool:
    return (
        bool(history)
        and isinstance(history[0], SystemMessage)
        and history[0].text.startswith(("You read one part", "You write one section"))
    )


async def test_what_a_reading_job_reads_never_enters_the_main_history(repo: Path) -> None:
    model = MonorepoModel(repo)

    await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    jobs = [h for h in model.received if is_job(h)]
    main = [h for h in model.received if not is_job(h)]
    assert all("### " in str(h[1]) for h in jobs if "S1/7 · read" in str(h[1]))  # files handed in
    assert main and not any(isinstance(m, ToolResult) for h in main for m in h)
    longest_job = max(len(str(h)) for h in jobs)
    assert max(len(str(h)) for h in main) < 4 * longest_job  # no growth: stays small


async def test_each_section_is_one_job_with_its_own_short_context(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    sections = [h for h in model.received if is_job(h) and "S4 · section" in str(h[1])]
    titles = [first_line(h) for h in sections]
    assert len(sections) == len(set(titles)) == dg_groups()  # one call each, none twice
    assert all(len(h) == 2 for h in sections)  # system and prompt: nothing else
    notes_ = [n for n in notes(events, "stage") if n.summary.startswith("Bölüm yazıldı")]
    assert len(notes_) == dg_groups()
    assert all(n.data and n.data["usage"]["calls"] == 1 for n in notes_)
    assert all(not h[0].text.startswith("x") for h in sections)  # no tool in these jobs


def first_line(history: tuple[Any, ...]) -> str:
    return str(history[1].text).split("\n", 1)[0]


async def test_a_failing_section_is_asked_again_alone(repo: Path) -> None:
    model = MonorepoModel(repo)

    await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    asked = [first_line(h) for h in model.received if is_job(h) and "S4 · section" in str(h[1])]
    assert len(asked) == len(set(asked))  # the honest scripted model needs no second round


class SlowModel(MonorepoModel):
    """Counts how many reading jobs are inside `complete` at the same time."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.inside = 0
        self.most = 0

    async def complete(self, history: Any, tools: Any = ()) -> Any:
        self.inside += 1
        self.most = max(self.most, self.inside)
        await asyncio.sleep(0.01)
        try:
            return await super().complete(history, tools)
        finally:
            self.inside -= 1


async def test_jobs_run_in_parallel_up_to_the_limit(repo: Path) -> None:
    model = SlowModel(repo)
    agent = agent_for(repo, model, max_steps=200)  # type: ignore[arg-type]
    agent.design_parallel = 3

    events = await drive(agent, TASK)

    assert 2 <= model.most <= 3
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


def test_the_estimate_grows_with_the_reading_and_names_calls(repo: Path) -> None:
    structure = json.loads(_structure(repo))
    plan = de.reading_plan(structure)

    tokens, calls = dg.estimate_cost(plan)

    assert 60_000 < tokens < 350_000 and calls <= 25


async def test_the_user_sees_the_estimate_and_may_cancel(repo: Path) -> None:
    model = MonorepoModel(repo)

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Vazgeç"],
    )

    budget = next(
        q for q in events if isinstance(q, QuestionAsked) and q.call_id.endswith("budget")
    )
    assert "Tahmini maliyet" in budget.question and "bin token" in budget.question
    assert not model.received  # nothing was read or written
    assert not (repo / dc.DOC).exists()
    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "done"


async def test_a_run_past_twice_its_estimate_stops_and_leaves_a_consistent_document(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dg, "BUDGET_FACTOR", 1.0)  # reading fits, the section jobs run past it
    model = UsageModel(repo, tokens=12_000)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    state = state_of(repo)
    assert state["incomplete"] is True and "token sınırı" in state["stop_reason"]
    assert (repo / dc.DOC).is_file() and "(doldur)" not in doc_text(repo)
    closing = prompts_of(model)[-1]
    assert "Yarım kaldı: token sınırı" in closing and "/design" in closing
    assert isinstance(events[-1], TaskFinished)
    assert len(state["sections_done"]) < 14  # it did not write them all


def doc_text(root: Path) -> str:
    return (root / dc.DOC).read_text(encoding="utf-8")


class UsageModel(MonorepoModel):
    """Every answer reports `tokens` of input."""

    def __init__(self, root: Path, tokens: int = 0, quota_after: int | None = None) -> None:
        super().__init__(root)
        self.tokens = tokens
        self.quota_after = quota_after
        self.sections_answered = 0

    async def complete(self, history: Any, tools: Any = ()) -> Any:
        if (
            self.quota_after is not None
            and is_job(tuple(history))
            and "S4 · section" in str(history[1])
        ):
            if self.sections_answered >= self.quota_after:
                raise RuntimeError("subscription_sharing_usage_limit_exceeded: try later")
            self.sections_answered += 1
        reply = await super().complete(history, tools)
        return reply.model_copy(update={"usage": TokenUsage(input_tokens=self.tokens)})


async def test_a_quota_error_keeps_the_half_document_and_design_continues_from_it(
    repo: Path,
) -> None:
    model = UsageModel(repo, quota_after=2)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    state = state_of(repo)
    assert state["incomplete"] is True and "kota doldu" in state["stop_reason"]
    assert len(state["sections_done"]) == 6  # the first two groups: about, 0 to 4
    assert "Yarım kaldı: kota doldu" in prompts_of(model)[-1]
    assert notes(events, "degrade")
    written = set(state["sections_done"])

    # a new /design run: the finished sections are skipped, the rest is written
    again = UsageModel(repo)
    agent = agent_for(repo, again, max_steps=200)  # type: ignore[arg-type]
    agent.design_next = True
    resumed = await drive(agent, "devam")

    asked = [first_line(h) for h in again.received if is_job(h)]
    assert asked and not any(any(w in a for w in written) for a in asked)  # none rewritten
    assert len(asked) == dg_groups() - 2
    after = state_of(repo)
    assert after["incomplete"] is False and len(after["sections_done"]) == 14
    assert not any(isinstance(q, QuestionAsked) for q in resumed)  # no card, no questions
    assert "(doldur)" not in doc_text(repo)


def dg_groups() -> int:
    from design_support import sections_count

    return sections_count()


async def test_past_the_soft_limit_the_user_decides_and_stopping_keeps_a_consistent_document(
    repo: Path,
) -> None:
    model = UsageModel(repo, tokens=10_000)

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Devam", "Doğru", "Burada bitir", "Geç"],
    )

    asked = [q for q in events if isinstance(q, QuestionAsked)]
    over = next(q for q in asked if q.call_id.endswith("overrun"))
    assert "Tahmin aşıldı" in over.question and "daha harcanır" in over.question
    assert over.options == ("Devam", "Burada bitir")
    state = state_of(repo)
    assert state["incomplete"] is True and "burada bitirdi" in state["stop_reason"]
    assert "(doldur)" not in doc_text(repo)  # what was not written became open questions
    assert "Yarım kaldı" in prompts_of(model)[-1]


async def test_going_on_past_the_soft_limit_writes_every_section(repo: Path) -> None:
    model = UsageModel(repo, tokens=10_000)

    events = await drive(
        agent_for(repo, model, unattended=False, max_steps=200),  # type: ignore[arg-type]
        TASK,
        ["Evet", "Devam", "Doğru", "Devam", "Geç"],
    )

    assert [q.call_id.split(":")[1] for q in events if isinstance(q, QuestionAsked)].count(
        "overrun"
    ) == 1  # asked once, not again
    state = state_of(repo)
    assert state["incomplete"] is False and len(state["sections_done"]) == 14
    assert "(doldur)" not in doc_text(repo)


async def test_unattended_runs_keep_the_hard_limit_and_never_ask(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dg, "BUDGET_FACTOR", 1.2)
    model = UsageModel(repo, tokens=40_000)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    assert not [q for q in events if isinstance(q, QuestionAsked) and q.call_id.endswith("overrun")]
    assert "token sınırı" in state_of(repo)["stop_reason"]


def new_guide(root: Path) -> dg.DesignGuide:
    skill = dg.builtin_skill()
    assert skill is not None
    return dg.DesignGuide(root, request=TASK, skill=skill, ask_tool=True)


async def test_repairs_never_touch_generated_blocks(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    guide = new_guide(tmp_path)
    doc = (
        "## 1. A\n\n<!-- gen:glossary -->\n| Terim (belge) | 1 |\n<!-- /gen:glossary -->\n\n"
        "Söz. (belge)\n"
    )
    guide._write_doc(doc)  # pyright: ignore[reportPrivateUsage]
    guide._gen_snapshot = dc.gen_bodies(doc)  # pyright: ignore[reportPrivateUsage]

    await guide._repair()  # pyright: ignore[reportPrivateUsage]

    after = (tmp_path / dc.DOC).read_text(encoding="utf-8")
    assert "| Terim (belge) | 1 |" in after  # the script's own tag stays
    assert "Söz. (çıkarım)" in after  # the model's bare tag is weakened
    assert not dc.changed_blocks(guide._gen_snapshot, after)  # pyright: ignore[reportPrivateUsage]


def test_each_open_ledger_row_goes_to_one_section_and_answers_to_all(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    guide = new_guide(tmp_path)
    guide.ledger = [
        dg.LedgerEntry("hikâye", "Kart doğru mu?", "Doğru", "answered", "d"),
        dg.LedgerEntry("paydaş", "Kimler kullanıyor?", None, "open", "d"),
        dg.LedgerEntry("kalite", "Hangi hedef?", None, "open", "d"),
        dg.LedgerEntry("karar", "Neden?", None, "open", "d"),
    ]

    first = guide._ledger_text(["Bu doküman hakkında", "0. Tur", "1. Giriş"])  # pyright: ignore
    quality = guide._ledger_text(["8. Kesişen", "9. Kararlar", "10. Kalite"])  # pyright: ignore

    assert "Kimler kullanıyor?" in first and "Hangi hedef?" not in first
    assert "Hangi hedef?" in quality and "Neden?" in quality and "Kimler" not in quality
    assert "answered «Doğru»" in first and "answered «Doğru»" in quality


async def test_diagram_sections_get_the_real_dependency_edges(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    guide = new_guide(tmp_path)
    guide.facts = (
        "# Olgular\n\n## Bileşenler ve bağımlılıklar\n- app (5 modül) → —\n"
        "- app.api (7 modül) → app, app.services\n\n## Modüller\n- x.py (1)\n"
    )
    guide._write_doc("## 2. B\n\ntext\n\n## 5. Yapı taşları\n\ntext\n")  # pyright: ignore

    plain = guide._group_job(["2. B"])  # pyright: ignore[reportPrivateUsage]
    drawing = guide._group_job(["5. Yapı taşları"])  # pyright: ignore[reportPrivateUsage]

    assert plain is not None and drawing is not None
    assert "app.api (7 modül) → app, app.services" in drawing.prompt
    assert "needs `A → B` below" in drawing.prompt and "Components of the code" not in plain.prompt


async def test_a_package_summary_longer_than_the_old_limit_is_not_lost(repo: Path) -> None:
    long = "Sipariş işlerini yürütür, " + "ayrıntılı bir cümle. " * 40
    model = MonorepoModel(repo, summary_does=long)

    events = await drive(agent_for(repo, model, max_steps=200), TASK)  # type: ignore[arg-type]

    state = state_of(repo)
    assert all(p["known"] for p in state["packages"])
    assert not [n for n in notes(events, "degrade") if "özetlenemedi" in n.summary]
    [story] = [q for q in events if isinstance(q, QuestionAsked)]
    assert "Özetlenemeyen" not in story.question
