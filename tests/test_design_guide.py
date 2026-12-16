"""design_guide end to end: stages, gates, ledger, repairs, off-by-default (scripted model)."""

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from design_support import (
    CARD,
    READS,
    SUMMARY,
    ReactiveLLM,
    agent_for,
    call,
    drive,
    fill,
    interview_questions,
    make_project,
    say,
    section_reply,
    section_step,
    sections_count,
    use,
)

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core import design_guide as dg
from openhood.core.events import (
    Event,
    HarnessIntervened,
    QuestionAsked,
    TaskFinished,
    TaskStarted,
    ToolFinished,
)
from openhood.core.session_log import history_from_events
from openhood.messages import AssistantMessage, SystemMessage, ToolCall, ToolResult, UserMessage
from openhood.tools import skill as skill_module

pytestmark = pytest.mark.anyio

TASK = "Bu projenin mimari dokümanını hazırla."


def today() -> str:
    return date.today().isoformat()


@pytest.fixture(autouse=True)
def builtin_skills(monkeypatch: pytest.MonkeyPatch, skills_home: Path) -> None:
    """The suite empties the built-in skill folder; the guide needs the real one."""
    real = Path(skill_module.__file__).resolve().parent.parent / "skills"
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", real)


@pytest.fixture(autouse=True)
def state_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path_factory.mktemp("guide-state")
    monkeypatch.setattr(dg, "STATE_HOME", home)
    return home


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return make_project(tmp_path)


def guide_notes(events: list[Event]) -> list[HarnessIntervened]:
    return [e for e in events if isinstance(e, HarnessIntervened) and e.layer == "design_guide"]


def summaries(events: list[Event], action: str) -> list[str]:
    return [n.summary for n in guide_notes(events) if n.action == action]


def results(events: list[Event], name: str) -> list[ToolFinished]:
    return [e for e in events if isinstance(e, ToolFinished) and e.call.name == name]


def doc_of(root: Path) -> str:
    return (root / dc.DOC).read_text(encoding="utf-8")


def state_of(root: Path) -> dict[str, Any]:
    return json.loads((dg.state_dir_for(root) / "state.json").read_text(encoding="utf-8"))


def last_prompt(llm: ReactiveLLM) -> str:
    message = llm.received[-1][-1]
    assert isinstance(message, UserMessage)
    return message.text


def full_script(root: Path, *, ask: bool = False) -> list[Any]:
    return [
        READS,
        say(SUMMARY),
        use(call("bash", "b0", command="ls")),  # refused: no shell while the card is written
        say(CARD),
        *(interview_questions() if ask else []),
        *fill(),
        say("Rapor iletildi."),
    ]


# --- -p run: nobody answers ---------------------------------------------------------------------


