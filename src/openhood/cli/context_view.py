"""`/context`: what the model gets on its next call, item by item with a token estimate.

Pure text building (no widgets). Every item is an estimate (characters / CHARS_PER_TOKEN); only
the total can come from the provider's own count of the last reply.
"""

from collections.abc import Sequence

from openhood.cli import copy
from openhood.cli.statusline import compact
from openhood.core.compaction import context_tokens, estimate_context
from openhood.core.instructions import Section
from openhood.core.pruning import estimate_tokens
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolResult,
    ToolSpec,
    UserMessage,
)


def _share(tokens: int, total: int) -> str:
    if not total or not tokens:
        return ""
    percent = 100 * tokens / total
    return f"%{percent:.0f}" if percent >= 1 else "%<1"


def _row(label: str, tokens: int, total: int, indent: int = 0) -> tuple[str, str, str]:
    return (" " * indent + label, copy.thousands(tokens), _share(tokens, total))


def section_label(section: Section) -> str:
    kind = copy.label_of(copy.SECTION_KINDS, section.kind)
    name = copy.SECTION_NAMES.get((section.kind, section.name), section.name)
    if section.kind == "style":
        name = copy.label_of(copy.STYLE_LABELS, section.name)
    return f"{kind} · {name}"


def context_text(
    sections: Sequence[Section],
    history: Sequence[Message],
    specs: Sequence[ToolSpec],
    window: int | None,
) -> str:
    """The items of the next call: instruction sections (layer additions included), tool schemas
    and messages. `window`: the model's context window when known."""
    chat = [m for m in history if not isinstance(m, SystemMessage)]
    users = [m for m in chat if isinstance(m, UserMessage)]
    replies = [m for m in chat if isinstance(m, AssistantMessage)]
    results = [m for m in chat if isinstance(m, ToolResult)]
    instruction = [
        (section_label(s), estimate_tokens([SystemMessage(text=s.text)])) for s in sections
    ]
    schemas = estimate_context([], specs)
    parts = [
        (copy.context_users(len(users)), estimate_tokens(list(users))),
        (copy.context_replies(len(replies)), estimate_tokens(list(replies))),
        (copy.context_results(len(results)), estimate_tokens(list(results))),
    ]
    instructions_total = sum(tokens for _, tokens in instruction)
    messages_total = sum(tokens for _, tokens in parts)
    estimated = instructions_total + schemas + messages_total

    rows: list[tuple[str, str, str]] = [
        _row(copy.CONTEXT_INSTRUCTIONS, instructions_total, estimated),
        *(_row(label, tokens, estimated, 2) for label, tokens in instruction),
        _row(copy.context_tools(len(specs)), schemas, estimated),
        _row(copy.CONTEXT_MESSAGES, messages_total, estimated),
        *(_row(label, tokens, estimated, 2) for label, tokens in parts),
    ]
    label_width = max(len(copy.CONTEXT_ITEM), *(len(label) for label, _, _ in rows))
    token_width = max(len(copy.CONTEXT_TOKENS), *(len(tokens) for _, tokens, _ in rows))
    lines = [
        f"{label:<{label_width}}  {tokens:>{token_width}}  {share}".rstrip()
        for label, tokens, share in rows
    ]

    used = context_tokens(history, specs)
    by_provider = any(
        isinstance(m, AssistantMessage) and m.usage is not None and m.usage.input_tokens is not None
        for m in history
    )
    source = copy.CONTEXT_COUNTED if by_provider else copy.CONTEXT_ESTIMATED
    total = f"{copy.CONTEXT_TOTAL} {copy.thousands(used)} token ({source})"
    if window:
        full = f"{_share(used, window)} {copy.CONTEXT_FULL}"
        total += f" · {copy.CONTEXT_WINDOW} {compact(window)} · {full}"
    item, count, share = copy.CONTEXT_ITEM, copy.CONTEXT_TOKENS, copy.CONTEXT_SHARE
    header = f"{item:<{label_width}}  {count:>{token_width}}  {share}"
    return "\n".join([total, "", "```", header, *lines, "```", "", copy.CONTEXT_NOTE])
