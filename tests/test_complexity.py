"""`--auto`: karmaşıklığa göre effort/anatomi seçimi (ağsız, sahte modelle)."""

import pytest

from openhood.cli.complexity import classify_complexity, effort_for
from openhood.llm.providers import PROVIDERS
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, UserMessage

pytestmark = pytest.mark.anyio


def test_effort_for_empty_efforts_stays_none() -> None:
    chatgpt = PROVIDERS["chatgpt"]
    assert chatgpt.efforts == ()
    assert effort_for(chatgpt, "simple") is None
    assert effort_for(chatgpt, "medium") is None
    assert effort_for(chatgpt, "complex") is None


def test_effort_for_picks_lowest_and_highest() -> None:
    openai = PROVIDERS["openai"]
    assert openai.efforts == ("minimal", "low", "medium", "high")
    assert effort_for(openai, "simple") == "minimal"
    assert effort_for(openai, "medium") is None  # modelin kendi varsayılanı
    assert effort_for(openai, "complex") == "high"


async def test_classify_complexity_parses_each_level() -> None:
    for level in ("simple", "medium", "complex"):
        model = ScriptedLLM([AssistantMessage(text=level)])
        assert await classify_complexity("bir görev", model) == level


async def test_classify_complexity_is_case_and_punctuation_tolerant() -> None:
    model = ScriptedLLM([AssistantMessage(text="Complex.")])
    assert await classify_complexity("bir görev", model) == "complex"


async def test_classify_complexity_falls_back_to_medium_when_unparseable() -> None:
    model = ScriptedLLM([AssistantMessage(text="bilmiyorum")])
    assert await classify_complexity("bir görev", model) == "medium"


async def test_classify_complexity_sends_task_as_user_message() -> None:
    model = ScriptedLLM([AssistantMessage(text="simple")])
    await classify_complexity("şu dosyayı oku", model)
    (history,) = model.received
    sent = history[-1]
    assert isinstance(sent, UserMessage) and sent.text == "şu dosyayı oku"


async def test_classify_complexity_still_reads_the_turkish_names() -> None:
    for word, level in (("basit", "simple"), ("orta", "medium"), ("Karmaşık.", "complex")):
        model = ScriptedLLM([AssistantMessage(text=word)])
        assert await classify_complexity("bir görev", model) == level
