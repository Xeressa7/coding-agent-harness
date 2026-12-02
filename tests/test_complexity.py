"""`--auto`: karmaşıklığa göre effort/anatomi seçimi (ağsız, sahte modelle)."""

import pytest

from harness.cli.complexity import classify_complexity, effort_for, resolve_model_and_effort
from harness.llm.providers import PROVIDERS
from harness.llm.scripted import ScriptedLLM
from harness.messages import AssistantMessage, UserMessage

pytestmark = pytest.mark.anyio


def test_effort_for_empty_efforts_stays_none() -> None:
    chatgpt = PROVIDERS["chatgpt"]
    assert chatgpt.efforts == ()
    assert effort_for(chatgpt, "basit") is None
    assert effort_for(chatgpt, "orta") is None
    assert effort_for(chatgpt, "karmaşık") is None


def test_effort_for_picks_lowest_and_highest() -> None:
    openai = PROVIDERS["openai"]
    assert openai.efforts == ("minimal", "low", "medium", "high")
    assert effort_for(openai, "basit") == "minimal"
    assert effort_for(openai, "orta") is None  # modelin kendi varsayılanı
    assert effort_for(openai, "karmaşık") == "high"


def test_resolve_model_and_effort_uses_override_for_opencode() -> None:
    opencode = PROVIDERS["opencode"]
    assert resolve_model_and_effort(opencode, "glm-5.3-flash", "karmaşık") == (
        "claude-opus-5-5",
        "max",
    )


def test_resolve_model_and_effort_falls_through_without_an_override() -> None:
    opencode = PROVIDERS["opencode"]
    # "basit" için elle tanım yok (ücretsiz modeller API'den çalışmıyor): model sabit kalır.
    assert resolve_model_and_effort(opencode, "glm-5.3-flash", "basit") == ("glm-5.3-flash", None)
    assert resolve_model_and_effort(opencode, "glm-5.3-flash", "orta") == ("glm-5.3-flash", None)
    chatgpt = PROVIDERS["chatgpt"]
    assert resolve_model_and_effort(chatgpt, "gpt-6-luna", "karmaşık") == ("gpt-6-luna", None)


async def test_classify_complexity_parses_each_level() -> None:
    for level in ("basit", "orta", "karmaşık"):
        model = ScriptedLLM([AssistantMessage(text=level)])
        assert await classify_complexity("bir görev", model) == level


async def test_classify_complexity_is_case_and_punctuation_tolerant() -> None:
    model = ScriptedLLM([AssistantMessage(text="Karmaşık.")])
    assert await classify_complexity("bir görev", model) == "karmaşık"


async def test_classify_complexity_falls_back_to_orta_when_unparseable() -> None:
    model = ScriptedLLM([AssistantMessage(text="bilmiyorum")])
    assert await classify_complexity("bir görev", model) == "orta"


async def test_classify_complexity_sends_task_as_user_message() -> None:
    model = ScriptedLLM([AssistantMessage(text="basit")])
    await classify_complexity("şu dosyayı oku", model)
    (history,) = model.received
    sent = history[-1]
    assert isinstance(sent, UserMessage) and sent.text == "şu dosyayı oku"
