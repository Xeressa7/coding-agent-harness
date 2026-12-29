# Alt ajan araştırması #3 — Gemini CLI ve Qwen Code (delegasyon mekaniği)

Durum: tamamlandı. Tarih: 2026-12-28.
Kaynak kod: yerel shallow clone, `~/.hermes/cache/scratch/research/gemini-cli` ve `.../qwen-code`.
Alıntılar İngilizce orijinal, değerlendirme Türkçe.

## 0. Sürümler ve commit'ler

| Repo | Commit | Sürüm | Tarih (git log -1) |
|---|---|---|---|
| google-gemini/gemini-cli | `65067659da4db7a7f354379b7aa118b3cf2b749a` | `0.76.0-nightly.20261215.ga637190d5` (kök `package.json`) | 2026-12-23 `fix(core): prevent out-of-workspace shell file reads without confirmation (#31036)` |
| QwenLM/qwen-code | `46f44cd2d48bad7126fa37e0cdba0dc94b872423` | `0.32.0` (kök `package.json`) | 2026-12-28 18:02:55 +0000 `feat(serve): trace Inbox Agent decisions and execution by event number (#22892)` |

URL şablonu: `https://github.com/google-gemini/gemini-cli/blob/65067659da4db7a7f354379b7aa118b3cf2b749a/<path>` ve
`https://github.com/QwenLM/qwen-code/blob/46f44cd2d48bad7126fa37e0cdba0dc94b872423/<path>`.

ASLA okumadığım / doğrulamadığım bir şey iddia edilmedi; aşağıdaki tüm satır numaraları bu commit'lerdeki dosyalardan.

İki repo ilişkisi: qwen-code gemini-cli'nin çatalı (lisans başlıkları `Copyright 2025/2026 Qwen`), ama alt ajan katmanı
çataldan sonra ciddi ölçüde ayrışmış. Gemini'de "local/remote subagent" temel primitifi var; Qwen'de aynı temel
üzerine fork (bağlam paylaşımı), background subagent + notification, resume/mesajlaşma, team, workflow, arena,
farklı approval modları, sandbox'lı worktree izolasyonu eklenmiş. Aşağıda önce Gemini, sonra "farklar / eklenenler" olarak Qwen.

---

## 1. Gemini CLI — alt ajanlar var (varsayılan açık)

### 1.1 Alt ajan nedir, nasıl çağrılır

`docs/core/subagents.md:8-22`:

> "Subagents are "specialists" that the main Gemini agent can hire for a specific job.
> - **Focused context:** Each subagent has its own system prompt and persona.
> - **Specialized tools:** Subagents can have a restricted or specialized set of tools.
> - **Independent context window:** Interactions with a subagent happen in a separate context loop, which saves tokens in your main conversation history.
>
> Subagents are exposed to the main agent as a tool of the same name. When the main agent calls the tool, it delegates the task to the subagent. Once the subagent completes its task, it reports back to the main agent with its findings."

Tek araç: `invoke_agent` (`packages/core/src/tools/tool-names.ts:191` → `export const AGENT_TOOL_NAME = 'invoke_agent';`).
Parametreler `agent_name` + `prompt` (`packages/core/src/agents/agent-tool.ts:43-77`). `prompt` açıklaması (satır 67-70) —
bağlam aktarımının tek sözleşmesi burada, sistem prompt'unda değil:

> "The COMPLETE query to send the subagent. MUST be comprehensive and detailed. Include all context, background, questions, and expected output format. Do NOT send brief or incomplete instructions."

Araç `Kind.Agent` (agent-tool.ts:58); çıktı markdown, ilerleme canlı akıyor (`canUpdateOutput: true`).

