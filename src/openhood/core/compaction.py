"""Summarizing compaction (anatomy layer `compaction`): the conversation becomes a summary.

Pruning (`pruning.py`) only drops old tool results. Compaction asks the same model, on the
same provider, to summarize the whole conversation, then continues from the summary plus the
user's most recent messages.

Cache: the summary request is the existing message list unchanged, with one instruction
appended at the end, and the same tool schemas. The provider's prompt cache already holds
that prefix, so the call costs about one cache-read of the context plus the summary output.
Nothing earlier in the history is edited, reordered or filtered for the call. The only
exception is a context overflow: then old tool results are stubbed first (the prefix is
useless anyway because the request does not fit).

The history after compaction is: system instruction, one summary user message, the latest
user messages up to a token budget, then a closing note that tells the model to continue from
the summary's next step. The note comes last because the model acts on what it read last: the
carried-over request would otherwise read like a fresh one and finished work would be redone.
Assistant and tool messages are dropped whole, so a tool call is never separated from its
result and no reasoning blob or provider data is carried into the new history.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, NamedTuple

import httpx

from openhood.core.history import STEP_LIMIT_NOTE, close_open_calls
from openhood.core.pruning import CHARS_PER_TOKEN, estimate_tokens, prune
from openhood.llm.base import NO_TOOL_CALLS, LLMClient, LLMError, is_context_overflow
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolSpec,
    UserMessage,
)

Trigger = Literal["auto", "manual", "overflow"]

TRIGGER_SHARE = 0.85  # auto trigger: estimated context over this share of the window
MIN_WINDOW_TOKENS = 16_000  # no real window is smaller: below this the window is not even asked
KEEP_USER_TOKENS = 20_000  # recent user messages carried over (capped at 1/8 of the window)
REGROW_SHARE = 0.10  # after a compaction, auto needs this much growth of the window to run again
SUMMARY_HEADER = "[harness · compaction] conversation summary"
NOTE_PREFIX = "[harness · compaction]"
CONTINUE_NOTE = (
    f"{NOTE_PREFIX} The earlier messages were replaced by the summary above. The user messages "
    "above were handled up to the point the summary describes. If work was in progress, "
    'continue from "Remaining work and next step" in the summary; do not redo finished work '
    "or answer an old request again. A user message that comes after this note takes priority."
)
TRUNCATED_NOTE = "\n[harness · compaction: message truncated to fit the carried-over budget]"

SUMMARY_INSTRUCTION = """\
[harness · compaction request]
The conversation above is about to be replaced by a summary. Write that summary now. \
You, or another assistant, must be able to continue the work from it alone.

Do not call tools and do not continue the task. Reply with the summary only, as Markdown, \
using exactly these sections (write "(none)" for an empty one):

## User goal and open requests
- What the user wants overall, and every request that is still unanswered or unfinished, \
in the user's own words where the wording matters.

## Changes made
- Files created, edited or deleted (exact paths) and what changed in each, one line each. \
Say whether changes are uncommitted, committed or pushed.

## Findings and decisions
- Facts learned about the code or the problem, and decisions taken with the reason.

## Errors and fixes
- Failed commands, failing tests, wrong approaches and how each was resolved or why it is \
still open.

## Remaining work and next step
1. Ordered list of what is left; the first item is the very next action.

## User rules for this session
- Rules, preferences and boundaries the user gave in this session (style, scope, things \
not to do, permission decisions, answers to your questions) that still apply.

