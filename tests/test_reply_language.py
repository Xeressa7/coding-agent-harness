"""Cevap dili: talimat İngilizce, kullanıcıya hangi dilde cevap verileceği sabit son satırdır."""

from openhood.core.anatomy import get_preset
from openhood.core.config import Settings
from openhood.core.instructions import language_line, load_system_prompt


def test_chosen_language_is_the_last_line_of_every_prompt() -> None:
    for name in ("raw", "files", "bash+tool_guidance+skills+narrow_scope"):
        prompt = load_system_prompt(get_preset(name), "Turkish")
        assert prompt.endswith(language_line("Turkish"))
        assert "Always reply to the user in Turkish" in prompt


def test_without_a_choice_the_agent_follows_the_users_language() -> None:
    prompt = load_system_prompt(get_preset("bash"))
    assert prompt.endswith("Reply to the user in the language of their latest message.")
    assert "Always reply" not in prompt


def test_instructions_are_english() -> None:
    prompt = load_system_prompt(get_preset("bash+tool_guidance+narrow_scope+scope_focus"))
    assert not set("çğışöüÇĞİŞÖÜ") & set(prompt)


def test_language_setting_is_optional() -> None:
    assert Settings().language is None
    assert Settings.model_validate_json('{"language": "Turkish"}').language == "Turkish"
