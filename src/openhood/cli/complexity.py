"""`--auto`: reads the task and picks effort + anatomy by its complexity.

Most providers have no "cheap model" / "strong model" catalog (a single `default_model`), so
model and provider stay fixed and only effort (how much the model thinks) and anatomy (the open
tool set) follow the complexity. The complexity itself comes from one classification request
sent with the same model at its lowest effort.

The level names are internal values: the model answers with one of them and `_parse` matches
it; the screen shows `copy.COMPLEXITY_LABELS` instead.
"""

import re
from typing import Literal, cast, get_args

from openhood.cli import copy
from openhood.llm.base import LLMClient
from openhood.llm.providers import Provider
from openhood.messages import SystemMessage, UserMessage

Complexity = Literal["simple", "medium", "complex"]
_LEVELS: tuple[Complexity, ...] = get_args(Complexity)
_DEFAULT_COMPLEXITY: Complexity = "medium"

ANATOMY_BY_COMPLEXITY: dict[Complexity, str] = {
    "simple": "files",
    "medium": "bash+tool_guidance",
    "complex": "full+tool_guidance+memory+narrow_scope+test_guard",
}

# Sent to the model, so English; `_parse` also accepts the Turkish names.
_SYSTEM_PROMPT = (
    "Rate how complex the task below is. Reply with exactly one of these three words and "
    "nothing else: simple, medium, complex.\n\n"
    "simple: a small job, such as answering one question or reading one file.\n"
    "medium: an ordinary task, such as reading a few files and making a small change.\n"
    "complex: a task with many steps or many files, or one that affects the architecture."
)
# The Turkish display names double as the older values and answers: still read, mapped back.
_TURKISH: dict[str, Complexity] = {
    label: cast(Complexity, level) for level, label in copy.COMPLEXITY_LABELS.items()
}


def effort_for(provider: Provider, complexity: Complexity) -> str | None:
    """Maps the complexity to a position in `provider.efforts`; always None for an empty list.

    Providers with an empty `efforts` tuple (chatgpt, opencode, opencode-go, lmstudio: their
    levels come per model from the catalog, not from the provider table) get None for every
    complexity: `--auto` then only picks the anatomy and the model keeps its own thinking level."""
    if not provider.efforts:
        return None
    if complexity == "simple":
        return provider.efforts[0]
    if complexity == "complex":
        return provider.efforts[-1]
    return None


_NEGATORS = frozenset({"not", "no", "never"})


def _parse(text: str) -> Complexity:
    """The last level word in the answer ("not simple, complex" -> complex). A level word right
    after an English negation ("not simple") is skipped."""
    words = re.findall(r"[^\W\d_]+", text.casefold())
    found: Complexity | None = None
    for position, word in enumerate(words):
        level: Complexity | None = next((n for n in _LEVELS if word.startswith(n)), None)
        level = level or next((n for label, n in _TURKISH.items() if label in word), None)
        if level is None:
            continue
        if position == 0 or words[position - 1] not in _NEGATORS:
            found = level
    return found or _DEFAULT_COMPLEXITY


async def classify_complexity(task: str, llm: LLMClient) -> Complexity:
    """Has `llm` classify the task text; an unparseable answer falls back to "medium"."""
    reply = await llm.complete((SystemMessage(text=_SYSTEM_PROMPT), UserMessage(text=task)))
    return _parse(reply.text)
