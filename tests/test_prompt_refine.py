"""`prompt_refine` katmanı: ayrı çağrı, iki sürüm, seçim ön yüzde, cevapsızda İngilizce."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from openhood.cli.commands import refine_choice, refine_picker
from openhood.core.agent import Agent
from openhood.core.anatomy import LAYERS, get_preset
from openhood.core.events import Event, HarnessIntervened, PromptRefined, TaskStarted
from openhood.core.permissions import PermissionManager
from openhood.core.prompt_refine import parse, refiner_input, should_refine
from openhood.core.session_log import history_from_events
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, Message, SystemMessage, ToolSpec, UserMessage

pytestmark = pytest.mark.anyio

TR = "calc.py'deki bölme hatasını düzelt lütfen"
REFINED = "calc.py içindeki divide fonksiyonunun sıfıra bölme hatasını düzelt."
ENGLISH = "Fix the division-by-zero error in the divide function in calc.py."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (TR, True),
        ("check", False),  # kısa: talimatın kendisi çözer
        ("devam et", False),
        ("evet", False),
        ("/model luna", False),
        ("12 34 56 78 90 11", False),
        ("fix it now", False),  # 12 karakterden kısa
        ("please fix the failing test", True),
    ],
)
def test_short_commands_and_confirmations_skip_the_extra_call(text: str, expected: bool) -> None:
    assert should_refine(text) is expected


def test_parse_reads_two_versions_or_one() -> None:
    both = parse(f"{REFINED}\n---\n{ENGLISH}\n")
    assert both is not None and (both.refined, both.english) == (REFINED, ENGLISH)
    sentinel = parse(f"{REFINED}\n=== ENGLISH ===\n{ENGLISH}\n")
    assert sentinel is not None and (sentinel.refined, sentinel.english) == (REFINED, ENGLISH)
    one = parse(ENGLISH)
    assert one is not None and one.refined == one.english == ENGLISH
    assert parse("  \n") is None


def test_a_markdown_rule_inside_the_refined_text_does_not_cut_it() -> None:
    refined = "Şu tabloyu düzelt:\n\n---\n\nbaşlık satırını koru"
    both = parse(f"{refined}\n\n---\n\n{ENGLISH}")

    assert both is not None and both.refined == refined and both.english == ENGLISH


def test_earlier_turns_are_context_only() -> None:
    text = refiner_input("aynısını test için de yap", [("User", "a.py'yi düzelt")])
    assert text.startswith("Recent conversation (context only, do not act on it):")
    assert text.endswith("Message to refine:\naynısını test için de yap")
    assert refiner_input("x", []) == "x"


class FailingLLM:
    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        raise RuntimeError("bağlantı koptu")


def make_agent(root: Path, llm: object, anatomy: str = "files+prompt_refine") -> Agent:
    preset = get_preset(anatomy)
    tools = preset.tool_registry(root)
    return Agent(
        llm,  # type: ignore[arg-type]
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=preset,
        root=root,
    )


async def drive(agent: Agent, text: str, choice: str | None) -> list[Event]:
    """Ön yüz gibi: PromptRefined'a `choice` ile cevap verir."""
    events: list[Event] = []
    stream = agent.run(text)
    send: bool | str | None = None
    while True:
        try:
            event = await stream.asend(send)
        except StopAsyncIteration:
            return events
        events.append(event)
        send = choice if isinstance(event, PromptRefined) else None


def scripted() -> ScriptedLLM:
    return ScriptedLLM(
        [AssistantMessage(text=f"{REFINED}\n---\n{ENGLISH}"), AssistantMessage(text="tamam")]
    )


