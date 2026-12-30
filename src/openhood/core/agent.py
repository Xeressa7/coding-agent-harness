"""Döngü yöneticisi: Agent sınıfı (rapor Bölüm 7 ve 11).

Görevi alır ve modeli çağırır. Yanıtta araç çağrısı varsa çağrıyı izin
katmanından geçirip çalıştırır, sonucu mesaj geçmişine ekler ve modeli yeniden
çağırır. Model araç çağırmayı bıraktığında ya da adım/token limiti dolduğunda
durur.

Ekrana yazmaz: her adımda events.py'deki bir olayı üretir, onu çizmek ön
yüzün (cli/) işidir. İzin katmanı "sor" dediğinde PermissionRequested üretir
ve cevabı kendisi sormadan, `asend` ile geri gelecek şekilde bekler; cevapsız
(örn. sade `async for` ile) geçilirse güvenli taraf seçilir: araç reddedilir.
"""

import asyncio
import hashlib
import json
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from functools import partial
from inspect import isawaitable
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import ValidationError

from openhood.core.anatomy import Anatomy
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable
from openhood.core.code_blocks import extract_code_blocks, save_code_blocks
from openhood.core.compaction import (
    MIN_WINDOW_TOKENS,
    REGROW_SHARE,
    CompactionFailed,
    ContextBudget,
    Trigger,
    compact,
    context_tokens,
    estimate_context,
    trigger_tokens,
)
from openhood.core.context import grouped, limit_output, spill_output
from openhood.core.design_checks import should_start
from openhood.core.design_guide import (
    DEFAULT_TEXTS,
    DOC_EXISTS_NOTICE,
    GUIDE_MIN_STEPS,
    MAX_GUIDE_QUESTIONS,
    MAX_GUIDE_ROUNDS,
    Ask,
    DesignGuide,
    GuideTexts,
    Move,
    Note,
    builtin_skill,
    doc_state,
)
from openhood.core.design_guide import LAYER as DESIGN_LAYER
from openhood.core.design_jobs import Job, JobResult, run_job
from openhood.core.environment import environment_text, git_snapshot, with_model
from openhood.core.events import (
    CodeBlocksSaved,
    ContextAssembled,
    ContextCompacted,
    Event,
    HarnessIntervened,
    ModelReasoningDelta,
    ModelReplied,
    ModelStarted,
    ModelTextDelta,
    PermissionRequested,
    PromptRefined,
    QuestionAsked,
    Steered,
    SubagentPart,
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.finish_check import FinishCheck
from openhood.core.finish_check import note as finish_note
from openhood.core.guards import GuardVerdict, RepeatGuard, TestGuard
from openhood.core.history import (
    EMPTY_REPLY_NOTE,
    STEP_LIMIT_NOTE,
    cancelled_result,
    close_open_calls,
    open_calls,
)
from openhood.core.hooks import HookRunner, Hooks, load_hooks
from openhood.core.instructions import Instructions, Section, project_section
from openhood.core.permissions import Decision, PermissionManager
from openhood.core.project_context import CtxMemory, MemoryUnavailable, load_instructions
from openhood.core.prompt_refine import (
    RefineFailed,
    Refinement,
    refine,
    should_refine,
    unchanged,
)
from openhood.core.pruning import ContextPruner
from openhood.core.roles import Acquired, RoleRouter, Target, portable
from openhood.core.tool_call_fallback import recover_tool_calls
from openhood.llm import pricing
from openhood.llm.base import (
    NO_TOOL_CALLS,
    ContextOverflowError,
    LLMClient,
    LLMError,
    ReplyCutOff,
    StreamingLLMClient,
    UsageLimitError,
    is_context_overflow,
)
from openhood.llm.retry import RetryingLLM, Waited
from openhood.messages import (
    AssistantMessage,
    ImageAttachment,
    Message,
    ReasoningDelta,
    SystemMessage,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from openhood.tools.ask_user import AskUserParams, answered, question_of
from openhood.tools.base import (
    OUTSIDE_ROOT_ALLOWED,
    ToolCategory,
    ToolOutcome,
    ToolOutput,
    ToolRegistry,
    short,
)
from openhood.tools.skill import SkillSet, SkillTool, skill_index
from openhood.tools.subagent import AgentParams, AgentTool, WorkerWrites
from openhood.tools.subagent_progress import PartUpdate

# Hafızanın "dosyaya dokununca hatırlat" kancası hangi araçlarda çalışır (ctx'in araç adlarıyla).
_RECALL_TOOLS = {"read_file": "Read", "edit_file": "Edit", "write_file": "Write"}
CHECKPOINT_CANCEL_WAIT_SECONDS = 2.0  # bounded wait for an in-flight snapshot on turn cancel
PART_POLL_SECONDS = 0.25  # how often sub-agent progress is read while the agent waits

# What a model-side call hands to `Agent._pump` for each event it wants the consumer to see.
Emit = Callable[[Event], Awaitable[None]]
BatchKind = Literal["read", "agent", "none"]


@dataclass(frozen=True)
class HandoverOffer:
    """A prepared main-model spare: a built client, or why the handover is skipped."""

    target: Target | None
    llm: LLMClient | None = None
    reason: str = ""
    summary: str = ""
    skip_summary: str = ""
    price_known: bool = True
    context_tokens: int | None = None
    code: str = ""
    crew_integrity: str = ""
    max_cost_usd: float | None = None


class HandoverBudgetExceeded(RuntimeError):
    """Fallback spend reached the policy's per-task ceiling."""


class MainHandover(Protocol):
    """The session's side of a running-leader handover; core stays independent of cli."""

    def prepare(
        self, current: Target, *, context_tokens: int | None, needs: Sequence[str]
    ) -> HandoverOffer | Awaitable[HandoverOffer]: ...

    def swapped(self, old_llm: LLMClient, old: Target, new_llm: LLMClient, new: Target) -> None: ...

    def failed(self, target: Target, error: BaseException) -> None: ...


@dataclass
class _HandoverOutcome:
    event: HarnessIntervened | None = None
    error: BaseException | None = None
    retry: bool = False


class Agent:
    """Modele sorar, istediği araçları çalıştırır, model "bitti" diyene kadar tekrarlar.

    Mesaj geçmişi `history`'de tutulur ve yalnız sona eklenerek büyür.
    `permissions` da açıktır: ön yüz, "bu oturum için her zaman izin ver"
    seçildiğinde doğrudan `agent.permissions.grant(ad)` çağırır.
    """

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry,
        system_prompt: str | Instructions,
        *,
        permissions: PermissionManager,
        max_steps: int = 20,
        model_label: str | None = None,
        provider: str | None = None,
        effort: str | None = None,
        anatomy: Anatomy | None = None,
        root: Path | None = None,
        history: Sequence[Message] = (),
        memory_session_id: str | None = None,
        checkpoints: Checkpoints | None = None,
        hooks: Hooks | None = None,
        context_window: int | None = None,
        max_output: int | None = None,
        window_loader: Callable[[], Awaitable[ContextBudget | int | None]] | None = None,
        environment: str | None = None,
        roles: RoleRouter | None = None,
        handover: MainHandover | None = None,
        design_texts: GuideTexts | None = None,
        agent_role: str | None = None,
    ) -> None:
        """root: harness'ın kendisinin dosya yazdığı çalışma dizini (seviye 0 kod blokları).

        history: talimattan sonra gelen önceki konuşma; devam edilen oturum ya da
        sohbet ortasında model değişimi için.

        memory_session_id: hafıza katmanının ctx'e verdiği oturum kimliği. ctx aynı notu
        aynı kimlikte bir kez verir; sohbet ajanı yeniden kurarken (model/katman değişimi)
        aynı kimliği geçirir ki geçmişte zaten olan notlar tekrar eklenmesin.

        checkpoints: her görevden önce çalışma dizininin görüntüsünü alır (sohbetin `/undo`'su).
        Model bunu görmez; katman değil, kullanıcının güvenlik ağıdır.

        hooks: `hooks` katmanının kancaları; verilmezse ayar dosyalarından okunur.

        context_window / max_output / window_loader: modelin bağlam penceresi (token) ve bir
        cevabın en çok çıktısı, ya da onları ilk ihtiyaçta bulan kanca (`ContextBudget` ya da
        yalnız pencere döner). Pencere bilinmiyorsa `compaction` katmanı kendiliğinden
        tetiklenmez; taşma hatasında ve elle `compact()` ile yine çalışır.

        environment: önceki ajanın ortam bölümü (`Agent.environment`). Model/effort/katman
        değişiminde ajan yeniden kurulur; ortam bölümü oturum başındaki hâliyle taşınır (yalnız
        model satırı güncellenir), böylece sistem talimatı ve önbellek değişmez.

        agent_role: the crew role this process works as; recorded with every task.
        """
        self._agent_role = agent_role
        if anatomy is not None and anatomy.save_code_blocks and root is None:
            raise ValueError("Kod bloklarını kaydeden anatomi bir çalışma dizini (root) ister.")
        self._model_label = model_label
        self.side_costs: list[tuple[str, float]] = []  # (provider/model, USD) of refine calls
        # Roles apply only with the layer on; the limit handover does not depend on the layer.
        self._roles = roles if anatomy is not None and anatomy.model_roles else None
        self._router = roles  # the session router: also books fallback spend when the layer is off
        self._handover = handover
        self._visible_text = False  # a text delta for the call being made now was shown
        self._handover_used = False  # this task already switched leaders
        self._handed_over = False  # a leader swap happened in this agent's lifetime
        self._handover_origin: Target | None = None
        self._handover_target: Target | None = None
        self._handover_cost_limit: float | None = None  # per-task ceiling of the active handover
        # The active automatic fallback outlives a single task (the session keeps running on it
        # until the user picks another model); its budget must be enforced across tasks too.
        self._active_fallback: Target | None = None
        self._active_fallback_limit: float | None = None
        self._active_fallback_spent: float = 0.0
        self._active_fallback_unpriced: bool = False
        self._provider = provider
        self._anatomy = anatomy
        self._root = root
        self._effort = effort
        self._llm: LLMClient = llm
        self._last_context_tokens = 0
        self._tools = tools
        self._parts = tools.parts  # sub-agent progress to publish, when delegating
        self.permissions = permissions
        self._crew_events: list[HarnessIntervened] = []  # to publish at the next safe moment
        delegate = tools.get(AgentTool.name)
        self._delegate = delegate if isinstance(delegate, AgentTool) else None
        if self._delegate is not None:
            self._delegate.leader_writes = self._worker_writes
            self._delegate.notice = self._crew_event
        self._write_refused = False  # in this task: a worker must not do it instead
        self._max_steps = max_steps
        # Anatomisiz kurulan ajan (testler, eski çağıranlar) katmanlarda varsayılanları kullanır.
        self._layers = anatomy if anatomy is not None else Anatomy(name="varsayılan")
        self._prepared = False
        self._session_id = memory_session_id or uuid4().hex
        self._memory = (
            CtxMemory(root, session_id=self._session_id)
            if self._layers.memory and root is not None
            else None
        )
        self._hooks = (
            HookRunner(hooks if hooks is not None else load_hooks(root), root, self._session_id)
            if self._layers.hooks and root is not None
            else None
        )
        self.instructions = (
            system_prompt
            if isinstance(system_prompt, Instructions)
            else Instructions.plain(system_prompt)
        )
        self.history: list[Message] = [SystemMessage(text=self.instructions.text()), *history]
        # Proje bölümleri eklenmeden önceki metin: parmak izi depodan bağımsız kalır.
        self.fingerprint = harness_fingerprint(self.instructions.text(), tools)
        self._checkpoints = checkpoints
        self._context_window = context_window
        self._max_output = max_output
        self._window_loader = window_loader
        # Ortam bölümü metni; ilk görevde kurulur (ya da taşınır), sonra oturum boyu aynı kalır.
        self.environment: str | None = environment
        self._waits: _WaitLog | None = None
        if isinstance(llm, RetryingLLM):
            if not isinstance(llm.waits, _WaitLog):
                llm.waits = _WaitLog(llm.waits)
            self._waits = llm.waits
        self._window_asked = context_window is not None
        self._running = False
        self._task_ok = True
        self._started_calls: set[str] = set()  # tool calls that reached ToolStarted
        # Bir sonraki adımın başına eklenecek araya girişler (metin, görseller). Ön yüz
        # `steer()` ile doldurur; tur biterse ön yüzün sırasına kalır (burada tutulmaz).
        self._steering: list[tuple[str, tuple[ImageAttachment, ...]]] = []
        # Bir sonraki görevin başına eklenecek harness notları (ör. "kullanıcı geri aldı").
        # Görev metnine girer: kayıtta görünür, oturuma devam edilince de geçmişte kalır.
        self.notes: list[str] = []
        # `/design`: the next task starts the guided document process without the trigger match.
        self.design_next = False
        self.design_parallel = 3  # reading and section jobs of the guide that run at once
        self.design_ask_next = False  # `/design --ask`: the guide interviews before the document
        # Nobody can answer (-p, eval): the guide starts without the offer, questions go unanswered.
        self.unattended = False
        self._design_texts = design_texts or DEFAULT_TEXTS
        self._design_forced_now = False
        self._design_ask_now = False
        self._design_notice: str | None = None  # told once: a document exists, no guided update
        self._design_notice_given = False
        self._design_declined = False  # the user said no to the offer: not asked again
        self._guide: DesignGuide | None = None
        self._step = 0  # of the running turn

    @property
    def prepared(self) -> bool:
        """Proje bölümleri (AGENTS.md, hafıza, skill'ler) talimata eklendi mi (ilk görevde)."""
        return self._prepared

    @property
    def _routed(self) -> bool:
        """Events name the answering model when more than one model can answer, or after a
        limit handover (even with the model_roles layer off)."""
        return self._roles is not None or self._handed_over

    @property
    def running(self) -> bool:
        """A turn is in progress: the history must not be replaced now (`compact`)."""
        return self._running

    @property
    def llm(self) -> LLMClient:
        """Modelle konuşan adaptör (ör. ChatGPT planı son yanıtın limit başlıklarını tutar)."""
        return self._llm

    async def _add_project_context(self) -> AsyncGenerator[HarnessIntervened]:
        """AGENTS.md ve hafıza haritasını sistem talimatının sonuna ekler (adım 0).

        Eklenen metnin kendisi ilk `ContextAssembled`'da görünür; burada her ekleme
        (ya da çalışmayan katman) ayrı bir müdahale olarak kaydedilir.
        """
        blocks: list[Section] = []
        now = datetime.now
        if self._layers.agents_md and self._root is not None:
            found = load_instructions(self._root)
            # ctx'in hafıza bölümü memory katmanına ait; bu katman onu hiç taşımaz.
            split = f"hafıza bölümü ({grouped(found.memory_chars)}) ayrıldı" if found else ""
            if found is not None and found.text:
                blocks.append(project_section(found.source, found.text))
                summary = f"{found.source} · {grouped(len(found.text))} karakter"
                yield HarnessIntervened(
                    step=0,
                    layer="agents_md",
                    action="inject",
                    summary=f"{summary} · {split}" if found.memory_chars else summary,
                    timestamp=now(UTC),
                )
            elif found is not None:
                yield HarnessIntervened(
                    step=0,
                    layer="agents_md",
                    action="skip",
                    summary=f"{found.source} yalnız ctx hafıza bölümünden oluşuyor · {split}",
                    timestamp=now(UTC),
                )
        if self._memory is not None:
            try:
                index = await self._memory.index()
            except MemoryUnavailable as exc:
                self._memory = None  # dosya başına tekrar denenip yavaşlatmasın
                yield HarnessIntervened(
                    step=0, layer="memory", action="skip", summary=str(exc), timestamp=now(UTC)
                )
            else:
                if index:
                    blocks.append(Section(kind="memory", name="ctx", source="ctx", text=index))
                    yield HarnessIntervened(
                        step=0,
                        layer="memory",
                        action="inject",
                        summary=f"not haritası · {grouped(len(index))} karakter",
                        timestamp=now(UTC),
                    )
        if self._hooks is not None:
            for problem in self._hooks.hooks.problems:
                yield HarnessIntervened(
                    step=0, layer="hooks", action="skip", summary=problem, timestamp=now(UTC)
                )
            if self._hooks.hooks:
                yield HarnessIntervened(
                    step=0,
                    layer="hooks",
                    action="inject",
                    summary=f"{self._hooks.hooks.count()} kanca yüklendi",
                    timestamp=now(UTC),
                )
        tool = self._tools.get(SkillTool.name)
        if isinstance(tool, SkillTool):
            for problem in tool.skills.problems:
                yield HarnessIntervened(
                    step=0,
                    layer="skills",
                    action="skip",
                    summary=f"{problem.path}: {problem.reason}",
                    timestamp=now(UTC),
                )
            # Built-in skills stay out of the list (it is paid on every request): the user runs
            # one with `/<name>`; project and user skills are listed.
            own = SkillSet(
                tuple(s for s in tool.skills.skills if s.source != "builtin"), tool.skills.problems
            )
            index = skill_index(own)
            if index:
                blocks.append(Section(kind="skills", name="skills", source="skills", text=index))
                names = ", ".join(s.name for s in own.skills)
                yield HarnessIntervened(
                    step=0,
                    layer="skills",
                    action="inject",
                    summary=f"{len(own.skills)} skill listelendi: {short(names, 120)}",
                    timestamp=now(UTC),
                )
        if self._layers.environment and self._root is not None:
            if self.environment is not None:  # carried from the session's first agent
                text = with_model(self.environment, self._model_label)
            else:
                git = await git_snapshot(self._root)
                text = environment_text(
                    self._root,
                    model=self._model_label,
                    today=datetime.now().date(),
                    git=git,
                    has_shell=self._tools.get("bash") is not None,
                )
            self.environment = text
            # Not an intervention: the section shows in `TaskStarted.instructions`.
            blocks.append(Section(kind="env", name="environment", source="runtime", text=text))
        if blocks and isinstance(self.history[0], SystemMessage):
            self.instructions = self.instructions.add(*blocks)
            self.history[0] = SystemMessage(text=self.instructions.text())

    def _new_guide(self, request: str) -> DesignGuide | None:
        """The guided document process for this task, or None (layer off, no match, no skill)."""
        self._design_forced_now = self.design_next
        self._design_ask_now = self.design_ask_next
        self.design_next = self.design_ask_next = False
        if not self._layers.design_guide or self._root is None:
            return None
        if not self._design_forced_now and (self._design_declined or not should_start(request)):
            return None
        if not self._design_forced_now and doc_state(self._root) == "filled":
            # No offer for a document that exists: the update path is not implemented. Say so once.
            if not self._design_notice_given:
                self._design_notice = DOC_EXISTS_NOTICE
                self._design_notice_given = True
            return None
        skill = builtin_skill()  # never a project skill of the same name: its script would run
        if skill is None:
            return None
        return DesignGuide(
            self._root,
            request=request,
            skill=skill,
            ask_tool=self._tools.get("ask_user") is not None,
            agents_md_loaded=self._layers.agents_md,
            texts=self._design_texts,
            ask=self._design_ask_now,
            attended=not self.unattended,
        )

    def _apply_guide_move(self, move: Move, *, add_prompt: bool = True) -> DesignGuide | None:
        """Prompt into the history; the guide steps aside when the move says so."""
        if move.prompt and add_prompt:
            self.history.append(UserMessage(text=move.prompt))
        if move.declined:
            self._design_declined = True
        if move.abort:
            self._guide = None
        return self._guide

    async def _run_guide_jobs(
        self, guide: DesignGuide, jobs: list[Job], step: int
    ) -> AsyncGenerator[Event]:
        """The guide's jobs, a few at a time, each in a conversation of its own (nothing of it
        enters the main history). The role `worker` answers when the model-roles layer is
        on, else the main model; when the side model fails (a used-up plan too) this and every
        later job goes to the main model. Each call is booked and reported as a side
        `ModelReplied`, so /usage, the panels and the session record see the whole spend."""
        roles = self._roles
        acquired = roles.acquire("worker") if roles is not None else None
        state: dict[str, Any] = {
            "side": acquired.llm if acquired is not None else None,
            "main": acquired,  # what main-model calls are booked as (`failed` replaces it)
        }
        gate = asyncio.Semaphore(max(1, self.design_parallel))

        async def hooks(call: ToolCall) -> str | None:
            if self._hooks is None:
                return None
            verdict = await self._hooks.pre(call)
            return f"A hook blocked the call: {verdict.message}" if verdict.blocked else None

        async def attempt(llm: LLMClient, job: Job) -> JobResult:
            return await run_job(
                llm, self._tools, job, guide.stop_check, guide.book_job_usage, hooks
            )

        async def one(job: Job) -> tuple[Job, JobResult, list[tuple[bool, JobResult]]]:
            async with gate:
                self._check_handover_budget()
                OUTSIDE_ROOT_ALLOWED.set(self.permissions.bypass)  # this task's own context
                runs: list[tuple[bool, JobResult]] = []
                side = state["side"]
                if side is not None:
                    result = await attempt(side, job)
                    runs.append((True, result))
                    if not result.error:
                        return job, result, runs
                    if state["side"] is not None and acquired is not None and roles is not None:
                        state["side"] = None  # once: the role is off, later jobs go to main
                        state["main"] = roles.failed(acquired, RuntimeError(result.error))
                result = await attempt(self._llm, job)
                runs.append((False, result))
                return job, result, runs

        tasks = [asyncio.ensure_future(one(job)) for job in jobs]
        try:
            for finished in asyncio.as_completed(tasks):
                job, result, runs = await finished
                for from_side, run in runs:
                    for event in self._job_replies(step, run, acquired if from_side else None):
                        yield event
                    spent = TokenUsage(
                        input_tokens=run.input_tokens,
                        output_tokens=run.output_tokens,
                        cached_tokens=run.cached_tokens,
                    )
                    if from_side and acquired is not None and roles is not None:
                        roles.record(acquired, spent)
                    elif state["main"] is not None and roles is not None:
                        roles.record(state["main"], spent)  # main again, as `failed` said
                    else:
                        self._book_main(spent)
                # Book every run of this job before checking, so no incurred run cost is lost
                # when an earlier run already crossed the cap.
                self._check_handover_budget()
                for item in await guide.job_finished(job, result):
                    yield self._guide_event(step, item)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _job_replies(
        self, step: int, run: JobResult, acquired: "Acquired | None"
    ) -> list[ModelReplied]:
        """One side `ModelReplied` per model call of a job run, with its cost."""
        if acquired is not None:
            target = acquired.route.model
            provider, model = target.provider, target.model
        else:
            provider, model = self._provider, self._model_label
        return [
            ModelReplied(
                step=step,
                text="",
                usage=usage,
                duration_seconds=seconds,
                cost_usd=pricing.cost_usd(provider, model, usage, datetime.now(UTC)),
                provider=provider,
                model=model,
                side=True,
                timestamp=datetime.now(UTC),
            )
            for usage, seconds in run.usages
        ]

    def _guide_question(self, step: int, ask: Ask) -> QuestionAsked:
        return QuestionAsked(
            step=step,
            call_id=f"{DESIGN_LAYER}:{ask.kind}",
            question=ask.question,
            options=ask.options,
            why=ask.why or None,
            guided=True,
            timestamp=datetime.now(UTC),
        )

    async def _guide_gate(
        self, ticket: "_Ticket", guide: DesignGuide, step: int
    ) -> AsyncGenerator[HarnessIntervened]:
        """The guide's tool table runs before hooks and permissions (`--allow all` cannot pass)."""
        refusal = guide.allows(ticket.call)
        if refusal is not None and ticket.result is None:
            ticket.result = ToolResult(tool_call_id=ticket.call.id, content=refusal, is_error=True)
            ticket.label = self._design_texts.blocked_label
            yield HarnessIntervened(
                step=step,
                layer=DESIGN_LAYER,
                action="block",
                summary=f"{ticket.call.name}: {short(refusal, 160)}",
                call_id=ticket.call.id,
                timestamp=datetime.now(UTC),
            )
        for item in guide.drain():
            yield self._guide_event(step, item)

    def _code_blocks_event(self, step: int, text: str) -> CodeBlocksSaved | None:
        """Level 0: the named code blocks of the answer are written to files."""
        if not (self._anatomy and self._anatomy.save_code_blocks and self._root):
            return None
        blocks, unnamed = extract_code_blocks(text)
        saved, rejected = save_code_blocks(blocks, self._root)
        return CodeBlocksSaved(
            step=step,
            saved=tuple(saved),
            rejected=tuple(rejected),
            unnamed=unnamed,
            timestamp=datetime.now(UTC),
        )

    def _take_steering(self, step: int) -> list[Steered]:
        """Messages the user sent mid-turn enter the history now (the one consistent moment)."""
        taken: list[Steered] = []
        while self._steering:
            text, images = self._steering.pop(0)
            self.history.append(UserMessage(text=text, images=images))
            taken.append(Steered(step=step, text=text, images=images, timestamp=datetime.now(UTC)))
        return taken

    async def _guide_tick(self, guide: DesignGuide | None, step: int) -> Move | None:
        return await guide.tick(step, self._step_cap()) if guide is not None else None

    def _step_cap(self) -> int:
        """The guided process needs many steps; once it is gone the usual cap applies again."""
        guided = self._guide is not None
        return max(self._max_steps, GUIDE_MIN_STEPS) if guided else self._max_steps

    def _steps(self) -> Iterator[int]:
        step = 0
        while step < self._step_cap():
            step += 1
            yield step

    async def _guide_wrap_up(
        self, step: int, pending: Move | None
    ) -> AsyncGenerator[HarnessIntervened]:
        """Step limit during a guided run: first the move that was waiting is delivered (its notes
        are recorded, a question nobody can answer now gets no answer), then the harness finishes
        the stages it can without the model and the closing call reports the result."""
        guide = self._guide
        for _ in range(3):
            if guide is None or pending is None:
                break
            for item in pending.notes:
                yield self._guide_event(step, item)
            if pending.question is None:
                guide = self._apply_guide_move(pending, add_prompt=False)
                break
            pending = await guide.receive(None)
        if guide is None:
            return
        move = await guide.wrap_up()
        for item in move.notes:
            yield self._guide_event(step, item)
        if move.prompt:
            self.history.append(UserMessage(text=move.prompt))

    def _question_why(self, question: str) -> str | None:
        return (self._guide.question_why(question) if self._guide is not None else "") or None

    def _question_options(self, asked: AskUserParams) -> tuple[str, ...]:
        options = tuple(asked.options)
        return self._guide.question_options(options) if self._guide is not None else options

    def _question_answer(self, asked: AskUserParams, reply: str | None) -> ToolOutput:
        if self._guide is not None:
            return self._guide.answer(asked.question, reply)
        return answered(asked, reply)

    def _guide_event(self, step: int, item: Note) -> HarnessIntervened:
        return HarnessIntervened(
            step=step,
            layer=DESIGN_LAYER,
            action=item.action,
            summary=item.summary,
            data=item.data,
            timestamp=datetime.now(UTC),
        )

    def _retry_note(self, step: int, wait: Waited) -> HarnessIntervened:
        return HarnessIntervened(
            step=step,
            layer="retry",
            action="wait",
            summary=(
                f"{'HTTP ' + str(wait.status) if wait.status else 'bağlantı hatası'} · "
                f"{wait.seconds:g} sn bekleme (deneme {wait.attempt}) · {short(wait.reason, 120)}"
            ),
            timestamp=datetime.now(UTC),
        )

    async def _pump[T](
        self,
        step: int,
        work: Callable[[Emit], Awaitable[T]],
        out: "_Pumped[T]",
    ) -> AsyncGenerator[Event]:
        """Runs `work` in a task and yields what it emits, plus a `retry` event at the moment
        the LLM wrapper starts a backoff wait (not after it ends). That holds on cancellation
        and for a call that finally fails: the events were yielded when the waits began. The
        result and timings land in `out`; the work's own exception is raised after the last
        event. Callers close the generator (`aclosing`): the call is cancelled with it.

        `emit` is lock-step: the work waits until the consumer asked for the next event, so a
        slow consumer slows the stream down (as with a plain loop) and its time is kept in
        `out.blocked`, outside the call's own time."""
        queue: asyncio.Queue[tuple[Event, asyncio.Future[None] | None] | tuple[()] | None] = (
            asyncio.Queue()
        )
        waits = self._waits

        def on_wait(wait: Waited) -> None:
            out.waited += wait.seconds
            queue.put_nowait((self._retry_note(step, wait), None))

        async def emit(event: Event) -> None:
            ack: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            queue.put_nowait((event, ack))
            paused = perf_counter()
            await ack
            out.blocked += perf_counter() - paused

        async def timed() -> T:
            started = perf_counter()
            try:
                return await work(emit)
            finally:
                out.seconds = perf_counter() - started

        if waits is not None:
            waits.listener = on_wait
        task = asyncio.ensure_future(timed())
        task.add_done_callback(lambda _: queue.put_nowait(None))
        try:
            while True:
                if self._parts is None and self._roles is None:
                    item = await queue.get()
                else:  # child progress or role decisions go out while this waits
                    try:
                        item = await asyncio.wait_for(queue.get(), PART_POLL_SECONDS)
                    except TimeoutError:
                        item = ()
                for decision in self._drain_roles():
                    yield decision
                for part in self._drain_parts(step):
                    yield part
                if item is None:
                    break
                if not item:
                    continue
                event, ack = item
                try:
                    yield event
                finally:
                    if ack is not None and not ack.done():
                        ack.set_result(None)
            for decision in self._drain_roles():  # before what follows the work
                yield decision
            for part in self._drain_parts(step):  # before what follows the work
                yield part
            out.value = task.result()
        finally:
            if waits is not None:
                waits.listener = None
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _call_model(
        self,
        step: int,
        messages: tuple[Message, ...],
        specs: tuple[ToolSpec, ...],
        emit: Emit,
    ) -> AssistantMessage:
        self._visible_text = False
        if not isinstance(self._llm, StreamingLLMClient):
            return await self._llm.complete(messages, specs)
        reply: AssistantMessage | None = None
        async with aclosing(self._llm.stream(messages, specs)) as parts:
            async for part in parts:
                if isinstance(part, AssistantMessage):
                    reply = part
                    break
                if part.text:
                    now = datetime.now(UTC)
                    if isinstance(part, ReasoningDelta):
                        await emit(ModelReasoningDelta(step=step, text=part.text, timestamp=now))
                    else:
                        self._visible_text = True
                        await emit(ModelTextDelta(step=step, text=part.text, timestamp=now))
        if reply is None:
            raise RuntimeError("Model akışı tamamlanmış yanıt vermeden bitti.")
        return reply

    async def _call_closing(
        self,
        messages: tuple[Message, ...],
        specs: tuple[ToolSpec, ...],
        emit: Emit,
    ) -> AssistantMessage:
        """The closing call at the step limit: no streaming, tools offered but not allowed."""
        self._visible_text = False
        no_tools = NO_TOOL_CALLS.set(True)
        try:
            return await self._llm.complete(messages, specs)
        finally:
            NO_TOOL_CALLS.reset(no_tools)

    def _current_target(self) -> Target:
        return Target(self._provider or "", self._model_label or "", self._effort)

    def _on_handover_target(self) -> bool:
        if self._handover_target is None:
            return False
        return self._current_target()[:2] == self._handover_target[:2]

    def _history_needs(self) -> tuple[str, ...]:
        """Input kinds the history requires: user images must be accepted by the spare."""
        has_images = any(isinstance(m, UserMessage) and bool(m.images) for m in self.history)
        return ("image",) if has_images else ()

    def _handover_failure(self, exc: BaseException) -> BaseException:
        """A call on the fallback failed: name both leaders, keep the original class if any."""
        origin, target = self._handover_origin, self._handover_target
        if origin is None or target is None:
            return exc
        if isinstance(exc, UsageLimitError):
            return _combined_limit(exc, origin, target)
        detail = str(exc)
        message = f"asıl lider {origin.label} yerine geçen yedek {target.label} başarısız: {detail}"
        wrapped: BaseException
        if isinstance(exc, ReplyCutOff):
            wrapped = ReplyCutOff(exc.reason, message)  # keep the cut-off classification
        elif isinstance(exc, LLMError):
            wrapped = LLMError(
                message, status=exc.status, transient=exc.transient, retry_after=exc.retry_after
            )
        else:
            wrapped = RuntimeError(message)
        wrapped.__cause__ = exc
        return wrapped

    async def _handover_boundary(
        self, step: int, exc: UsageLimitError, specs: tuple[ToolSpec, ...]
    ) -> "_HandoverOutcome":
        """One main-model handover after a quota refusal at a clean call boundary.

        The callback validates and builds the spare before any state changes. On success the
        swap is in memory only: history, tools, permissions, guards and step stay untouched and
        the same call is retried once. On refusal the original error is kept.
        """
        current = self._current_target()
        callback = self._handover
        on_fallback = self._handover_used or self._on_handover_target()
        if on_fallback and callback is not None:
            callback.failed(current, exc)
            origin = self._handover_origin or current
            return _HandoverOutcome(error=_combined_limit(exc, origin, current))
        if callback is None or self._visible_text or self._handover_used:
            return _HandoverOutcome(error=exc)
        tokens = context_tokens(self.history, specs)
        try:
            prepared = callback.prepare(current, context_tokens=tokens, needs=self._history_needs())
            offer = await prepared if isawaitable(prepared) else prepared
        except asyncio.CancelledError:
            discard = getattr(callback, "discard", None)
            if discard is not None:
                discard()
            raise
        except Exception as build_error:  # building the spare must never hide the refusal
            discard = getattr(callback, "discard", None)
            if discard is not None:
                discard()
            offer = HandoverOffer(
                None, reason=f"yedek istemci kurulamadı: {build_error}", context_tokens=tokens
            )
        if offer.target is None or offer.llm is None:
            reason = offer.reason or "uygun yedek yok"
            event = HarnessIntervened(
                step=step,
                layer="model_roles",
                action="handover_skip",
                summary=offer.skip_summary or f"lider devri atlandı: {reason}",
                data={
                    "role": "main",
                    "from_provider": current.provider,
                    "from_model": current.model,
                    "from_effort": current.effort,
                    "reason": reason,
                    "skipped_reason": reason,
                    "code": offer.code or "handover_skip",
                    "crew_integrity": offer.crew_integrity,
                    "unverified": offer.crew_integrity == "unverified",
                    "context_tokens": offer.context_tokens
                    if offer.context_tokens is not None
                    else tokens,
                    "price_known": offer.price_known,
                    "max_cost_usd": offer.max_cost_usd,
                },
                timestamp=datetime.now(UTC),
            )
            return _HandoverOutcome(event=event, error=exc)
        old_llm = self._llm
        new_llm, new_target = offer.llm, offer.target
        self._llm = new_llm
        self._provider = new_target.provider
        self._model_label = new_target.model
        self._effort = new_target.effort
        self._context_window = None
        self._max_output = None
        self._window_asked = False
        self._last_context_tokens = 0
        self._handed_over = True
        self._handover_used = True
        self._handover_origin = current
        self._handover_target = new_target
        self._handover_cost_limit = offer.max_cost_usd
        if self._router is not None:
            self._router.begin_fallback(new_target, offer.max_cost_usd)
        else:
            self._active_fallback = new_target
            self._active_fallback_limit = offer.max_cost_usd
            self._active_fallback_spent = 0.0
            self._active_fallback_unpriced = False
        callback.swapped(old_llm, current, new_llm, new_target)
        reason = _limit_reason(exc)
        event = HarnessIntervened(
            step=step,
            layer="model_roles",
            action="handover",
            summary=offer.summary
            or f"{current.label} kotası doldu · lider {new_target.label} ile devam ediliyor",
            data={
                "role": "main",
                "from_provider": current.provider,
                "from_model": current.model,
                "from_effort": current.effort,
                "provider": new_target.provider,
                "model": new_target.model,
                "effort": new_target.effort,
                "reason": reason,
                "code": offer.code or "handover",
                "limit_kind": exc.kind,
                "limit_code": exc.code,
                "resets_at": exc.resets_at.isoformat(timespec="seconds") if exc.resets_at else None,
                "quota_source": "provider",
                "crew_integrity": offer.crew_integrity,
                "unverified": offer.crew_integrity == "unverified",
                "context_tokens": offer.context_tokens
                if offer.context_tokens is not None
                else tokens,
                "price_known": offer.price_known,
                "max_cost_usd": offer.max_cost_usd,
                "handover_count": 1,
            },
            timestamp=datetime.now(UTC),
        )
        return _HandoverOutcome(event=event, retry=True)

    async def _call_compact(
        self,
        trigger: Trigger,
        step: int,
        tokens_before: int | None,
        specs: tuple[ToolSpec, ...],
        emit: Emit,
    ) -> ContextCompacted | HarnessIntervened:
        return await self._compact(trigger, "", step=step, tokens_before=tokens_before, specs=specs)

    async def _call_refine(self, task: str, emit: Emit) -> Refinement:
        self._check_handover_budget()
        roles = self._roles
        if roles is None:
            done = await refine(self._llm, task, self.history[1:])
            self._book_main(done.usage)
            self._check_handover_budget()
            self._note_side_cost(done.usage, self._provider, self._model_label)
            return done
        acquired = roles.acquire("refine")
        if acquired.llm is not None:
            try:
                done = await refine(acquired.llm, task, self.history[1:])
            except RefineFailed as exc:
                # The message is still refined, on the main model; its call is booked there.
                acquired = roles.failed(acquired, exc)
            else:
                roles.record(acquired, done.usage)
                self._check_handover_budget()
                target = acquired.route.model
                self._note_side_cost(done.usage, target.provider, target.model)
                return done
        done = await refine(self._llm, task, self.history[1:])
        roles.record(acquired, done.usage)
        self._check_handover_budget()
        self._note_side_cost(done.usage, self._provider, self._model_label)
        return done

    def _note_side_cost(
        self, usage: TokenUsage | None, provider: str | None, model: str | None
    ) -> None:
        """Refinement spend for the eval total (it has no event of its own); in memory only."""
        cost = pricing.cost_usd(provider, model, usage, datetime.now(UTC))
        if cost:
            self.side_costs.append((f"{provider}/{model}", cost))

    def _note_fallback_charge(self, target: Target, cost: float | None) -> None:
        """Any charge on the active fallback target counts, whichever router path booked it
        (main reply, side role, guide job, subagent). Missing cost stops the next check."""
        if (
            self._active_fallback is None
            or target[:2] != self._active_fallback[:2]
            or self._active_fallback_limit is None
        ):
            return
        if cost is None:
            self._active_fallback_unpriced = True
        else:
            self._active_fallback_spent += cost

    def _book_main(self, usage: TokenUsage | None) -> None:
        """A main-model call counts against the plan ledger; after a handover, layer or not."""
        target = (
            Target(self._provider, self._model_label)
            if self._provider and self._model_label
            else None
        )
        router = self._router
        if (
            router is not None
            and target is not None
            and (
                self._roles is not None
                or self._handed_over
                or router.is_active_fallback(target)
            )
        ):
            router.record_main(target, usage)  # router books main + fallback budget centrally
            return
        if target is None or self._active_fallback is None:
            return
        cost = (
            pricing.cost_usd(
                pricing.price_provider(target.provider),
                target.model,
                usage,
                datetime.now(UTC),
            )
            if usage is not None
            else None
        )
        self._note_fallback_charge(target, cost)

    def _check_handover_budget(self) -> None:
        """Refuse another fallback model call once the active fallback's spend hit its ceiling.

        The active fallback can outlive the task and the Agent (a layer/style/effort rebuild);
        the router keeps the cumulative spend until an explicit model choice clears it.
        Missing usage on a cost-capped fallback stops the task instead of bypassing the
        ceiling silently."""
        target = self._current_target()
        router = self._router
        if router is not None:
            message = router.fallback_budget_message(target)
            if message is not None:
                raise HandoverBudgetExceeded(message)
            return
        if (
            self._active_fallback is None
            or target[:2] != self._active_fallback[:2]
            or self._active_fallback_limit is None
        ):
            return
        limit = self._active_fallback_limit
        if self._active_fallback_unpriced:
            raise HandoverBudgetExceeded(
                f"yedek lider {target.label} maliyeti ölçülemedi; "
                f"${limit:g} maliyet tavanı denetlenemiyor, görev durduruldu"
            )
        if self._active_fallback_spent >= limit:
            raise HandoverBudgetExceeded(
                f"yedek lider {target.label} maliyet tavanı aşıldı: "
                f"${self._active_fallback_spent:.4f} >= ${limit:g}"
            )

    def _drain_parts(self, step: int) -> list[SubagentPart]:
        if self._parts is None:
            return []
        return [part_event(step, update) for update in self._parts.drain()]

    def _drain_roles(self) -> list[HarnessIntervened]:
        """Role decisions made since the last call (compaction, refinement, sub-agent launch)."""
        crew, self._crew_events = self._crew_events, []
        return [*(self._roles.take_events() if self._roles is not None else []), *crew]

    def _late_results(self) -> tuple[list[str], list[str]]:
        """(agent ids, texts) of background parts that ended without the model reading them."""
        found = self._delegate.late_results() if self._delegate is not None else []
        return [part for part, _ in found], [limit_output(text) or text for _, text in found]

    def _open_parts_note(self) -> str | None:
        """What the model is told once when it would finish while parts are open."""
        if self._delegate is None or not self._delegate.open_parts():
            return None
        ended, results = self._late_results()
        running = [f"{p.agent_id} ({short(p.prompt, 60)})" for p in self._delegate.open_parts()]
        lines = ["[harness] You are about to finish, but not every part you handed out is done."]
        if running:
            later = (
                "They are stopped when you finish."
                if self.unattended
                else "Otherwise their results only reach you with the user's next message."
            )
            lines.append(
                f"Still running: {', '.join(running)}. Wait for what the task needs with "
                f"agent_output, stop the rest with agent_stop. {later}"
            )
        if results:
            lines += ["Ended, and you have not read the result:", *results]
        lines.append("Take this into account, then give your final answer.")
        self._crew_event(
            "parts_open", "the model was about to finish with open parts", "warn",
            running=[p.agent_id for p in self._delegate.open_parts()], ended=ended,
        )  # fmt: skip
        return "\n\n".join(lines)

    def _worker_writes(self) -> WorkerWrites:
        """Write tools a worker started now may have: the ones this session may use itself. A
        tool the user's PreToolUse hooks check is left out: those hooks do not run in a part.
        None for the rest of a task in which the user refused a write."""
        if self._write_refused:
            self._crew_event("worker_refused", "the user refused a write in this task")
            why = (
                "The user refused a file change in this task, so its workers can only read. Do "
                "not try to make that change another way."
            )
            return WorkerWrites(why=why)
        own = self.permissions.writable(attended=not self.unattended)
        hooks = self._hooks.hooks if self._hooks is not None else None
        allowed = frozenset(t for t in own if hooks is None or not hooks.checks(t))
        if not allowed:
            code = "worker_hooked" if own else "worker_read_only"
            self._crew_event(code, "a worker started by this session cannot write files")
        return WorkerWrites(allowed)

    def _crew_event(self, code: str, summary: str, action: str = "skip", **data: object) -> None:
        """A crew matter for the record; front ends word it from `code` (cli/copy.py)."""
        self._crew_events.append(
            HarnessIntervened(
                step=self._step,
                layer="subagents",
                action=action,
                summary=summary,
                data={"code": code, **data},
                timestamp=datetime.now(UTC),
            )
        )

    async def _window(self) -> int | None:
        """Context window of the model; asked once per turn, and only for a context big enough
        that the answer can matter (the loader may cost a network call)."""
        if (
            self._context_window is None
            and self._window_loader is not None
            and not self._window_asked
            and estimate_context(self.history) >= MIN_WINDOW_TOKENS
        ):
            self._window_asked = True
            try:
                loaded = await self._window_loader()
            except Exception:  # unknown window: no automatic trigger, the turn goes on
                loaded = None
            if isinstance(loaded, ContextBudget):
                self._context_window, self._max_output = loaded.window, loaded.max_output
            else:
                self._context_window = loaded
        return self._context_window

    async def compact(self, focus: str = "") -> ContextCompacted | HarnessIntervened:
        """`/compact`: summarizes the conversation now. Not while a turn runs. The caller
        records the returned event; on failure the history is unchanged."""
        if self._running:
            raise RuntimeError("compact() cannot run while a turn is in progress")
        if self._roles is not None:
            self._roles.step = 0  # outside a turn
        return await self._compact("manual", focus)

    async def _compact(
        self,
        trigger: Trigger,
        focus: str,
        *,
        step: int = 0,
        tokens_before: int | None = None,
        specs: Sequence[ToolSpec] | None = None,
    ) -> ContextCompacted | HarnessIntervened:
        self._check_handover_budget()
        specs = tuple(self._tools.specs()) if specs is None else specs
        before = tokens_before if tokens_before is not None else context_tokens(self.history, specs)
        window = self._context_window
        provider, model = self._provider, self._model_label
        roles = self._roles
        acquired: Acquired | None = None
        if roles is not None:
            await roles.refresh_quota()
            acquired = roles.acquire("compact", before)
        try:
            done = None
            if roles is not None and acquired is not None and acquired.llm is not None:
                target = acquired.route.model
                try:
                    # One try on the role's model, no overflow retry: the next call is main's.
                    done = await compact(
                        acquired.llm,
                        portable(self.history),
                        specs,
                        focus=focus,
                        window=window,
                        retry_overflow=False,
                    )
                    provider, model = target.provider, target.model
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # any role-model failure: summarize on main instead
                    acquired = roles.failed(acquired, exc)
            if done is None:
                done = await compact(self._llm, self.history, specs, focus=focus, window=window)
        except CompactionFailed as exc:
            return HarnessIntervened(
                step=step,
                layer="compaction",
                action="skip",
                summary=f"özetlenemedi: {exc}",
                timestamp=datetime.now(UTC),
            )
        if roles is not None and acquired is not None:
            roles.record(acquired, done.reply.usage)
        else:
            self._book_main(done.reply.usage)
        self._check_handover_budget()
        self.history[:] = done.history
        return ContextCompacted(
            step=step,
            trigger=trigger,
            tokens_before=before,
            tokens_after=estimate_context(done.history, specs),
            summary=done.summary,
            focus=focus.strip(),
            messages=tuple(m for m in done.history if not isinstance(m, SystemMessage)),
            duration_seconds=done.seconds,
            usage=done.reply.usage,
            cost_usd=pricing.cost_usd(provider, model, done.reply.usage, datetime.now(UTC)),
            provider=provider if roles is not None else None,
            model=model if roles is not None else None,
            timestamp=datetime.now(UTC),
        )

    async def _recall(
        self, tool: str, details: dict[str, Any], is_error: bool
    ) -> tuple[str, str] | None:
        """Hafıza katmanı: dokunulan dosyayı anan notlar → (modele not, kayıt özeti).

        ctx çalışmazsa `MemoryUnavailable` çağırana gider (katmanı kapatıp kaydeder)."""
        kind = _RECALL_TOOLS.get(tool)
        path = details.get("path")
        if self._memory is None or kind is None or is_error or not isinstance(path, str):
            return None
        notes = await self._memory.recall(path, kind)
        if not notes:
            return None
        count = sum(line.startswith("- ") for line in notes.splitlines())
        return f"[harness · memory]\n{notes}", f"{path} → {count} not"

    def steer(self, text: str, images: Sequence[ImageAttachment] = ()) -> None:
        """Tur sürerken araya giren kullanıcı mesajı; bir sonraki adımın başında geçmişe girer.

        Adım sınırı geçmişin tutarlı olduğu tek andır (araç sonuçları tamamlanmış olur).
        Tur mesajı almadan biterse burada tutulmaz; onu sıradaki tur yapar ön yüz.
        """
        if text.strip():
            self._steering.append((text, tuple(images)))

    def unsteer(self, text: str, images: Sequence[ImageAttachment] = ()) -> bool:
        """Takes an unseen steering message back; False if the agent already took it."""
        entry = (text, tuple(images))
        if entry not in self._steering:
            return False
        self._steering.remove(entry)
        return True

    async def run(
        self, task: str, images: Sequence[ImageAttachment] = ()
    ) -> AsyncGenerator[Event, bool | str | None]:
        """Bir görevi çalıştırır; görseller (varsa) kullanıcı mesajına eklenir."""
        if self._running:
            raise RuntimeError("a turn is already in progress; wait for it to finish")
        # Running covers the whole turn, preparation included: /compact must not slip in.
        self._running = True
        self._task_ok = True
        try:
            request = task
            refined: tuple[str, str] | None = None  # prompt_refine kaydı: (eylem, özet)
            if self._roles is not None:
                self._roles.step = 0
                self._roles.kick_refresh()  # background: never holds the turn back
            if self._layers.prompt_refine and should_refine(task):
                refining = _Pumped[Refinement]()
                try:
                    async with aclosing(
                        self._pump(0, partial(self._call_refine, task), refining)
                    ) as stream:
                        async for note in stream:
                            yield note
                    refinement = refining.value
                    assert refinement is not None
                except RefineFailed as exc:
                    refined = ("skip", f"mesaj olduğu gibi gitti: {exc}")
                else:
                    cost = _usage_note(refinement.usage)
                    if unchanged(task, refinement):
                        refined = ("keep", f"model mesajı değiştirmedi{cost}")
                    else:
                        choice = yield PromptRefined(
                            original=task,
                            refined=refinement.refined,
                            english=refinement.english,
                            timestamp=datetime.now(UTC),
                        )
                        sent = choice if isinstance(choice, str) and choice.strip() else None
                        task = sent if sent is not None else refinement.english
                        which = {
                            refinement.english: "İngilizce sürüm",
                            refinement.refined: "kendi dilindeki sürüm",
                            request: "asıl mesaj",
                        }.get(task, "düzenlenmiş metin")
                        action = "keep" if task == request else "rewrite"
                        refined = (action, f"{which} gönderildi{cost}")
            chosen = task  # harness notları eklenmeden önce: kullanıcının (seçtiği) metni
            self._step = 0
            self._write_refused = False
            self._handover_used = False
            self._handover_origin = None
            self._handover_target = None
            self._handover_cost_limit = None
            ended, late = self._late_results()
            if late:
                self.notes.append(
                    "[harness] Parts you handed out earlier ended after your last answer. This is "
                    "their output, not the user's words:\n\n" + "\n\n".join(late)
                )
                self._crew_event(
                    "late_results", "results of earlier parts were delivered", "inject", ended=ended
                )
            if self.notes:
                task = "\n\n".join([*self.notes, task])
                self.notes.clear()
            self.history[:] = close_open_calls(
                self.history, self._started_calls
            )  # yarıda kalan tur
            self._started_calls.clear()
            self.history.append(UserMessage(text=task, images=tuple(images)))
            guard = RepeatGuard() if self._anatomy and self._anatomy.loop_guard else None
            tests = TestGuard(self._root) if self._layers.test_guard and self._root else None
            pruner = ContextPruner() if self._layers.context_prune else None
            finish = (
                FinishCheck(can_run_commands=any(s.name == "bash" for s in self._tools.specs()))
                if self._layers.finish_check
                else None
            )
            guide = self._new_guide(chosen)
            self._guide = guide
            guide_move: Move | None = None
            started = perf_counter()
            step = 0
            # Proje bölümleri TaskStarted'dan önce kurulur ki tur kaydı modele giden talimatın
            # tamamını söylesin; müdahale olayları ve olası hata yine turun içinde gelir.
            prepared: list[HarnessIntervened] = []
            prepare_error: Exception | None = None
            if (
                not self._prepared
            ):  # talimat bir kez kurulur; hata olursa sonraki görev yeniden dener
                try:
                    prepared = [note async for note in self._add_project_context()]
                except Exception as exc:
                    prepare_error = exc
                else:
                    self._prepared = True
            yield TaskStarted(
                task=task,
                images=tuple(images),
                provider=self._provider,
                model=self._model_label,
                effort=self._effort,
                anatomy=self._anatomy,
                root=str(self._root) if self._root else None,
                fingerprint=self.fingerprint,
                request=request if chosen != request or late else None,
                instructions=self.instructions.summary(),
                agent_role=self._agent_role,
                timestamp=datetime.now(UTC),
            )
        except BaseException:
            self._running = False  # the turn-level finally below is not reached yet
            raise
        self._window_asked = self._context_window is not None
        compaction_floor = 0  # context size after the last compaction of this turn
        compaction_failed = False  # one failed attempt per turn is enough
        empty_nudged = False  # the "empty reply" note is given once per turn
        parts_told = False  # so is the note about parts that are still open
        try:
            if self._checkpoints is not None and self._checkpoints.broken is None:
                checkpoint_cancel = threading.Event()
                save_task = asyncio.ensure_future(
                    asyncio.to_thread(self._checkpoints.save, request, cancelled=checkpoint_cancel)
                )
                try:
                    tree = await asyncio.shield(save_task)
                except CheckpointUnavailable as exc:  # `save` marks the checkpoints broken
                    action, summary = "skip", f"geri alma bu oturumda kapalı: {exc}"
                except BaseException:
                    # The worker thread cannot be stopped: tell it to drop the point, wait a
                    # bounded moment for it, then return. A late worker sees the flag and adds
                    # nothing, so no point appears after cancellation has returned.
                    checkpoint_cancel.set()
                    with suppress(BaseException):
                        await asyncio.wait_for(
                            asyncio.shield(save_task), timeout=CHECKPOINT_CANCEL_WAIT_SECONDS
                        )
                    if save_task.done() and not save_task.cancelled():
                        save_task.exception()
                    raise
                else:
                    action, summary = "save", f"görev öncesi görüntü {tree[:8]}"
                yield HarnessIntervened(
                    step=0,
                    layer="checkpoint",
                    action=action,
                    summary=summary,
                    timestamp=datetime.now(UTC),
                )
            if refined is not None:
                yield HarnessIntervened(
                    step=0,
                    layer="prompt_refine",
                    action=refined[0],
                    summary=refined[1],
                    timestamp=datetime.now(UTC),
                )
            for decision in self._drain_roles():  # refinement happened before the task started
                yield decision
            if prepare_error is not None:
                raise prepare_error
            for note in prepared:
                yield note
            if self._design_notice:
                yield self._guide_event(0, Note("skip", self._design_notice))
                self._design_notice = None
            if guide is not None:
                offer = not (self._design_forced_now or self.unattended)
                guide_move = await guide.start(offer=offer)
            for step in self._steps():
                self._step = step
                # Araya giren mesajlar model çağrılmadan önce geçmişe girer: adım sınırı,
                # araç sonuçlarının tamamlandığı ve geçmişin tutarlı olduğu tek andır.
                for steered in self._take_steering(step):
                    yield steered
                guide_move = guide_move or await self._guide_tick(guide, step)
                if guide is not None and guide_move is not None:
                    asked = rounds = 0  # a question may lead to the next one, a job to more jobs
                    while True:
                        for item in guide_move.notes:
                            yield self._guide_event(step, item)
                        if guide_move.jobs:  # isolated reading and writing jobs, then the next move
                            rounds += 1
                            if rounds > MAX_GUIDE_ROUNDS:
                                raise RuntimeError("design_guide: too many rounds of jobs")
                            async with aclosing(
                                self._run_guide_jobs(guide, guide_move.jobs, step)
                            ) as stream:
                                async for event in stream:
                                    yield event
                            guide_move = await guide.jobs_done()
                            continue
                        if guide_move.question is None:
                            break
                        asked += 1
                        said = None  # past the cap the question is left unanswered, not dropped
                        if asked <= MAX_GUIDE_QUESTIONS:
                            answer = yield self._guide_question(step, guide_move.question)
                            said = answer if isinstance(answer, str) else None
                        guide_move = await guide.receive(said)
                    if (
                        guide_move.done and not guide_move.prompt
                    ):  # the user closed it: no model call
                        yield TaskFinished(
                            reason="done",
                            steps=step,
                            duration_seconds=perf_counter() - started,
                            timestamp=datetime.now(UTC),
                        )
                        return
                    guide = self._apply_guide_move(guide_move)
                    guide_move = None
                if self._roles is not None:
                    self._roles.step = step
                # A sub-agent launched last step; progress that arrived between turns or steps.
                for decision in [*self._drain_roles(), *self._drain_parts(step)]:
                    yield decision
                if self._layers.compaction and not compaction_failed:
                    window = await self._window()
                    if window:
                        specs = tuple(self._tools.specs())
                        tokens = context_tokens(self.history, specs)
                        if tokens >= trigger_tokens(window, self._max_output) and (
                            tokens >= compaction_floor + window * REGROW_SHARE
                        ):
                            yield HarnessIntervened(
                                step=step,
                                layer="compaction",
                                action="start",
                                summary=f"~{tokens // 1000}k token",
                                timestamp=datetime.now(UTC),
                            )
                            compacting = _Pumped[ContextCompacted | HarnessIntervened]()
                            auto = partial(self._call_compact, "auto", step, tokens, specs)
                            async with aclosing(self._pump(step, auto, compacting)) as stream:
                                async for note in stream:
                                    yield note
                            outcome = compacting.value
                            assert outcome is not None
                            for decision in self._drain_roles():
                                yield decision
                            yield outcome
                            if isinstance(outcome, ContextCompacted):
                                compaction_floor = outcome.tokens_after
                            else:
                                compaction_failed = True
                if pruner is not None:
                    last = next(
                        (m for m in reversed(self.history) if isinstance(m, AssistantMessage)),
                        None,
                    )
                    used = last.usage.input_tokens if last and last.usage else None
                    checked = pruner.check(self.history, used)
                    if checked is not None:  # geçmiş bir kez kısalır; önbellek o noktadan kırılır
                        self.history[:], report = checked
                        yield HarnessIntervened(
                            step=step,
                            layer="context_prune",
                            action="prune",
                            summary=report.summary(),
                            timestamp=datetime.now(UTC),
                        )
                overflow_retried = False
                while True:
                    self._check_handover_budget()
                    messages = tuple(self.history)
                    specs = tuple(self._tools.specs())
                    yield ContextAssembled(
                        step=step, messages=messages, tools=specs, timestamp=datetime.now(UTC)
                    )
                    yield ModelStarted(step=step, timestamp=datetime.now(UTC))
                    called = _Pumped[AssistantMessage]()
                    try:
                        model_call = partial(self._call_model, step, messages, specs)
                        async with aclosing(self._pump(step, model_call, called)) as stream:
                            async for event in stream:
                                yield event
                    except UsageLimitError as exc:
                        outcome = await self._handover_boundary(step, exc, specs)
                        if outcome.event is not None:
                            yield outcome.event
                        if outcome.retry:
                            continue
                        assert outcome.error is not None
                        if outcome.error is exc:
                            raise
                        raise outcome.error from exc
                    except LLMError as exc:
                        if isinstance(exc, ContextOverflowError) or not is_context_overflow(exc):
                            if self._on_handover_target() and not isinstance(
                                exc, ContextOverflowError
                            ):
                                raise self._handover_failure(exc) from exc
                            raise
                        # Bağlam pencereye sığmadı: bir kez önce özetlenip, olmazsa (katman açıksa)
                        # budanıp yeniden denenir.
                        if overflow_retried:
                            raise ContextOverflowError(exc) from exc
                        overflow_retried = True
                        if self._layers.compaction:
                            yield HarnessIntervened(
                                step=step,
                                layer="compaction",
                                action="start",
                                summary="pencere doldu",
                                timestamp=datetime.now(UTC),
                            )
                            compacting = _Pumped[ContextCompacted | HarnessIntervened]()
                            squeeze = partial(self._call_compact, "overflow", step, None, specs)
                            async with aclosing(self._pump(step, squeeze, compacting)) as stream:
                                async for event in stream:
                                    yield event
                            outcome = compacting.value
                            assert outcome is not None
                            for decision in self._drain_roles():
                                yield decision
                            yield outcome
                            if isinstance(outcome, ContextCompacted):
                                compaction_floor = outcome.tokens_after
                                continue
                        forced = pruner.force(self.history) if pruner is not None else None
                        if forced is None:
                            raise ContextOverflowError(exc) from exc
                        self.history[:], report = forced
                        yield HarnessIntervened(
                            step=step,
                            layer="context_prune",
                            action="prune",
                            summary=f"bağlam pencereye sığmadı, yeniden deneniyor · "
                            f"{report.summary()}",
                            timestamp=datetime.now(UTC),
                        )
                        continue
                    break
                reply = called.value
                assert reply is not None
                # Backoff sleeps are not model time: they are reported as `retry` events.
                model_duration = max(called.seconds - called.waited - called.blocked, 0.0)
                calls = reply.tool_calls
                recovered: tuple[ToolCall, ...] = ()
                if not calls and self._layers.tool_call_fallback:
                    # A fresh id prefix per recovery: ids repeating across steps or turns would
                    # overwrite the spill file of an earlier result.
                    recovered = recover_tool_calls(
                        reply.text, self._tools, f"recovered_{uuid4().hex[:8]}"
                    )
                    if recovered:
                        calls = recovered
                        # Results need a preceding assistant message that names the calls. The
                        # provider blocks are dropped: they do not hold these calls, and an
                        # adapter that replays them verbatim would send results without a call.
                        reply = reply.model_copy(
                            update={"tool_calls": recovered, "provider_data": None}
                        )
                self.history.append(reply)
                if reply.usage is not None and reply.usage.input_tokens is not None:
                    self._last_context_tokens = reply.usage.input_tokens
                yield ModelReplied(
                    step=step,
                    text=reply.text,
                    tool_calls=reply.tool_calls,
                    usage=reply.usage,
                    first_text_seconds=reply.first_text_seconds,
                    duration_seconds=model_duration,
                    reasoning=reply.reasoning,
                    provider_data=reply.provider_data,
                    cost_usd=pricing.cost_usd(
                        self._provider, self._model_label, reply.usage, datetime.now(UTC)
                    ),
                    provider=self._provider if self._routed else None,
                    model=self._model_label if self._routed else None,
                    timestamp=datetime.now(UTC),
                )
                self._book_main(reply.usage)
                self._check_handover_budget()
                if guide is not None:
                    guide.add_usage(reply.usage)
                if recovered:
                    yield HarnessIntervened(
                        step=step,
                        layer="tool_call_fallback",
                        action="recover",
                        summary="metne yazılmış araç çağrısı yakalandı: "
                        + ", ".join(c.name for c in recovered),
                        timestamp=datetime.now(UTC),
                    )

                if not calls and not reply.text.strip():
                    # No text and no call (thinking only is empty too): not an answer. One nudge
                    # per turn, then the turn stops instead of ending as a silent "done".
                    if empty_nudged:
                        self._task_ok = False
                        yield TaskFinished(
                            reason="error",
                            steps=step,
                            error="Model iki kez boş yanıt verdi; görev durduruldu.",
                            duration_seconds=perf_counter() - started,
                            timestamp=datetime.now(UTC),
                        )
                        return
                    empty_nudged = True
                    self.history.append(UserMessage(text=EMPTY_REPLY_NOTE))
                    yield HarnessIntervened(
                        step=step,
                        layer="empty_reply",
                        action="warn",
                        summary=EMPTY_REPLY_NOTE,
                        timestamp=datetime.now(UTC),
                    )
                    continue

                if not calls and guide is not None:
                    move = await guide.advance(reply.text)
                    if not move.done:
                        guide_move = move
                        continue
                    for item in move.notes:
                        yield self._guide_event(step, item)
                if not calls and not parts_told and (note := self._open_parts_note()):
                    parts_told = True
                    self.history.append(UserMessage(text=note))
                    for decision in self._drain_roles():
                        yield decision
                    continue
                if not calls:
                    missing = (
                        finish.check(reply.text) if finish is not None and guide is None else None
                    )
                    if missing is not None:  # bir kez: eksik söylenir, döngü bir adım sürer
                        self.history.append(UserMessage(text=finish_note(missing)))
                        yield HarnessIntervened(
                            step=step,
                            layer="finish_check",
                            action="warn",
                            summary=missing,
                            timestamp=datetime.now(UTC),
                        )
                        continue
                    blocks_event = None if guide else self._code_blocks_event(step, reply.text)
                    if blocks_event is not None:
                        yield blocks_event
                    yield TaskFinished(
                        reason="done",
                        steps=step,
                        duration_seconds=perf_counter() - started,
                        timestamp=datetime.now(UTC),
                    )
                    return

                # Consecutive read-only calls run together, and so do consecutive foreground
                # sub-agents; anything else (write, command, question) runs alone. A change of
                # kind first settles the batch, so results stay in call order.
                batch: list[_Ticket] = []
                kind: BatchKind = "none"
                for call in calls:
                    category, summary = self._tools.describe(call)
                    before, kind = kind, self._batch_kind(call)
                    if kind == "none" or kind != before or self._same_part(call, batch):
                        async for event in self._settle(batch, step, tests, finish, guard):
                            yield event
                        for decision in self._drain_roles():  # a sub-agent launched by these calls
                            yield decision
                        batch = []
                    ticket = _Ticket(call, category, summary)
                    batch.append(ticket)
                    waiting = self._tools.is_waiting(call)  # asking again is how one waits
                    verdict = guard.check(call) if guard and not waiting else None
                    ticket.verdict = verdict
                    if verdict is not None:
                        yield HarnessIntervened(
                            step=step,
                            layer="loop_guard",
                            action=verdict.action,
                            summary=f"{call.name} art arda {verdict.repeats}. kez",
                            call_id=call.id,
                            timestamp=datetime.now(UTC),
                        )
                    if verdict is not None and verdict.action == "block":
                        ticket.result = ToolResult(
                            tool_call_id=call.id, content=verdict.message(call.name), is_error=True
                        )
                        ticket.details = {"blocked": "loop_guard", "repeats": verdict.repeats}
                    if guide is not None:
                        async for event in self._guide_gate(ticket, guide, step):
                            yield event
                    if ticket.result is None and self._hooks is not None:
                        gate = await self._hooks.pre(call)
                        for problem in gate.problems:
                            yield HarnessIntervened(
                                step=step,
                                layer="hooks",
                                action="skip",
                                summary=problem,
                                call_id=call.id,
                                timestamp=datetime.now(UTC),
                            )
                        if gate.blocked:
                            ticket.result = ToolResult(
                                tool_call_id=call.id,
                                content=f"A hook blocked the call: {gate.message}",
                                is_error=True,
                            )
                            ticket.label = "kanca engelledi"
                            yield HarnessIntervened(
                                step=step,
                                layer="hooks",
                                action="block",
                                summary=f"{call.name}: {short(gate.message, 160)}",
                                call_id=call.id,
                                timestamp=datetime.now(UTC),
                            )
                    if ticket.result is None and ticket.outcome is None:
                        problem = self._precheck(call)
                        if problem is not None:  # the tool would refuse: do not ask first
                            first_line = problem.splitlines()[0] if problem else ""
                            ticket.outcome = ToolOutcome(
                                result=ToolResult(
                                    tool_call_id=call.id, content=problem, is_error=True
                                ),
                                summary=first_line[:120],
                            )
                            # Seen as an ordinary tool error: the row appears, then fails.
                            yield ToolStarted(
                                call=call,
                                category=category,
                                summary=summary,
                                timestamp=datetime.now(UTC),
                            )
                    if ticket.result is None and ticket.outcome is None:
                        decision = self.permissions.decide(call)
                        if decision is Decision.ASK:
                            answer = yield PermissionRequested(
                                call=call, summary=summary, timestamp=datetime.now(UTC)
                            )
                            decision = Decision.ALLOW if answer else Decision.DENY
                            if not answer and category == "write" and not self.unattended:
                                self._write_refused = True
                        if decision is Decision.DENY:
                            ticket.result = ToolResult(
                                tool_call_id=call.id,
                                content="Permission denied; the tool was not run.",
                                is_error=True,
                            )
                            ticket.label = "izin verilmedi"
                    if ticket.result is None and ticket.outcome is None:
                        yield ToolStarted(
                            call=call,
                            category=category,
                            summary=summary,
                            timestamp=datetime.now(UTC),
                        )
                        if tests is not None:
                            tests.before(call)
                        asked = question_of(call) if self._tools.get(call.name) else None
                        if asked is not None:  # soruyu ön yüz sorar, cevabı asend ile verir
                            asked_at = perf_counter()
                            reply_text = yield QuestionAsked(
                                step=step,
                                call_id=call.id,
                                question=asked.question,
                                why=self._question_why(asked.question),
                                options=self._question_options(asked),
                                guided=True if self._guide is not None else None,
                                timestamp=datetime.now(UTC),
                            )
                            given = self._question_answer(
                                asked, reply_text if isinstance(reply_text, str) else None
                            )
                            ticket.outcome = ToolOutcome(
                                result=ToolResult(tool_call_id=call.id, content=given.content),
                                summary=given.summary,
                                details=given.details,
                            )
                            ticket.duration = perf_counter() - asked_at
                    if kind == "none":
                        async for event in self._settle(batch, step, tests, finish, guard):
                            yield event
                        for decision in self._drain_roles():  # a sub-agent launched by these calls
                            yield decision
                        batch = []
                async for event in self._settle(batch, step, tests, finish, guard):
                    yield event
                for decision in self._drain_roles():  # a sub-agent launched by these calls
                    yield decision

            # Adım sınırı: tur sessizce bitmesin. Araçsız son bir çağrı kapanış raporu yazar;
            # kullanıcı "noldu" diye sormak zorunda kalmaz. Adım numarası son iş adımıdır.
            # Son adımda bitiş kontrolü de not eklemiş olabilir: iki kullanıcı mesajı art arda
            # gelir, sağlayıcılar bunu birleştirir ya da kabul eder.
            async for event in self._guide_wrap_up(step, guide_move):
                yield event
            self.history.append(UserMessage(text=STEP_LIMIT_NOTE))
            yield HarnessIntervened(
                step=step,
                layer="step_limit",
                action="warn",
                summary=STEP_LIMIT_NOTE,
                timestamp=datetime.now(UTC),
            )
            overflow_retried = False
            while True:
                self._check_handover_budget()
                messages = tuple(self.history)
                # Geçmiş araç çağrısı taşıdığı için şemalar yine gider (Anthropic `tools` ister,
                # önbellek öneki bozulmaz); adaptör `tool_choice: none` ekler.
                specs = tuple(self._tools.specs())
                yield ContextAssembled(
                    step=step, messages=messages, tools=specs, timestamp=datetime.now(UTC)
                )
                yield ModelStarted(step=step, timestamp=datetime.now(UTC))
                closed = _Pumped[AssistantMessage]()
                try:
                    closing = partial(self._call_closing, messages, specs)
                    async with aclosing(self._pump(step, closing, closed)) as stream:
                        async for event in stream:
                            yield event
                except UsageLimitError as exc:
                    outcome = await self._handover_boundary(step, exc, specs)
                    if outcome.event is not None:
                        yield outcome.event
                    if outcome.retry:
                        continue
                    assert outcome.error is not None
                    if outcome.error is exc:
                        raise
                    raise outcome.error from exc
                except LLMError as exc:
                    if isinstance(exc, ContextOverflowError) or not is_context_overflow(exc):
                        if self._on_handover_target() and not isinstance(exc, ContextOverflowError):
                            raise self._handover_failure(exc) from exc
                        raise
                    if overflow_retried or not self._layers.compaction:
                        raise ContextOverflowError(exc) from exc
                    overflow_retried = True
                    yield HarnessIntervened(
                        step=step,
                        layer="compaction",
                        action="start",
                        summary="pencere doldu",
                        timestamp=datetime.now(UTC),
                    )
                    compacting = _Pumped[ContextCompacted | HarnessIntervened]()
                    squeeze = partial(self._call_compact, "overflow", step, None, specs)
                    async with aclosing(self._pump(step, squeeze, compacting)) as stream:
                        async for event in stream:
                            yield event
                    outcome = compacting.value
                    assert outcome is not None
                    for decision in self._drain_roles():
                        yield decision
                    yield outcome
                    if not isinstance(outcome, ContextCompacted):
                        raise ContextOverflowError(exc) from exc
                    # The rebuilt history leaves harness notes out; the report request must stay.
                    self.history.append(UserMessage(text=STEP_LIMIT_NOTE))
                    continue
                break
            final = closed.value
            assert final is not None
            # Model yine de çağrı üretirse yalnız metni rapor sayılır. Sağlayıcı blokları da
            # gider: onlar aynı çağrıları taşır, sonuçsuz çağrı bir sonraki istekte 400 olur.
            update: dict[str, Any] = {"tool_calls": ()}
            if final.tool_calls:
                update["provider_data"] = None
            final = final.model_copy(update=update)
            self.history.append(final)
            yield ModelReplied(
                step=step,
                text=final.text,
                usage=final.usage,
                duration_seconds=max(closed.seconds - closed.waited - closed.blocked, 0.0),
                provider_data=final.provider_data,
                cost_usd=pricing.cost_usd(
                    self._provider, self._model_label, final.usage, datetime.now(UTC)
                ),
                provider=self._provider if self._routed else None,
                model=self._model_label if self._routed else None,
                timestamp=datetime.now(UTC),
            )
            self._book_main(final.usage)
            self._check_handover_budget()
        except asyncio.CancelledError:
            # Sonuçsuz kalan araç çağrıları "iptal edildi" olur: oturum aynı geçmişle sürebilsin.
            for call in open_calls(self.history):
                result = cancelled_result(call, started=call.id in self._started_calls)
                self.history.append(result)
                category, summary = self._tools.describe(call)
                yield ToolFinished(
                    call=call,
                    result=result,
                    duration_seconds=0.0,
                    category=category,
                    summary=summary,
                    outcome="kesildi" if call.id in self._started_calls else "iptal edildi",
                    timestamp=datetime.now(UTC),
                )
            # How the stopped parts ended belongs to this task, not to the next one.
            for left in [*self._drain_roles(), *self._drain_parts(step)]:
                yield left
            self._task_ok = False
            yield TaskFinished(
                reason="cancelled",
                steps=step,
                duration_seconds=perf_counter() - started,
                timestamp=datetime.now(UTC),
            )
            raise
        except Exception as exc:
            for left in [*self._drain_roles(), *self._drain_parts(step)]:
                yield left
            self._task_ok = False
            yield TaskFinished(
                reason="error",
                steps=step,
                error=str(exc),
                duration_seconds=perf_counter() - started,
                timestamp=datetime.now(UTC),
            )
            raise
        finally:
            self._running = False
            router = self._router
            if router is not None and (self._roles is not None or self._handed_over):
                router.close_task(
                    self._task_ok
                )  # what the task cost per model feeds the capacity gate
            self._guide = None
            self._handover_used = False
            self._handover_origin = None
            self._handover_target = None
            self._handover_cost_limit = None
            # Tura sığmayan araya girişler burada kalmaz: onları sıradaki tur yapar ön yüz.
            self._steering.clear()

        yield TaskFinished(
            reason="step_limit",
            steps=step,
            duration_seconds=perf_counter() - started,
            timestamp=datetime.now(UTC),
        )

    def _runs_in_parallel(self, call: ToolCall) -> bool:
        """Read-only tools (no permission ask, nothing written) can share a batch, unless a read
        changes state (a job's output cursor): those run one at a time, in call order."""
        tool = self._tools.get(call.name)
        return (
            tool is not None
            and tool.parallel_safe
            and self.permissions.read_only(call.name)
            and question_of(call) is None
        )

    def _batch_kind(self, call: ToolCall) -> BatchKind:
        """What the call may run together with: other reads, other sub-agents, or nothing."""
        if self._runs_in_parallel(call):
            return "read"
        part = self._part_params(call)
        return "agent" if part and not part.background and not part.live_id else "none"

    def _part_params(self, call: ToolCall) -> AgentParams | None:
        if self._delegate is None or call.name != self._delegate.name:
            return None
        try:
            return AgentParams.model_validate_json(call.arguments)
        except ValidationError:
            return None

    def _same_part(self, call: ToolCall, batch: list["_Ticket"]) -> bool:
        """A second message to a session that is already in the batch waits for the first."""
        part = self._part_params(call)
        if part is None or not part.session_id:
            return False
        others = [self._part_params(ticket.call) for ticket in batch]
        return any(other and other.session_id == part.session_id for other in others)

    async def _settle(
        self,
        batch: list["_Ticket"],
        step: int,
        tests: TestGuard | None,
        finish: FinishCheck | None,
        guard: RepeatGuard | None,
    ) -> AsyncGenerator[Event]:
        """Runs the batch's runnable calls together, then finishes every call in call order."""
        runnable = [t for t in batch if t.result is None and t.outcome is None]
        if runnable and self._parts is None:
            await self._execute_all(runnable)
        elif runnable:
            async with aclosing(
                self._pump(step, lambda _: self._execute_all(runnable), _Pumped[None]())
            ) as stream:
                async for event in stream:
                    yield event
        for ticket in batch:
            if ticket.result is not None:  # settled without running: blocked or denied
                self.history.append(ticket.result)
                yield ToolFinished(
                    call=ticket.call,
                    result=ticket.result,
                    duration_seconds=0.0,
                    category=ticket.category,
                    summary=ticket.summary,
                    outcome=ticket.label,
                    details=ticket.details,
                    timestamp=datetime.now(UTC),
                )
            else:
                async for event in self._finish_call(ticket, step, tests, finish, guard):
                    yield event
        self._check_handover_budget()  # e.g. a sub-agent child ran on the active fallback

    def _precheck(self, call: ToolCall) -> str | None:
        """Invalid arguments or a failed pre-condition, known before the user is asked."""
        reset = OUTSIDE_ROOT_ALLOWED.set(self.permissions.bypass)
        try:
            return self._tools.precheck(call)
        finally:
            OUTSIDE_ROOT_ALLOWED.reset(reset)

    async def _execute_all(self, tickets: list["_Ticket"]) -> None:
        """Runs the tools concurrently. `ToolRegistry.execute` turns a tool's own failure into
        a result, so one failing tool never touches the others. Anything that still escapes
        (a bug, cancellation) cancels and awaits every running tool, then propagates."""
        reset = OUTSIDE_ROOT_ALLOWED.set(self.permissions.bypass)
        try:
            if len(tickets) == 1:
                await self._execute_one(tickets[0])
                return
            tasks = [asyncio.ensure_future(self._execute_one(t)) for t in tickets]
            try:
                await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
        finally:
            OUTSIDE_ROOT_ALLOWED.reset(reset)

    async def _execute_one(self, ticket: "_Ticket") -> None:
        self._started_calls.add(ticket.call.id)  # from here on the call may have changed things
        started = perf_counter()
        ticket.outcome = await self._tools.execute(ticket.call)
        ticket.duration = perf_counter() - started

    async def _finish_call(
        self,
        ticket: "_Ticket",
        step: int,
        tests: TestGuard | None,
        finish: FinishCheck | None,
        guard: RepeatGuard | None,
    ) -> AsyncGenerator[Event]:
        """Output limit, harness notes, memory and hooks, then the result enters the history."""
        call, verdict, outcome = ticket.call, ticket.verdict, ticket.outcome
        assert outcome is not None
        result = outcome.result
        # Önce aracın kendi çıktısı kesilir; harness notları sonra eklenir. Böylece
        # `full_content` yalnız aracın tam metnidir ve notlar kesilip kaybolmaz.
        full_content: str | None = None
        limited: str | None = None
        layer = "output_limit"
        if self._layers.output_spill and self._root is not None:
            layer = "output_spill"
            try:
                limited = spill_output(result.content, self._root, call.id)
            except OSError:  # yazılamadı: ortayı kesmeye dönülür
                layer = "output_limit"
                limited = limit_output(result.content)
        elif self._layers.output_limit:
            limited = limit_output(result.content)
        if limited is not None:  # modele kesilmiş hâl gider, tam hâl kayıtta kalır
            full_content = result.content
            result = result.model_copy(update={"content": limited})
            yield HarnessIntervened(
                step=step,
                layer=layer,
                action="truncate",
                summary=f"{call.name} sonucu {grouped(len(full_content))} → "
                f"{grouped(len(limited))} karakter",
                call_id=call.id,
                timestamp=datetime.now(UTC),
            )
        seen = guard.observe(call, outcome.result) if guard is not None else None
        if verdict is None and seen is not None:  # same error again, other arguments
            verdict = seen
            yield HarnessIntervened(
                step=step,
                layer="loop_guard",
                action="warn",
                summary=f"{call.name} aynı hatayı art arda {seen.repeats}. kez verdi",
                call_id=call.id,
                timestamp=datetime.now(UTC),
            )
        if verdict is not None:  # uyarı: çağrı çalıştı, modele not düşülür
            note = verdict.message(call.name)
            content = f"{result.content}\n\n{note}"
            result = result.model_copy(update={"content": content})
        removed = tests.after(call) if tests is not None else None
        if removed is not None:  # eski testten doğrulama eksildi: modele sorulur
            if finish is not None:
                finish.guard_warned()
            content = f"{result.content}\n\n{removed.message()}"
            result = result.model_copy(update={"content": content})
            yield HarnessIntervened(
                step=step,
                layer="test_guard",
                action="warn",
                summary=f"{removed.path}: {len(removed.removed)} eski doğrulama",
                call_id=call.id,
                timestamp=datetime.now(UTC),
            )
        try:
            recalled = await self._recall(call.name, outcome.details, result.is_error)
        except MemoryUnavailable as exc:
            # Takılan/bozuk ctx her dosyada yeniden beklenmesin: katman kapanır.
            self._memory = None
            recalled = None
            yield HarnessIntervened(
                step=step,
                layer="memory",
                action="skip",
                summary=f"{exc} · hafıza bu oturumda kapatıldı",
                call_id=call.id,
                timestamp=datetime.now(UTC),
            )
        if recalled is not None:
            notes, recall_summary = recalled
            content = f"{result.content}\n\n{notes}"
            result = result.model_copy(update={"content": content})
            yield HarnessIntervened(
                step=step,
                layer="memory",
                action="recall",
                summary=recall_summary,
                call_id=call.id,
                timestamp=datetime.now(UTC),
            )
        if self._hooks is not None and not result.is_error:
            after = await self._hooks.post(call, result)
            for problem in after.problems:
                yield HarnessIntervened(
                    step=step,
                    layer="hooks",
                    action="skip",
                    summary=problem,
                    call_id=call.id,
                    timestamp=datetime.now(UTC),
                )
            if after.message:
                content = f"{result.content}\n\n[harness · hook]\n{after.message}"
                result = result.model_copy(update={"content": content})
                yield HarnessIntervened(
                    step=step,
                    layer="hooks",
                    action="warn",
                    summary=f"{call.name}: {short(after.message, 160)}",
                    call_id=call.id,
                    timestamp=datetime.now(UTC),
                )
        self.history.append(result)
        if finish is not None:
            finish.saw(call, result, outcome.details)
        if self._guide is not None:
            self._guide.saw(call, result, outcome.details)
            for item in self._guide.drain():  # e.g. the interview ended on this answer
                yield self._guide_event(step, item)
        yield ToolFinished(
            call=call,
            result=result,
            duration_seconds=ticket.duration,
            category=ticket.category,
            summary=ticket.summary,
            outcome=outcome.summary,
            details=outcome.details,
            full_content=full_content,
            timestamp=datetime.now(UTC),
        )


def part_event(step: int, update: PartUpdate) -> SubagentPart:
    return SubagentPart(step=step, **{f.name: getattr(update, f.name) for f in fields(update)})


class _WaitLog(list[Waited]):
    """`RetryingLLM.waits` that also tells a listener the moment a wait starts, so the agent can
    report it while the call is still waiting (the llm layer cannot import core)."""

    listener: Callable[[Waited], None] | None = None

    def append(self, wait: Waited) -> None:
        super().append(wait)
        if self.listener is not None:
            self.listener(wait)


@dataclass
class _Pumped[T]:
    """Result of a call run through `Agent._pump`."""

    value: T | None = None
    seconds: float = 0.0  # wall time of the call
    waited: float = 0.0  # of which retry backoff sleeps
    blocked: float = 0.0  # of which the consumer spent on the events (not the model's time)


@dataclass
class _Ticket:
    """One tool call of a step on its way to a result."""

    call: ToolCall
    category: ToolCategory | None
    summary: str
    verdict: GuardVerdict | None = None
    result: ToolResult | None = None  # settled without running (blocked, denied)
    label: str = ""  # ToolFinished.outcome of a settled call
    details: dict[str, Any] = field(default_factory=dict)  # ToolFinished.details of a settled call
    outcome: ToolOutcome | None = None  # set once the tool ran (or the question was answered)
    duration: float = 0.0


def _usage_note(usage: TokenUsage | None) -> str:
    if usage is None or usage.input_tokens is None:
        return ""
    return f" · {usage.input_tokens} girdi / {usage.output_tokens or 0} çıktı token"


def _limit_reason(error: UsageLimitError) -> str:
    reset = f" resets={error.resets_at.isoformat(timespec='seconds')}" if error.resets_at else ""
    return f"{error.kind}/{error.code}{reset}"


def _combined_limit(error: UsageLimitError, origin: Target, fallback: Target) -> UsageLimitError:
    """Quota refusal on the fallback: one structured error naming both leaders."""
    detail = (
        f"{error.detail} · devir: asıl lider {origin.label} yerine geçen yedek "
        f"{fallback.label} de kotayı doldurdu"
    )
    combined = UsageLimitError(
        error.kind,
        error.code,
        detail,
        provider=error.provider or fallback.provider,
        plan=error.plan,
        resets_at=error.resets_at,
        status=error.status,
    )
    combined.__cause__ = error
    return combined


def harness_fingerprint(system_prompt: str, tools: ToolRegistry) -> str:
    """Talimat + araç şemalarının özeti (sha256, ilk 16 hane). Proje bağlamı (AGENTS.md, hafıza)
    sonradan eklendiği için girmez: parmak izi depodan bağımsız, yalnız harness ayarını söyler."""
    blob = json.dumps(
        {"system": system_prompt, "tools": [spec.model_dump() for spec in tools.specs()]},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
