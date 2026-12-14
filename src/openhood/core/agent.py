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
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from uuid import uuid4

from openhood.core.anatomy import Anatomy
from openhood.core.checkpoints import Checkpoints, CheckpointUnavailable
from openhood.core.code_blocks import extract_code_blocks, save_code_blocks
from openhood.core.context import grouped, limit_output, spill_output
from openhood.core.events import (
    CodeBlocksSaved,
    ContextAssembled,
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
    TaskFinished,
    TaskStarted,
    ToolFinished,
    ToolStarted,
)
from openhood.core.finish_check import FinishCheck
from openhood.core.finish_check import note as finish_note
from openhood.core.guards import RepeatGuard, TestGuard
from openhood.core.history import cancelled_result, close_open_calls, open_calls
from openhood.core.hooks import HookRunner, Hooks, load_hooks
from openhood.core.instructions import Instructions, Section, project_section
from openhood.core.permissions import Decision, PermissionManager
from openhood.core.project_context import CtxMemory, MemoryUnavailable, load_instructions
from openhood.core.prompt_refine import RefineFailed, refine, should_refine, unchanged
from openhood.core.pruning import ContextPruner
from openhood.core.router import Phase, RoutingPolicy, has_edited
from openhood.core.tool_call_fallback import recover_tool_calls
from openhood.llm import pricing
from openhood.llm.base import (
    NO_TOOL_CALLS,
    ContextOverflowError,
    LLMClient,
    LLMError,
    StreamingLLMClient,
    is_context_overflow,
)
from openhood.llm.providers import PROVIDERS, Provider
from openhood.messages import (
    AssistantMessage,
    ImageAttachment,
    Message,
    ReasoningDelta,
    SystemMessage,
    TokenUsage,
    ToolResult,
    UserMessage,
)
from openhood.tools.ask_user import answered, question_of
from openhood.tools.base import OUTSIDE_ROOT_ALLOWED, ToolOutcome, ToolRegistry, short
from openhood.tools.skill import SkillTool, skill_index

# Hafızanın "dosyaya dokununca hatırlat" kancası hangi araçlarda çalışır (ctx'in araç adlarıyla).
_RECALL_TOOLS = {"read_file": "Read", "edit_file": "Edit", "write_file": "Write"}