Kullanım yolları (`docs/core/subagents.md:26-50`): otomatik delegasyon (sistem prompt'u açıkça söylüyor) veya `@isim`
önekiyle zorlama: "the CLI injects a system note that nudges the primary model to use that specific subagent tool immediately."

### 1.2 Sistem prompt'undaki delegasyon yönergesi (birebir)

`packages/core/src/prompts/snippets.ts:273-312` (`renderSubAgents`), sistem prompt'una `# Available Sub-Agents` olarak girer; alt ajanlar `<available_subagents><subagent><name/><description/></subagent>...` XML'i ile listelenir (satır 275-282).

> "Sub-agents are specialized expert agents. You can invoke them using the invoke_agent tool by passing their name to the `agent_name` parameter. You MUST delegate tasks to the sub-agent with the most relevant expertise." (287)

> "### Strategic Orchestration & Delegation
> Operate as a **strategic orchestrator**. Your own context window is your most precious resource. Every turn you take adds to the permanent session history. To keep the session fast and efficient, use sub-agents to "compress" complex or repetitive work." (290)

> "When you delegate, the sub-agent's entire execution is consolidated into a single summary in your history, keeping your main loop lean." (292)

> "**Concurrency Safety and Mandate:** You should NEVER run multiple subagents in a single turn if their abilities mutate the same files or resources. This is to prevent race conditions and ensure that the workspace is in a consistent state. Only run multiple subagents in parallel when their tasks are independent (e.g., multiple concurrent research or read-only tasks) or if parallel execution is explicitly requested by the user." (294)

> "**High-Impact Delegation Candidates:**
> - **Repetitive Batch Tasks:** Tasks involving more than 3 files or repeated steps (e.g., "Add license headers to all files in src/", "Fix all lint errors in the project").
> - **High-Volume Output:** Commands or tools expected to return large amounts of data (e.g., verbose builds, exhaustive file searches).
> - **Speculative Research:** Investigations that require many "trial and error" steps before a clear path is found." (296-299)

> "**Assertive Action:** Continue to handle "surgical" tasks directly—simple reads, single-file edits, or direct questions that can be resolved in 1-2 turns. Delegation is an efficiency tool, not a way to avoid direct action when it is the fastest path." (301)

> "Remember that the closest relevant sub-agent should still be used even if its expertise is broader than the given task." (307)
> "A license-agent -> Should be used for a range of tasks, including reading, validating, and updating licenses and headers. A test-fixing-agent -> Should be used both for fixing tests as well as investigating test failures." (309-311)

Ayrıca ana prompt'un "Research" adımında (`snippets.ts:748`) alt ajan ilk keşif mekanizması olarak öneriliyor:
"Use specialized sub-agents (e.g., `codebase_investigator`) as the primary mechanism for initial discovery when the task involves **complex refactoring, codebase exploration or system-wide analysis**."
Legacy sürüm daha da güçlü (`snippets.legacy.ts:210`, `:569`): "You MUST always delegate tasks to the sub-agent with the relevant expertise, if one is available."; "your **first and primary action** must be to delegate to the 'codebase_investigator' agent".

Tasarım notu: yeni prompt'ta "MUST" yerine "MUST delegate ... to the most relevant expertise" + net negatif eşik (surgical, 1-2 tur) konmuş — modelin her işi delegate etmesini değil, bağlam maliyeti yüksek işleri devretmesini hedefliyor.

### 1.3 Yerleşik ve özel alt ajanlar (ajan tanım dosyaları)

Yerleşikler:
- `codebase_investigator` (`packages/core/src/agents/codebase-investigator.ts:66-125`): read-only araçlar (ls, read_file, glob, grep), `maxTurns: 50`, `maxTimeMinutes: 10`, temperature 0.1, HIGH thinking, yapılandırılmış JSON rapor (`CodebaseInvestigationReportSchema`). Girdi `objective`: "A comprehensive and detailed description of the user's ultimate goal. You must include original user's objective as well as questions and any extra context..." (79-80).
- `cli_help` (`cli-help-agent.ts:29-89`): sadece `GetInternalDocsTool`, `maxTurns: 10`, 3 dk.
- `generalist` (`generalist-agent.ts`): "uses the inherited tool access ... Useful for executing broad, resource-heavy subtasks in an isolated conversation" (`docs/core/subagents.md:88-106`). Tanımı (satır 28-35): "A general-purpose AI agent with access to all tools. Highly recommended for tasks that are turn-intensive or involve processing large amounts of data. Use this to keep the main session history lean and efficient." Plan modunda description metni değişir (31-34) — description dinamik olabiliyor. Prompt: ana prompt'un aynısı ama `resolveSubAgent` sonrası `getCoreSystemPrompt(context.config, /*userMemory=*/ undefined, /*interactiveOverride=*/ false, /*topicUpdateNarrationOverride=*/ false)` → **kullanıcı hafızası (GEMINI.md) yok**, non-interactive (62-71). `model: 'inherit'`, `maxTurns: 20`, 10 dk (73-76). Query şablonu sadece `'${request}'` — ebeveyn geçmişi yok.
- `browser_agent` (opsiyonel, `docs/core/subagents.md:108-311`): Chrome DevTools MCP üzerinden tarayıcı; `allowedDomains`, `maxActionsPerTask` (100), `confirmSensitiveActions`, `blockFileUploads`. Politika: `fill`/`fill_form` her zaman kullanıcı onayı ister.

Özel ajanlar: `.gemini/agents/*.md` (proje, ekip) veya `~/.gemini/agents/*.md` (kullanıcı); ayrıca extension'lar paketleyebilir. YAML frontmatter + gövde = system prompt (`docs/core/subagents.md:318-373`). Alanlar:

| Alan | Not |
|---|---|
| `name`, `description` | description "is visible to the main agent to help it decide when to call this subagent" (365) |
| `kind` | `local` (varsayılan) / `remote` (A2A) |
| `tools` | araç adları, `*`, `mcp_*`, `mcp_server_*` joker; **atlanırsa ebeveyndeki tüm araçları miras alır** (367) |
| `mcpServers` | yalnız bu ajana özel satır içi MCP sunucuları |
| `model` | varsayılan `inherit` (ana oturum modeli) |
| `temperature` | varsayılan 1 |
| `max_turns` | varsayılan 30; `types.ts:51` `DEFAULT_MAX_TURNS = 30` |
| `timeout_mins` | varsayılan 10; `types.ts:56` `DEFAULT_MAX_TIME_MINUTES = 10` |

`settings.json`: `agents.overrides.<name>` (enabled, runConfig.maxTurns/maxTimeMinutes, modelConfig), `modelConfigs.overrides[].match.overrideScope` ile ajana özel model/generateContentConfig; `experimental.enableAgents: false` ile tamamen kapatma; `/agents` interaktif yönetim.

Bir gerçek kullanım örneği: repo kendi botu için `tools/gemini-cli-bot/.gemini/agents/WORKER.md` ile `worker` ajanı tanımlıyor:
"General purpose agent for any tasks that need a scoped context window." Gövdesinde "Stick strictly to the task described in your prompt. You MUST ONLY perform a **single, specific task** as instructed by the Orchestrator. Do not attempt to fix unrelated bugs or perform 'drive-by' refactoring." ve "you MUST use the **'memory' skill** ... You are STRICTLY FORBIDDEN from updating this file; you must only report your findings to the Orchestrator."

### 1.4 Bağlam aktarımı ve izolasyon (kod)

`LocalAgentExecutor.runInternal` (`packages/core/src/agents/local-executor.ts:626-740`):
- İlk kullanıcı mesajı yalnızca üç parçadan oluşur (728-740): `environmentMemory` (GEMINI.md proje/extension bağlamı; `<loaded_context><project_context>...`), o an bekleyen kullanıcı ipuçları (`user_steering`, 712-717), ve `query` (ajanın `promptConfig.query` şablonundan türetilir; varsayılan `DEFAULT_QUERY_STRING`).
- `environmentMemory` tanımı `config.ts:2649-2669`: `getSessionMemory()` → `<extension_context>` + `<project_context>`; alt ajan extension belleğini `includeExtensionContext: false` ile kapatabilir (722-726).
- **Ebeveyn konuşma geçmişi yoktur.** Alt ajan yalnız ajan tanımının sistem prompt'unu + yukarıdaki ilk mesajı ve kendi tur geçmişini görür.
- Ebeveyne dönen şey: `local-invocation.ts:338-347`:
  `Subagent '<name>' finished.\nTermination Reason: <GOAL|MAX_TURNS|TIMEOUT|ERROR...>\nResult:\n<result>` (+ erken bitiş yönlendirmesi). Yani tüm ara turlar, düşünceler ve araç çıktıları ebeveyn bağlamına **hiç girmez**; tek bir özet metin girer. UI tarafında `SubagentProgress` (thought/tool_call listesi, `MAX_RECENT_ACTIVITY`) ayrı akar.
- Parent oturum kimliği korunur: `local-executor.ts:170` `parentSessionId: this.context.parentSessionId || this.context.promptId` ("Always preserve the main agent session ID"); kayıt/telemetri alt oturumu ebeveyn altında ayrı transcript olarak tutar (`Docs` değil; `services/usageAggregator.ts:281` "Subagent recordings live one directory level under chats/<parentSessionId>/*.jsonl").
- Her alt ajan çalışması sonunda kaç tur/süre ile bittiği metadata olarak yazılır (`local-executor.ts:1020-1028`: terminateReason, turnCount, durationMs) ve `getTruncatedSummary` ile kırpılmış oturum özeti kaydedilir (871, 920, 975).

### 1.5 Bitiş protokolü, limitler, toparlanma

- Alt ajan `complete_task` çağırmadan duramaz: araç tanımı (`packages/core/src/tools/complete-task.ts:38-44`, alt ajan kaydı `local-executor.ts:303-309`): "Call this tool to submit your final findings and complete the task. This is the ONLY way to finish." `result` alanı: "Your final results or findings to return to the orchestrator. Ensure this is comprehensive and follows any formatting requested in your instructions." Çıktı şeması tanımlıysa (zod → JSON schema) yapılandırılmış çıktı zorunlu (`complete-task.ts:53-82`); `generalist` `{response: string}` döner (`generalist-agent.ts:14-16`).
- Limit tetiklendiğinde (MAX_TURNS / TIMEOUT / ERROR) düz kesmek yerine **kurtarma turu** atılır: `executeFinalWarningTurn` (`local-executor.ts:815-865`, çağrı 823, 905, 961). Model son bir kez "bitir ve `complete_task` ile raporla" diye uyarılır; başarılıysa `terminateReason = GOAL`, sonuç kurtarılır. Kullanıcı onayı beklenirken süre sayacı durur (646-652 `deadlineTimer.pause()`), yani onay beklemek zaman aşımını yemez.
- Sonsuz döngü koruması: ebeveyn `LocalAgentExecutor.create` içinde `tool.kind === Kind.Agent` olan araçlar hiç kaydedilmez (`local-executor.ts:224-238`): "Check if the tool is an agent tool to prevent recursion. We do not allow agents to call other agents." `*` joker verilse bile (docs:392-394). Yani **tek seviye** delegasyon.
- Sıkıştırma: her tur öncesi `tryCompressChat` (`local-executor.ts:361-383`, 1046+), eşik `getCompressionThreshold() * tokenLimit(model)`; `ChatCompressionService`; sıkıştırma başarısız olursa içerik kırpma (`COMPRESSION_FAILED_INFLATED_TOKEN_COUNT` tekrar denemeyi engeller 1098-1125).
- Kullanıcı ipuçları (`user_steering`) ve arka plan tamamlanmaları alt ajanın turları arasına enjekte edilir (713-735, 783-800); remote ajanlara `withUserHints` ile prompt'a eklenir (agent-tool.ts:245-281).

### 1.6 Araç izolasyonu, izinler, politika

- Her alt ajan kendi `ToolRegistry`, `PromptRegistry`, `ResourceRegistry`'sini alır (`local-executor.ts:201-207`); araç nesneleri `tool.clone(subagentMessageBus)` ile klonlanır (235-237). `subagentMessageBus = parentMessageBus.derive(definition.name)` (199) — onay istekleri hangi alt ajanın istediğini taşır.
- `tools` verilmişse yalnız onlar; verilmemişse ebeveynin tüm araçları kaydedilir (293-298). Satır içi MCP sunucuları yalnız o ajana ayrı registry'ye kaydedilir (209-220); çalışma sonunda global MCP'den bu registry'ler geri sökülür (805-812).
- Politika motoru: `docs/reference/policy-engine.md:504-528` — "When the main agent invokes a subagent ... the Policy Engine automatically treats the target `agent_name` as a virtual tool alias for rule matching." Yani `[[rule]] toolName = "codebase_investigator" decision = "deny"`. Ayrıca "who is calling" için `subagent` alanı (TOML rule'da `subagent = "pr-creator"`; policy-engine.ts:195-206, 977-980). Doküman: "To create rules based on **who** is calling a tool, use the `subagent` field instead."
- Alt ajana özel politika örneği (`docs/core/subagents.md:452-462`): `subagent = "pr-creator"`, `action="allow"`, `toolName="run_shell_command"`, `commandPrefix="git push"`. Kural yalnız o alt ajanın adıyla eşleşir.
- `AgentRegistry` dinamik politika kuralı üretir (`registry.ts:42` `DYNAMIC_RULE_SOURCE = 'AgentRegistry (Dynamic)'`, 432 `PolicyDecision.ASK_USER`) ve onaylanan/reddedilen ajanlar `acknowledgedAgents.ts` ile proje yoluna göre hatırlanır.

### 1.7 Paralellik ve arka plan

- Gemini'de alt ajanlar **senkron** çalışır; background subagent yok (agents/ içinde background altyapısı yok; `background` yalnız shell aracında: `tools/shellBackgroundTools.ts`).
- Birden çok `invoke_agent` çağrısı aynı yanıtta gelirse scheduler bunları eşzamanlı yürütür: `scheduler/scheduler.ts:391` `getToolCallGroupIds(..., (request) => toolRegistry.getTool(request.name)?.kind === Kind.Agent)`; 545-555 "If the first tool is parallelizable, batch all contiguous parallelizable tools"; 568/588 `Promise.all`. `utils/tool-utils.ts:29-41`: `isParallelizable` yalnız `update_topic` ve düzenleme araçlarını hariç tutar; `wait_for_previous: true` verilirse seriye zorlar. Yani `Kind.Agent` paralelizable.
- Eşzamanlılık sınırı (maks. eşzamanlı alt ajan sayısı) bu repoda tanımlı değil; ayrı grup kimliği verilir (`groupId`) ama kota yok gibi. Yazma çakışmasına karşı koruma **prompt kuralı** ("NEVER run multiple subagents ... if their abilities mutate the same files").
- Checkpoint'ler (`docs/cli/checkpointing.md`): dosya değiştiren her araç onayında `~/.gemini/history/<project_hash>` gölge git deposuna snapshot + tüm konuşma geçmişi + araç çağrısı kaydedilir; `/restore` dosyaları ve konuşmayı geri alıp çağrıyı yeniden önerir. Varsayılan kapalı. Subagent'a özel checkpoint dokümantasyonu yok. Git worktrees deneysel olarak **oturum başına** (`docs/cli/git-worktrees.md`), alt ajan başına değil.

### 1.8 Model yönlendirme, maliyet, muhasebe

- Ajan başına model: frontmatter `model` (`inherit` varsayılan) veya `agents.overrides.<name>.modelConfig`; `LocalAgentExecutor.callModel` `modelConfigService.getResolvedConfig({ model: alias, overrideScope: this.definition.name })` ile çözer (`local-executor.ts:1142-1150`). `overrideScope` = ajan adı — aynı mekanizma `modelConfigs.overrides[].match.overrideScope` ile kullanıcıya dışarıdan ayar verir.
- `auto` model seçilirse `ModelRouterService.route(RoutingContext{history, request, signal, requestedModel})` çağrılır ve sonuç ajan başına `LRUCache(10)`'da önbelleğe alınır (`local-executor.ts:1153-1177`; cache tanımı 164, 349). Hata olursa `DEFAULT_GEMINI_MODEL`. Model değişikliğinde registry ajanları yeniden yükler (`registry.ts:73-77` `CoreEvent.ModelChanged`).
- Çağrılar `LlmRole.SUBAGENT` ile işaretlenir (`local-executor.ts:1180`; `telemetry/llmRole.ts:9`); ajan başlaması/bitişi `logAgentStart`/`logAgentFinish` (AgentStartEvent/AgentFinishEvent, agentId, süre, tur, terminateReason — 661-664, 1033-1042). Yani alt ajan token'ları ana modelden ayrı rol ile raporlanabilir.
- Token caching (`docs/cli/token-caching.md`): yalnız API key/Vertex; OAuth (Code Assist) desteklemiyor. `/stats` cached token tasarrufunu gösterir. Alt ajan prompt'ları ebeveynden farklı sistem prompt'u + farklı araç listesi içerdiği için prefix paylaşımı yok (Qwen'de bu bilinçli çözülmüş — §2.7).
- Auto Memory (`docs/cli/auto-memory.md`): geçmiş oturumları tarayıp bellek/skill taslağı çıkarır; "Auto Memory ignores active, trivial, and sub-agent sessions." Alt ajan oturumları hafıza madenciliğine girmiyor.
- Model routing dokümanı (`docs/cli/model-routing.md`): "Model routing" burada fallback model seçimi; `ModelAvailabilityService` + Gemma tabanlı yerel yönlendirme. (Yani "routing" kelimesi kullanıcı modeli seçimi anlamına gelmiyor.)

### 1.9 Delegasyon davranışını ölçen evals (kritik)

`evals/subagents.eval.ts` (suite `USUALLY_PASSES`, `experimental.enableAgents: true`), test adları — hepsi davranışsal, LLM'in kararını ölçüyor:
- `should delegate to user provided agent with relevant expertise`
- `should avoid delegating trivial direct edit work`
- `should prefer relevant specialist over generalist`
- `should use multiple relevant specialists for multi-surface task`
- `should select the correct subagent from a pool of 10 different agents`
- `should select the correct subagent from a pool of 10 different agents with MCP tools present`

`evals/generalist_delegation.eval.ts`: `should delegate batch error fixing to generalist agent` (10 dosya), `should autonomously delegate complex batch task to generalist agent`, `should NOT delegate simple read and fix to generalist agent`, `should NOT delegate simple direct question to generalist agent`.

`evals/subtask_delegation.eval.ts`: görev izleyici (`taskTracker` deneysel `tracker_create_task`) + 3 uzman (researcher/developer/doc-expert) ile **sıralı** ayrıştırma: "should delegate sequential subtasks to relevant experts using the task tracker"; test hem tracker çağrılarını hem alt ajan araç çağrılarını hem üretilen dosyaları doğruluyor.

`evals/cli_help_delegation.eval.ts`: "should delegate to cli_help agent for subagent creation questions" — `invoke_agent` çağrısının ilk 5 tur içinde gelmesini bekliyor (prompt nudge'ının etkinliği ölçümü).

Bu dosyalar Openhood'un "lider çoğu zaman tek başına çalışıyor" gözleminin sektörde bilinen ve **eval'e bağlanmış** bir sorun olduğunu gösteriyor: pozitif ("should delegate") ve negatif ("should NOT delegate") vakalar ayrı ayrı test ediliyor.

---

## 2. Qwen Code — çataldan sonra alt ajan katmanı

Sürüm 0.32.0. Gemin'deki `invoke_agent` + `AgentRegistry`/`LocalAgentExecutor` tasarımı korunmuş ama yeniden düzenlenmiş: `packages/core/src/subagents/` (SubagentManager, 2553 satır), `packages/core/src/agents/runtime/` (AgentHeadless, AgentCore, workflow), `packages/core/src/tools/agent/agent.ts` (5459 satır), `packages/core/src/agents/forkedAgent.ts`, `background-tasks.ts`, `team/`, `arena/`. Araç adı `Agent` (tool-names.ts:33 `AGENT: 'agent'`, görünen ad 138 `'Agent'`).

### 2.1 Tanım katmanı ve yerleşik ajanlar

`subagents/types.ts:44-56` — öncelik (yüksekten düşüğe): `session` (çalışma anı, salt-okunur) > `project` (`.qwen/agents/`) > `user` (`~/.qwen/agents/`) > `extension` > `builtin` (her zaman mevcut, değiştirilemez).

`SubagentConfig` alanları (types.ts:62-140): `tools` (atlanırsa tüm araçları devralır), `disallowedTools` (allowlist + MCP bypass'tan **sonra** uygulanır, MCP sunucu örüntüleri destekler), `approvalMode` (`default|plan|auto-edit|yolo|bubble`), `systemPrompt` (`${var}` şablonlama), `model`, `runConfig`, `color`; `executor`: dış süreç (ACP veya Codex app-server) — "an unrecognized `kind`, a missing/blank `command`, or a malformed `args` yields `undefined` ... the frontmatter loader then **rejects the whole definition** rather than dropping the field" (kind/types.ts:52-69).

`approvalMode: 'bubble'` (types.ts:24-34): alt ajan için özel mod; normal onay gerektirir ama arka planda çalışırken onay istemini **ebeveyn oturumun UI'ına** kuyruklanmış onay olarak "fışkırtır" (auto-deny yerine). Bu, Openhood'un "arka plan çalışan işçi onay gerektirdiğinde ne olacak?" sorusuna doğrudan cevap.

`model` seçicileri (types.ts:108-118): `inherit` (varsayılan) / `fast` ("use the configured fast model when available ... silently inherits otherwise") / `model-id` / `authType:model-id`. `subagent-manager.ts:1580-1690` (`resolveModelRoute`, `resolveSubagentModelRoute`) bu çözümü tüm spawn yolları için **tek** yardımcıdan geçiriyor: "Every spawn path must resolve routes through this single helper so the same `.qwen/agents/<name>.md` definition always maps to the same provider route".

Yerleşik ajanlar (`subagents/builtin-agents.ts`):
- `general-purpose` (tool listesi yok → hepsini devralır): system prompt "Complete only the assigned task... Do not expand the scope or perform adjacent work" + rapor formatı: "Return a concise report to the parent agent containing, as applicable: the result and key evidence, files changed, verification performed and its outcome, and remaining issues or blockers." + "Include code snippets only when the exact text is load-bearing... do not recap code you merely read." + "Agent threads always have their cwd reset between bash calls, as a result please only use absolute file paths."
- `Explore` (read-only, açıkça "RAW-ONLY MODE"): read_file/grep/glob/shell(read-only)/webfetch/skill/lsp; `ASK_USER_QUESTION is deliberately absent: Explore is a read-only search worker that typically runs as a subagent with no human in the loop — an interactive question would block forever (#7126)` (115-117). Description: "Fast agent specialized for exploring codebases... specify ... thoroughness level: 'quick' ... 'medium' ... 'very thorough'".
- `review-agent` (REVIEW_BUILTIN_SUBAGENT_TYPE, ayrı bir inceleme iş akışı), `statusline-setup`, `claude-code` (ACP adaptörü), `codex` (Codex CLI). Yani "başka harness'ı alt ajan olarak çağırma" birinci sınıf.

### 2.2 Prompt yönergesi (iki katman)

**Katman 1 — ana sistem prompt'u** (`packages/core/src/core/prompts.ts:466` ve CodeMode varyantı 483):

> "- **Subagent Delegation:** Use the 'agent' tool with specialized agents when the task at hand matches the agent's description. Do not duplicate work a subagent is already doing — if you delegate research to a subagent, do not perform the same searches yourself. A background subagent's result arrives as a task notification in a later turn; while waiting, do not read its transcript, predict its findings, or launch a replacement for the same task."

> "- **Codebase Search:** For simple, directed codebase searches (e.g., for a specific file/class/function) call `grep` or `glob` yourself. For broader codebase exploration and deep research, use the 'agent' tool with subagent_type=Explore — it is slower, so only when a directed search proves insufficient or the task clearly requires more than 3 queries." (467)

> "- When an active Todo plan covers work delegated through top-level Agent calls, pass the matching Todo ID as `todo_id` ... Do not create a Todo solely to wrap a delegation that does not otherwise need task tracking." (519)

Bu satırlar bir "gate" tablosuyla araç yüzeyine göre filtreleniyor (`prompts.ts:294-312`, `TOOL_GUIDANCE_LINE_GATES`); Agent aracı delege edilmiş (deferred) olsa bile "Agent policy also survives when Agent is reachable through the deferred-tool bridge" (315-324) — delegasyon yönergesi araç listesinden düşse bile sessizce silinmesin diye ayrıcalıklı.

**Katman 2 — Araç tanımı** (`tools/agent/agent.ts:729-730` ilk satır; 1038-1086 tam metin). İlk satır:

> "Delegate complex, independent work to specialized agents for explicit parallel requests or broad codebase research that clearly needs more than 3 searches."

"Usage notes" (1053-1067):

> "- Always include a short description (3-5 words) summarizing what the agent will do
> - Delegate only concrete, bounded tasks that can run independently.
> - Keep immediate critical-path work local when your next action depends on it.
> - Do not duplicate work between the parent and subagents.
> - Run agents concurrently only when their tasks are independent. For code changes, give concurrent agents disjoint write scopes; launch them in a single message with multiple tool uses.
> - A background agent reports its result through a completion notification in a later turn. A foreground regular agent returns its result inline. Agent results are not visible to the user, so relay the relevant outcome in your response.
> - While background agents run, continue meaningful non-overlapping work. Wait for an agent only when its result blocks the next required step.
> - Reuse an existing background agent for related follow-up work instead of launching a duplicate: call list_agents ... then call send_message with its `task_id` ...
> - Regular subagents and named teammates start without parent conversation history. Only fork agents accept `fork_turns`, `fork_tools`, and `fork_profile` ...
> - Treat the agent's output as evidence, not as automatically correct. Verify factual claims, review code changes, and run relevant checks before integrating or relaying the result.
> - If the agent description mentions that it should be used proactively, then you should try your best to use it without the user having to ask for it first. Use your judgement.
> - If the user asks for agents "in parallel", group independent launches in a single message with multiple Agent tool use content blocks. Do not parallelize overlapping code changes."

"Working with background agents" (1069-1075):

> "**Don't peek.** Do not read or tail a background agent's output file while it runs. You get a completion notification; trust it. Reading the transcript mid-flight pulls the agent's tool noise into your context, which defeats the point of delegating.
> **Don't race.** After launching a background agent, you know nothing about what it found. Never fabricate or predict its results in any format ... If the user asks a follow-up before the notification lands, tell them the agent is still running — give status, not a guess.
> **Don't relaunch.** A notification that has not arrived means the agent is still running, not that it was lost. Do not start a replacement agent for the same task ..."

**Katman 3 — bundled skill `agent-delegation`** (`packages/core/src/skills/bundled/agent-delegation/SKILL.md`), skill açıklaması: "Load before writing a delegation prompt for a subagent or fork; follow the Agent tool's own description for launch rules." Yani *ne zaman* değil, *nasıl brief yazılır* bilgisi talep üzerine yükleniyor. Birebir:

> "Brief the agent like a smart colleague: make the delegated task, boundaries, and expected output explicit. Regular subagents have not seen this conversation; forks inherit all or the selected recent window.
> - Explain what you're trying to accomplish and why.
> - Describe what you've already learned or ruled out.
> - Give enough context about the surrounding problem that the agent can make judgment calls rather than just following a narrow instruction.
> - If you need a short response, say so explicitly.
> - For lookups, provide the exact target. For investigations, provide the actual question rather than an over-prescribed sequence of steps.
> - Provide clear, detailed prompts so the agent can work autonomously and return exactly the information you need.
> - Clearly tell the agent whether you expect it to write code or just to do research (search, file reads, web fetches, etc.), since it is not aware of the user's intent.
>
> Terse command-style prompts produce shallow, generic work.
>
> **Never delegate understanding.** Do not write prompts like "based on your findings, fix the bug" or "based on the research, implement it." Those phrases push synthesis onto the agent instead of doing it yourself. ...
>
> **A custom subagent's own definition outranks your prompt.** When `subagent_type` names a subagent someone defined, that definition already fixes its scope, its tools and its output contract; your prompt adds task context, not a new contract. Asking one confined to a single file to search the repository does not widen it — the dispatch simply cannot succeed."
>
> "With the default full history, the prompt is a _directive_ — what to do, not what the situation is. When `fork_turns` limits history, include any older context the fork still needs. Be specific about scope: what's in, what's out, what another agent is handling."

Bu skill'in neden var olduğu ayrı bir tasarım dokümanında (`docs/design/2026-09-20-agent-delegation-reference.md`) ölçülmüş: bkz. §2.7.

### 2.3 Bağlam aktarımı: iki mod — regular (izole) ve fork (tüm bağlam)

Araç şeması (`agent.ts:212-247`, 875-924):
`subagent_type` (ad veya `fork`), `prompt`, `description`, `model?`, `name?` (team), `read_only?`, `isolation?` (`worktree`), `working_dir?`, `todo_id?`, `fork_turns?` ("Only valid with subagent_type 'fork'. Omit it or use 'all' to inherit the full parent conversation; use a positive integer string such as '3' to inherit the most recent three real user turns. Tool responses and pure system reminders do not count as turns."), `fork_tools?` ("The model-visible tool declarations remain unchanged for prompt-cache sharing, while the task prompt tells the fork about the restriction. Forks can never execute ask_user_question..."), `fork_profile?` (`.qwen/fork-profiles/<name>.md`), `run_in_background?`.

Araç tanımındaki kural (1062): "Regular subagents and named teammates start without parent conversation history." Fork tanımı (1079-1083):

> "A fork (`subagent_type: "fork"`) inherits your full context by default. Set `fork_turns` to a positive integer string only when a bounded recent window is sufficient. A fork always runs in the background and reports its result through a completion notification. Omitting `subagent_type` does NOT fork.
> Choose a fork when the task needs substantial context from the parent conversation. Use a regular subagent when a fresh prompt provides enough context.
> Forks are cheap because they share your prompt cache. Don't set `model` on a fork — a different model can't reuse the parent's cache. Pass a short `name` ..."

Yani: **varsayılan = temiz bağlam** (Openhood'un mevcut modeliyle aynı), ama "aynı konuşmayı miras al" ayrı bir açık mod. Ek olarak `fork_tools` sadece yürütme izni kısar, modelin gördüğü araç listesini değiştirmez — prefix cache bozulmasın diye.

### 2.4 Arka plan, bildirim, yeniden kullanım

- Top-level regular subagent'lar için `run_in_background` önceliği: açık parametre > tanımdaki `background: true` > `agents.defaultBackground` (**varsayılan `true`**). Yani Qwen'de delegasyon **varsayılan olarak arka planda**; `run_in_background: false` "Inline blocking result" ister (agent.ts:360, 1066). Fork her zaman arka planda. Nested ajanlar ön planda ve doğrudan ebeveynine döner; nested'de `run_in_background: true` **reddedilir** ("nested agents cannot receive background completion notifications").
- `background-tasks.ts:7-22`: arka plan girdileri turlar arasında yaşar, terminal durumda `<task-notification>` yayar — "the parent's only return channel"; headless çağıranların döngüsünü `hasUnfinalizedTasks()` ile açık tutar. Ön plandaki çağrı normal tool-result kanalından döner (XML yok), `execute()` bitince kayıttan çıkar.
- Bildirim XML'i (background-tasks.ts:2096-2140): `<task-notification><task-id>…</task-id><tool-use-id>…<status>…</status><summary>Agent "<desc>" completed.</summary><remaining>N</remaining><all-terminal>bool</all-terminal><result>…</result>[<output-file>…][<usage><total_tokens>…<tool_uses>…<duration_ms>…</usage>][<follow-up>…]</task-notification>`. Yani maliyet/istatistik alt ajandan ebeveyne yapısal alanlarla taşınıyor.
- Eşzamanlılık: `DEFAULT_MAX_CONCURRENT_BACKGROUND_AGENTS = 10` (`background-tasks.ts:54`), `QWEN_CODE_MAX_BACKGROUND_AGENTS` env ile ayarlanır; `MAX_RECENT_ACTIVITIES = 10` rolling buffer (UI için).
- Resume/mesaj: `list_agents` + `send_message(task_id, ...)`: "Running agents receive the message at the next tool-round boundary; paused agents resume with it as their first continuation instruction; completed agents continue on their resident runtime when available and otherwise revive from their retained transcript." (1061). `agents/background-agent-resume.ts`, `agents/background-notice-policy.ts` (interim bildirimler arasında min 10 sn; upstream monitor selini engeller — `INTERIM_MONITOR_MIN_TURN_INTERVAL_MS = 10_000`), `background-notification-queue.ts`.
- `isolation: "worktree"`: "run the agent in a temporary git worktree, giving it an isolated copy of the repository. The worktree is automatically cleaned up if the agent makes no changes; if changes are made, the worktree path and branch are returned in the result so you can review or merge them." (1067).

### 2.5 Araç kısıtları, iç içe geçme, izinler

- `ToolConfig` (runtime/agent-types.ts:94-115): `tools` + `executionAllowedTools` (yürütme katmanı allowlist'i; "Tool declarations remain unchanged, but calls outside this list are rejected before scheduling or approval") + `disallowedTools`.
- `spawnBlockReason` (agent.ts:2861-2890): derinlik sınırı (`DEFAULT_MAX_SUBAGENT_DEPTH = 5`, `config/subagent-limits.ts:8`), "teammates do not nest in v1", "forks must never spawn". Gemini'deki "alt ajan asla alt ajan çağırmaz" kuralı Qwen'de "derinlik ≤ 5, fork asla, teammate asla"ya gevşemiş. Engellenen spawn, hata olarak (scheduler failure) döner; mesaj "do the task yourself instead" içerir (2700-2718 yorumu).
- Gemini'deki gibi her alt ajanın ayrı `ToolRegistry`'si vardır (subagent-manager / agent-core `prepareTools`), ama Qwen ayrıca `fork_tools`/`fork_profile` ile *çalışma anında* kısıt koyabiliyor; modelin gördüğü listeyi değiştirmeden.

### 2.6 Team / workflow / arena (delegasyonun üst katmanları)

- **Team**: `team_create` + `Agent` aracında `name`; "Named teammates always run concurrently and report through team messaging"; paylaşımlı görev listesi, ajanlar arası mesaj (agent.ts:1010). Yalnız top-level oturum teammate açabilir; lider sahipli worktree'de tek yazan teammate pinlenir.
- **Workflow**: `tools/workflow/workflow.ts` + `agents/runtime/workflow-orchestrator.ts` (script tabanlı fan-out; `max_turns: resolveSubagentMaxTurns(env, 500)` review iş akışında 500); workflow checkpoint/journal/resume dosyaları (`workflow-checkpoint.ts`, `workflow-resume-call.ts`, `workflow-journal.ts`), bütçe defteri (`workflow-budget.ts`). Bu, "çok sayıda paralel ajanı kod ile orkestre et" seviyesi.
- **Arena**: `agents/arena` (birden çok ajanı aynı göreve koşup karşılaştırma).
- Bu üçü Openhood kapsamı dışı ama "delegasyon kararı verilmeden önce hangi orkestrasyon seviyesinde olunduğu" ayrımı önemli: Qwen'de Agent (tek seferlik, çoğunlukla arka plan) ile workflow (programatik) farklı araçlar ve farklı prompt yüzeyleri.

### 2.7 Kod optimizasyonları ve maliyet muhasebesi (ölçülmüş

**a) Fork = prompt-cache paylaşımı.** `agents/forkedAgent.ts:80-124` `CacheSafeParams` "Snapshot of the main conversation's cache-critical parameters. Captured after each successful main turn so forked queries share the same prompt prefix (systemInstruction + history) for cache hits."; `sessionId` alanı `#9233` cross-session sızıntısına karşı. `createForkedChat` (257-290): geçmiş ya tam ya son `MAX_FORK_HISTORY_ENTRIES = 40` girdi; `thinkingConfig: {includeThoughts:false}` ("no reasoning tokens needed, and it doesn't affect the cache prefix"); `isForkedChat = true`; `scopeInheritedSystemInstructionToModel()`. `LlmChat` yolunda araçlar varsayılan `NO_TOOLS` ile soyulur ("to prevent function calls"); `preserveTools: true` "keep the parent's tools prefix for Anthropic prompt-cache hits".
Ekonomi yorumu (forkedAgent.ts:228-256): "A capped fork starts mid-conversation, so it shares only the system prompt and tools with the parent request and writes its whole tail to the cache, where no later request reads it. A full-history fork reads the parent request's cached prefix instead. DashScope bills reads at 0.1x and writes at 1.25x the input price, so the full history is cheaper while it stays within 12.5 times the tail." → `FULL_HISTORY_MAX_TAIL_MULTIPLE = 12.5`, `fullHistoryReadsParentCacheCheaper` yalnız DashScope + prefix caching + cacheControl açıkken. (Anthropic yolunda thinking ayarı farklı olduğu için fork cache'i geçersiz kılıyor — bilinçli kapatılmış.)
Fork'un ayrıca `no chatRecordingService`, `no telemetryService` ile kurulması (280-287) ve `runWithChatRecordingSuppressed` kullanımı: fork yan kayıt üretmiyor.

**b) Araç tanımının token bütçesi.** Tasarım dokümanı `docs/design/2026-09-20-agent-delegation-reference.md` §3 ölçüm tablosu: Agent description 9,730 char (≈2,433 token) → briefing kısmı `agent-delegation` skill'ine taşındıktan sonra pointer şeklinde 7,386 char (≈1,847 token): "saves **2,344 characters ≈ 586 tokens per request**, against a 192-character pointer." Liste maliyeti 371 char (≈93 token); skill yüklenirse gövde ~3,270 char (≈+324 token/sonraki tur). Yani değişim "çoğu oturum delege etmiyorsa kazanç" bahsi. Ayrıca `MAX_SKILL_LISTING_CHARS = 8000` eşiğindeki trim davranışı raporlanmış. Bu, "her istekte ödenen sistem prompt'u maliyetini" ölçmeyi disiplin haline getiriyor.
İlgili: `agent-description-budget.test.ts` description'ın üst sınırlarını (pointer 7,750; inline 10,750 vb.) testle sabitliyor; `SKILL.test.ts` hangi metnin description'da kalıp hangisinin skill'e taşındığını iki yönlü doğruluyor.

**c) Sonuç temizleme.** `agents/subagent-result.ts:145-154` `toModelVisibleSubagentResult(text, terminateMode)`: sadece GOAL ise `<analysis>` bloklarını ve görünür etiketleri süpürür (düşünce/analiz sızıntısını ebeveyne taşımamak için). `agent-transcript.ts` arka plan XML'i. (Karşılaştırma: Gemini tarafında ilerleme akışındaki `recentActivity` listesi `MAX_RECENT_ACTIVITY = 3` ile sınırlı — gemini `agents/local-session-invocation.ts:43`.)

**d) Uç nokta / maliyet raporu.** Bildirimde `<usage><total_tokens>` (§2.4); `forkedAgent` `GenerateContentResponseUsageMetadata`, `cacheHitTokens` taşıyor (410 `cacheHitTokens: number`).

**e) Model seçimi.** `model` seçici tek helper'dan (§2.1); fork'ta `model` ayarlamama kuralı prompt'a gömülü (cache gerekçesiyle) ve teammate'de `model` parametresi **reddediliyor** (agent.ts:2814-2820).

**f) Prompt satırı gating.** `TOOL_GUIDANCE_LINE_GATES` + `filterToolCallExamples`: bu oturumda ilan edilmeyen araçlara ait guidance satırı ve `<example>` blokları prompt'tan düşürülüyor (`prompts.ts:294-401`, "so the prompt never shows the model a call it cannot make (#12032)").

---

## 3. Openhood için somut çıkarımlar

1. **Delegasyon kuralı pozitif eşikli + negatif sınırlı olmalı.** Gemini: ">3 dosya", "yüksek hacimli çıktı", "spekülatif araştırma" / "surgical iş kendin yap (1-2 tur)". Qwen: "more than 3 searches" → Explore; "Delegate only concrete, bounded tasks... Keep immediate critical-path work local"; "Delegation is an efficiency tool, not a way to avoid direct action". Openhood'un "lider tek başına çalışıyor" gözlemi, leader prompt'undaki "otherwise do it alone" ifadesinin baskın gelmesinden besleniyor olabilir: kuralı "kendi başına yap" varsayılanı değil, **eşik soran** bir cümleyle yaz (dosya sayısı/satır, arama sayısı, çıktı hacmi). Kullanıcının kuralıyla uyumlu eşik: >2 dosya veya ~30 satır ya da ">3 arama gerektiren keşif" → worker/researcher.
2. **Bağlam maliyetini gerekçe olarak yaz.** Gemini'nin çerçevesi: "Your own context window is your most precious resource... When you delegate, the sub-agent's entire execution is consolidated into a single summary in your history." Openhood'da alt ajan "görmez" olduğundan bu, tek başına çalışma kararını doğrudan etkileyecek tek cümle.
3. **Brief kalitesini prompt'a, araç tanımından değil role değil, tool parametre açıklamasına yaz.** İki repoda da "prompt MUST be complete" ifadesi araç şemasında (agent-tool.ts:69) ve ayrıca Qwen'de "Never delegate understanding" skill'inde. Openhood: `delegate_task`/rol çağrısının `prompt` alanına "tam brief: amaç, bilinen/elenen şeyler, kapsam içi/dışı, beklenen çıktı biçimi, yazma mı araştırma mı" sözleşmesini koy; skill/referans olarak ağır hali talep üzerine yükle (yarım-bıçak brief bu projelerde ölçülen bir hata sınıfı).
4. **Rol açıklaması = ne zaman kullanılır.** Gemini: "It decides whether an agent is a relevant expert based on the agent's description... improve the reliability ... by updating the description to more clearly indicate: Its area of expertise. When it should be used. Some example scenarios." Qwen: "If the agent description mentions that it should be used proactively, then you should try your best to use it without the user having to ask for it first." Openhood: worker/researcher/designer/reviewer tanımlarına "şu durumda kullan" + örnek senaryo ekle; roster'ı prompt'a XML/şablon olarak bas.
5. **Bağlam aktarımı: varsayılan temiz, "devral" açık seçenek.** Gemini tarafı tamamen izole (sadece proje bağlamı GEMINI.md + brief); Qwen'de regular izole, `fork` tüm konuşmayı paylaşır ve bu *cache ucuzluğu* gerekçesiyle anlatılır. Openhood'un "subagent konuşmayı görmez" varsayılanı doğru; ama tekrarlanan/uzun bağlam gerektiren iş için "son N kullanıcı turunu devral" modu (ayrı model seçmeden, aynı prefix'le) düşünülebilir. Bu, tasarım maliyeti düşük (mevcut mesaj geçmişinden dilim) ve Openhood'un briefing zayıflığından gelen başarısızlıkları azaltır.
6. **Sonucu tek, yapılandırılmış, kırpılmış özetle ebeveyne ver.** Gemini `complete_task` (zorunlu bitiş aracı; yoksa `ERROR_NO_COMPLETE_TASK_CALL`), Qwen general-purpose prompt'u: "result and key evidence, files changed, verification performed and its outcome, and remaining issues or blockers" + "Include code snippets only when the exact text is load-bearing... do not recap code you merely read". Openhood: role sonuç şeması (değişen dosyalar, çalıştırılan doğrulama, açık riskler) + uzunluk tavanı; alt ajanın tüm transcript'i ebeveyne **girmez** (UI'ya ayrı akar).
7. **Limit vurulunca kurtarma turu.** Gemini: MAX_TURNS/TIMEOUT sonrası `executeFinalWarningTurn` ile son bir "toparla ve complete_task çağır" turu; onay beklemede süre sayacı durur. Openhood'da işçi ya da araştırmacı limitin sonunda hiçbir şey döndürmeden kesiliyorsa bu, "lider sonunda kendisi yapıyor" davranışının bir sebebi daha. Rol tanımlarına `max_turns` + `timeout` ve "limite yaklaşırken elindekini raporla" kuralı ekle; recovered result'ı başarı sayma (terminate_reason'u ebeveyne taşı — Gemini'nin yaptığı gibi "Termination Reason: MAX_TURNS" satırı).
8. **Paralel fan-out ve yazma ayrımı.** Gemini: aynı yanıtta birden çok `invoke_agent` çağrısı scheduler'da grup olarak `Promise.all` ile koşar; tek kural "NEVER ... mutate the same files or resources"; "only ... when independent ... or explicitly requested by user". Qwen: "For code changes, give concurrent agents disjoint write scopes; launch them in a single message with multiple tool uses"; "Do not parallelize overlapping code changes." Openhood'un "bağımsız dosyalara göre böl" kuralı sektörle uyumlu; prompt'a "tek yanıtta birden çok çağrı" ve "yazma alanları ayrık değilse sıralı" cümlelerini açıkça koy, ayrıca eşzamanlılık tavanı koy (Qwen 10 arka plan ajanı).
9. **Arka plan + bildirim + "peek etme" kuralları.** Qwen'de delegasyon varsayılan arka plan: lider işi başlatıp başka işe devam eder, sonuç bir sonraki turda `<task-notification>` (status, remaining, result, usage) olarak gelir. Aynı zamanda üç disiplin kuralı: Don't peek / Don't race / Don't relaunch — bunlar tam olarak "lider alt ajan çalışırken kendi kendine aynı aramayı yapıyor" davranışını engelliyor. Openhood gerçek koşularında "lider tek başına çalışıyor" ise ikinci bir sebep de bu olabilir: alt ajan senkron çalıştığı için lider sonucu beklemeden daha ucuz bir kendi-yap yolunu seçiyor. Ayrıca işin arka planda da tamamlanıp liderin turlar arasında mesaj alabilmesi (resume/`send_message`) ve onay gereksiniminin ebeveyne "fışkırtılması" (`bubble`).
10. **İç içe geçme kararı: Gemini tek seviye, Qwen ≤5.** Openhood'un "lider + rol" tek seviyesi maliyet açısından doğru; istisna olarak derinlik 2 (ör. reviewer'ın dar bir araştırma işi açması) düşünülecekse Qwen gibi **açık üst sınır** ve "fork asla spawn etmez" kuralı kopyalanabilir.
11. **Politika/izinler: alt ajan adına göre kural.** Gemini: alt ajan adı sanal araç adı olarak politika motoruna girer (`toolName = "codebase_investigator"` → deny) ve `subagent = "pr-creator"` alanı "kim çağırıyor" kuralı yazar; araç klonları alt ajanın adıyla türetilmiş messageBus taşır (`parentMessageBus.derive(name)`) → onay istemleri alt ajan bağlamıyla gelir. Openhood: rol başına allowlist (researcher/reviewer salt-okunur; designer UI dosyaları; worker yazma) yetmezse aynı satır mantığıyla rol adına kural ekle; onay isteminde "hangi rol istedi" taşınsın.
12. **Prompt token bütçesi ölçülmeli.** Qwen'in tasarım dokümanı, Agent tool açıklamasını 2,344 karakter kısaltmanın her istekte ≈586 token tasarruf ettiğini tabloyla gösteriyor; uzun delegasyon rehberini talep üzerine yüklenen skill'e taşıdı ve testle iki yönlü sabitledi. Openhood kuralları da "her oturuma yüklenen bağlam maliyetsiz olmalı" diyor: leader prompt'unu her zaman taşınan (kural/roster) ve talep üzerine yüklenen (brief nasıl yazılır, örnekler) diye ayır; `description`/`prompt` uzunluğuna test tabanlı tavan koy.
13. **Delegasyon davranışını eval'le.** Gemini'nin `subagents.eval.ts`/`generalist_delegation.eval.ts` seti tam olarak Openhood'un gördüğü arızayı ölçüyor: "should delegate to user provided agent with relevant expertise", "should avoid delegating trivial direct edit work", "should prefer relevant specialist over generalist", "should use multiple relevant specialists for multi-surface task", "should select the correct subagent from a pool of 10", "should NOT delegate simple read and fix", "should NOT delegate simple direct question", "should delegate ... using the task tracker" (3 sıralı uzman + tracker). Openhood'a "lider doğru rolde delege ediyor mu?" ve "gereksiz delege etmiyor mu?" eval'leri gerek ucuşu gerek regresyonu yakalar; ölçüt avantajları: `enableAgents` gibi tek bayrak, `breakpoint`/`waitForPendingConfirmation` ile "şu ajan çağrıldı mı" kontrolü.
14. **Model yönlendirme ve etiketleme.** Alt ajan modeli tanımdan gelir, varsayılan `inherit`; `auto` ise router kararı ajan başına önbelleklenir; çağrılar `LlmRole.SUBAGENT` ile etiketlenir, `AgentStartEvent/AgentFinishEvent` (süre, tur, terminateReason) loglanır. Qwen'de `fast` seçici (hızlı/ucuz model) ve fork'ta model değiştirmeme kuralı (cache). Openhood'un rol-model eşlemesi (worker cheap-flash, reviewer terra) burada karşılığını buluyor; ek olarak "inherit" varsayılanı ve rol başına telemetri etiketi (token, tur, süre, bitiş nedeni) maliyet raporlaması için gerekli.
15. **Maliyet muhasebesi.** Qwen bildirimi `<usage><total_tokens>/<tool_uses>/<duration_ms>` taşıyor ve fork `cacheHitTokens` döndürüyor; Gemini `/stats` cached token tasarrufunu gösteriyor ve alt ajan transcript'ini ebeveyn oturumun altında ayrı tutuyor. Openhood: her rol çağrısının token/tur/süre ve "kurtarma turu harcandı mı" bilgisini ebeveyne ve loga taşı; fork/bağlam devralma eklenirse cache-hit oranı ayrı raporlanmalı.
16. **İsimlendirme.** Gemini `invoke_agent`, Qwen `Agent`; kimlik Qwen'de `subagent_type` + `prompt`. Openhood'un kullanıcı ilkesi "adlar diğer harness'lardaki karşılığıyla aynı": delegasyon aracı adında `agent`/`subagent` çizgisi, parametrelerde `subagent_type`/`prompt`/`run_in_background` çizgisi tercih edilmeli.
17. **Küçük ama işe yarar detaylar.** (a) Ajan `description`'ı çalışma moduna göre dinamik değişebilir (Gemini generalist plan modunda "large-scale investigation and batch planning" der) — Openhood roster açıklaması da moda göre değişebilir. (b) Sistem prompt'u araç listesine göre gating: bu oturumda açık olmayan rol/araçlara ait guidance satırı prompt'a basılmaz (Qwen). (c) `Agent` çağrısına `@isim` ile zorlama (Gemini: kullanıcı "bu işi araştırmacıya ver" diyebilsin). (d) Gemini auto-memory alt ajan oturumlarını madencilik dışında tutuyor — Openhood hafıza önerisi üretkenliği varsa alt ajan oturumlarını dışla. (e) Gemini checkpoint'leri her dosya-yazan araç onayında gölge git snapshot'ı alır; Openhood geri dönüş/rewind için rol çalışmalarını da kapsamalı.

---

## 4. Kaynak listesi

Gemini CLI (commit `65067659da4db7a7f354379b7aa118b3cf2b749a`):
- `docs/core/subagents.md` — kullanıcı dokümanı, tüm ajan mekanikleri (§1.1-1.3)
- `docs/core/remote-agents.md` — A2A uzak alt ajanlar
- `packages/core/src/prompts/snippets.ts:125-128, 273-312, 742-748` — `SubAgentOptions`, `renderSubAgents`, research adımı
- `packages/core/src/prompts/snippets.legacy.ts:200-214, 569` — eski prompt
- `packages/core/src/agents/agent-tool.ts:43-77` — `AgentTool`, `prompt` tanımı; `:156-207` invocation seçimi
- `packages/core/src/agents/local-executor.ts:151-352, 595-1044, 1046-1301` — yürütücü, izolasyon, limit, kurtarma, sıkıştırma, model çözümü
- `packages/core/src/agents/local-invocation.ts:338-347` — ebeveyne dönen sonuç biçimi
- `packages/core/src/agents/generalist-agent.ts` — generalist tanımı, `getCoreSystemPrompt(... userMemory=undefined ...)`
- `packages/core/src/agents/codebase-investigator.ts:66-125` — yerleşik araştırmacı
- `packages/core/src/agents/types.ts:51,56` — `DEFAULT_MAX_TURNS=30`, `DEFAULT_MAX_TIME_MINUTES=10`
- `packages/core/src/agents/registry.ts:42, 73-77, 432` — dinamik politika, model değişiminde yenileme
- `packages/core/src/tools/complete-task.ts:28-110` — bitiş protokolü
- `packages/core/src/scheduler/scheduler.ts:391, 545-588`; `packages/core/src/utils/tool-utils.ts:29-41` — paralel gruplama
- `packages/core/src/policy/policy-engine.ts:195-206, 977-980`; `docs/reference/policy-engine.md:504-528` — subagent politika
- `docs/cli/checkpointing.md`, `docs/cli/auto-memory.md`, `docs/cli/model-routing.md`, `docs/cli/token-caching.md`, `docs/cli/git-worktrees.md`
- `evals/subagents.eval.ts`, `evals/generalist_delegation.eval.ts`, `evals/subtask_delegation.eval.ts`, `evals/cli_help_delegation.eval.ts`
- `tools/gemini-cli-bot/.gemini/agents/WORKER.md` — gerçek kullanım örneği

Qwen Code (commit `46f44cd2d48bad7126fa37e0cdba0dc94b872423`):
- `packages/core/src/tools/agent/agent.ts:212-247, 729-730, 875-924, 991-1086, 2700-2720, 2814-2890` — Agent tool şeması, description, spawn kuralları
- `packages/core/src/core/prompts.ts:294-312, 466-467 (483-484), 519` — ana prompt delegasyon satırları, gating
- `packages/core/src/skills/bundled/agent-delegation/SKILL.md` — brief yazma referansı
- `docs/design/2026-09-20-agent-delegation-reference.md` — token ölçümleri, tasarım gerekçesi
- `packages/core/src/subagents/types.ts:24-34, 44-56, 62-140` — seviyeler, approval `bubble`, alanlar, model seçicileri
- `packages/core/src/subagents/builtin-agents.ts:40-125` — general-purpose, Explore, review, statusline, claude-code, codex
- `packages/core/src/subagents/subagent-manager.ts:1580-1690` — model route çözümü
- `packages/core/src/agents/forkedAgent.ts:10-33, 80-124, 210-330` — cache-safe params, fork chat, 40-girdi sınırı, 12.5x kuralı
- `packages/core/src/agents/subagent-result.ts:145-154` — `toModelVisibleSubagentResult`
- `packages/core/src/agents/background-tasks.ts:7-22, 55, 2096-2140` — arka plan yaşam döngüsü, concurrency 10, `<task-notification>` XML
- `packages/core/src/agents/background-notice-policy.ts` — interim bildirim sıklığı
- `packages/core/src/config/subagent-limits.ts:8-10` — `DEFAULT_MAX_SUBAGENT_DEPTH=5`
- `packages/harness/core/src/skills/builtin/agent-creator/SKILL.md` — ajan tanımı üretme skill'i (adı geçti, içeriği okunmadı)
- `packages/core/src/agents/runtime/*` — AgentHeadless/AgentCore, workflow orkestratörü, bütçe/journal (yüzeysel)

Notlar / sınırlar: Qwen'in workflow/team/arena katmanları yalnız yüzeyden tarandı (dosya adları, prompt ve spawn kuralları); workflow script dilinin ve journal/resume mekanizmasının ayrıntısı bu raporda yok. Gemini'nin `browser_agent` alt ajanı ayrıntı dışı bırakıldı (doküman özetlendi). A2A remote ajan protokolü (§remote-agents.md) başlık düzeyinde bırakıldı; Openhood'un yerel rol modeli için ilgili görülmedi.
