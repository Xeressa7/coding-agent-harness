"""ask_user: istek gerçekten belirsizse kullanıcıya kısa bir soru sorar (`ask_user` katmanı).

Araç soruyu kendisi sormaz: ajan çağrıyı görünce `QuestionAsked` olayı üretir, ön yüz
cevabı (izin sorusu gibi `asend` ile) geri verir (core/agent.py). Cevap gelmezse (tek
görevlik `-p` koşusu, deney) model makul varsayımla devam etmeye ve varsayımını özetine
yazmaya yönlendirilir; böylece soru sorulamayan yerde de araç zarar vermez.
"""

from collections.abc import Sequence

from pydantic import BaseModel, Field, ValidationError

from openhood.messages import ToolCall
from openhood.tools.base import Tool, ToolOutput, short

NAME = "ask_user"
ASSUMPTION_LINE = "Assumption"
NEEDS_DECISION_LINE = "Needs decision"
NO_ANSWER = (
    "The user cannot be asked right now (nobody is there to answer). For a step that is safe "
    "and easy to undo, pick the most reasonable assumption and continue. Do not assume for a "
    "step that cannot be undone or that touches the user's own work (stash, reset, clean, "
    "checkout, deleting or overwriting files): do the safe part, leave that step undone, and "
    f'end your summary with a "{NEEDS_DECISION_LINE}: …" line naming the choice. Put an '
    f'"{ASSUMPTION_LINE}: …" line in your summary for each assumption you made.'
)


class AskUserParams(BaseModel):
    question: str = Field(min_length=1, description="A single, short, answerable question")
    options: list[str] = Field(
        default_factory=lambda: [],
        max_length=5,
        description="Suggested answers (at most 5); the user may also type something else",
    )


class AskUser(Tool[AskUserParams]):
    name = NAME
    description = (
        "Asks the user a short question and returns the answer. Use it when the intent of the "
        "request is unclear and a wrong guess would waste work, for example a terse message "
        "the conversation does not explain. Do not ask what you can find out from the code, "
        "the tests or the request."
    )
    params_model = AskUserParams
    category = "plan"  # izin sormaz: kullanıcıya soru zaten kullanıcının önüne gelir

    def describe(self, params: AskUserParams) -> str:
        return short(params.question, 70)

    async def run(self, params: AskUserParams) -> ToolOutput:
        return answered(params, None)  # ajan araya girmediyse soracak ön yüz yok


def question_of(call: ToolCall) -> AskUserParams | None:
    """Çağrı geçerli bir soruysa parametreleri; değilse None (araç kendi hatasını döner)."""
    if call.name != NAME:
        return None
    try:
        return AskUserParams.model_validate_json(call.arguments)
    except ValidationError:
        return None


def pick_answer(typed: str, options: Sequence[str]) -> str | None:
    """Ön yüzün aldığı metin: seçenek numarası seçeneğe çevrilir; boş metin cevap yok."""
    text = typed.strip()
    if not text:
        return None
    if text.isdigit() and 1 <= int(text) <= len(options):
        return options[int(text) - 1]
    return text


def answered(params: AskUserParams, answer: str | None) -> ToolOutput:
    if answer is None or not answer.strip():
        return ToolOutput(NO_ANSWER, summary="cevap yok", details={"answered": False})
    return ToolOutput(
        f"The user answered: {answer.strip()}",
        summary=short(answer, 60),
        details={"answered": True, "question": params.question},
    )
