"""design_guide end to end: stages, gates, ledger, repairs, off-by-default (scripted model)."""

import json
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from design_support import (
    CARD,
    READ_DOC,
    READS,
    ReactiveLLM,
    agent_for,
    call,
    complete,
    drive,
    fill_step,
    interview_questions,
    make_project,
    say,
    use,
)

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
from openhood.messages import AssistantMessage, ToolCall, UserMessage
from openhood.tools import skill as skill_module
from openhood.tools.skill import discover_skills

pytestmark = pytest.mark.anyio

TASK = "Bu projenin mimari dokümanını hazırla."


def today() -> str:
    return date.today().isoformat()


@pytest.fixture(autouse=True)
def builtin_skills(monkeypatch: pytest.MonkeyPatch, skills_home: Path) -> None:
    """The suite empties the built-in skill folder; the guide needs the real one."""
    real = Path(skill_module.__file__).resolve().parent.parent / "skills"
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", real)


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
    return json.loads((root / dg.STATE_DIR / "state.json").read_text(encoding="utf-8"))


def last_prompt(llm: ReactiveLLM) -> str:
    message = llm.received[-1][-1]
    assert isinstance(message, UserMessage)
    return message.text


def full_script(root: Path) -> list[Any]:
    return [
        use(call("bash", "b0", command="ls")),  # refused: no shell in S1
        READS,
        say(CARD),
        *interview_questions(),
        use(call("write_file", "x", path="other.md", content="x")),  # refused: not the doc
        READ_DOC,
        fill_step(root),
        say("DOLDURMA BİTTİ"),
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
    assert dc.open_question_count(doc, "") >= 6  # one per unanswered question
    assert doc.count("— (cevap yok)") == 6  # the interview table: story + five topics
    assert not (project / "other.md").exists()
    state = state_of(project)
    assert state["stage"] == "done" and state["asked"] == 6
    assert [e["status"] for e in state["ledger"]] == ["unanswered"] * 6
    assert state["check"] == {"status": "GEÇTİ", "errors": []}


async def test_every_transition_is_recorded_as_a_harness_note(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    stages = summaries(events, "stage")
    for marker in (
        "S0 olgular",
        "S1 kart tamam",
        "hikâye onayı",
        "S2 görüşme bitti",
        "S3 iskelet",
        "S4 doldurma bitti",
        "S5 check: GEÇTİ",
        "S6 rapor",
    ):
        assert any(marker in s for s in stages), marker
    assert len(summaries(events, "block")) == 3  # bash in S1, the bad question, other.md in S4


async def test_the_model_cannot_run_commands_or_write_elsewhere(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    refused = [r.result.content for r in results(events, "bash")]
    assert refused and "not available in this stage" in refused[0]
    other = [r for r in results(events, "write_file") if "other.md" in r.result.content]
    assert other and other[0].result.is_error


async def test_the_closing_prompt_carries_the_harness_report(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    closing = last_prompt(llm)
    assert closing.startswith("[design_guide · done]")
    assert f"Mimari doküman: {dc.DOC}" in closing
    assert "Doğrulama (archdoc check): GEÇTİ" in closing
    assert "Görüşme: 6 soru sorulandı, 0 cevaplandı." in closing
    assert "Kapsam ihlali: yok" in closing


async def test_unanswered_questions_get_the_no_answer_text_not_the_assume_text(
    project: Path,
) -> None:
    llm = ReactiveLLM(full_script(project))

    events = await drive(agent_for(project, llm), TASK)

    texts = [r.result.content for r in results(events, "ask_user") if not r.result.is_error]
    assert len(texts) == 5 and all(t.startswith("No answer. Write") for t in texts)
    assert not any("most reasonable assumption" in t for t in texts)


async def test_the_card_and_reading_list_reach_the_model_prompts(project: Path) -> None:
    llm = ReactiveLLM(full_script(project))

    await drive(agent_for(project, llm), TASK)

    prompts = [h[-1].text for h in llm.received if isinstance(h[-1], UserMessage)]
    assert prompts[0].startswith("[design_guide S1/6")
    assert "README.md, docs/plan.md, app/core.py, pyproject.toml" in prompts[0]
    s4 = next(p for p in prompts if p.startswith("[design_guide S4/6"))
    assert "Amaç: Ofiste tek dongle'ı sırayla açar (belge: README.md)" in s4
    assert "[kalite]" in s4 and 'write "Açık soru:' in s4


# --- interactive run ---------------------------------------------------------------------


def interactive_questions() -> list[Any]:
    return [
        use(
            call(
                "ask_user",
                "q2",
                question="[kalite] `Service.open` kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
            call(
                "ask_user",
                "q3",
                question="[kısıt] `docs/plan.md` tek dongle diyor; başka var mı?",
                options=["Yok", "Süre"],
            ),
        ),
        use(
            call(
                "ask_user",
                "q4",
                question="[karar] `app/store.py` durumu dosyada tutuyor; neden?",
                options=["Tek süreç", "Bağımlılık azlığı"],
            ),
            call(
                "ask_user",
                "q5",
                question="[terim] `YDS` kodda geçiyor; ne demek?",
                options=["Yapı Denetim Sistemi", "Başka"],
            ),
        ),
        say("GÖRÜŞME BİTTİ"),
    ]


def answered_fill(root: Path, history: object) -> AssistantMessage:
    doc = complete(doc_of(root))
    lines = (
        f"Hedef giriş süresi 30 sn. (kullanıcı, {today()})\n\n"
        f"Durum dosyada tutuluyor. (kullanıcı, {today()})\n"
    )
    doc = doc.replace("## 1. Giriş ve hedefler\n", f"## 1. Giriş ve hedefler\n\n{lines}", 1)
    return use(call("write_file", "w1", path=dc.DOC, content=doc))


async def test_interactive_answers_become_user_tagged_text(project: Path) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            *interactive_questions(),
            READ_DOC,
            lambda history: answered_fill(project, history),
            say("DOLDURMA BİTTİ"),
            say("Rapor iletildi."),
        ]
    )
    answers = ["Evet", "Doğru", "30 sn", "Yok", "Tek süreç", "Yapı Denetim Sistemi"]

    events = await drive(agent_for(project, llm), TASK, answers)

    asked = [e for e in events if isinstance(e, QuestionAsked)]
    assert asked[0].call_id == "design_guide:offer" and asked[0].options[0] == "Evet"
    assert asked[1].call_id == "design_guide:story"
    assert asked[1].question.startswith("Projeyi şöyle anladım:")
    assert "• Tür: cli-tool" in asked[1].question  # the harness's type, not the model's
    assert "Betik" in asked[1].question  # the model proposed another type
    assert all(q.options[-1] == dc.SKIP_OPTION for q in asked[2:])  # the harness adds the skip
    state = state_of(project)
    ledger = state["ledger"]
    assert [e["status"] for e in ledger] == ["answered"] * 6  # story, stakeholder, four asked
    assert ledger[0]["answer"] == "Doğru"
    assert state["asked"] == 5 and state["check"]["status"] == "GEÇTİ"
    doc = doc_of(project)
    assert dc.strip_generated(doc).count(f"(kullanıcı, {today()})") == 2
    assert "| kalite |" in doc and "| 30 sn |" in doc


async def test_dont_know_and_stop_words_turn_into_open_questions(project: Path) -> None:
    ask = [
        use(
            call(
                "ask_user",
                "q1",
                question="[paydaş] `app/core.py` çalışanlar; okur kim?",
                options=["Sahip", "Geliştirici"],
            ),
            call(
                "ask_user",
                "q2",
                question="[kalite] `Service.open` kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
        ),
        use(  # the interview is over after "yeter": this one is refused
            call(
                "ask_user",
                "q4",
                question="[karar] `app/store.py` dosyada; neden?",
                options=["Tek süreç", "Az bağımlılık"],
            ),
        ),
        say("GÖRÜŞME BİTTİ"),
    ]
    llm = ReactiveLLM(
        [READS, say(CARD), *ask, READ_DOC, fill_step(project), say("DOLDURMA BİTTİ"), say("ok")]
    )

    events = await drive(
        agent_for(project, llm), TASK, ["Evet", "Kısmen: düzelteceğim", "Bilmiyorum", "yeter"]
    )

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
    agent = agent_for(project, llm)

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
    assert (
        not (project / dg.STATE_DIR).exists() and not (project / "docs" / "architecture").exists()
    )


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
    assert any(p.startswith("[design_guide S1/6") for p in prompts)
    assert any(p.startswith("[design_guide S4/6") for p in prompts)
    assert prompts[-1].startswith("[design_guide · done]")


# --- S0 / S1 / skeleton paths ------------------------------------------------------------


async def test_a_failing_script_hands_the_skill_to_a_normal_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: dg.DesignGuide, *args: str) -> tuple[int, str]:
        return 1, "boom"

    monkeypatch.setattr(dg.DesignGuide, "_run_sync", boom)
    llm = ReactiveLLM([say("normal")])

    events = await drive(agent_for(project, llm), TASK, ["Evet"])

    assert summaries(events, "skip") and "facts exit code 1" in summaries(events, "skip")[0]
    assert '<skill name="architecture-docs">' in last_prompt(llm)


async def test_a_bad_card_is_sent_back_once_then_its_fields_become_unknown(
    project: Path,
) -> None:
    bad = CARD.replace("(belge: README.md)\nKullanıcı", "(belge: docs/yok.md)\nKullanıcı")
    llm = ReactiveLLM(
        [
            use(call("read_file", "r1", path="README.md")),  # the other files stay unread
            say(bad),
            say(bad),
            say("GÖRÜŞME BİTTİ"),
            READ_DOC,
            fill_step(project),
            say("DOLDURMA BİTTİ"),
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    reprompt = summaries(events, "reprompt")
    assert len(reprompt) == 1 and "S1 kart kabul edilmedi" in reprompt[0]
    note = next(n for n in guide_notes(events) if n.action == "reprompt")
    assert note.data is not None
    assert "you did not read" in note.data["prompt"]
    assert "paths not on disk: docs/yok.md" in note.data["prompt"]
    assert summaries(events, "degrade")[0].startswith("S1 kartın bozuk alanları")
    assert "Açık soru" in doc_of(project)


async def test_without_the_ask_tool_every_gap_is_an_open_question(project: Path) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            READ_DOC,
            fill_step(project, opens=0),
            say("DOLDURMA BİTTİ"),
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


def lying_doc(root: Path, history: object) -> AssistantMessage:
    doc = complete(doc_of(root))
    lie = (
        f"Hedef 30 sn. (kullanıcı, {today()})\n\nKaynak yok. (belge: docs/adr/001.md)\n\n"
        "Performans önemli. (çıkarım)\n"
    )
    doc = doc.replace("## 1. Giriş ve hedefler\n", f"## 1. Giriş ve hedefler\n\n{lie}", 1)
    return use(call("write_file", "w1", path=dc.DOC, content=doc))


async def test_dishonest_text_is_sent_back_once_then_repaired_not_extended(project: Path) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            *interview_questions(),
            READ_DOC,
            lambda history: lying_doc(project, history),
            say("DOLDURMA BİTTİ"),
            use(call("read_file", "rd2", path=dc.DOC)),
            lambda history: lying_doc(project, history),  # the same lies after the reprompt
            say("DOLDURMA BİTTİ"),
            say("DÜZELTME BİTTİ"),  # Y1 stays: S5 rounds give the model two more tries
            say("DÜZELTME BİTTİ"),
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    note = next(n for n in guide_notes(events) if n.action == "reprompt")
    assert note.data is not None
    listing = "\n".join(note.data["violations"])
    for code in ("Y1", "Y2", "Y5"):
        assert f"[{code}]" in listing
    doc = doc_of(project)
    assert not dc.USER_TAG.findall(dc.strip_generated(doc))  # weakened, nothing new claimed
    assert "Hedef 30 sn. (çıkarım)" in doc and "Kaynak yok. (çıkarım)" in doc
    assert "docs/adr/001.md" not in doc
    assert "Dürüstlük uyarıları: [Y1]" in last_prompt(llm)


async def test_editing_a_generated_block_is_caught_and_restored(project: Path) -> None:
    def tamper(history: object) -> AssistantMessage:
        doc = complete(doc_of(project))
        doc = doc.replace("| — (cevap yok) |", "| Sahip ekibi söyledi |")
        return use(call("write_file", "w1", path=dc.DOC, content=doc))

    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            *interview_questions(),
            READ_DOC,
            tamper,
            say("DOLDURMA BİTTİ"),
            use(call("read_file", "rd2", path=dc.DOC)),
            tamper,
            say("DOLDURMA BİTTİ"),
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    note = next(n for n in guide_notes(events) if n.action == "reprompt")
    assert note.data is not None and "[blocks]" in "\n".join(note.data["violations"])
    assert "Sahip ekibi söyledi" not in doc_of(project)
    repairs = [n.data for n in guide_notes(events) if n.data and "repairs" in n.data]
    assert repairs and "gen blokları yeniden üretildi" in repairs[0]["repairs"]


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


def wrong_diagram(root: Path, history: object) -> AssistantMessage:
    doc = complete(doc_of(root))
    start = doc.index("### 0.2 Ana akış tek resimde")
    end = doc.index("### 0.3")
    doc = doc[:start] + WRONG_ARROW + "\n" + doc[end:]
    return use(call("write_file", "w1", path=dc.DOC, content=doc))


async def test_a_diagram_that_never_passes_check_leaves_a_warning_and_kaldi(
    project: Path,
) -> None:
    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            *interview_questions(),
            READ_DOC,
            lambda history: wrong_diagram(project, history),
            say("DOLDURMA BİTTİ"),
            say("DÜZELTME BİTTİ"),  # round 1: the model changes nothing
            say("DÜZELTME BİTTİ"),  # round 2
            say("Rapor iletildi."),
        ]
    )

    events = await drive(agent_for(project, llm), TASK)

    rounds = [s for s in summaries(events, "reprompt") if s.startswith("S5 tur")]
    assert len(rounds) == dg.CHECK_ROUNDS
    doc = doc_of(project)
    assert "> Uyarı: doğrulama KALDI (" in doc
    assert "gizli_islem()" in doc  # the model's work stays; the problem is shown, not hidden
    assert "Doğrulama (archdoc check): KALDI" in last_prompt(llm)
    assert state_of(project)["check"]["status"] == "KALDI"
    s5 = [h[-1].text for h in llm.received if isinstance(h[-1], UserMessage)]
    assert any("S5 · check" in p and "HATA:" in p for p in s5)


async def test_scope_violations_are_reported(project: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)

    def stray(history: Any) -> AssistantMessage:
        (project / "stray.txt").write_text("x", encoding="utf-8")
        return fill_step(project)(history)

    llm = ReactiveLLM(
        [
            READS,
            say(CARD),
            *interview_questions(),
            READ_DOC,
            stray,
            say("DOLDURMA BİTTİ"),
            say("Rapor iletildi."),
        ]
    )

    await drive(agent_for(project, llm), TASK)

    assert "Kapsam ihlali: stray.txt" in last_prompt(llm)


# --- tool table and path gate ------------------------------------------------------------

README_FILE = "references/arc42-template.md"
Q_OK = {"question": "[kalite] `x` kaç sn?", "options": ["1 sn", "2 sn"]}


def make_guide(root: Path, stage: str = "fill") -> dg.DesignGuide:
    skill = discover_skills(root).get(dg.SKILL_NAME)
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

    assert guide.allows(ask("[kalite] `x` kaç sn?", "1 sn", "2 sn")) is None
    guide.answer("[kalite] `x` kaç sn?", "1 sn")
    assert [g.slot for g in guide.queue] == ["kısıt", "karar", "terim"]  # paydaş was passed
    refused = guide.allows(ask("[paydaş] `x` kim?", "a", "b"))
    assert refused is not None and "not an open topic" in refused
    assert [e.status for e in guide.ledger] == ["open", "answered"]


def test_a_topic_the_card_answered_is_refused(project: Path) -> None:
    guide = open_interview(project)  # the purpose has a document: no [amaç] topic

    refused = guide.allows(ask("[amaç] `README.md` ne diyor?", "a", "b"))

    assert refused is not None and "already" in refused and "Open topics" in refused


def test_the_budget_is_seven_and_a_rejected_question_costs_nothing(project: Path) -> None:
    guide = open_interview(project)
    assert guide.allows(ask("kötü soru", "a")) is not None
    assert guide.asked_total == 1  # a refusal does not count
    guide.asked_total = dg.QUESTION_BUDGET

    refused = guide.allows(ask("[kalite] `x` kaç sn?", "1 sn", "2 sn"))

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
    guide.allows(ask("[paydaş] `x` kim?", "a", "b"))
    said = guide.answer("q", "Sahip ekibi").content
    assert "«Sahip ekibi»" in said and f"(kullanıcı, {guide.day})" in said
    guide.allows(ask("[kalite] `x` kaç sn?", "1 sn", "2 sn"))
    assert guide.answer("q", dc.SKIP_OPTION).content.startswith("No answer.")
    assert guide.question_options(("a", "bilmiyorum", "b")) == ("a", "b", dc.SKIP_OPTION)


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