Rules:
- Keep exact file paths, commands, identifiers, error strings and URLs.
- Be concise: single-line bullets, no prose paragraphs, no nested lists.
- Leave out the system instructions and project instruction files (AGENTS.md); they are \
provided again.
- Do not mention the summary process or that the context was compacted.\
"""


class CompactionFailed(Exception):
    """The summary could not be made; the message is shown to the user."""


@dataclass(frozen=True)
class Compaction:
    history: list[Message]  # new history, system message first
    summary: str
    reply: AssistantMessage  # carries usage
    seconds: float


def summary_instruction(focus: str = "") -> str:
    focus = focus.strip()
    if not focus:
        return SUMMARY_INSTRUCTION
    return (
        f"{SUMMARY_INSTRUCTION}\n\nFocus for this summary: {focus}\n"
        "Give this extra detail and keep the other sections brief."
    )


def is_summary(message: Message) -> bool:
    return isinstance(message, UserMessage) and message.text.startswith(SUMMARY_HEADER)


def _schema_chars(specs: Sequence[ToolSpec]) -> int:
    return sum(len(s.name) + len(s.description) + len(json.dumps(s.parameters)) for s in specs)


def estimate_context(history: Sequence[Message], specs: Sequence[ToolSpec] = ()) -> int:
    """Pure estimate: message characters plus tool schemas."""
    return estimate_tokens(list(history)) + round(_schema_chars(specs) / CHARS_PER_TOKEN)


def context_tokens(history: Sequence[Message], specs: Sequence[ToolSpec] = ()) -> int:
    """Context size for the next call: the last reply's provider-counted input plus an
    estimate of that reply and everything after it; a pure estimate without usage."""
    for index in range(len(history) - 1, -1, -1):
        message = history[index]
        if isinstance(message, AssistantMessage) and message.usage is not None:
            counted = message.usage.input_tokens
            if counted is not None:
                return counted + estimate_tokens(list(history[index:]))
    return estimate_context(history, specs)


class ContextBudget(NamedTuple):
    """What a model call may use: the window and the most one reply can add to it."""

    window: int
    max_output: int | None = None


def trigger_tokens(window: int, max_output: int | None = None) -> int:
    """Context size at which auto compaction starts.

    The share of the window, but never more than `window - max_output`: a provider that
    reserves the reply's output tokens (Anthropic `max_tokens`) rejects a context that leaves
    less room than that. The reserve is capped at half the window so a model with an odd
    declared output limit still compacts at a sane size."""
    reserve = min(max_output or 0, window // 2)
    return int(min(window * TRIGGER_SHARE, window - reserve))


def keep_budget(window: int | None) -> int:
    return KEEP_USER_TOKENS if not window else min(KEEP_USER_TOKENS, window // 8)


_NOTE_PREFIXES = ("[harness] ", NOTE_PREFIX)


def _is_harness_note(message: UserMessage) -> bool:
    """A message made only of harness notes. A note joined to a real request (the `/undo` note
    is put in front of the next task) is not one: dropping it would drop the request."""
    if is_summary(message) or message.text == STEP_LIMIT_NOTE:
        return True
    paragraphs = [p for p in message.text.split("\n\n") if p.strip()]
    return bool(paragraphs) and all(p.startswith(_NOTE_PREFIXES) for p in paragraphs)


def recent_user_messages(history: Sequence[Message], keep_tokens: int) -> list[UserMessage]:
    """The newest user messages that fit the budget, oldest first. The newest one is always
    kept; if it alone is over budget its beginning is kept."""
    budget = round(keep_tokens * CHARS_PER_TOKEN)
    kept: list[UserMessage] = []
    for message in reversed(history):
        if not isinstance(message, UserMessage) or _is_harness_note(message):
            continue
        if len(message.text) <= budget:
            budget -= len(message.text)
            kept.append(message)
            continue
        if not kept:
            # The request usually sits at the end of a long message: keep the end.
            tail = message.text[-budget:] if budget > 0 else ""
            kept.append(message.model_copy(update={"text": TRUNCATED_NOTE.lstrip() + "\n" + tail}))
        break
    kept.reverse()
    return kept


def rebuild(history: Sequence[Message], summary: str, keep_tokens: int) -> list[Message]:
    system = [history[0]] if history and isinstance(history[0], SystemMessage) else []
    note = UserMessage(text=f"{SUMMARY_HEADER}\n\n{summary.strip()}")
    kept = recent_user_messages(history, keep_tokens)
    return [*system, note, *kept, UserMessage(text=CONTINUE_NOTE)]


async def _ask(
    llm: LLMClient, history: Sequence[Message], specs: Sequence[ToolSpec], focus: str
) -> AssistantMessage:
    request = (*history, UserMessage(text=summary_instruction(focus)))
    token = NO_TOOL_CALLS.set(True)  # schemas stay (cache prefix); adapters add tool_choice none
    try:
        reply = await llm.complete(request, specs)
    finally:
        NO_TOOL_CALLS.reset(token)
    if not reply.text.strip():  # a tool call or nothing: no summary, tool calls are ignored
        raise CompactionFailed("Model özet yazmadı.")
    return reply


async def compact(
    llm: LLMClient,
    history: Sequence[Message],
    specs: Sequence[ToolSpec] = (),
    *,
    focus: str = "",
    window: int | None = None,
    retry_overflow: bool = True,
) -> Compaction:
    """Summarizes `history` and returns the replacement history; `history` is not changed."""
    base = close_open_calls(history)
    started = perf_counter()
    try:
        try:
            reply = await _ask(llm, base, specs, focus)
        except LLMError as exc:
            if not retry_overflow or not is_context_overflow(exc):
                raise
            # Does not fit even for the summary: stub old tool results and ask once more.
            shrunk, count, _ = prune(base, 1)
            if not count:
                raise
            reply = await _ask(llm, shrunk, specs, focus)
    except (LLMError, httpx.TransportError) as exc:
        raise CompactionFailed(" ".join((str(exc) or type(exc).__name__).split())[:200]) from exc
    return Compaction(
        history=rebuild(base, reply.text, keep_budget(window)),
        summary=reply.text.strip(),
        reply=reply,
        seconds=perf_counter() - started,
    )