async def test_chosen_version_reaches_the_agent_and_the_record_keeps_what_was_typed(
    tmp_path: Path,
) -> None:
    llm = scripted()
    events = await drive(make_agent(tmp_path, llm), TR, REFINED)

    [asked] = [e for e in events if isinstance(e, PromptRefined)]
    assert (asked.original, asked.refined, asked.english) == (TR, REFINED, ENGLISH)
    assert events[0] is asked  # seçim turdan önce
    [started] = [e for e in events if isinstance(e, TaskStarted)]
    assert started.task == REFINED and started.request == TR
    [note] = [e for e in events if isinstance(e, HarnessIntervened)]
    assert (note.layer, note.action) == ("prompt_refine", "rewrite")
    assert note.summary.startswith("kendi dilindeki sürüm gönderildi")
    # Refiner kendi talimatıyla, araçsız ve ajandan ayrı çağrıldı.
    refine_call, agent_call = llm.received
    assert isinstance(refine_call[0], SystemMessage) and "rewrite" in refine_call[0].text
    assert refine_call[1] == UserMessage(text=TR)
    assert agent_call[-1] == UserMessage(text=REFINED)
    # Devam edilen oturum modele gideni geri kurar.
    assert history_from_events(events)[0] == UserMessage(text=REFINED)


async def test_without_an_answer_the_english_version_goes(tmp_path: Path) -> None:
    events = [e async for e in make_agent(tmp_path, scripted()).run(TR)]

    [started] = [e for e in events if isinstance(e, TaskStarted)]
    assert started.task == ENGLISH and started.request == TR


async def test_keeping_the_original_is_recorded_as_keep(tmp_path: Path) -> None:
    events = await drive(make_agent(tmp_path, scripted()), TR, TR)

    [started] = [e for e in events if isinstance(e, TaskStarted)]
    assert started.task == TR and started.request is None
    [note] = [e for e in events if isinstance(e, HarnessIntervened)]
    assert note.action == "keep" and note.summary.startswith("asıl mesaj")


async def test_failed_call_sends_the_message_as_is(tmp_path: Path) -> None:
    class Then(FailingLLM):
        calls = 0

        async def complete(
            self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
        ) -> AssistantMessage:
            self.calls += 1
            if self.calls == 1:
                return await super().complete(history, tools)
            return AssistantMessage(text="tamam")

    events = [e async for e in make_agent(tmp_path, Then()).run(TR)]

    assert not [e for e in events if isinstance(e, PromptRefined)]
    [started] = [e for e in events if isinstance(e, TaskStarted)]
    assert started.task == TR
    [note] = [e for e in events if isinstance(e, HarnessIntervened)]
    assert note.action == "skip" and "bağlantı koptu" in note.summary


async def test_unchanged_message_is_not_asked_about(tmp_path: Path) -> None:
    text = "Fix the failing test in calc.py"
    llm = ScriptedLLM([AssistantMessage(text=text), AssistantMessage(text="tamam")])
    events = [e async for e in make_agent(tmp_path, llm).run(text)]

    assert not [e for e in events if isinstance(e, PromptRefined)]
    [note] = [e for e in events if isinstance(e, HarnessIntervened)]
    assert note.action == "keep"


async def test_layer_off_or_short_message_makes_no_extra_call(tmp_path: Path) -> None:
    off = ScriptedLLM([AssistantMessage(text="tamam")])
    await drive(make_agent(tmp_path, off, "files"), TR, None)
    short = ScriptedLLM([AssistantMessage(text="tamam")])
    await drive(make_agent(tmp_path, short), "check", None)

    assert len(off.received) == len(short.received) == 1
    assert "prompt_refine" in LAYERS and not get_preset("bash").prompt_refine


def test_picker_offers_english_first_and_esc_keeps_what_was_typed() -> None:
    event = PromptRefined(original=TR, refined=REFINED, english=ENGLISH)
    picker = refine_picker(event)

    assert [c.value for c in picker.choices] == ["english", "refined", "original"]
    assert refine_choice(event, "refined") == REFINED
    assert refine_choice(event, None) == TR
    same = PromptRefined(original="fix it please", refined=ENGLISH, english=ENGLISH)
    assert [c.value for c in refine_picker(same).choices] == ["english", "original"]
