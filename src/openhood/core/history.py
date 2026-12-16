"""Konuşma geçmişinin tutarlılığı: araç isteyen her model cevabının sonucu olmalı.

Tur iptal edilir ya da yarıda kesilirse son model cevabı araç istemiş ama sonuçlarını
alamamış kalabilir; sağlayıcılar böyle bir geçmişi 400 ile reddeder. Eksik çağrılara
"iptal edildi" sonucu yazılır; böylece oturum aynı geçmişle sürebilir.
"""

from collections.abc import Collection, Sequence

from openhood.messages import AssistantMessage, Message, ToolCall, ToolResult

# Never started: safe to retry as is. Started (or unknown): it may have changed things already.
CANCELLED_RESULT = "Cancelled: the tool was not run."
INTERRUPTED_RESULT = (
    "Interrupted: the tool had started and may have partly run; "
    "check the current state before retrying."
)

# Adım sınırına gelince modele verilen son not: tur sessizce bitmesin, kapanış raporu yazsın.
STEP_LIMIT_NOTE = (
    "Step limit reached; make no more tool calls and write the final report to the user: "
    "what was done, what remains, how it was verified, what was not verified."
)


# Given once per turn when the model answers with no text and no tool call: not a final answer.
EMPTY_REPLY_NOTE = (
    "[harness] continue: your last reply was empty (no text, no tool call). Call a tool to go "
    "on with the task, or write the final reply to the user."
)


def cancelled_result(call: ToolCall, *, started: bool = False) -> ToolResult:
    content = INTERRUPTED_RESULT if started else CANCELLED_RESULT
    return ToolResult(tool_call_id=call.id, content=content, is_error=True)


def open_calls(history: Sequence[Message]) -> list[ToolCall]:
    """Geçmişin sonundaki model cevabının sonuçsuz kalan araç çağrıları."""
    for index in range(len(history) - 1, -1, -1):
        message = history[index]
        if isinstance(message, ToolResult):
            continue
        if not isinstance(message, AssistantMessage):
            return []
        answered = {m.tool_call_id for m in history[index + 1 :] if isinstance(m, ToolResult)}
        return [call for call in message.tool_calls if call.id not in answered]
    return []


def close_open_calls(
    history: Sequence[Message], started: Collection[str] | None = None
) -> list[Message]:
    """Her araç isteyen cevabın eksik sonuçlarını, mevcut sonuçlarının hemen ardına ekler.

    `started`: ids known to have started; any other id is reported as not run. None: unknown,
    so every open call is reported as possibly run."""
    fixed: list[Message] = []
    index = 0
    while index < len(history):
        message = history[index]
        fixed.append(message)
        index += 1
        if not isinstance(message, AssistantMessage) or not message.tool_calls:
            continue
        answered: set[str] = set()
        while index < len(history) and isinstance(history[index], ToolResult):
            result = history[index]
            assert isinstance(result, ToolResult)
            answered.add(result.tool_call_id)
            fixed.append(result)
            index += 1
        fixed.extend(
            cancelled_result(c, started=started is None or c.id in started)
            for c in message.tool_calls
            if c.id not in answered
        )
    return fixed
