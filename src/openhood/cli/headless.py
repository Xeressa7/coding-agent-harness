"""`-p --output-format json|stream-json`: the machine-readable result of one turn.

Field names mirror Claude Code's `-p --output-format json`; extras are `log_path`,
`permission_denials`, `permission_denied`, `stop_reason` and `error`. Pure functions over core
events, no printing.

`stop_reason` says why the run ended (`completed`, `step_limit`, `error`, `cancelled`) and
`permission_denied` whether a tool call had to be refused because `-p` cannot ask (the task may be
incomplete; `--allow <tool>` lets it through). A run that did not complete cleanly is an error
(`is_error`), and the process exit code tells which way, in this order of precedence:

    0    completed, nothing refused
    1    error (model, network, anything unexpected)
    3    step limit reached
    4    a permission was denied
    130  interrupted (Ctrl+C)
"""

from collections.abc import Sequence
from typing import Any

from httpx import HTTPError

from openhood.cli import copy
from openhood.core.events import Event, ModelReplied, TaskFinished, ToolFinished
from openhood.llm.base import ContextOverflowError, LLMError
from openhood.llm.chatgpt_auth import AuthError
from openhood.llm.pricing import total_cost
from openhood.tools.subagent_harnesses import PROVIDER_ERROR

DENIED_CONTENT = "Permission denied; the tool was not run."
DENIED_OUTCOME = "izin verilmedi"

OUTPUT_FORMATS = ("text", "json", "stream-json")
SUBTYPES = {
    "done": "success",
    "step_limit": "step_limit",
    "error": "error",
    "cancelled": "cancelled",
}
STOP_REASONS = {
    "done": "completed",
    "step_limit": "step_limit",
    "error": "error",
    "cancelled": "cancelled",
}
EXIT_CODES = {"completed": 0, "error": 1, "step_limit": 3, "permission_denied": 4, "cancelled": 130}


def exit_code(stop_reason: str, permission_denied: bool) -> int:
    """Process exit code of a finished run (see the module docstring)."""
    if stop_reason != "completed":
        return EXIT_CODES[stop_reason]
    return EXIT_CODES["permission_denied"] if permission_denied else 0


def error_kind_of(error: Exception) -> str | None:
    """`provider` when the model, its provider or the connection refused; None otherwise. A
    conversation too long for the window says nothing about the model."""
    if isinstance(error, ContextOverflowError):
        return None
    return PROVIDER_ERROR if isinstance(error, LLMError | AuthError | HTTPError) else None


def _total(values: list[int | None]) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def usage_totals(events: Sequence[Event]) -> dict[str, int | None]:
    """Sum of provider-reported counts over this run's model replies; None when never reported."""
    usages = [e.usage for e in events if isinstance(e, ModelReplied) and e.usage is not None]
    return {
        "input_tokens": _total([u.input_tokens for u in usages]),
        "output_tokens": _total([u.output_tokens for u in usages]),
        "cached_tokens": _total([u.cached_tokens for u in usages]),
        "reasoning_tokens": _total([u.reasoning_tokens for u in usages]),
    }


def result_object(
    events: Sequence[Event],
    *,
    session_id: str | None,
    log_path: str | None,
    duration_ms: int,
    failure: str | None = None,
    interrupted: bool = False,
    error_kind: str | None = None,
) -> dict[str, Any]:
    """The single result object. `failure`: error that stopped the run before any finish event;
    `interrupted`: Ctrl+C ended the run before one; `error_kind`: see `error_kind_of`."""
    finish = next((e for e in reversed(events) if isinstance(e, TaskFinished)), None)
    reason = finish.reason if finish is not None else ("cancelled" if interrupted else "error")
    answer = ""
    for event in reversed(events):
        if isinstance(event, ModelReplied) and not event.tool_calls and not event.side:
            answer = event.text
            break
    denied = [
        event.call.name
        for event in events
        if isinstance(event, ToolFinished)
        and event.result.is_error
        and (event.outcome == DENIED_OUTCOME or event.result.content.strip() == DENIED_CONTENT)
    ]
    error = failure or (finish.error if finish is not None else None)
    if finish is None and error is None and not interrupted:
        error = copy.HEADLESS_CUT
    stop_reason = STOP_REASONS[reason]
    refused = bool(denied)
    result: dict[str, Any] = {
        "type": "result",
        "subtype": SUBTYPES[reason],
        "is_error": stop_reason != "completed" or refused,
        "stop_reason": stop_reason,
        "permission_denied": refused,
        "result": answer,
        "error": error,
        "session_id": session_id,
        "num_turns": finish.steps if finish is not None else 0,
        "duration_ms": duration_ms,
        # sum of priced steps (llm/pricing.py); None when the model has no known price
        "total_cost_usd": total_cost(e.cost_usd for e in events if isinstance(e, ModelReplied)),
        "usage": usage_totals(events),
        "log_path": log_path,
        "permission_denials": denied,
    }
    if error_kind is not None and stop_reason == "error":  # only there when it says something
        result["error_kind"] = error_kind
    return result