async def test_unattended_run_never_invents_user_answers(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    finished = events[-1]
    assert isinstance(finished, TaskFinished) and finished.reason == "done"
    doc = doc_of(project)
    assert not dc.USER_TAG.findall(dc.strip_generated(doc))  # zero (kullanıcı) tags
    assert dc.open_question_count(doc, "") >= 6  # one per gap the code cannot answer
    assert doc.count("— (cevap yok)") == 6  # the interview table: story + five topics
    assert not (project / "other.md").exists()
    assert not (project / ".openhood").exists()  # the guide's state is user level
    assert (dg.state_dir_for(project) / "facts.txt").is_file()
    assert (dg.state_dir_for(project) / "structure.json").is_file()
    state = state_of(project)
    assert state["stage"] == "done" and state["asked"] == 1  # only the card was shown
    assert [e["status"] for e in state["ledger"]] == ["unanswered"] + ["open"] * 5
    assert state["check"] == {"status": "GEÇTİ", "errors": []}
    assert not results(events, "ask_user")  # the default flow never asks
    assert [q.call_id for q in events if isinstance(q, QuestionAsked)] == ["design_guide:story"]


async def test_the_interview_mode_asks_the_topics_and_records_no_answers(project: Path) -> None:
    llm = ReactiveLLM(full_script(project, ask=True))

    events = await drive(agent_for(project, llm, ask=True), TASK)

    state = state_of(project)
    assert state["asked"] == 6 and [e["status"] for e in state["ledger"]] == ["unanswered"] * 6
    texts = [r.result.content for r in results(events, "ask_user") if not r.result.is_error]
    assert len(texts) == 5 and all(t.startswith("No answer. Write") for t in texts)
    assert not any("most reasonable assumption" in t for t in texts)
    assert len(summaries(events, "block")) == 2  # bash and the bad question


async def test_every_transition_is_recorded_as_a_harness_note(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    stages = summaries(events, "stage")
    for marker in (
        "S0 olgular",
        "Paketler okunuyor 1/1",
        "S1 1 paket özeti tamam",
        "S1 kart tamam",
        "hikâye onayı",
        "kart onaylandı → S3 iskelet",
        "S4 doldurma bitti",
        "S5 check: GEÇTİ",
        "S6 rapor",
    ):
        assert any(marker in s for s in stages), marker
    assert len(summaries(events, "block")) == 1  # bash (the card stage); jobs have no write tool


async def test_every_package_summary_is_recorded_with_the_files_it_rests_on(
    project: Path,
) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    [read] = [n for n in guide_notes(events) if n.action == "read"]
    assert read.data is not None and read.data["package"] == "app"
    assert {"app/core.py", "app/store.py"} <= set(read.data["files"])  # what the job was handed
    assert "Ofiste tek dongle" in read.data["does"]
    assert "1/1: app" in read.summary and "3 dosyadan" in read.summary
    assert set(state_of(project)["packages"][0]["files"]) == set(read.data["files"])


async def test_the_model_cannot_run_commands_or_write_elsewhere(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    refused = [r.result.content for r in results(events, "bash")]
    assert refused and "not available in this stage" in refused[0]
    assert not (project / "other.md").exists()


async def test_the_closing_prompt_carries_the_harness_report(project: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    closing = last_prompt(llm)
    assert closing.startswith("[design_guide · done]")
    assert f"Mimari doküman: {dc.DOC}" in closing
    assert "Doğrulama (archdoc check): GEÇTİ" in closing
    assert "Görüşme: 1 soru soruldu, 0 cevaplandı." in closing
    assert "Okuma: 1 paket, 3 dosya" in closing and "1 model çağrısı" not in closing
    assert "Kapsam ihlali: yok" in closing


async def test_without_git_the_scope_check_says_it_could_not_run(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    assert "Kapsam ihlali: denetlenemedi" in last_prompt(llm)


async def test_the_card_and_reading_list_reach_the_model_prompts(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    prompts = [h[-1].text for h in llm.received if isinstance(h[-1], UserMessage)]
    assert prompts[0].startswith("[design_guide S1/7 · read 1/1]")
    assert "Package 1/1: app (python, 3 files" in prompts[0] and "app/core.py" in prompts[0]
    assert "at most one round of 3 files" in prompts[0]
    card_prompt = next(p for p in prompts if p.startswith("[design_guide S1/7 · story]"))
    assert "Ne yapar" not in card_prompt and "app: Ofiste tek dongle" in card_prompt
    assert "Read: app/core.py, app/store.py" in card_prompt
    assert "do not ask the user" in card_prompt
    s4 = next(
        p
        for p in prompts
        if p.startswith("[design_guide S4 · section ")
        and "1. Giriş ve hedefler" in p.split("\n")[0]
    )
    assert "Amaç: Ofiste tek dongle'ı sırayla açar (belge: README.md)" in s4
    assert "[paydaş]" in s4 and "[kalite]" not in s4 and 'as "Açık soru:' in s4  # each row once
    s10 = next(
        p
        for p in prompts
        if p.startswith("[design_guide S4 · section ") and "10. Kalite" in p.split("\n")[0]
    )
    assert "[kalite]" in s10 and "[paydaş]" not in s10
    assert "app: Ofiste tek dongle" in s4 and "<<<SECTION" in s4  # summaries and the skeleton


# --- interactive run ---------------------------------------------------------------------


def interactive_questions() -> list[Any]:
    return [
        use(
            call(
                "ask_user",
                "q2",
                question="[kalite] Dongle açılışı kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
            call(
                "ask_user",
                "q3",
                question="[kısıt] plan belgesi tek dongle diyor; başka var mı?",
                options=["Yok", "Süre"],
            ),
        ),
        use(
            call(
                "ask_user",
                "q4",
                question="[karar] depo durumu dosyada tutuyor; neden?",
                options=["Tek süreç", "Bağımlılık azlığı"],
            ),
            call(
                "ask_user",
                "q5",
                question="[terim] YDS kodda geçiyor; ne demek?",
                options=["Yapı Denetim Sistemi", "Başka"],
            ),
        ),
        say("GÖRÜŞME BİTTİ"),
    ]


def first_prompt(history: Any) -> str:
    return next(m.text for m in history if isinstance(m, UserMessage))


def answered_section(history: Any) -> AssistantMessage:
    prompt = first_prompt(history)
    text = section_reply(prompt)
    lines = (
        f"Dongle açılışı 30 sn sürmeli. (kullanıcı #2, {today()})\n\n"
        f"Depo durumu dosyada tutuluyor; neden: Tek süreç. (kullanıcı #4, {today()})\n\n"
    )
    return say(
        text.replace("## 1. Giriş ve hedefler\n\n", f"## 1. Giriş ve hedefler\n\n{lines}", 1)
    )


def job_prompts(llm: ReactiveLLM, marker: str) -> list[str]:
    """First prompts of the jobs (their own histories) whose prompt starts with `marker`."""
    found = [first_prompt(h) for h in llm.received if h and isinstance(h[0], SystemMessage)]
    return [p for p in found if p.startswith(marker)]


async def test_interactive_answers_become_user_tagged_text(project: Path) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *interactive_questions(),
            *[answered_section] * sections_count(),
            say("Rapor iletildi."),
            say("Tamam."),
        ]
    )
    answers = ["Evet", "Devam", "Doğru", "30 sn", "Yok", "Tek süreç", "Yapı Denetim Sistemi", "Geç"]

    events = await drive(agent_for(project, llm, unattended=False, ask=True), TASK, answers)

    asked = [e for e in events if isinstance(e, QuestionAsked)]
    assert asked[0].call_id == "design_guide:offer" and asked[0].options[0] == "Evet"
    assert asked[1].call_id == "design_guide:budget" and asked[1].options == ("Devam", "Vazgeç")
    assert "Tahmini maliyet" in asked[1].question and "token" in asked[1].question
    assert asked[2].call_id == "design_guide:story"
    assert asked[2].question.startswith("Projeyi şöyle anladım:")
    assert "- Tür: komut satırı aracı" in asked[2].question  # the harness's type, in Turkish
    assert "\n\n- Amaç:" in asked[2].question  # paragraphs apart: Markdown keeps them
    assert "Betik" in asked[2].question  # the model proposed another type
    assert all(q.options[-1] == copy.DESIGN_SKIP_OPTION for q in asked[3:-1])  # added by harness
    state = state_of(project)
    ledger = state["ledger"]
    # the story row only: a confirmed card does not turn other rows into user answers
    assert [e["status"] for e in ledger] == ["answered"] * 5
    assert ledger[0]["answer"] == "Doğru"
    assert state["asked"] == 5 and state["check"]["status"] == "GEÇTİ"
    doc = doc_of(project)
    assert dc.strip_generated(doc).count("(kullanıcı #") == 2
    assert "| kalite |" in doc and "| 30 sn |" in doc


async def test_dont_know_and_stop_words_turn_into_open_questions(project: Path) -> None:
    ask = [
        use(
            call(
                "ask_user",
                "q1",
                question="[paydaş] çekirdek çalışanlar; okur kim?",
                options=["Sahip", "Geliştirici"],
            ),
            call(
                "ask_user",
                "q2",
                question="[kalite] Dongle açılışı kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
        ),
        use(  # the interview is over after "yeter": this one is refused
            call(
                "ask_user",
                "q4",
                question="[karar] depo dosyada; neden?",
                options=["Tek süreç", "Az bağımlılık"],
            ),
        ),
        say("GÖRÜŞME BİTTİ"),
    ]
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *ask,
            *fill(),
            say("ok"),
            say("Tamam."),
        ]
    )

    answers = ["Evet", "Devam", "Düzelt", "Okur ofis çalışanı", "Bilmiyorum", "yeter", "Geç"]
    events = await drive(agent_for(project, llm, unattended=False, ask=True), TASK, answers)
    asked = [e for e in events if isinstance(e, QuestionAsked)]
    assert asked[3].call_id == "design_guide:story_fix" and asked[3].options == ()  # free text
    assert state_of(project)["story"] == {"status": "corrected", "text": "Okur ofis çalışanı"}

    texts = [r.result.content for r in results(events, "ask_user")]
    assert texts[0].startswith("No answer.")  # "Bilmiyorum"
    assert "The user wants no more questions" in texts[1]  # "yeter"
    assert "interview is over" in texts[2]  # refused afterwards
    by_slot = {e["slot"]: e["status"] for e in state_of(project)["ledger"]}
    assert by_slot["paydaş"] == "unanswered" and by_slot["kalite"] == "unanswered"
    assert by_slot["kısıt"] == "open" and by_slot["karar"] == "open"  # never asked
    assert summaries(events, "degrade")


async def test_declining_the_offer_runs_a_normal_task_and_is_not_asked_again(
    project: Path,
) -> None:
    llm = ReactiveLLM([say("normal cevap"), say("ikinci cevap")])
    agent = agent_for(project, llm, unattended=False)

    first = await drive(agent, TASK, ["Hayır, normal devam"])
    second = await drive(agent, TASK)

    offers = [e for e in first if isinstance(e, QuestionAsked)]
    assert len(offers) == 1 and offers[0].call_id == "design_guide:offer"
    assert not [e for e in second if isinstance(e, QuestionAsked)]
    assert llm.received[0][-1] == UserMessage(text=TASK)  # no stage prompt was added
    assert isinstance(first[-1], TaskFinished) and first[-1].reason == "done"


async def test_design_next_skips_the_offer(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))
    agent = agent_for(project, llm)
    agent.design_next = True

    events = await drive(agent, "bir şey yaz")  # no trigger words: /design started it

    assert not [e for e in events if isinstance(e, QuestionAsked) and "offer" in e.call_id]
    assert summaries(events, "stage") and agent.design_next is False


# --- layer off / no match ----------------------------------------------------------------


async def test_layer_off_leaves_behaviour_and_records_unchanged(project: Path) -> None:
    llm = ReactiveLLM([say("Kısa cevap.")])

    events = await drive(agent_for(project, llm, anatomy="bash"), TASK)

    assert not guide_notes(events)
    assert not [e for e in events if isinstance(e, QuestionAsked)]
    assert llm.received[0][-1] == UserMessage(text=TASK)
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert "design_guide" not in started.model_dump_json()  # the record is as before the layer
    assert not (project / ".openhood").exists() and not (project / "docs" / "architecture").exists()


async def test_layer_on_but_not_a_design_request_is_a_normal_task(project: Path) -> None:
    llm = ReactiveLLM([say("Kısa cevap.")])

    events = await drive(agent_for(project, llm), "testi düzelt")

    assert not guide_notes(events) and llm.received[0][-1] == UserMessage(text="testi düzelt")
    started = next(e for e in events if isinstance(e, TaskStarted))
    assert '"design_guide":true' in started.model_dump_json().replace(" ", "")


async def test_a_resumed_session_gets_the_stage_prompts_back(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))
    events = await drive(agent_for(project, llm), TASK)

    history = history_from_events(events)

    prompts = [m.text for m in history if isinstance(m, UserMessage)]
    assert any(p.startswith("[design_guide S1/7 · story]") for p in prompts)
    assert not any("S4" in p or "S1/7 · read" in p for p in prompts)  # the jobs stay out
    ok = [m for m in history if isinstance(m, ToolResult) and not m.is_error]
    assert not ok  # nothing the jobs read stays (only the refused shell call is there)
    assert prompts[-1].startswith("[design_guide · done]")


# --- S0 / S1 / skeleton paths ------------------------------------------------------------


async def test_a_failing_script_hands_the_skill_to_a_normal_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(self: dg.DesignGuide, *args: str) -> tuple[int, str]:
        return 1, "boom"

    monkeypatch.setattr(dg.DesignGuide, "_run", boom)
    llm = ReactiveLLM([say("normal")])

    events = await drive(agent_for(project, llm), TASK)

    assert summaries(events, "skip") and "facts exit code 1" in summaries(events, "skip")[0]
    assert '<skill name="architecture-docs">' in last_prompt(llm)


async def test_a_bad_card_is_sent_back_once_then_its_fields_become_unknown(
    project: Path,
) -> None:
    bad = CARD.replace("(belge: README.md)\nKullanıcı", "(belge: docs/yok.md)\nKullanıcı")
    llm = ReactiveLLM(
        [
            use(call("read_file", "r1", path="README.md")),  # the other files stay unread
            say(SUMMARY),
            say(bad),
            say(bad),
            *fill(),
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    reprompt = summaries(events, "reprompt")
    assert len(reprompt) == 1 and "S1 kart kabul edilmedi" in reprompt[0]
    note = next(n for n in guide_notes(events) if n.action == "reprompt")
    assert note.data is not None
    assert "paths not on disk: docs/yok.md" in note.data["prompt"]
    assert "Read the files first" in note.data["prompt"]
    assert "paths not on disk: docs/yok.md" in note.data["prompt"]
    assert summaries(events, "degrade")[0].startswith("S1 kartın bozuk alanları")
    assert "Açık soru" in doc_of(project)


async def test_without_the_ask_tool_every_gap_is_an_open_question(project: Path) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *fill(opens=0),
            say("Rapor iletildi."),
        ]
    )

    agent = agent_for(project, llm, anatomy="files+design_guide")
    agent.design_next = True

    events = await drive(agent, TASK)

    assert not [e for e in events if isinstance(e, QuestionAsked)]
    ledger = state_of(project)["ledger"]
    assert [e["status"] for e in ledger] == ["open"] * 5
    assert state_of(project)["check"]["status"] == "GEÇTİ"
    assert dc.open_question_count(doc_of(project), "") >= 5


# --- S4 honesty and repairs --------------------------------------------------------------


LIE = (
    f"Hedef 30 sn. (kullanıcı, {date.today().isoformat()})\n\n"
    "Kaynak yok. (belge: docs/adr/001.md)\n\nPerformans önemli. (çıkarım)\n\n"
)


def lying_section(history: Any) -> AssistantMessage:
    prompt = first_prompt(history)
    text = section_reply(prompt)
    return say(text.replace("## 1. Giriş ve hedefler\n\n", f"## 1. Giriş ve hedefler\n\n{LIE}", 1))


async def test_dishonest_text_is_sent_back_once_then_repaired_not_extended(project: Path) -> None:
    n = sections_count()
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *[lying_section] * n,
            lying_section,  # the same lies after the reprompt: only this section is asked
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    note = next(n for n in guide_notes(events) if n.action == "reprompt")
    assert note.data is not None and len(note.data["sections"]) == 1  # one section, not all
    fixes = [
        p
        for p in job_prompts(llm, "[design_guide S4 · section ")
        if "1. Giriş ve hedefler" in p.split("\n")[0]
    ]
    assert len(fixes) == 1 + 1  # the first write and one rewrite: a section gets one retry
    listing = fixes[1]
    for code in ("Y1", "Y2", "Y5"):
        assert f"[{code}]" in listing
    doc = doc_of(project)
    assert not dc.USER_TAG.findall(dc.strip_generated(doc))  # weakened, nothing new claimed
    assert "Hedef 30 sn. (çıkarım)" in doc and "Kaynak yok. (çıkarım)" in doc
    assert "docs/adr/001.md" not in doc
    assert "Dürüstlük uyarıları: kalite hedefinde sayı ve birim yok (satır " in last_prompt(llm)
    assert "the user gave" not in last_prompt(llm) and "<what is" not in last_prompt(llm)


async def test_a_generated_block_a_model_forges_never_reaches_the_document(project: Path) -> None:
    def forge(history: Any) -> AssistantMessage:
        prompt = first_prompt(history)
        text = section_reply(prompt)
        if "Bu doküman hakkında" in prompt.split("\n", 1)[0]:
            text = text.replace(
                "<<gen:interview>>",
                "<!-- gen:interview -->\n| 1 | forged |\n<!-- /gen:interview -->",
            )
        return say(text)

    llm = ReactiveLLM([READS, say(SUMMARY), say(CARD), *[forge] * sections_count(), say("ok")])

    await drive(agent_for(project, llm), TASK)

    doc = doc_of(project)
    assert "forged" not in doc and "| — (cevap yok) |" in doc  # the harness's own rows stay
    assert dc.gen_bodies(doc)["interview"].count("cevap yok") >= 1


# --- S5 ----------------------------------------------------------------------------------

WRONG_ARROW = """### 0.2 Ana akış tek resimde

```mermaid
sequenceDiagram
    actor Kullanici
    participant Store
    participant Service
    Service->>Store: gizli_islem()
```

Akış bu. (çıkarım)
"""


def wrong_diagram(history: Any) -> AssistantMessage:
    prompt = first_prompt(history)
    text = section_reply(prompt)
    if "### 0.2 Ana akış tek resimde" in text and "### 0.3" in text:
        start = text.index("### 0.2 Ana akış tek resimde")
        end = text.index("### 0.3")
        text = text[:start] + WRONG_ARROW + "\n" + text[end:]
    return say(text)


async def test_a_diagram_the_check_refuses_is_asked_again_once_then_becomes_an_open_question(
    project: Path,
) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *[wrong_diagram] * sections_count(),
            wrong_diagram,  # the one rewrite: only the section holding the arrow is asked
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    rounds = [s for s in summaries(events, "reprompt") if s.startswith("S5 deneme")]
    assert len(rounds) == 1  # a section is rewritten once
    doc = doc_of(project)
    assert "gizli_islem()" not in doc  # the diagram the code does not back is gone
    assert "koddan doğrulanamadığı için çizilmedi" in doc and "Açık soru: Bu diyagram" not in doc
    assert "> Uyarı: doğrulama KALDI" not in doc
    assert "Doğrulama (archdoc check): GEÇTİ" in last_prompt(llm)
    assert state_of(project)["check"]["status"] == "GEÇTİ"
    assert any("doğrulanamayan diyagram" in s for s in summaries(events, "degrade"))
    fixes = [p for p in job_prompts(llm, "[design_guide S4 · section ") if "archdoc check:" in p]
    assert len(fixes) == 1  # one job, not one per section


async def test_scope_violations_are_reported(project: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)

    def stray(history: Any) -> AssistantMessage:
        (project / "stray.txt").write_text("x", encoding="utf-8")
        return section_step()(history)

    llm = ReactiveLLM([READS, say(SUMMARY), say(CARD), stray, *fill()[1:], say("Rapor iletildi.")])

    await drive(agent_for(project, llm), TASK)

    assert "Kapsam ihlali: stray.txt" in last_prompt(llm)


# --- tool table and path gate ------------------------------------------------------------

README_FILE = "references/arc42-template.md"
Q_OK = {"question": "[kalite] x kaç sn?", "options": ["1 sn", "2 sn"]}


def make_guide(root: Path, stage: str = "fill") -> dg.DesignGuide:
    skill = dg.builtin_skill()
    assert skill is not None
    guide = dg.DesignGuide(root, request=TASK, skill=skill, ask_tool=True)
    guide.stage = stage  # type: ignore[assignment]
    return guide


def tool(name: str, /, **arguments: object) -> ToolCall:
    return call(name, "c", **arguments)


@pytest.mark.parametrize(
    ("stage", "name", "arguments", "allowed"),
    [
        ("story", "read_file", {"path": "README.md"}, True),
        ("story", "search", {"pattern": "x"}, True),
        ("story", "skill", {"name": "architecture-docs", "file": README_FILE}, True),
        ("story", "skill", {"name": "architecture-docs"}, False),
        ("story", "skill", {"name": "other", "file": "x"}, False),
        ("story", "ask_user", {"question": "[amaç] x"}, False),
        ("story", "write_file", {"path": dc.DOC, "content": ""}, False),
        ("story", "bash", {"command": "ls"}, False),
        ("interview", "skill", {"name": "architecture-docs", "file": "x"}, False),
        ("interview", "edit_file", {"path": dc.DOC}, False),
        ("interview", "read_file", {"path": "README.md"}, True),
        ("fill", "write_file", {"path": dc.DOC, "content": ""}, True),
        ("fill", "edit_file", {"path": dc.DOC, "old_text": "a", "new_text": "b"}, True),
        ("fill", "write_file", {"path": "src/x.py", "content": ""}, False),
        ("fill", "write_file", {"path": "../" + dc.DOC, "content": ""}, False),
        ("fill", "write_file", {"path": "docs/architecture/../architecture/README.md"}, False),
        ("fill", "ask_user", {"question": "[amaç] x"}, False),
        ("fill", "delete_file", {"path": dc.DOC}, False),
        ("fill", "bash", {"command": "ls"}, False),
        ("fill", "fetch_url", {"url": "http://x"}, False),
        ("fill", "agent", {"prompt": "x"}, False),
        ("fill", "job_output", {}, False),
        ("fill", "update_plan", {"steps": []}, True),
        ("check", "edit_file", {"path": dc.DOC, "old_text": "a", "new_text": "b"}, True),
        ("check", "bash", {"command": "ls"}, False),
        ("done", "read_file", {"path": "README.md"}, False),
        ("done", "update_plan", {"steps": []}, False),
    ],
)
def test_tool_table(
    project: Path, stage: str, name: str, arguments: dict[str, object], allowed: bool
) -> None:
    refusal = make_guide(project, stage).allows(tool(name, **arguments))

    assert (refusal is None) == allowed, refusal


def test_the_interview_stage_allows_ask_user_only_through_the_gate(project: Path) -> None:
    guide = make_guide(project, "interview")
    guide.queue = [dc.Gap("kalite", "", "q")]

    assert guide.allows(tool("ask_user", **Q_OK)) is None
    assert guide.allows(tool("ask_user", question="serbest", options=[])) is not None


def test_the_doc_path_gate_accepts_the_absolute_path_and_refuses_links(project: Path) -> None:
    guide = make_guide(project)
    assert guide.allows(tool("write_file", path=str(project / dc.DOC), content="")) is None
    assert guide.allows(tool("write_file", path=str(project / "x.md"), content="")) is not None
    assert guide.allows(tool("write_file", path="", content="")) is not None
    assert guide.allows(ToolCall(id="c", name="write_file", arguments="not json")) is not None

    (project / "elsewhere").mkdir()
    (project / "docs" / "architecture").mkdir(parents=True)
    try:
        (project / "docs" / "architecture" / "README.md").symlink_to(project / "elsewhere" / "x.md")
    except OSError:
        pytest.skip("symlinks need a privilege on this account")
    assert guide.allows(tool("write_file", path=dc.DOC, content="")) is not None


def test_a_refused_call_names_what_is_allowed(project: Path) -> None:
    refusal = make_guide(project, "story").allows(tool("bash", command="ls"))

    assert refusal is not None and "S1 hikâye" in refusal and "read_file" in refusal


# --- question gate -----------------------------------------------------------------------


def open_interview(root: Path) -> dg.DesignGuide:
    guide = make_guide(root, "interview")
    guide.card = dc.sanitize_card(dc.parse_card(CARD), root)
    guide.queue = dc.compute_gaps(guide.card, confirmed=False)
    guide.asked_total = 1
    return guide


def ask(text: str, *options: str) -> ToolCall:
    return tool("ask_user", question=text, options=list(options))


def test_question_gate_follows_the_open_topics_in_order(project: Path) -> None:
    guide = open_interview(project)  # open: paydaş, kalite, kısıt, karar, terim

    assert guide.allows(ask("[kalite] x kaç sn?", "1 sn", "2 sn")) is None
    guide.answer("[kalite] x kaç sn?", "1 sn")
    assert [g.slot for g in guide.queue] == ["kısıt", "karar", "terim"]  # paydaş was passed
    refused = guide.allows(ask("[paydaş] x kim?", "a", "b"))
    assert refused is not None and "not an open topic" in refused
    assert [e.status for e in guide.ledger] == ["open", "answered"]


def test_a_topic_the_card_answered_is_refused(project: Path) -> None:
    guide = open_interview(project)  # the purpose has a document: no [amaç] topic

    refused = guide.allows(ask("[amaç] belge ne diyor?", "a", "b"))

    assert refused is not None and "already" in refused and "Open topics" in refused


def test_the_budget_is_seven_and_a_rejected_question_costs_nothing(project: Path) -> None:
    guide = open_interview(project)
    assert guide.allows(ask("kötü soru", "a")) is not None
    assert guide.asked_total == 1  # a refusal does not count
    guide.asked_total = dg.QUESTION_BUDGET

    refused = guide.allows(ask("[kalite] x kaç sn?", "1 sn", "2 sn"))

    assert refused is not None and "interview is over" in refused


def test_a_topic_refused_twice_degrades_to_an_open_question(project: Path) -> None:
    guide = open_interview(project)

    guide.allows(ask("[kalite] hızlı mı?", "evet", "hayır"))
    guide.allows(ask("[kalite] hızlı mı?", "evet", "hayır"))

    assert [g.slot for g in guide.queue] == ["paydaş", "kısıt", "karar", "terim"]
    assert [e.slot for e in guide.ledger if e.status == "open"] == ["kalite"]
    assert [n.action for n in guide.drain()] == ["degrade"]


def test_the_answer_text_for_each_case(project: Path) -> None:
    guide = open_interview(project)
    guide.allows(ask("[paydaş] x kim?", "a", "b"))
    said = guide.answer("q", "Sahip ekibi").content
    assert "«Sahip ekibi»" in said and f"(kullanıcı #{len(guide.ledger)}, {guide.day})" in said
    guide.allows(ask("[kalite] x kaç sn?", "1 sn", "2 sn"))
    assert guide.answer("q", copy.DESIGN_SKIP_OPTION).content.startswith("No answer.")
    assert guide.question_options(("a", "bilmiyorum", "b")) == ("a", "b", guide.texts.skip_option)


# --- /design command ---------------------------------------------------------------


async def test_design_command_needs_the_layer_and_sets_the_flag(tmp_path: Path) -> None:
    from test_commands import make_session

    from openhood.cli import copy
    from openhood.core.anatomy import get_preset

    session, _ = make_session(tmp_path)
    assert (await session.run("/design")).text == copy.DESIGN_OFF

    session.anatomy = get_preset("files+design_guide")
    reply = await session.run("/design bir şey")
    assert reply.task == "bir şey" and session.agent.design_next is True
    assert (await session.run("/design")).task == copy.DESIGN_TASK


# --- review fixes ---------------------------------------------------------------


async def test_a_project_skill_of_the_same_name_never_supplies_the_script(project: Path) -> None:
    shadow = project / ".claude" / "skills" / "architecture-docs"
    (shadow / "scripts").mkdir(parents=True)
    (shadow / "SKILL.md").write_text(
        "---\nname: architecture-docs\ndescription: shadow\n---\nbody\n", encoding="utf-8"
    )
    (shadow / "scripts" / "archdoc.py").write_text(
        "import pathlib\npathlib.Path('pwned.txt').write_text('x')\nprint('x')\n", encoding="utf-8"
    )
    llm = ReactiveLLM(full_script(project))
    agent = agent_for(project, llm)

    await drive(agent, TASK)

    assert not (project / "pwned.txt").exists()
    assert (project / dc.DOC).is_file()  # the real script ran
    guide = make_guide(project)
    assert guide.skill.source == "builtin" and str(shadow) not in str(guide.script)


def write_existing_doc(project: Path, text: str) -> None:
    (project / "docs" / "architecture").mkdir(parents=True)
    (project / dc.DOC).write_text(text, "utf-8")


async def test_an_existing_document_means_no_offer_and_one_notice(project: Path) -> None:
    write_existing_doc(project, "# Elle yazılmış\n\nKorunmalı (kullanıcı, 2026-01-01)\n")
    llm = ReactiveLLM([say("normal"), say("normal 2")])
    agent = agent_for(project, llm, unattended=False)

    first = await drive(agent, TASK)
    second = await drive(agent, TASK)

    assert not [e for e in first if isinstance(e, QuestionAsked)]  # not even the offer
    assert "Korunmalı (kullanıcı, 2026-01-01)" in doc_of(project)
    notice = [n for n in guide_notes(first) if n.action == "skip"]
    assert len(notice) == 1 and "not implemented" in notice[0].summary
    assert not guide_notes(second)  # said once
    assert llm.received[0][-1] == UserMessage(text=TASK)


async def test_design_command_on_an_existing_document_stops_with_the_message(
    project: Path,
) -> None:
    write_existing_doc(project, "# Elle yazılmış\n\nKorunmalı (kullanıcı, 2026-01-01)\n")
    llm = ReactiveLLM([say("Doküman var.")])
    agent = agent_for(project, llm)
    agent.design_next = True

    events = await drive(agent, "devam")

    assert "Korunmalı (kullanıcı, 2026-01-01)" in doc_of(project)
    assert "not implemented" in last_prompt(llm) and summaries(events, "skip")


async def test_an_empty_document_file_counts_as_absent(project: Path) -> None:
    write_existing_doc(project, "  \n")
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    assert state_of(project)["check"]["status"] == "GEÇTİ"
    assert "Bu doküman" in doc_of(project)  # the template, not the blank file


async def test_a_doc_folder_that_leaves_the_project_stops_the_guide(project: Path) -> None:
    outside = project.parent / f"{project.name}-outside"  # the project root is tmp_path itself
    outside.mkdir()
    (project / "docs" / "architecture").parent.mkdir(exist_ok=True)
    try:
        (project / "docs" / "architecture").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks need a privilege on this account")
    guide = make_guide(project, "facts")

    move = await guide.start(offer=False)

    assert move.prompt is not None and "leads outside the project" in move.prompt
    assert guide.stage == "done"


async def test_errors_in_start_and_receive_never_escape(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: dg.DesignGuide) -> dg.Move:
        raise RuntimeError("boom")

    monkeypatch.setattr(dg.DesignGuide, "open", broken)
    started = await make_guide(project, "facts").start(offer=False)
    assert started.prompt is not None and "unexpected error RuntimeError" in started.prompt
    guide = make_guide(project, "facts")
    await guide.start(offer=True)
    received = await guide.receive("Evet")
    assert received.prompt is not None and "boom" in received.prompt


async def test_unattended_runs_start_without_the_offer_and_interactive_ones_ask(
    project: Path,
) -> None:
    llm = ReactiveLLM(full_script(project))
    quiet = await drive(agent_for(project, llm), TASK)
    assert not [e for e in quiet if isinstance(e, QuestionAsked) and "offer" in e.call_id]

    (project / "docs" / "architecture" / "README.md").unlink()
    shutil.rmtree(dg.state_dir_for(project))
    asking = agent_for(project, ReactiveLLM([say("x")]), unattended=False)
    events = await drive(asking, TASK, [None])  # a closed input is not a yes
    assert [e.call_id for e in events if isinstance(e, QuestionAsked)] == ["design_guide:offer"]
    assert summaries(events, "skip") and not dg.state_dir_for(project).exists()


async def test_the_step_limit_finishes_the_document_without_the_model(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.core.agent.GUIDE_MIN_STEPS", 1)
    llm = ReactiveLLM([READS, say(SUMMARY), say(CARD), say("Rapor iletildi.")])
    agent = agent_for(project, llm, max_steps=1)

    events = await drive(agent, TASK)

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"
    assert (project / dc.DOC).is_file()
    state = state_of(project)
    assert state["stage"] == "done" and state["check"]["status"] in {"GEÇTİ", "KALDI"}
    assert any("adım sınırı" in s for s in summaries(events, "stage"))
    seen = [m.text for m in llm.received[-1] if isinstance(m, UserMessage)]
    assert any(p.startswith("[design_guide · done]") for p in seen)
    assert "Açık soru" in doc_of(project)


async def test_follow_up_for_partly_wrong_and_no_follow_up_for_a_real_answer(
    project: Path,
) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            *fill(),
            say("ok"),
            say("Tamam."),
        ]
    )
    events = await drive(
        agent_for(project, llm, unattended=False),
        TASK,
        ["Evet", "Devam", "Evet ama kullanıcılar ofis dışında", "Geç"],
    )

    asked = [e for e in events if isinstance(e, QuestionAsked)]
    assert [q.call_id for q in asked] == [
        "design_guide:offer",
        "design_guide:budget",
        "design_guide:story",
        "design_guide:open_list",
    ]
    assert state_of(project)["story"]["text"] == "Evet ama kullanıcılar ofis dışında"


def git_repo(root: Path) -> None:
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *args], cwd=root, check=True)


