"""Isolated model jobs of the `design_guide` layer: a small conversation of its own.

A job gets its own short system text and prompt, read-only file tools, and a step cap; what it
reads never enters the main history. Only its final text (a package summary, a document section)
comes back. The runner is model-agnostic: it takes any `LLMClient` (the main one or a side role's)
and the agent's tool registry.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from openhood.llm.base import limit_from_error
from openhood.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolResult,
    UserMessage,
)

if TYPE_CHECKING:
    from openhood.llm.base import LLMClient
    from openhood.tools.base import ToolRegistry

READ_TOOLS = frozenset({"read_file", "list_dir", "search", "glob"})
RESULT_CHARS = 24_000  # one tool result in a job, middle cut beyond this


@dataclass(frozen=True)
class Job:
    id: str
    kind: str  # package | section | fold
    label: str
    system: str
    prompt: str
    tools: frozenset[str] = READ_TOOLS
    max_steps: int = 5
    read_cap: int = 6  # successful read_file calls
    check: Callable[[str, "JobResult"], str | None] | None = None  # a problem: asked once more
    data: dict[str, Any] = field(default_factory=lambda: {})


@dataclass
class JobResult:
    text: str = ""
    files: list[str] = field(default_factory=lambda: [])  # read_file paths that succeeded
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    seconds: float = 0.0
    error: str = ""
    quota: bool = False  # the error is a used-up plan or balance (`limit_from_error`)
    stopped: str = ""  # the budget said stop before the job could finish
    usages: list[tuple[TokenUsage | None, float]] = field(default_factory=lambda: [])  # per call

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def _add(result: JobResult, usage: TokenUsage | None) -> None:
    if usage is None:
        return
    result.input_tokens += usage.input_tokens or 0
    result.output_tokens += usage.output_tokens or 0
    result.cached_tokens += usage.cached_tokens or 0


def _path_of(call: ToolCall) -> str:
    try:
        data = json.loads(call.arguments)
    except ValueError:
        return ""
    return str(data.get("path", "")) if isinstance(data, dict) else ""


async def run_job(
    llm: "LLMClient",
    registry: "ToolRegistry",
    job: Job,
    stop: Callable[[], str] = lambda: "",
    book: Callable[[TokenUsage | None], None] = lambda usage: None,
    gate: Callable[[ToolCall], Awaitable[str | None]] | None = None,
) -> JobResult:
    """The job's own conversation until it answers without a tool call, hits its step cap, or the
    budget says stop. Never raises: a provider failure is `result.error`."""
    result = JobResult()
    started = time.perf_counter()
    specs = tuple(s for s in registry.specs() if s.name in job.tools)
    messages: list[Message] = [SystemMessage(text=job.system), UserMessage(text=job.prompt)]
    asked_again = False
    for step in range(job.max_steps + 1):
        why = stop()
        if why:
            result.stopped = why
            break
        last = step == job.max_steps
        if (
            last and job.tools and not isinstance(messages[-1], UserMessage)
        ):  # out of steps: no tools offered, an answer is required
            messages.append(UserMessage(text="Stop reading. Write the answer now, in the format."))
        asked = time.perf_counter()
        try:
            reply: AssistantMessage = await llm.complete(tuple(messages), () if last else specs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # any provider failure: the guide decides what it means
            result.error = " ".join(f"{type(exc).__name__}: {exc}".split())[:300]
            result.quota = limit_from_error(exc) is not None
            break
        result.calls += 1
        result.usages.append((reply.usage, time.perf_counter() - asked))
        _add(result, reply.usage)
        book(reply.usage)  # at once: the budget check of the next job must see it
        messages.append(reply)
        if not reply.tool_calls or last:
            problem = job.check(reply.text, result) if job.check and not asked_again else None
            if problem and not last:
                asked_again = True
                messages.append(UserMessage(text=problem))
                continue
            result.text = reply.text
            break
        messages.extend(await _run_calls(registry, job, reply.tool_calls, result, gate))
    result.seconds = time.perf_counter() - started
    return result


async def _run_calls(
    registry: "ToolRegistry",
    job: Job,
    calls: tuple[ToolCall, ...],
    result: JobResult,
    gate: Callable[[ToolCall], Awaitable[str | None]] | None = None,
) -> list[Message]:
    allowed: list[ToolCall] = []
    answers: dict[str, ToolResult] = {}
    reads = len(result.files)
    for call in calls:
        if call.name not in job.tools:
            note = f"{call.name} is not available here; read tools only."
        elif (
            call.name == "read_file"
            and reads + sum(c.name == "read_file" for c in allowed) >= job.read_cap
        ):
            note = f"Read budget ({job.read_cap} files) is used: write the answer now."
        elif gate is not None and (blocked := await gate(call)) is not None:
            note = blocked  # a PreToolUse hook said no
        else:
            allowed.append(call)
            continue
        answers[call.id] = ToolResult(tool_call_id=call.id, content=note, is_error=True)
    outcomes = await asyncio.gather(*(registry.execute(c) for c in allowed))
    for call, outcome in zip(allowed, outcomes, strict=True):
        content = outcome.result.content
        from openhood.core.context import limit_output  # not at import: copy.py loads this module

        cut = limit_output(content, RESULT_CHARS)
        answers[call.id] = ToolResult(
            tool_call_id=call.id,
            content=cut if cut is not None else content,
            is_error=outcome.result.is_error,
        )
        if call.name == "read_file" and not outcome.result.is_error:
            path = _path_of(call)
            if path and path not in result.files:
                result.files.append(path)
    return [answers[c.id] for c in calls]