# Adım sınırına gelince modele verilen son not: tur sessizce bitmesin, kapanış raporu yazsın.
STEP_LIMIT_NOTE = (
    "Adım sınırı doldu; araç çağrısı yapmadan kullanıcıya son raporu yaz: "
    "ne yapıldı, ne kaldı, nasıl doğrulandı, ne doğrulanmadı."
)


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
        router: RoutingPolicy | None = None,
        llm_factory: Callable[[Provider, str, str | None], LLMClient] | None = None,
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

        router: adım başına model yönlendirmesi (core/router.py); verilmezse (varsayılan)
        bugünkü davranış birebir korunur. `llm_factory` de verilmeden tek başına hiçbir
        şey yapmaz (yeni bir LLMClient kuracak yolu yok).

        llm_factory: router yeni bir model isteyince `LLMClient` kuran geri çağırım
        (sağlayıcı/anahtar okuma mantığı core'a sızmasın diye `cli` katmanından geçirilir).
        """
        if anatomy is not None and anatomy.save_code_blocks and root is None:
            raise ValueError("Kod bloklarını kaydeden anatomi bir çalışma dizini (root) ister.")
        self._model_label = model_label
        self._provider = provider
        self._anatomy = anatomy
        self._root = root
        self._effort = effort
        self._llm: LLMClient = llm
        self._router: RoutingPolicy | None = router
        self._llm_factory: Callable[[Provider, str, str | None], LLMClient] | None = llm_factory
        self._last_context_tokens = 0
        self._tools = tools
        self.permissions = permissions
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
        # Bir sonraki adımın başına eklenecek araya girişler (metin, görseller). Ön yüz
        # `steer()` ile doldurur; tur biterse ön yüzün sırasına kalır (burada tutulmaz).
        self._steering: list[tuple[str, tuple[ImageAttachment, ...]]] = []
        # Bir sonraki görevin başına eklenecek harness notları (ör. "kullanıcı geri aldı").
        # Görev metnine girer: kayıtta görünür, oturuma devam edilince de geçmişte kalır.
        self.notes: list[str] = []

    @property
    def prepared(self) -> bool:
        """Proje bölümleri (AGENTS.md, hafıza, skill'ler) talimata eklendi mi (ilk görevde)."""
        return self._prepared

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
            index = skill_index(tool.skills)
            if index:
                blocks.append(Section(kind="skills", name="skills", source="skills", text=index))
                names = ", ".join(s.name for s in tool.skills.skills)
                yield HarnessIntervened(
                    step=0,
                    layer="skills",
                    action="inject",
                    summary=f"{len(tool.skills.skills)} skill listelendi: {short(names, 120)}",
                    timestamp=now(UTC),
                )
        if blocks and isinstance(self.history[0], SystemMessage):
            self.instructions = self.instructions.add(*blocks)
            self.history[0] = SystemMessage(text=self.instructions.text())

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
        return f"[harness · hafıza]\n{notes}", f"{path} → {count} not"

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
        request = task
        refined: tuple[str, str] | None = None  # prompt_refine kaydı: (eylem, özet)
        if self._layers.prompt_refine and should_refine(task):
            try:
                refinement = await refine(self._llm, task, self.history[1:])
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
        if self.notes:
            task = "\n\n".join([*self.notes, task])
            self.notes.clear()
        self.history[:] = close_open_calls(self.history)  # yarıda kalan tur geçmişi bozmasın
        self.history.append(UserMessage(text=task, images=tuple(images)))
        guard = RepeatGuard() if self._anatomy and self._anatomy.loop_guard else None
        tests = TestGuard(self._root) if self._layers.test_guard and self._root else None
        pruner = ContextPruner() if self._layers.context_prune else None
        finish = (
            FinishCheck(can_run_commands=any(s.name == "bash" for s in self._tools.specs()))
            if self._layers.finish_check
            else None
        )
        started = perf_counter()
        step = 0
        # Proje bölümleri TaskStarted'dan önce kurulur ki tur kaydı modele giden talimatın
        # tamamını söylesin; müdahale olayları ve olası hata yine turun içinde gelir.
        prepared: list[HarnessIntervened] = []
        prepare_error: Exception | None = None
        if not self._prepared:  # yalnız ilk görevde: talimat bir kez kurulur
            self._prepared = True
            try:
                prepared = [note async for note in self._add_project_context()]
            except Exception as exc:
                prepare_error = exc
        yield TaskStarted(
            task=task,
            images=tuple(images),
            provider=self._provider,
            model=self._model_label,
            effort=self._effort,
            anatomy=self._anatomy,
            root=str(self._root) if self._root else None,
            fingerprint=self.fingerprint,
            request=request if chosen != request else None,
            instructions=self.instructions.summary(),
            timestamp=datetime.now(UTC),
        )
        if self._checkpoints is not None and self._checkpoints.broken is None:
            try:
                tree = await asyncio.to_thread(self._checkpoints.save, request)
            except CheckpointUnavailable as exc:
                action, summary = "skip", f"geri alma bu oturumda kapalı: {exc}"
            else:
                action, summary = "save", f"tur öncesi görüntü {tree[:8]}"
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
        try:
            if prepare_error is not None:
                raise prepare_error
            for note in prepared:
                yield note
            for step in range(1, self._max_steps + 1):
                # Araya giren mesajlar model çağrılmadan önce geçmişe girer: adım sınırı,
                # araç sonuçlarının tamamlandığı ve geçmişin tutarlı olduğu tek andır.
                while self._steering:
                    text, images = self._steering.pop(0)
                    self.history.append(UserMessage(text=text, images=images))
                    yield Steered(step=step, text=text, images=images, timestamp=datetime.now(UTC))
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
                router, llm_factory = self._router, self._llm_factory
                if router is not None and llm_factory is not None:
                    provider_obj = PROVIDERS.get(self._provider or "")
                    if provider_obj is not None:
                        phase: Phase = "düzenleme" if has_edited(self.history) else "keşif"
                        choice = router(step, phase, self._last_context_tokens, provider_obj)
                        if choice is not None and (choice.provider, choice.model) != (
                            self._provider,
                            self._model_label,
                        ):
                            old_model = self._model_label
                            self._llm = llm_factory(provider_obj, choice.model, choice.effort)
                            self._provider = choice.provider
                            self._model_label = choice.model
                            if choice.effort is not None:
                                self._effort = choice.effort
                            yield HarnessIntervened(
                                step=step,
                                layer="router",
                                action="switch",
                                summary=f"{phase}: {old_model} -> {choice.model}",
                                timestamp=datetime.now(UTC),
                            )
                overflow_retried = False
                while True:
                    messages = tuple(self.history)
                    specs = tuple(self._tools.specs())
                    yield ContextAssembled(
                        step=step, messages=messages, tools=specs, timestamp=datetime.now(UTC)
                    )
                    yield ModelStarted(step=step, timestamp=datetime.now(UTC))
                    model_started = perf_counter()
                    consumer_seconds = 0.0
                    try:
                        if isinstance(self._llm, StreamingLLMClient):
                            reply: AssistantMessage | None = None
                            async with aclosing(self._llm.stream(messages, specs)) as parts:
                                async for part in parts:
                                    if isinstance(part, AssistantMessage):
                                        reply = part
                                        break
                                    if part.text:
                                        paused = perf_counter()
                                        now = datetime.now(UTC)
                                        if isinstance(part, ReasoningDelta):
                                            yield ModelReasoningDelta(
                                                step=step, text=part.text, timestamp=now
                                            )
                                        else:
                                            yield ModelTextDelta(
                                                step=step, text=part.text, timestamp=now
                                            )
                                        consumer_seconds += perf_counter() - paused
                            if reply is None:
                                raise RuntimeError("Model akışı tamamlanmış yanıt vermeden bitti.")
                        else:
                            reply = await self._llm.complete(messages, specs)
                    except LLMError as exc:
                        if isinstance(exc, ContextOverflowError) or not is_context_overflow(exc):
                            raise
                        # Bağlam pencereye sığmadı: budama açıksa bir kez budanıp yeniden denenir.
                        forced = (
                            None
                            if overflow_retried or pruner is None
                            else pruner.force(self.history)
                        )
                        if forced is None:
                            raise ContextOverflowError(exc) from exc
                        overflow_retried = True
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
                model_duration = perf_counter() - model_started - consumer_seconds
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
                    cost_usd=pricing.cost_usd(self._provider, self._model_label, reply.usage),
                    provider=self._provider,
                    model=self._model_label,
                    timestamp=datetime.now(UTC),
                )

                calls = reply.tool_calls
                if not calls and self._layers.tool_call_fallback:
                    recovered = recover_tool_calls(reply.text, self._tools)
                    if recovered:
                        calls = recovered
                        # results need a preceding assistant message that names the calls
                        self.history[-1] = reply.model_copy(update={"tool_calls": tuple(recovered)})
                        yield HarnessIntervened(
                            step=step,
                            layer="tool_call_fallback",
                            action="recover",
                            summary="metne yazılmış araç çağrısı yakalandı: "
                            + ", ".join(c.name for c in recovered),
                            timestamp=datetime.now(UTC),
                        )

                if not calls:
                    missing = finish.check(reply.text) if finish is not None else None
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
                    if self._anatomy and self._anatomy.save_code_blocks and self._root:
                        blocks, unnamed = extract_code_blocks(reply.text)
                        saved, rejected = save_code_blocks(blocks, self._root)
                        yield CodeBlocksSaved(
                            step=step,
                            saved=tuple(saved),
                            rejected=tuple(rejected),
                            unnamed=unnamed,
                            timestamp=datetime.now(UTC),
                        )
                    yield TaskFinished(
                        reason="done",
                        steps=step,
                        duration_seconds=perf_counter() - started,
                        timestamp=datetime.now(UTC),
                    )
                    return

                for call in calls:
                    category, summary = self._tools.describe(call)
                    verdict = guard.check(call) if guard else None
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
                        result = ToolResult(
                            tool_call_id=call.id, content=verdict.message(call.name), is_error=True
                        )
                        self.history.append(result)
                        yield ToolFinished(
                            call=call,
                            result=result,
                            duration_seconds=0.0,
                            category=category,
                            summary=summary,
                            outcome="takılma: çalıştırılmadı",
                            timestamp=datetime.now(UTC),
                        )
                        continue
                    if self._hooks is not None:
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
                            result = ToolResult(
                                tool_call_id=call.id,
                                content=f"Kanca çağrıyı engelledi: {gate.message}",
                                is_error=True,
                            )
                            self.history.append(result)
                            yield HarnessIntervened(
                                step=step,
                                layer="hooks",
                                action="block",
                                summary=f"{call.name}: {short(gate.message, 160)}",
                                call_id=call.id,
                                timestamp=datetime.now(UTC),
                            )
                            yield ToolFinished(
                                call=call,
                                result=result,
                                duration_seconds=0.0,
                                category=category,
                                summary=summary,
                                outcome="kanca engelledi",
                                timestamp=datetime.now(UTC),
                            )
                            continue
                    decision = self.permissions.decide(call)
                    if decision is Decision.ASK:
                        answer = yield PermissionRequested(
                            call=call, summary=summary, timestamp=datetime.now(UTC)
                        )
                        decision = Decision.ALLOW if answer else Decision.DENY
                    if decision is Decision.DENY:
                        result = ToolResult(
                            tool_call_id=call.id,
                            content="İzin verilmedi, araç çalıştırılmadı.",
                            is_error=True,
                        )
                        self.history.append(result)
                        yield ToolFinished(
                            call=call,
                            result=result,
                            duration_seconds=0.0,
                            category=category,
                            summary=summary,
                            outcome="izin verilmedi",
                            timestamp=datetime.now(UTC),
                        )
                        continue
                    yield ToolStarted(
                        call=call, category=category, summary=summary, timestamp=datetime.now(UTC)
                    )
                    if tests is not None:
                        tests.before(call)
                    tool_started = perf_counter()
                    asked = question_of(call) if self._tools.get(call.name) else None
                    if asked is not None:  # soruyu ön yüz sorar, cevabı asend ile verir
                        reply_text = yield QuestionAsked(
                            step=step,
                            call_id=call.id,
                            question=asked.question,
                            options=tuple(asked.options),
                            timestamp=datetime.now(UTC),
                        )
                        given = answered(asked, reply_text if isinstance(reply_text, str) else None)
                        outcome = ToolOutcome(
                            result=ToolResult(tool_call_id=call.id, content=given.content),
                            summary=given.summary,
                            details=given.details,
                        )
                    else:
                        reset = OUTSIDE_ROOT_ALLOWED.set(self.permissions.bypass)
                        try:
                            outcome = await self._tools.execute(call)
                        finally:
                            OUTSIDE_ROOT_ALLOWED.reset(reset)
                    tool_duration = perf_counter() - tool_started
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
                            content = f"{result.content}\n\n[harness · kanca]\n{after.message}"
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
                    yield ToolFinished(
                        call=call,
                        result=result,
                        duration_seconds=tool_duration,
                        category=category,
                        summary=summary,
                        outcome=outcome.summary,
                        details=outcome.details,
                        full_content=full_content,
                        timestamp=datetime.now(UTC),
                    )

            # Adım sınırı: tur sessizce bitmesin. Araçsız son bir çağrı kapanış raporu yazar;
            # kullanıcı "noldu" diye sormak zorunda kalmaz. Adım numarası son iş adımıdır.
            self.history.append(UserMessage(text=STEP_LIMIT_NOTE))
            yield HarnessIntervened(
                step=step,
                layer="step_limit",
                action="warn",
                summary=STEP_LIMIT_NOTE,
                timestamp=datetime.now(UTC),
            )
            messages = tuple(self.history)
            # Geçmiş araç çağrısı taşıdığı için şemalar yine gider (Anthropic `tools` ister,
            # önbellek öneki bozulmaz); adaptör `tool_choice: none` ekler.
            specs = tuple(self._tools.specs())
            yield ContextAssembled(
                step=step, messages=messages, tools=specs, timestamp=datetime.now(UTC)
            )
            yield ModelStarted(step=step, timestamp=datetime.now(UTC))
            final_started = perf_counter()
            no_tools = NO_TOOL_CALLS.set(True)
            try:
                closing = cast(LLMClient, self._llm)  # akış daraltmasından kurtulur
                final = await closing.complete(messages, specs)
            except LLMError as exc:
                if isinstance(exc, ContextOverflowError) or not is_context_overflow(exc):
                    raise
                raise ContextOverflowError(exc) from exc
            finally:
                NO_TOOL_CALLS.reset(no_tools)
            # Model yine de çağrı üretirse yalnız metni rapor sayılır.
            final = final.model_copy(update={"tool_calls": ()})
            self.history.append(final)
            yield ModelReplied(
                step=step,
                text=final.text,
                usage=final.usage,
                duration_seconds=perf_counter() - final_started,
                cost_usd=pricing.cost_usd(self._provider, self._model_label, final.usage),
                provider=self._provider,
                model=self._model_label,
                timestamp=datetime.now(UTC),
            )
        except asyncio.CancelledError:
            # Sonuçsuz kalan araç çağrıları "iptal edildi" olur: oturum aynı geçmişle sürebilsin.
            for call in open_calls(self.history):
                result = cancelled_result(call)
                self.history.append(result)
                category, summary = self._tools.describe(call)
                yield ToolFinished(
                    call=call,
                    result=result,
                    duration_seconds=0.0,
                    category=category,
                    summary=summary,
                    outcome="iptal edildi",
                    timestamp=datetime.now(UTC),
                )
            yield TaskFinished(
                reason="cancelled",
                steps=step,
                duration_seconds=perf_counter() - started,
                timestamp=datetime.now(UTC),
            )
            raise
        except Exception as exc:
            yield TaskFinished(
                reason="error",
                steps=step,
                error=str(exc),
                duration_seconds=perf_counter() - started,
                timestamp=datetime.now(UTC),
            )
            raise
        finally:
            # Tura sığmayan araya girişler burada kalmaz: onları sıradaki tur yapar ön yüz.
            self._steering.clear()

        yield TaskFinished(
            reason="step_limit",
            steps=step,
            duration_seconds=perf_counter() - started,
            timestamp=datetime.now(UTC),
        )


def _usage_note(usage: TokenUsage | None) -> str:
    if usage is None or usage.input_tokens is None:
        return ""
    return f" · {usage.input_tokens} girdi / {usage.output_tokens or 0} çıktı token"


def harness_fingerprint(system_prompt: str, tools: ToolRegistry) -> str:
    """Talimat + araç şemalarının özeti (sha256, ilk 16 hane). Proje bağlamı (AGENTS.md, hafıza)
    sonradan eklendiği için girmez: parmak izi depodan bağımsız, yalnız harness ayarını söyler."""
    blob = json.dumps(
        {"system": system_prompt, "tools": [spec.model_dump() for spec in tools.specs()]},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