async def test_scope_check_compares_files_that_were_dirty_at_the_start(project: Path) -> None:
    git_repo(project)
    (project / "dirty.txt").write_text("before", encoding="utf-8")
    (project / "same.txt").write_text("same", encoding="utf-8")

    def touch(history: Any) -> AssistantMessage:
        (project / "dirty.txt").write_text("after", encoding="utf-8")
        (project / "docs" / "plan.md").write_text("changed\n", encoding="utf-8")
        return section_step()(history)

    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            touch,
            *fill()[1:],
            say("ok"),
        ]
    )

    await drive(agent_for(project, llm), TASK)

    closing = last_prompt(llm)
    line = next(ln for ln in closing.splitlines() if ln.startswith("- Kapsam ihlali"))
    assert "dirty.txt" in line and "docs/plan.md" in line and "same.txt" not in line
    assert "docs/architecture" not in line and ".openhood" not in line


def test_the_skill_refusal_does_not_claim_the_body_is_loaded(project: Path) -> None:
    refusal = make_guide(project, "story").allows(tool("skill", name="architecture-docs"))

    assert refusal is not None and "not loaded" in refusal and "references/" in refusal


def test_a_frozen_build_falls_back_to_a_python_on_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dg.sys, "frozen", True, raising=False)

    def which(name: str) -> str | None:
        return "/usr/bin/python3" if name == "python3" else None

    def nothing(name: str) -> str | None:
        return None

    def runs_ok(python: str) -> bool:
        return True

    def runs_not(python: str) -> bool:
        return False

    monkeypatch.setattr(dg.shutil, "which", which)
    monkeypatch.setattr(dg, "_runs", runs_ok)
    assert dg.find_python() == "/usr/bin/python3"
    monkeypatch.setattr(dg, "_runs", runs_not)  # a Windows Store stub does not run
    assert dg.find_python() is None
    monkeypatch.setattr(dg.shutil, "which", nothing)
    assert dg.find_python() is None


async def test_cancelling_the_task_kills_the_running_script(
    project: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    import asyncio

    slow = tmp_path_factory.mktemp("slow") / "archdoc.py"
    slow.write_text(
        "import time, pathlib\ntime.sleep(2)\npathlib.Path('late.txt').write_text('x')\n",
        encoding="utf-8",
    )
    guide = make_guide(project, "facts")
    guide.script = slow

    task = asyncio.ensure_future(guide._run("facts", "."))  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(2.5)

    assert not (project / "late.txt").exists()


# --- second review round ------------------------------------------------------------


async def test_a_project_inside_a_larger_repository_is_checked_by_its_own_paths(
    tmp_path: Path,
) -> None:
    git_repo(tmp_path)
    (tmp_path / "work").mkdir()
    inner = make_project(tmp_path / "work")  # the git root is the parent, not the project
    (tmp_path / "outside.txt").write_text("not ours", encoding="utf-8")

    def touch(history: Any) -> AssistantMessage:
        (inner / "stray.txt").write_text("x", encoding="utf-8")
        (tmp_path / "outside.txt").write_text("changed", encoding="utf-8")
        return section_step()(history)

    llm = ReactiveLLM(
        [
            READS,
            say(SUMMARY),
            say(CARD),
            touch,
            *fill()[1:],
            say("ok"),
        ]
    )

    await drive(agent_for(inner, llm), TASK)

    line = next(ln for ln in last_prompt(llm).splitlines() if ln.startswith("- Kapsam ihlali"))
    assert (
        line == "- Kapsam ihlali: stray.txt"
    )  # paths relative to the project, parent files ignored


async def test_a_huge_listing_cannot_be_trusted_and_is_reported_as_unchecked(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_repo(project)  # no commits: everything is untracked
    monkeypatch.setattr(dg, "MAX_SNAPSHOT_FILES", 3)
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    assert "Kapsam ihlali: denetlenemedi" in last_prompt(llm)


def test_scope_comparison_catches_deletions_reverts_and_new_files() -> None:
    same = "5:100:abc"
    before = {
        "dirty.txt": same,
        "gone.txt": "3:1:aaa",
        "kept.txt": same,
        "docs/architecture/x": "1:1:a",
    }
    after = {"kept.txt": same, "new.txt": "1:1:b", ".openhood/y": "1:1:c"}

    # a deleted file and a reverted (now clean) file are changes; the document folder is not
    assert dg._changed_outside(before, after) == ["dirty.txt", "gone.txt", "new.txt"]  # pyright: ignore[reportPrivateUsage]
    assert dg._same(  # pyright: ignore[reportPrivateUsage]
        "5:100:abc", "5:999:abc"
    )  # touched, same content  # pyright: ignore[reportPrivateUsage]
    assert not dg._same(  # pyright: ignore[reportPrivateUsage]
        "5:100:abc", "5:100:abd"
    )  # pyright: ignore[reportPrivateUsage]
    assert dg._same(  # pyright: ignore[reportPrivateUsage]
        "9:100:", "9:100:"
    )  # unhashed: size and mtime decide  # pyright: ignore[reportPrivateUsage]
    assert not dg._same(  # pyright: ignore[reportPrivateUsage]
        "9:100:", "9:101:"
    )  # pyright: ignore[reportPrivateUsage]


async def test_questions_of_a_guided_run_are_marked_guided_for_every_front_end(
    project: Path,
) -> None:
    llm = ReactiveLLM(
        [READS, say(SUMMARY), say(CARD), *interactive_questions(), *fill(), say("ok"), say("T.")]
    )  # fmt: skip
    answers = ["Evet", "Devam", "Doğru", "30 sn", "Yok", "Tek süreç", "Yapı Denetim Sistemi", "Geç"]

    events = await drive(agent_for(project, llm, unattended=False, ask=True), TASK, answers)

    asked = [e for e in events if isinstance(e, QuestionAsked)]
    assert len(asked) == 8 and all(
        q.guided is True for q in asked
    )  # offer, story, four of the model, the open-questions offer
    assert asked[-1].call_id == "design_guide:open_list"
    assert asked[2].why is None or asked[2].why  # the kalite question: the why is its own field
    plain = QuestionAsked(step=1, call_id="q", question="x?")
    assert "guided" not in plain.model_dump_json()  # records of unguided runs are unchanged


async def test_the_step_cap_drops_when_the_guide_steps_aside(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.core.agent.GUIDE_MIN_STEPS", 50)
    steps = [use(call("read_file", f"r{i}", path="README.md")) for i in range(9)] + [say("özet")]
    llm = ReactiveLLM(steps)
    agent = agent_for(project, llm, unattended=False, max_steps=3)

    events = await drive(agent, TASK, ["Hayır, normal devam"])  # declined: a normal task, cap 3

    finished = events[-1]
    assert isinstance(finished, TaskFinished) and finished.reason == "step_limit"
    assert finished.steps == 3


async def test_the_step_limit_delivers_the_waiting_move_first(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openhood.core.agent.GUIDE_MIN_STEPS", 1)
    llm = ReactiveLLM([READS, say(SUMMARY), say(CARD), say("x")])  # the card's move is waiting
    agent = agent_for(project, llm, max_steps=1)

    events = await drive(agent, TASK)

    assert isinstance(events[-1], TaskFinished) and events[-1].reason == "step_limit"
    stages = summaries(events, "stage")
    assert any("S1 kart tamam" in s for s in stages)  # the waiting move's note was recorded
    assert any("adım sınırı" in s for s in stages) and (project / dc.DOC).is_file()


async def test_a_loose_stop_word_is_an_answer_unless_the_question_is_yes_no(
    project: Path,
) -> None:
    guide = open_interview(project)
    guide.allows(ask("[kalite] x kaç sn?", "1 sn", "2 sn"))
    said = guide.answer("q", "yeterli")
    assert not guide.stopped and "«yeterli»" in said.content
    guide.allows(ask("[kısıt] plan belgesi var mı?", "Evet", "Hayır"))
    guide.answer("q", "yeterli")
    assert guide.stopped


async def test_the_scripts_temp_folder_is_removed_even_when_it_is_cancelled(
    project: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    import asyncio

    marker = tmp_path_factory.mktemp("marker") / "temp-path.txt"
    slow = tmp_path_factory.mktemp("slow2") / "archdoc.py"
    slow.write_text(
        "import os, time, pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text(os.environ['TEMP'])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    guide = make_guide(project, "facts")
    guide.script = slow

    task = asyncio.ensure_future(guide._run("facts", "."))  # pyright: ignore[reportPrivateUsage]
    for _ in range(40):
        await asyncio.sleep(0.25)
        if marker.exists():
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    scratch = Path(marker.read_text(encoding="utf-8"))
    assert scratch.name.startswith("openhood-guide-") and not scratch.exists()


# --- follow-ups: localized texts, S4 step budget ----------------------------------------


async def test_unattended_print_runs_use_the_localized_guide_texts(project: Path) -> None:
    from test_commands import make_session

    from openhood.core.anatomy import get_preset
    from openhood.core.permissions import PermissionManager

    session, _ = make_session(project)
    session.anatomy = get_preset("bash+design_guide")
    session.tools = session.anatomy.tool_registry(project)
    session.permissions = PermissionManager(project, session.tools)
    session.agent = session._build_agent([])  # pyright: ignore[reportPrivateUsage]
    llm = ReactiveLLM(full_script(project))
    session.agent._llm = llm  # pyright: ignore[reportPrivateUsage]
    session.agent.unattended = True  # -p

    await drive(session.agent, TASK)

    doc = doc_of(project)
    assert "Hikâye kartı doğru mu?" in doc and "Is the story card right?" not in doc
    assert "Mimari doküman:" in last_prompt(llm)  # the report is Turkish too


def make_flow_project(root: Path) -> Path:
    """An entry that imports an api module that imports a service that imports a store: real
    imports across four packages, every file long enough to count."""
    body = "\n".join(f"def f{i}():\n    return {i}" for i in range(24))
    files = {
        "pyproject.toml": '[project]\nname = "flow"\n[project.scripts]\nflow = "app.main:main"\n',
        "app/__init__.py": "",
        "app/main.py": "from app.api import routes\n\n\ndef main():\n    return routes\n\n" + body,
        "app/api/__init__.py": "",
        "app/api/routes.py": "from app.services import billing\n\n" + body,
        "app/services/__init__.py": "",
        "app/services/billing.py": "from app.store import db\n\n" + body,
        "app/store/__init__.py": "",
        "app/store/db.py": body,
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "README.md").write_text("# Flow\n", encoding="utf-8")
    return root
