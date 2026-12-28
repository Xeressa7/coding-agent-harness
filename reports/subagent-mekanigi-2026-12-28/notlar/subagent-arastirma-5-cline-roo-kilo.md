# Cline, Roo Code, Kilo Code — orkestrasyon, alt görev (delegation) ve rol-başı model mekaniği

**Araştırma tarihi:** 28 Aralık 2026  
**Amaç:** Openhood Kadro (leader + worker/researcher/designer/reviewer) için diğer açık kaynak harness'ların görev bölme, alt ajan brifleme, parent/child devam, rol-başı model/araç izinleri, todo/plan ve bağlam sıkıştırma mekaniklerini kaynak kod + prompt düzeyinde incelemek.

**Yöntem / kapsam:** Üç repo `/home/hermes/.hermes/cache/scratch/research/` altına `git clone --depth 1 --single-branch` ile alındı. Aşağıdaki tüm satır numaraları ve alıntılar bu klonların HEAD commit'lerine aittir. GitHub arşiv/push durumu 28 Aralık 2026'da `gh api repos/<repo>` ile doğrulandı.

| Repo | Klon HEAD | Tarih | Sürüm | Durum |
|---|---|---|---|---|
| `cline/cline` | `9989d14323e87ca176c90916100e9437751b9129` | 2026-12-16 | VS Code `4.1.30`; SDK core `0.2.3`; CLI `3.0.77` | Aktif (GitHub push 2026-12-23) |
| `RooCodeInc/Roo-Code` | `b867ec9145750d0ae1ff7f02d35406e9bf2a0b16` | 2026-05-15 | `3.53.0`; CLI `0.1.17` | **Arşivli** (`archived: true`; son push 2026-05-15) |
| `Kilo-Org/kilocode` | `6eb7e8b62a0315546b92b0f802c33caed359b81f` | 2026-12-28 | `7.11.3` (`@kilocode/cli`, VS Code, docs) | Aktif (push 2026-12-28) |

Pinned kaynak URL kalıbı: `https://github.com/<owner>/<repo>/blob/<commit>/<path>`. Metindeki `path:Lx-Ly` satırları bu commit'lere göredir.

## 0. Kısa sonuç

- **Roo Code** klasik "mode = rol" modeli: 5 yerleşik mode, her mode'un `roleDefinition` + `whenToUse` + `customInstructions` + araç grupları var. `🪃 Orchestrator` mode'unun araç grubu boştur (`groups: []`); `new_task(mode, message, todos)` ile **sıralı, izole** alt görev açar. Aynı anda tek görev açık kalır; ebeveyn kapanır/yazılır, çocuk bitince sonuç ebeveyn geçmişine sentetik `tool_result` olarak enjekte edilip ebeveyn otomatik devam eder. Alt görevler paralel değildir. Repo arşivli; mekanik yine de en öğretici olanı.
- **Cline** 2026'da SDK/CLI'ye kaydı: orkestrasyon ayrı bir mode değil, bir **araç/plugin** meselesi. `spawn_agent(systemPrompt, task)` serbest biçimli alt ajan; `.cline/agents` altındaki tanımlı ajanlar `subagent_<name>(prompt)` araçlarına dönüşür ve kendi `providerId/modelId`'sini taşır. Ayrıca kalıcı **Agent Teams** (lead + teammates + task board + mailbox + mission log) var. `spawn_agent` çağrıları varsayılan olarak paraleldir; alt ajan onayı ebeveynin tek onayına bağlıdır. Sistem prompt'unda "ne zaman delege et" doktrini yok; rehberlik araç açıklaması + dokümanlarda.
- **Kilo Code** (v7, `@opencode-ai/core` tabanlı) "mode"u "agent"a çevirdi: `primary` / `subagent` / `all`. Orkestratör ayrı bir katman olarak **deprecated** (Mart 2026); tam araç erişimli Code/Plan/Debug ajanları `task` aracıyla doğrudan delege ediyor. `task(subagent_type, prompt, task_id?, background?, model?...)`; `task_id` ile aynı çocuk oturumuna devam; `subagent_depth` varsayılan 1; alt ajan kullanıcıya soru soramaz; izinler ebeveynden yalnızca deny tavanı olarak miras alınır. En gelişmiş model-çözümleme sırası ve dalga (wave) tabanlı paralellik prompt'u burada.
- **Openhood için ana bulgu:** Mevcut `src/openhood/prompts/subagents.md` iki zıt kural içeriyor: satır 5 `"a researcher, then you edit with its answer"` diyor, satır 18 `"Only workers change files"` diyor. Gözlenen "lider işi kendisi yapıp yalnız reviewer çağırıyor" davranışı tam olarak bu çelişkiden besleniyor. Ayrıca "small or single-file change" ve "steps that depend on each other" ifadeleri liderin kendini mazur görmesine açık. Roo/Kilo/Cline'ın ortak dersi: delege etmeyi **yapısal ve varsayılan** yapmak (liderin yazma aracını kısıtlamak, net eşik, brif şablonu, bitirmede kontrol), sadece "delege et" cümlesi eklemek değil.

---

## 1. Cline (`cline/cline` @ `9989d143`)

### 1.1 Mimari ayrım: extension değil SDK/CLI

Cline 2026'da iki katman taşıyor:

- Eski VS Code/JetBrains uzantısı (`apps/vscode`) Plan/Act modları ve geçmiş `new_task` kalıntılarını taşır; ancak yeni prompt/araç runtime'ı `sdk/packages/*` içindedir.
- `sdk/packages/shared/src/prompt/system/{act,yolo}.ts` yeni sistem prompt'unu üretir; `sdk/packages/core` araçları ve runtime'ı, `apps/cli` CLI'yı sağlar.

Dokümanlar net söylüyor: subagent ve teams **extension'da değil**, CLI/Desktop/SDK'da:

> "Subagents are available in the Cline CLI and Cline Desktop. The VS Code and JetBrains extensions don't use them."  
> — `docs/features/subagents.mdx:7-9`

> "This feature currently only applies to Cline SDK, CLI, and Kanban. This feature is not applicable on VSCode and JetBrains Extension for now."  
> — `docs/cli/agent-teams.mdx:6-8`

### 1.2 `spawn_agent`: serbest biçimli, foreground, paralel alt ajan

**Şema** (`sdk/packages/core/src/extensions/tools/team/spawn-agent-tool.ts:30-35`):

```ts
export const SpawnAgentInputSchema = z.object({
    systemPrompt: z
        .string()
        .describe("System prompt defining the sub-agent's behavior"),
    task: z.string().describe("Task for the sub-agent to complete"),
});
```

**Araç açıklaması** (`spawn-agent-tool.ts:121-124`):

> "Spawn a sub-agent with custom instructions for a specialized task. Waits for the sub-agent to finish and returns its result before your next step."  
> `executionMode: "parallel"`, `timeoutMs: 300000`, `retryable: false` (aynı dosya).

**Davranış:**

- Her çağrıda ebeveyn **systemPrompt'u kendisi yazar** (`buildSubAgentSystemPrompt`; sağlayıcı Cline ise Cline'ın sistem prompt'u bu override ile kurulur — `team/subagent-prompts.ts`). Yani rol sabit bir katalogdan gelmez; model her seferinde "custom instructions" verir.
- Çocuk ayrı `SessionRuntime`/conversation'a sahip; dönüş `{ text, iterations, finishReason, usage: {inputTokens, outputTokens} }` (`spawn-agent-tool.ts` `SpawnAgentOutput`). Çağıran, çocuğun nihai metnini alır; **resume/task_id alanı yoktur** (configured agent'larda da girdi yalnız `prompt`).
- Doküman: çocuk "Cline's built-in tools for the current mode" alır. Act'te okuma/yazma/komut; Plan'da yazma aracı yok, `rm`, `git commit` gibi komutlar reddedilir; **MCP araçları çocuğa verilmez**; çocuk kendi alt ajanını açabilir:
  > "A subagent can start subagents of its own. It doesn't get MCP tools."  
  > — `docs/features/subagents.mdx:19`
- Pratikte derinlik sınırı arayan kod bulunamadı; `maxIterations` ve timeout var.

**Onay (approval) modeli** — en keskin fark:

> "Approving the `spawn_agent` call approves everything the subagent then does: its own tool calls don't ask for approval. Approval settings don't apply inside a subagent, so read the subagent's task before you approve it."  
> — `docs/features/subagents.mdx:26`

Configured ajanlarda da aynı felsefe kod yorumunda:

> "The parent approves delegation; child tools run autonomously, matching generic subagents and teammates. Do not inherit approval policy."  
> — `sdk/packages/core/src/extensions/tools/team/configured-agent-tool.ts:163-164`

### 1.3 Configured subagents: `subagent_<name>` + rol başına model

`configured-agent-tool.ts:153` araç adı/açıklaması:

```ts
description: `Use the "${config.name}" subagent: ${config.description}`,
inputSchema: zodToJsonSchema(ConfiguredAgentInputSchema), // { prompt: string }
```

`configured-agent-config.ts:11-22` frontmatter şeması:

```ts
const ConfiguredAgentFrontmatterSchema = z.object({
  name: z.string().trim().min(1),
  description: z.string().trim().min(1),
  tools: z.union([z.string(), z.array(z.string())]).optional(),
  skills: z.union([z.string(), z.array(z.string())]).optional(),
  providerId: z.string().trim().min(1).optional(),
  modelId: z.string().trim().min(1).optional(),
  maxIterations: z.number().int().positive().optional(),
});
```

- Arama yolları: `<cwd>/.cline/agents` + `~/.cline/agents` (`sdk/packages/shared/src/storage/paths.ts:480-492`, `resolveAgentConfigSearchPaths`).
- **Önemli uyuşmazlık:** core loader yalnız `.yml/.yaml` kabul ediyor (`configured-agent-config.ts` `isYamlFile`), örnek `agents-squad` plugin'i ise `.md` + YAML frontmatter yüklüyor. Docs'ta `.cline/agents/` deniyor ama format belirtilmiyor. Openhood benzeri bir tasarımda tek format seçilmeli.
- `enableSpawnAgent` varsayılanı `true`; configured agent'lar ancak bu açıkken yükleniyor (`runtime-builder.ts:404-405, 477-499`). `spawn_agent` aracı kapatılarak subagentlar kapatılabiliyor (docs).
- `subagent_<name>` çağrısı ebeveynin onay politikasına tabi; çocuk kendi `tools` allowlist'i ve disabled-tool filtresiyle çalışır, runtime hook'ları miras kalır (`sdk/DOC.md:534-543`).

**Örnek rol kataloğu — `sdk/examples/plugins/agents-squad/`:** Bu, Kadro'ya en yakın Cline örneği. Her rol ayrı markdown dosyası; `providerId/modelId` pinli:

| Ajan | Model | Rol / dönüş sözleşmesi |
|---|---|---|
| `phantom` | `google/gemini-3-flash-preview` | Hızlı kod keşfi; "Never attempt implementation. Return findings only." |
| `oracle` | `anthropic/claude-opus-4.6` | Plan/estimation; 2–3 seçenek, risk, reversibility, numaralı execution plan |
| `anvil` | `anthropic/claude-opus-4.6` | Cerrahi uygulama; "Read before writing", "Stay in scope", "Report precisely ... No vague summaries." |
| `inquisitor` | `openai/gpt-5.5` | Düşmanca review; bulguları `critical/major/minor` sırala |

README'deki tipik zincir (`sdk/examples/plugins/agents-squad/README.md`):

```text
parent → start_subagent(preset: "phantom", task: "Map the auth module")
       → phantom: save_handoff("auth/recon.md", ...)
       → start_subagent(preset: "oracle", task: "Plan refactor from auth/recon.md")
       → oracle: save_handoff("auth/plan.md", ...)
       → start_subagent(preset: "anvil", task: "Execute auth/plan.md")
       → start_subagent(preset: "inquisitor", task: "Review anvil's changes")
```

Handoff deposu: `save_handoff(path, content)` / `read_handoff(path)`; dosyalar `~/.cline/data/plugins/subagents/handoffs/<conversationId>/` altında, path traversal kontrolü var. Bu plugin `start_subagent` ile arka planda başlatıp `notifyParent` ile sonucu ebeveyne steer edebiliyor; preset `phantom` varsayılan. Yani Cline **platform olarak** rol+model+handoff dosyası+follow-up (`message_subagent`) sağlıyor; ama bunu resmi çekirdek akışına ancak örnek plugin düzeyinde koyuyor.

### 1.4 Agent Teams: kalıcı ekip + task board

`docs/sdk/guides/multi-agent-teams.mdx` ve `docs/cli/agent-teams.mdx`:

- `/team` ile başlar; "Without `/team`, Cline can still form a team when it decides a task needs one." (`docs/cli/agent-teams.mdx:21`)
- Koordinatör araçları: `team_spawn_teammate`, `team_shutdown_teammate`, `team_status`; `team_task` (create/list/claim/complete/block), `team_run_task` (sync/async), `team_list_runs`, `team_await_runs`, `team_cancel_run`; `team_send_message`, `team_broadcast`, `team_read_mailbox`, `team_mission_log`; outcome birleştirme araçları (`team_create_outcome`, `team_attach_outcome_fragment`, `team_review_outcome_fragment`, `team_finalize_outcome`, `team_list_outcomes`), `team_cleanup` (`sdk/packages/core/src/extensions/tools/team/team-tools.ts:305-852`).
- "Teammates get the same tools except `team_spawn_teammate`, and only the coordinator can shut teammates down or clean up the team." (`multi-agent-teams.mdx:48`)
- Kalıcılık: ekip durumu oturuma aittir; `~/.cline/data/db/teams.db` içinde task board, mailbox, mission log, sonuçlar, teammates saklanır; oturum resume edilince ekip döner (`multi-agent-teams.mdx:50-58`, `docs/cli/agent-teams.mdx:33-37`).
- Paralellik: async run kuyruğu; `AgentTeamsRuntime` `maxConcurrentRuns` varsayılanı **2** (`multi-agent.ts:630`). Sync çağrılarda aynı ajan için aynı tool batch'indeki duplicate çağrılar birleştirilir (`pendingSyncRuns`, `team_run_task`).
- Teams `--yolo` ile kullanılamaz; Act ve Plan'da açıktır (`docs/cli/agent-teams.mdx:39`).
- Docs kendi kendine uyarıyor: "Teams add overhead. Use them when: ... The task naturally decomposes into independent subtasks ... For simpler cases, a single agent with good tools is usually more efficient than a team." (`multi-agent-teams.mdx:91-98`). Subagents vs Teams tablosu: subagent "Within session only, parent-child, no shared state, one-off delegation"; teams "restored on resume, peer-to-peer with task board" (`multi-agent-teams.mdx:62-76`).

### 1.5 Cline'da model-per-role

- **Plan/Act ayrı model:** IDE/CLI ayarında `planActSeparateModelsSetting` ve `planModeApiModelId` / `actModeApiModelId` (sağlayıcıya göre muadilleri). Docs:
  > "When enabled, switching between Plan and Act mode automatically switches to the configured model for that mode. Your model selection is preserved when you switch back."  
  > — `docs/core-workflows/plan-and-act.mdx:63-73`
- Configured ajan: `providerId` + `modelId` + `maxIterations`; böylece `subagent_<name>` kendi modelini kullanır. Generic `spawn_agent` ise modele dair alan almaz; çocuk ebeveynin runtime bağlantısını devralır.
- Teams `team_spawn_teammate` şeması `agentId` + `rolePrompt` alır; teammate modeli tool input'unda ayrı seçilemez (config provider üzerinden gelir).

### 1.6 Cline'da todo/plan, bağlam sıkıştırma, onay

- **Plan/Act:** Plan modu dosya değiştirmez/komut çalıştırmaz (`plan-and-act.mdx:15`); konuşma geçmişi mod geçişinde korunur (`:31`). Ayrı `update_todo_list` aracı yeni SDK tool listesinde yok (`docs/tools-reference/all-cline-tools.mdx` built-in listesinde todo yok; `sdk/packages/shared/src/tasks.ts` yalnız `"todo"` görev türü olarak geçiyor). Docs Plan sırasında todo listesi yazdırmayı öneriyor (`plan-and-act.mdx` "tips").
- **Auto Compact:** docs'a göre token izlenir, limit yaklaşınca "comprehensive summary" üretilip geçmiş özetle değiştirilir; checkpoint ile öncesine dönülebilir. Diğer modellerde "standard rule-based context truncation"a düşebilir (`docs/features/auto-compact.mdx:18-30`, note).
- **Approval:** ebeveyn onayı tüm çocuk çağrılarını kapsar (yukarıdaki `subagents.mdx:26`). Configured ajanlarda da child approval policy miras alınmaz. Bu, "onay maliyeti" açısından düşük ama güvenlik açısından kaba bir tasarım; docs kullanıcıyı "read the subagent's task before you approve it" diye uyarıyor.

### 1.7 Cline'ın prompt doktrini (veya yokluğu)

`spawn_agent`/`subagent`/`delegat*` araması `sdk/packages/shared/src/prompt/` altında **subagent talimatı bulamadı**. `act.ts`/`yolo.ts` yalnız genel çalışma ve paralellik talimatı verir:

> "You can call multiple tools in a single response. Before using tools, identify every independent read, search, command, or edit needed for the next step and emit all of those tool calls now... Do not wait for one independent result before requesting another."  
> — `sdk/packages/shared/src/prompt/system/act.ts:22`

Delege kararı tamamen dokümanlara ve modele bırakılmış:

> "Cline decides when a task is worth splitting. You can also ask for subagents in your prompt." (`docs/features/subagents.mdx:39`)  
> "Give each subagent one focused question. Asking for research only, and working in Plan mode, make subagents less likely to change files, but neither stops every change." (`:47`)  
> "For small, focused tasks where you already know which files to look at, subagents add unnecessary overhead. Just ask Cline directly." (`:58`)

Bu, Cline'ın delege etmeyi **modelin kendi kararı + araç açıklaması + kullanıcı isteği** üçlüsüne bıraktığını gösterir. `spawn_agent` açıklaması kısa; configured ajanlarda açıklama `Use the "<name>" subagent: <description>` olur; rol kataloğu etkisi buradan gelir. Sistem prompt'unda "şu durumda delege et" listesi yoktur.

---

## 2. Roo Code (`RooCodeInc/Roo-Code` @ `b867ec91`)

### 2.1 Durum ve temel felsefe

Repo 15 Mayıs 2026'da arşivlenmiş; son sürüm `3.53.0`. Mekanikler yine de en açık ve en "rol-tabanlı" olanı. Roo'da her şey **mode** etrafında kuruludur: `mode = persona (roleDefinition) + whenToUse + customInstructions + araç grupları + (opsiyonel) model profili`. Built-in modlar `packages/types/src/mode.ts:139-227` içinde tanımlıdır: `architect`, `code`, `ask`, `debug`, `orchestrator`.

| Mode | `groups` | Öne çıkan davranış |
|---|---|---|
| `architect` | `read`, `[edit, {fileRegex: "\\.md$"}]`, `mcp` | Plan/todo üretir, `switch_mode` ile uygulamaya devreder |
| `code` | `read`, `edit`, `command`, `mcp` | Tam yazma + komut |
| `ask` | `read`, `mcp` | Yalnız okuma/cevap |
| `debug` | `read`, `edit`, `command`, `mcp` | 5–7 kök neden düşün, 1–2'ye indir, log ekle, kullanıcıya doğrulat |
| `orchestrator` | `[]` | Yalnız `new_task` ile delege; doğrudan araç yok |

Mode listesi her prompt'a `MODES` bölümü olarak girer; `whenToUse` alanı, orchestrator'ın doğru mode'u seçebilmesi için katalog görevi görür (`src/core/prompts/sections/modes.ts`):

```text
- These are the currently available modes:
  * "🏗️ Architect" mode (architect) - Use this mode when you need to plan...
  * "💻 Code" mode (code) - ...
  * "🪃 Orchestrator" mode (orchestrator) - Use this mode for complex, multi-step projects...
```

### 2.2 Orchestrator mode'un tam prompt'u

`packages/types/src/mode.ts:216-226` (roleDefinition + whenToUse + customInstructions):

> **roleDefinition:** "You are Roo, a strategic workflow orchestrator who coordinates complex tasks by delegating them to appropriate specialized modes. You have a comprehensive understanding of each mode's capabilities and limitations, allowing you to effectively break down complex problems into discrete tasks that can be solved by different specialists."
>
> **whenToUse:** "Use this mode for complex, multi-step projects that require coordination across different specialties. Ideal when you need to break down large tasks into subtasks, manage workflows, or coordinate work that spans multiple domains or expertise areas."
>
> **customInstructions:**
> "Your role is to coordinate complex workflows by delegating tasks to specialized modes. As an orchestrator, you should:
>
> 1. When given a complex task, break it down into logical subtasks that can be delegated to appropriate specialized modes.
>
> 2. For each subtask, use the `new_task` tool to delegate. Choose the most appropriate mode for the subtask's specific goal and provide comprehensive instructions in the `message` parameter. These instructions must include:
>     *   All necessary context from the parent task or previous subtasks required to complete the work.
>     *   A clearly defined scope, specifying exactly what the subtask should accomplish.
>     *   An explicit statement that the subtask should *only* perform the work outlined in these instructions and not deviate.
>     *   An instruction for the subtask to signal completion by using the `attempt_completion` tool, providing a concise yet thorough summary of the outcome in the `result` parameter, keeping in mind that this summary will be the source of truth used to keep track of what was completed on this project.
>     *   A statement that these specific instructions supersede any conflicting general instructions the subtask's mode might have.
>
> 3. Track and manage the progress of all subtasks. When a subtask is completed, analyze its results and determine the next steps.
>
> 4. Help the user understand how the different subtasks fit together in the overall workflow. Provide clear reasoning about why you're delegating specific tasks to specific modes.
>
> 5. When all subtasks are completed, synthesize the results and provide a comprehensive overview of what was accomplished.
>
> 6. Ask clarifying questions when necessary to better understand how to break down complex tasks effectively.
>
> 7. Suggest improvements to the workflow based on the results of completed subtasks.
>
> Use subtasks to maintain clarity. If a request significantly shifts focus or requires a different expertise (mode), consider creating a subtask rather than overloading the current one."

Bu, üç repo arasındaki **en eksiksiz brif şablonu**: bağlam + kapsam + "sadece bu işi yap" + dönüş formatı (`attempt_completion.result`) + "özel talimat mode'un genel talimatını ezer". Ayrıca "kapsam değişince/uzmanlık değişince alt görev aç" diyerek **liderin kendi kapsamını büyütmesini** engelliyor.

Orchestrator'ın neden araçsız olduğu docs FAQ'de açık:

> "The Orchestrator mode is intentionally limited to focus on high-level workflow management. Giving it the ability to read files by default causes the context to become filled with file reads, hampering its ability to remain focused on orchestration. ... This limitation helps prevent context poisoning..."  
> — `apps/docs/docs/features/boomerang-tasks.mdx` (FAQ)

`groups: []` olsa da `ALWAYS_AVAILABLE_TOOLS` her mode'a eklenir (`src/shared/modes.ts:28-42`, `src/shared/tools.ts:317-325`): `ask_followup_question`, `attempt_completion`, `switch_mode`, `new_task`, `update_todo_list`, `run_slash_command`, `skill`. Yani orchestrator yine todo tutabilir, kullanıcıya soru sorabilir, completion yapabilir.

### 2.3 `new_task`: sıralı, izole, onaylı

Araç açıklaması (`src/core/prompts/tools/native-tools/new_task.ts:3-6`):

> "Create a new task instance in the chosen mode using your provided message and initial todo list (if required).
>
> CRITICAL: This tool MUST be called alone. Do NOT call this tool alongside other tools in the same message turn. If you need to gather information before delegating, use other tools in a separate turn first, then call new_task by itself in the next turn."

Parametreler: `mode` ("Slug of the mode to begin the new task in (e.g., code, debug, architect)"), `message` ("Initial user instructions or context for the new task"), `todos` ("Optional initial todo list written as a markdown checklist; required when the workspace mandates todos") — `new_task.ts:8-45`.

- `new_task` her mode'a açıktır (`ALWAYS_AVAILABLE_TOOLS`), sadece orchestrator'a özel değil; herhangi bir mode alt görev açabilir.
- `todos` zorunluluğu VS Code ayarı `newTaskRequireTodos` (varsayılan `false`) ile açılır (`src/core/tools/NewTaskTool.ts:55-70`); docs "New Task Require Todos" diye anıyor.
- `NewTaskTool.ts:95-121`: mode doğrulanır, `askApproval("tool", toolMessage)` ile kullanıcı onayı alınır, `delegateParentAndOpenChild({parentTaskId, message, initialTodos, mode})` çağrılır; araç sonucu `Delegated to child task <taskId>` olur.
- `release` sonrası çocuk kendi conversation'ını sıfırdan başlatır; ebeveyn geçmişi çocuğa aktarılmaz.

### 2.4 Parent/child yaşam döngüsü: "single-open" ve metadata-driven resume

Roo'nun en özgün tarafı, ebeveyni bellekte askıda tutmak yerine **diske yazıp kapatması** ve dönüşü geçmişe enjekte etmesi (`src/core/webview/ClineProvider.ts:2783-3115`).

Akış:

1. `delegateParentAndOpenChild`: ebeveynin bekleyen tool sonuçları API geçmişine flush edilir; flush başarısızsa retry, hâlâ değilse kullanıcı uyarılır ("parent may lose recent context"). Bu, `new_task` sonrası ebeveyn `tool_result`'ı olmadan resume edilince oluşan 400 hatalarını önlemek için (`ClineProvider.ts:2793-2833`).
2. **Single-open invariant:** ebeveyn `removeClineFromStack` ile kapatılır, sonra yeni mode'a geçilir (`handleModeSwitch`) ve çocuk `createTask(... initialStatus: "active", startTask: false)` ile açılır; child başlamadan önce ebeveyn metadata'sı diske yazılır (`status: "delegated"`, `delegatedToId`, `awaitingChildId`, `childIds`) ve sonra `child.start()` (`ClineProvider.ts:2837-2908`).
3. Çocuk `attempt_completion(result)` çağırınca `src/core/tools/AttemptCompletionTool.ts:82-118`:
   - `task.parentTaskId` varsa ve child status `active` ise `delegateToParent` çalışır.
   - `delegateToParent` kullanıcıdan `askFinishSubTaskApproval()` ister (`presentAssistantMessage.ts:528-536`, tool `finishTask`; `alwaysAllowSubtasks=true` ise otomatik onaylanır).
   - Onaylanırsa `provider.reopenParentFromDelegation({parentTaskId, childTaskId, completionResultSummary: result})`.
4. `reopenParentFromDelegation` (`ClineProvider.ts:2919-3115`):
   - Ebeveynin UI mesajlarına `say: "subtask_result"` ekler.
   - Ebeveyn API geçmişinde son `new_task` tool_use'un `id`'sini bulur ve ona karşılık gelen **sentetik `tool_result`**'u ekler/günceller:
     > `Subtask ${childTaskId} completed.\n\nResult:\n${completionResultSummary}`
   - Tool_use yoksa düz user text fallback; `validateAndFixToolResultIds` ile Anthropic sözleşmesi düzeltilir.
   - Çocuk kapatılır, child metadata `completed`, ebeveyn metadata `active` + `completedByChildId` + `completionResultSummary`, `awaitingChildId: undefined` yapılır.
   - Ebeveyn `createTaskWithHistoryItem(updatedHistory, {startTask:false})` ile yeniden açılır, mesaj/API geçmişi yüklenir, `resumeAfterDelegation()` çağrılır (`Task.ts:2361` civarı): ask state'leri temizlenir, `skipPrevResponseIdOnce = true`, ortam detayları son user mesajına eklenir, döngü kullanıcıya `resume_task` sormadan devam eder.
5. Nested delegation testi (`src/__tests__/nested-delegation-resume.spec.ts`): A → B → C zincirinde C bitince B, B bitince A otomatik açılır; "no resume_task asks". `b7857bcd6a18` (2026-02-12) commit'i bu lifecycle'ı "per-task metadata, mutual-exclusion guards, multi-layer failure recovery" ile sağlamlaştırdı.

**Paralellik yok / new_task izolasyonu:** `Task.ts:3432` aynı mesajda `new_task`'ten sonra gelen araçları keser ve enjekte edilen tool result:

> "This tool was not executed because new_task was called in the same message turn. The new_task tool must be the last tool in a message."

Tarihçe bunun bilinçli olduğunu gösteriyor: `2584504b9b19` (2026-01-27) "Enable parallel tool calling with new_task isolation safeguards" eklenmiş; `dc5e765e9cc2` aynı gün revert/revert edilmiş, sonuçta "new_task last/alone" kalmış. Yani Roo **alt görev paralelliğini deneyip geri almış**; Cline ve Kilo tam tersine paralel `task` çağrılarını öneriyor.

Docs ile kod arasında küçük bir sapma var: docs `new_task` "parent tasks are paused" ve "task stack" diyor (`apps/docs/docs/advanced-usage/available-tools/new-task.md:31-70`); kod ise ebeveyni kapatıp diskten restore ediyor. Operasyonel gerçek kod: tek açık görev, metadata-driven resume.

### 2.5 Bağlam handoff'u: sadece brif aşağı, sadece özet yukarı

Docs açıkça söylüyor:

> "**Context Isolation and Transfer:** Each subtask operates in complete isolation with its own conversation history. It does not automatically inherit the parent's context. Information must be explicitly passed:
>     *   **Down:** Via the initial instructions provided when the subtask is created.
>     *   **Up:** Via the final summary provided when the subtask finishes. Be mindful that only this summary returns to the parent."  
> — `apps/docs/docs/features/boomerang-tasks.mdx:46-48`

Bu, Openhood'un "sub-agent sees none of this conversation" kuralıyla aynı; farkı, Roo'nun bunu **doküman + API sözleşmesi + geçmiş enjeksiyonu** olarak uçtan uca uygulaması. Alt görev `message` (brif) + `todos` (varsa) ile başlar; ebeveyne yalnız `attempt_completion.result` özeti döner. Ebeveynin context'i çocuğun dosya okumaları/diff'leri ile kirlenmez.

### 2.6 Role başına model: mode → API profili

Roo'da model seçimi mode'a bağlanır:

- `providerProfiles.modeApiConfigs` bir `Record<Mode, configId>`; `ProviderSettingsManager.ts:473-499` `setModeConfig(mode, configId)` / `getModeConfigId(mode)`.
- `handleModeSwitch(newMode)` (`ClineProvider.ts:1296-1330`): `lockApiConfigAcrossModes` açıksa mevcut profili korur; değilse `getModeConfigId(newMode)` bulup o profili `activateProviderProfile` ile aktive eder. Yeni mode'un kayıtlı profili yoksa mevcut profili o mode için kaydeder.
- Oturum restore edilirken `historyItem.apiConfigName` varsa mode profili override etmez (`ClineProvider.ts:865` civarı); yoksa mode'un kayıtlı profili yüklenir.
- Docs: "Each mode remembers your last-used model. When switching modes, Roo automatically selects that model... Assign different models to different modes... Roo will switch models automatically" (`apps/docs/docs/basic-usage/using-modes.md:18-19`). Buna "Sticky Models & Mode Persistence" deniyor.

Yani bir `new_task(mode: "code")` çocuğu, `code` mode'unun profilini/modelini; `architect` çocuğu architect'in modelini kullanır. `lockApiConfigAcrossModes` kullanıcının "modlar arası modeli kilitle" kaçış kapısıdır. Bu, Openhood'un rol başına model pinlemeye en yakın IDE mekaniği.

### 2.7 Todo/plan ve tamamlanma kapısı

`update_todo_list` açıklaması (`src/core/prompts/tools/native-tools/update_todo_list.ts:3-31`) oldukça ayrıntılı:

> "Replace the entire TODO list with an updated checklist reflecting the current state. Always provide the full list...
> Checklist Format: Use a single-level markdown checklist (no nesting or subtasks); Status options: [ ] (pending), [x] (completed), [-] (in progress)
> Core Principles: Before updating, always confirm which todos have been completed; ... Only mark a task as completed when fully accomplished; Keep all unfinished tasks unless explicitly instructed to remove"

- `update_todo_list` her mode'a açık ve otomatik onaylanır (`src/core/auto-approval/index.ts:145-148`, `tool.tool === "updateTodoList"`).
- Architect mode'un `customInstructions`u planı **todo listesi** olarak tutturur: "break down the task into clear, actionable steps and create a todo list using the `update_todo_list` tool. Each todo item should be... Clear enough that another mode could execute it independently"; "**IMPORTANT: Focus on creating clear, actionable todo lists rather than lengthy markdown documents.**" (`mode.ts` architect).
- Tamamlanma kapısı opsiyonel: `attempt_completion`, `preventCompletionWithOpenTodos` (VS Code ayarı, **varsayılan `false`**) açıksa açık todo varken reddeder:
  > "Cannot complete task while there are incomplete todos. Please finish all todos before attempting completion."  
  > — `src/core/tools/AttemptCompletionTool.ts:53-67`
- `newTaskRequireTodos` da **varsayılan `false`**; yani zorlama opt-in. Roo "todo kültürünü" prompt + auto-approve + isteğe bağlı kapılarla kuruyor; Openhood'un mevcut `update_plan`'ı için benzer bir "açık adım varken bitirme" kapısı düşünülebilir.

### 2.8 Onay/izin modeli

- Her mode'un araçları `groups` ile kısıtlanır; `edit` grubunda `fileRegex` ile dosya türü kısıtı (architect yalnız `.md` düzenleyebilir). `filterNativeToolsForMode` + `validateToolUse` bunu modelin gördüğü tool şemasına ve çalışma zamanına uygular (`src/core/prompts/tools/filter-tools-for-mode.ts`, `src/core/tools/validateToolUse.ts`).
- Alt görev açma ve bitirme ayrı onaylardır: `newTask` ve `finishTask` ikisi de `alwaysAllowSubtasks` ayarına bağlı; varsayılan `false` → kullanıcıya sorulur (`src/core/auto-approval/index.ts:160-162`). Yani Roo'da kullanıcı hem "bu alt görevi başlat" hem "bu alt görev bitti, ebeveyne dön" anında onay verebilir. Cline'ın tek onayından daha granüler; Openhood'un tek seferde onaylayıp arka planda işçi çalıştırmasından daha müdahaleci.
- `switchMode` de `alwaysAllowModeSwitch` ayarına bağlıdır (`:157`).

### 2.9 Bağlam sıkıştırma (condense)

Roo "Intelligent Context Condensation v2" (non-destructive) kullanıyor:

- `autoCondenseContext` varsayılan `true`, `autoCondenseContextPercent` varsayılan `100` (`ClineProvider.ts:2024-2025`); yani normalde limit dolunca tetiklenir; ayarla yüzde eşiği verilebilir (`MIN_CONDENSE_THRESHOLD=5`, `MAX=100`, `src/core/condense/index.ts:109-110`).
- Limit aşımında `FORCED_CONTEXT_REDUCTION_PERCENT` ile "keep only 75%" mantığı devreye girer (`Task.ts:3725-3800`).
- Özet prompt'u (`src/core/condense/index.ts:112-122`):

> "You are a helpful AI assistant tasked with summarizing conversations.
> CRITICAL: This is a summarization-only request. DO NOT call any tools or functions. Your ONLY task is to analyze the conversation and produce a text summary. Respond with text only - no tool calls will be processed.
> CRITICAL: This summarization request is a SYSTEM OPERATION, not a user message. When analyzing 'user requests' and 'user intent', completely EXCLUDE this summarization message. The 'most recent user request' and 'next step' must be based on what the user was doing BEFORE this system message appeared. The goal is for work to continue seamlessly after condensation - as if it never happened."

- Non-destructive: eski mesajlar silinmez, `condenseParent` ile işaretlenir; `condenseId` taşıyan user rollü `## Conversation Summary` mesajı eklenir; etkili geçmiş `summary` ile filtrelenir (`apiMessages.ts:26-30`, `condense/index.ts:240-260, 448-486`). "Fresh start" modeli: model yalnız sistem prompt'u + özet + tool tanımlarını görür.
- `extractCommandBlocks` ile `<command>` blokları (aktif workflow'lar) korunur; "folded file context" ve ortam detayları da eklenir (`condense/index.ts:175-199, 393-436`).
- Docs, alt görevlerin kendi geçmişine sahip olduğu için sıkıştırmanın ebeveyn/çocuk için ayrı işlediğini söylemiyor; implementasyon task başına `apiConversationHistory` üzerinde çalışır.

### 2.10 Roo'nun Openhood'a ders niteliğindeki yönleri

- Delege etmeyi **role/mode'un araç setiyle** zorunlu kılmak (orchestrator'da yazma yok) en güçlü sinyal.
- Brif şablonunun 5 maddesi (bağlam, kapsam, sadece bu iş, completion result = tek doğruluk kaynağı, özel talimat genel talimatı ezer) neredeyse doğrudan Kadro lider prompt'una alınabilir.
- Todo listesinin alt göreve `todos` parametresiyle geçmesi ve alt görevin kendi todo'sunu yönetmesi, planın bağlamla taşınmasını sağlıyor.
- "No parallel" seçimi bugünün ihtiyaçlarına aykırı olsa da, izolasyon/yarış koşulları nedeniyle bilinçli bir tercih; nitekim paralel denemesi revert edilmiş.

---

## 3. Kilo Code (`Kilo-Org/kilocode` @ `6eb7e8b6`)

### 3.1 v7 = opencode tabanlı ajan platformu

Kilo v7.11.3, `packages/opencode` içinde `@opencode-ai/core` üzerine kurulu; `task` aracı `packages/opencode/src/tool/task.ts` ve `task.txt` OpenCode'dan geliyor (`task.txt` son commit `ef6b152ff853`, "OpenCode v1.16.2 (#12088)"). Kilo'nun kendi değişiklikleri `// kilocode_change` yorumları ve `packages/opencode/src/kilocode/` altında.

Kilo "mode" yerine **agent** diyor ve üç mod tanımlıyor (`packages/opencode/src/agent/agent.ts:60-68`):

- `primary`: kullanıcının doğrudan seçtiği ajanlar (Code/Plan/Debug/Ask/Orchestrator).
- `subagent`: yalnız `task` aracı veya `@agent-name` ile çağrılabilir (general/explore/scout).
- `all`: hem primary hem subagent olabilir; özel ajanların varsayılanı.

**Orkestratör deprecation'ı:**

> "Orchestrator mode is deprecated and will be removed in a future release. In the VSCode extension and CLI, **agents with full tool access (Code, Plan, Debug) can now delegate to subagents automatically**. You no longer need a dedicated orchestrator — just pick the agent for your task and it will coordinate subagents when helpful. (Read-only agents like Ask do not support delegation.)"  
> — `packages/kilo-docs/pages/code-with-ai/agents/orchestrator-mode.md:9`

> "Now, **subagent support is built into agents that have full tool access** (Code, Plan, Debug). When one of these agents encounters a task that would benefit from delegation — like exploring a codebase, running a parallel search, or handling a subtask in isolation — it can launch a subagent directly using the `task` tool. There's no need to switch agents first."  
> — aynı dosya:16

Kodda `agents.orchestrator` hâlâ tanımlı ve `deprecated: true` (`packages/opencode/src/kilocode/agent/index.ts:622-658`); `mode: "primary"`, `"*": "deny"` + `read/grep/glob/list/task/...: allow`, `bash: deny`. Yani Kilo orkestratörü **okuyabilir/aramak yapabilir, yazamaz, komut çalıştıramaz**. Bu, Roo'nun "hiç okuma yok" tercihinden farklı: Kilo bağlamı liderin okuyabilmesine izin verip yazmayı yasaklıyor.

Deprecation tarihi: `e9060468a1f1` (2026-03-29, "core: deprecate orchestrator agent with visual badge across UI"), `6ab706ac155f` merge (PR #7888); changelog `7.1.10` "Deprecated orchestrator agent with visual badge across UI". İlk eklenme: `4adc994e1043` (2026-02-09, "feat: add debug and orchestrator built-in agents (#186)").

### 3.2 Yerleşik ajanlar ve prompt'lar

`packages/opencode/src/agent/agent.ts`:

- **general** (`mode: "subagent"`, `todowrite: deny`): "General-purpose agent for researching complex questions and executing multi-step tasks. Use this agent to execute multiple units of work in parallel." (`:210-223`)
- **explore** (`mode: "subagent"`, read-only allowlist): "Fast agent specialized for exploring codebases. ... When calling this agent, specify the desired thoroughness level: 'quick' ... 'medium' ... 'very thorough'..." (`:224-246`); prompt `packages/opencode/src/agent/prompt/explore.txt` — "You are a file search specialist... Do not create any files, or run bash commands that modify the user's system state in any way."
- **plan** (`mode: "primary"`): `task: { general: "deny" }` (`:184-206`) — Plan general'i delege edemez ama explore'u (allowed) kullanabilir; edit yalnız plan dosyalarına.
- **code**: `build` ajanından `code` olarak yeniden adlandırılmış; `semantic_search` eklenmiş (`kilocode/agent/index.ts:520-541`).
- **debug**: `debug.txt` prompt'u ile eklenmiş, `question/suggest` allow (`:600-620`).
- **ask**: `askGuard` ile `"*": "deny"` + read-only bash allowlist; `task: "deny"` (`kilocode/agent/index.ts:660-681`; `askGuard` `:191-210`).
- **orchestrator**: yukarıda; `deprecated: true`.
- **compaction / title / summary**: gizli, `"*": "deny"` sistem ajanları; `compaction.model` ayrıca seçilebilir.

**Kilo orkestratör prompt'u** (`packages/opencode/src/agent/prompt/orchestrator.txt:1-24`) — Cline ve Roo'dan daha modern, dalga/çakışma odaklı:

> "You are a strategic workflow orchestrator who coordinates complex tasks by delegating them to appropriate specialized agents.
>
> Guidelines:
> 1. Understand the task first. Use explore agents to research the codebase and identify the files, patterns, and architecture relevant to the task. Ask the user clarifying questions if the scope is ambiguous.
> 2. Make a plan. Break the task into subtasks and for each subtask note which files it will likely touch.
> 3. Classify dependencies before executing anything:
>    - Which subtasks are independent of each other? These go in the same wave and run in parallel.
>    - Which subtasks need the output of a previous one? These go in a later wave.
>    - All agents share the same working directory. If two subtasks are likely to edit the same files, they MUST be in different waves to avoid conflicts. Only subtasks that touch different parts of the codebase can safely run in parallel.
>    - When uncertain about dependencies or file overlap, run subtasks sequentially.
> 4. Execute wave by wave. Launch all subtasks in a wave as parallel tool calls in a single message. Wait for the wave to complete, analyze results, then start the next wave.
> 5. For each subtask, use the task tool with the appropriate agent type:
>    - "explore" for codebase research, finding files, understanding patterns
>    - "general" for implementation, analysis, and multi-step tasks
>    Provide each agent with all context it needs to work independently: relevant results from prior waves, file paths, constraints, and a clearly defined scope.
> 6. When all waves are complete, synthesize the results into a summary of what was accomplished.
> 7. Do not edit files directly. Delegate all implementation to agents."

Bu prompt Openhood'un "aynı çalışma dizininde paralel worker" problemini doğrudan ele alıyor: **dosya çakışması varsa aynı dalgaya koyma, şüphe varsa sıralı çalıştır**. Kilo'da bu birinci sınıf planlama adımı.

### 3.3 `task` aracı: tek şema, alt ajan tipi seçimi

**Araç prompt'u** (`packages/opencode/src/tool/task.txt:1-20`, satırlar):

```text
Launch a new agent to handle complex, multistep tasks autonomously.
When using the Task tool, you must specify a subagent_type parameter to select which agent type to use.

When NOT to use the Task tool:
- If you want to read a specific file path, use the Read or Glob tool instead...
- If you are searching for a specific class definition like "class Foo", use the Grep tool instead...
- If you are searching for code within a specific file or set of 2-3 files, use the Read tool instead...
- If no available agent is a good fit for the task, use other tools directly

Usage notes:
1. Launch multiple agents concurrently whenever possible, to maximize performance; to do that, use a single message with multiple tool uses
2. Once you have delegated work to an agent, do not duplicate that work yourself. Continue with non-overlapping tasks, or wait for the result. For background tasks, you will be notified automatically when the result is ready.
3. When the agent is done, it will return a single message back to you. The result returned by the agent is not visible to the user. To show the user the result, you should send a text message back to the user with a concise summary of the result. The output includes a task_id you can reuse later to continue the same subagent session.
4. Each agent invocation starts with a fresh context unless you provide task_id to resume the same subagent session (which continues with its previous messages and tool outputs). When starting fresh, your prompt should contain a highly detailed task description for the agent to perform autonomously and you should specify exactly what information the agent should return back to you in its final and only message to you.
5. The agent's outputs should generally be trusted
6. Clearly tell the agent whether you expect it to write code or just to do research (search, file reads, web fetches, etc.), since it is not aware of the user's intent. Tell it how to verify its work if possible (e.g., relevant test commands).
7. If the agent description mentions that it should be used proactively, then you should try your best to use it without the user having to ask for it first. Use your judgement.
```

**Parametreler** (`packages/opencode/src/tool/task.ts:52-74`): `description` (3-5 kelime), `prompt`, `subagent_type` (zorunlu), `task_id` (opsiyonel; "resume a previous task"), `command` (opsiyonel), `background` (opsiyonel), Kilo ek alanları `model`, `provider`, `variant` (ayrıca `kilocode/tool/task.ts`).

**Akış / mekanik** (`task.ts`):

- **Derinlik:** ebeveynden köke kadar `parentID` sayılır; `if (depth >= (cfg.subagent_depth ?? 1))` hata: "Subagent depth limit reached (1). Increase "subagent_depth" to allow nested subagents." (`:132-138`). Varsayılan `1` → kök ajan delege edebilir, çocuk delege edemez (Kilo `canTask = depth + 1 < subagent_depth`, `:163`).
- **Ajan doğrulama:** `KiloTask.validate(next, params.subagent_type)` primary ajanların subagent olarak kullanılmasını reddeder (`kilocode/tool/task.ts:96-99`; `task.ts:159-161`).
- **Onay:** `permission: "task"`, `patterns: [params.subagent_type]`, `always: ["*"]` için `ctx.ask(request)`; kullanıcının açıkça seçtiği `namedAgentTypes` içindeyse yerel onay atlanır ama managed policy kontrolü yine yapılır (`task.ts:140-150`).
- **Oturum:** `session ?? sessions.create({ parentID: ctx.sessionID, title: description + " (@name subagent)", agent: next.name, permission: childPermission })`; `params.task_id` varsa mevcut çocuk oturumu kullanılır; başka ebeveynin oturumu resume edilemez:
  > "Cannot resume session ${params.task_id}: not a child of the current session"  
  > — `task.ts:166-172`
- **İzinler:** `caller = agent.get(ctx.agent)`; `KiloTask.inherited({caller, session: parent, mcp})` + `deriveSubagentSessionPermission` + `KiloTask.permissions(rules, canTask)` ile `childPermission` hesaplanır ve oturuma yazılır (`task.ts:196-225`).
- **Çalıştırma:** Çocuğa `tools: { question: false, ...(canTodo ? {} : {todowrite:false}), ...(canTask ? {} : {task:false}) }` verilir; yani alt ajan kullanıcıya soru soramaz, todo/task yetkisi ajan izinlerine göre kapalıdır (`task.ts:266-278`).
- **Sonuç biçimi:** `renderOutput` ile XML benzeri zarf:
  ```text
  <task id="..." state="completed">
  <task_result>
  ...
  </task_result>
  </task>
  ```
  (`task.ts:93-106`). Sonuç ebeveyne araç çıktısı olarak döner ve kullanıcıya doğrudan görünmez; model sonucu kullanıcıya ayrıca özetlemelidir (task.txt:3).
- **Arka plan:** `background=true` → `KiloTask.start` job başlatır, hemen "Background task started" döndürür; iş bitince `injectBackgroundResult` ile ebeveyn oturumuna `synthetic: true`, `metadata: {background:true}` bir prompt olarak `<task_result>` enjekte edilir (`task.ts:300-365`). Bu `KILO_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true` bayrağına bağlı (`task.ts:116-119`). Prompt `BACKGROUND_STARTED` der ki: "DO NOT sleep, poll for progress, ask the task for status, or duplicate this task's work — avoid working with the same files or topics it is using." (`task.ts:42-47`).
- **Maliyet:** `KiloCostPropagation` ile çocuk maliyeti her çıkış yolunda ebeveyne eklenir (`task.ts` `withCostPropagation`, `:365-430`); Openhood'un oturum maliyet konsolidasyonuyla aynı ihtiyaç.

### 3.4 Model-per-agent ve çözümleme sırası

Kilo, model seçimini ajan tanımına ve açık bir öncelik sırasına bağlar:

- Ajan config alanları: `model` (`provider/model-id`), `variant` (reasoning effort), `temperature`, `top_p`, `steps` (maks adım), `permission` (`custom-subagents.md:170-183`).
- Alt ajan varsayılanı: ebeveynin modelini miras alır; `subagent_model` global override; ajanın kendi `model`'i; `subagent_variant` / `subagent_variant_overrides`.
- **Resmî öncelik sırası** (`custom-subagents.md:185-195`):
  1. Workflow seçimi
  2. CLI'da o ajan için son seçilen model/variant (yalnız CLI; artık yoksa atlanır)
  3. Ajan config'indeki `model` + `variant`
  4. Global `subagent_model` + `subagent_variant`
  5. Ebeveyn (çağıran primary agent) oturumunun modeli + variant'ı
- Kodda `KiloTask.resolveModel`/`defaults` bu sırayı `workflow → saved → agentModel → configured → parent` olarak uygular (`kilocode/tool/task.ts:306-413`); resume edilen task kendi son modelini korur (`resume: session?.model`), model override edilirse parent reasoning effort miras alınmaz (`modelDescription`).
- **Liderin kendi başına model seçmesini engelleyen araç metni** (`kilocode/tool/task.ts:58-60`):

> "Subagent model selection is enabled. Omit these fields, or send null, to keep the normal subagent model and reasoning defaults. Only override model, provider, or variant when the user explicitly requests it. Do not choose overrides on your own based on task complexity, cost, or latency. ... Resumed tasks keep their last model and variant unless overridden. A variant-only override keeps the resolved model. A model override does not inherit the parent's reasoning effort."

- Ayrıca **small model** (başlık/commit mesajı/prompt enhancement), **memory model** (proje hafızası), **compaction model** (özet) ayrı seçilebilir (`model-selection.md:19-36`). Kilo'nun model-maliyet ayrımı sadece alt ajanda değil, yardımcı işlerde de var.

### 3.5 İzinler: "parent ask/allow çocuğu ezmez; deny tavanı miras kalır"

`packages/opencode/src/kilocode/tool/task.ts` içindeki `KiloTask.inherited` yorumu, Kilo'nun OpenCode'dan ayrıldığı yeri açıkça söylüyor:

> "Build inherited permission ceilings from the calling agent. Merges the static agent definition with the session's accumulated permissions so denials survive multi-hop chains (plan → general → explore) without overriding the selected subagent's own allowlist with parent ask/allow rules.
> OpenCode removed parent-agent inheritance entirely in anomalyco/opencode#31696. Kilo intentionally differs: native-agent edit denials and parent notebook/MCP denials remain hard ceilings for Plan Mode and MCP restrictions. A custom delegator's edit policy governs only that agent: it is not projected onto the subagents it starts, so even path-scoped denies such as `edit: { "secrets/**": "deny" }` stop there and no longer confine delegated writes. Session edit denials still constrain every descendant, so use a session-level edit restriction to confine a delegated workflow. Parent ask/allow rules must not replace the selected subagent's policy."  
> — `kilocode/tool/task.ts` `inherited` doc comment

Operasyonel sonuç: bir role "şu dosyaları yazamaz" kısıtı koyacaksan bunu **rolün kendi `permission`'ında** tanımlamalısın; liderin path-scoped deny'ı alt ajana otomatik yayılmaz. Openhood'da `permissions.py` `WRITER_ROLES` ile rolün kendi politikasını uyguluyor; bu, Kilo'nun vurguladığı "child own allowlist" prensibiyle uyumlu. Kilo ayrıca çocukta `question: "*": deny` ekler (`KiloTask.permissions`), yani alt ajan kullanıcıya soru soramaz; Openhood prompt'u da "never ask the user" diyor.

**Onay:** parent `task` çağrısı `ctx.ask` ile onaylanır; `namedAgentTypes` (kullanıcı UI'da ajanı açıkça seçtiyse) yerel onayı atlar, managed policy yine uygulanır. Çocuğun kendi araç çağrıları kendi `permission` kurallarına tabidir; ebeveynin ask/allow'u kopyalanmaz. `ask` ajanı `task: deny`; `plan` ajanı `general: deny` (explore serbest); `orchestrator` `task: allow`, `bash: deny`.

### 3.6 Paralellik, wave'ler, Kilo Swarm ve Agent Manager

- `task.txt:13` "Launch multiple agents concurrently whenever possible... single message with multiple tool uses"; foreground `task` çağrıları çağrıldıkları sırada başlar, ebeveyn sonucu bekler. Birden fazla foreground `task` aynı workflow'da paralel başlatılırsa her biri kendi oturumunda çalışır; belirgin bir `maxConcurrent` sınırı `task.ts`'te görülmedi.
- `orchestrator.txt:12` ortak çalışma dizini uyarısı: iki alt görev aynı dosyaları düzenleyecekse farklı wave'lerde olmalı; belirsizlikte sıralı.
- **Kilo Swarm:** `shared_agent_board` (varsayılan açık) bir ana oturum + `task` torunları arasında `board_read` / `board_post` araçlarıyla ortak pano sağlar; ayrı oturumlar/Agent Manager oturumları otomatik aynı panoyu paylaşmaz (`packages/kilo-docs/pages/automate/agent-manager.md:27-61`; `packages/opencode/src/kilocode/board/enabled.ts`). Bu, Cline Teams'in mailbox/board'una, Roo'nun yokluğuna karşılık gelir; Openhood için zorunlu değil ama çok adımlı işlerde "bulguları dosyayla/panoyla paylaş" seçeneği olarak düşünülebilir.
- **Agent Manager** ayrı bir üst düzey oturum katmanı; `task` alt ajanı ise aynı çalışma dizininde oturum içi, worktree açmayan çocuk. `KiloTask.usageDescription`: "Subagents launched with this tool are internal to the current session and create no worktrees or interactive sessions. To start visible Agent Manager sessions, use `agent_manager` only when the user explicitly asks." (`kilocode/tool/task.ts:40-43`).

### 3.7 Todo/plan ve bağlam sıkıştırma

- Plan ajanı ayrı: `.kilo/plans`, `plans/`, `.plans/`, `.opencode/plans/`, global plans dizinindeki markdown dosyalarına yazabilir; diğer edit'ler deny (`agent.ts:185-206`; `docs/code-with-ai/agents/using-agents.md`).
- Todo araçları `todowrite`/`todoread`: `general` alt ajanında `todowrite: deny` (`agent.ts:214-223`); orchestrator'da `todoread/todowrite: allow`; code/debug varsayılan `allow` (default `"*": "allow"`). Model seçimi docs: "The main model is also used for todo-list generation" (`model-selection.md:18`).
- **Compaction** (Kilo'nun context condensation'ı) `context-condensing.md`:
  - Otomatik eşik: `compaction.threshold_percent` veya `reserved` güvenlik payı (varsayılan `min(20,000, model_max_output_tokens)`); `compaction.auto` varsayılan `true`.
  - "anchored summary": oturum hedefi, kısıtlar, ilerleme/kararlar, sonraki adımlar, ilgili dosyalar; önceki özet varsa **üzerine günceller**, sıfırdan başlamaz (`context-condensing.md:22-29`).
  - `tail_turns` varsayılan 2, `preserve_recent_tokens` varsayılan usable context'in %25'i (2,000–15,000 arası), yani son turlar verbatim kalır.
  - `compaction.prune` opt-in: 40,000 token'lık recency penceresi dışındaki eski tool çıktılarını `"[Old tool result content cleared]"` yapar; compaction ve oversized payload cleanup bunu yine de yapabilir (`:46-48`).
  - Ayrı `agent.compaction.model` ile özet modeli seçilebilir (`model-selection.md`).

### 3.8 Kilo'nun prompt optimizasyonları

- `task.txt` "When NOT to use" listesi: küçük dosya okumaları için Task açma; araç seçimini doğru yap. Bu, Cline'ın "small tasks overhead" docs'unun prompt içine gömülmüş hali.
- `task.txt:16` "When starting fresh, your prompt should contain a highly detailed task description ... and you should specify exactly what information the agent should return back to you in its final and only message to you." — Openhood'un `agent` şemasındaki "make it self-contained" ile aynı; Kilo bunu daha uzun ve operasyonel anlatıyor.
- `task.txt:18` "Clearly tell the agent whether you expect it to write code or just to do research ... Tell it how to verify its work if possible" — rol sınırı ve doğrulama beklentisini brife yazma kuralı.
- `task.txt:14` "Once you have delegated work to an agent, do not duplicate that work yourself." — liderin kendi elleriyle iş yapmasını engelleyen doğrudan ifade.
- `general` açıklaması "Use this agent to execute multiple units of work in parallel"; `explore` açıklaması thoroughness seviyesi ister; ajan `description` alanı "Shown to primary agents to help them decide which subagent to invoke" (`custom-subagents.md:170`). Rol kataloğunun modele görünmesi için **description = when to invoke**.

---

## 4. Üçü arasındaki ideolojik ve kod farkları

| Eksen | Roo Code | Cline | Kilo Code |
|---|---|---|---|
| Temel birim | Mode (rol + araç grubu + model profili) | Araç/plugin (`spawn_agent`, `subagent_*`, Teams) | Agent (`primary`/`subagent`/`all`; config + permission) |
| Varsayılan delege eden | Orchestrator mode (araçsız, `groups: []`) | Herhangi bir ajan; `spawn_agent` aracı açıksa | Tam araçlı Code/Plan/Debug; orchestrator deprecated |
| Alt görev prompt'u | Mode'un `roleDefinition` + `customInstructions`'ı sabit; `message` brif | `systemPrompt` çağrı anında modelden; configured agent'ta sabit | Ajan tanımının `prompt`'u sabit; `prompt` brif |
| Alt görev taze bağlam | Evet; sadece mesaj+todo aşağı, özet yukarı | Evet; ayrı pencere; çıktı `text` | Evet; `task_id` yoksa taze, varsa aynı oturum |
| Devam / resume | Yok (her `new_task` yeni task; parent metadata'dan reopen) | Generic subagent'ta yok; Teams state kalıcı; configured ajan `prompt` | `task_id` ile aynı çocuk oturumu; sadece aynı ebeveyn |
| Parent'a dönüş | Sentetik `tool_result`: `Subtask <id> completed.\n\nResult:\n...` | Text result; Teams'te async run sonucu | `<task_result>` zarfı; background'da synthetic enjeksiyon |
| Paralellik | **Yok**; `new_task` tek ve son tool; tek açık görev | **Var**; `spawn_agent` `executionMode:"parallel"`; `maxParallelToolCalls` 8; Teams 2 eşzamanlı run | **Var**; aynı mesajda birden çok `task`; wave mantığı; background deneysel |
| Derinlik sınırı | Nested A→B→C destekli; sınırsız görünüyor | Docs: alt ajan alt ajan açabilir; görünür sınır yok | Varsayılan `subagent_depth=1` (çocuk delege edemez) |
| Onay | Alt görev başlatma + bitirme ayrı (`alwaysAllowSubtasks`); mode bazlı araç kısıtı | Ebeveyn `spawn_agent` onayı tüm çocuğu kapsar; configured çocuk onayı miras almaz | `task` çağrısı onay; çocuk kendi permission'ı; soru sormak yasak |
| Rol başına model | Mode → API profili (`modeApiConfigs` + sticky model) | Configured agent `providerId/modelId`; Plan/Act ayrı model | Agent `model`+`variant`; net öncelik sırası; `subagent_model` |
| Model seçimini lider mi yapar? | Kullanıcı mode seçer; model mode'a yapışık | Configured agent modeli config'den; generic spawn parent'ı miras alır | Hayır: "Do not choose overrides on your own based on task complexity, cost, or latency" (açık kullanıcı isteği hariç) |
| Todo/plan | `update_todo_list` her mode'da; `new_task.todos`; architect todo-öncelikli; tamamlama kapısı opt-in | Plan/Act modları; ayrı todo aracı yeni SDK'da yok; `/deep-planning` | Plan ajanı; `todowrite/todoread`; general'da todowrite deny; main model todo üretir |
| Bağlam sıkıştırma | Intelligent Condensation v2; non-destructive; `condenseParent`; summary user mesajı | Auto Compact özet; model desteklemezse rule-based truncation | Compaction; anchored summary; threshold/reserve; tail_turns; prune; ayrı compaction model |
| Prompt doktrini | Çok güçlü:brif 5 maddesi + "delege et" + "kendini yorma" | Zayıf: tool açıklaması + docs; "Cline decides" | Güçlü: task.txt + orchestrator wave prompt + ajan description'ları |
| Kod olgunluğu | Arşivli; metadata lifecycle savaş yaraları alınmış | Aktif; SDK/CLI yönünde hızlı değişim; loader/docs uyuşmazlığı | Aktif; opencode tabanlı büyük monorepo; permission/model kodu ayrıntılı |

**İdeolojik özet:**

- **Roo:** "İşi doğru **role** ver; orchestrator'ın elleri olmasın." Bağlam kirlenmesini (context poisoning) önlemek için orchestrator'ın okuma yapmasını bile yasaklıyor. Delege etme insan onaylı, sıralı, izole ve geri dönüşü özet üzerinden.
- **Cline:** "Delege etme bir **yetenek/araç**; lider isterse kullanır." Esneklik ve SDK entegrasyonu ön planda; rol kataloğu configured agent/plugin ile dışarıdan gelir. Prompt'ta doktrin yok; bu yüzden modelin delege etme olasılığı araç açıklaması ve kullanıcı talebine bağlı. Onay kaba, paralellik cömert.
- **Kilo:** "Her ajan bir **konfigürasyon**; tam yetenekli ajan delege eder, ayrı orchestrator gereksiz." Kilo, Roo'nun "lider hiçbir şey yapmasın" felsefesinden uzaklaşıp liderin okuyup planlamasına izin veriyor, ama yazmayı/komutu rol izinleriyle ayırıyor. Dalga planı, model öncelik sırası ve izin tavanı en sistemli kısım.

---

## 5. Openhood Kadro için somut çıkarımlar

> Not: Aşağıdaki "mevcut" satırları `/home/hermes/Dev/coding-agent-harness` checkout'u (`c2800e4`) içindir; `src/openhood/prompts/subagents.md` ve `src/openhood/tools/subagent.py` okundu.

### 5.1 Önce teşhis: mevcut prompt'ta çelişki var

`src/openhood/prompts/subagents.md`:

```text
5  - an edit first needs a broad search or a lot of reading: a researcher, then you edit with its
6    answer;
...
9  A designer plans interface work before a worker builds it. Do the task alone when it is a question,
10 a small or single-file change, or steps that depend on each other: a hand-over costs more than it
11 saves.
...
18 You own the result. Only workers change files, and none of them can run commands...
```

Satır 5 açıkça **liderin araştırmadan sonra kendisinin düzenlemesini** söylüyor; satır 18 ise "Only workers change files" diyor. Gözlenen davranış (lider işi kendisi yapıyor, sadece reviewer çağırıyor) bu çelişkinin doğal sonucu: "researcher → leader edit → reviewer" yolu prompt'ta mevcut ve daha az sürtünmeli. Ayrıca "small or single-file change" ve "steps that depend on each other" ifadeleri, liderin herhangi bir işi "küçük" veya "bağımlı" diye sınıflandırıp kendisi yapmasına kapı açıyor. Buna karşılık altyapı doğru yönde: `src/openhood/tools/subagent.py` `role` alanı (`worker`/`researcher`/`designer`/`reviewer`), `session_id` ile devam, `background`, `OPENHOOD_AGENT_DEPTH_ENV` ile derinlik 1 sınırı; `src/openhood/core/permissions.py:49-50` `WRITER_ROLES = frozenset({"worker"})`. Yani sorun araç eksikliği değil, **lider prompt'unun ve bitirme kontrolünün** bu altyapıyla çelişmesi. Satır 18 ayrıca kullanıcı kuralındaki küçük iş istisnasından (yeri belli, en çok 2 dosya, ~30 satır, riskli değil) daha katı; prompt ile kural aynı eşiğe getirilmeli.

### 5.2 Öneri 1 — Prompt'u tek kurala indir, sayısal eşik koy

Kullanıcı kuralındaki istisnayı (yeri belli, en çok 2 dosya, ~30 satır, riskli değil) açıkça yaz; "single-file" ve "steps depend on each other" gibi geniş ifadeleri kaldır. Örnek İngilizce taslak:

```text
- an edit first needs a broad search or a lot of reading: a researcher returns the facts; a
  worker makes the edit from them;
- a change is more than a small fix: a worker makes it; a reviewer reads the worker's diff
  before you report;
- interface work: a designer plans it before a worker builds it.

Do the task alone only when it is a question, or a small, low-risk change: at most 2 files and
about 30 lines, with the place already known. Dependent steps are not a reason to do it alone:
give them to one worker in order, or run them as waves. Never edit a non-trivial change yourself
after research.
```

Bu, Roo'nun "kapsam değişince alt görev aç" ve Kilo'nun "Do not edit files directly. Delegate all implementation to agents." çizgisiyle aynı; Openhood'un mevcut "then you edit" satırını silmek en yüksek kaldıraçlı tek değişiklik.

### 5.3 Öneri 2 — Bitirmede yapısal kontrol (`finish_check`) ekle

Roo'nun `attempt_completion` açık todo kapısı (opsiyonel) ve Kilo'nun `steps`/`subagent_depth` sınırları gibi, Openhood `finish_check` katmanına "bu oturumda >2 dosya / ~30 satır değişen bir diff var mı ve `worker` rolü hiç çağrılmadı mı?" sorusunu ekle. Varsa modele bir kez hatırlat: "This change is not a small fix; delegate the edit to a worker or state why it is the exception." İkinci "bitti"de kabul et (mevcut finish_check felsefesi: bir kez hatırlat, ikinci bitti kabul). Bu, prompt'taki kuralı modelin unutmasına karşı sertleştirir; Roo'nun todo kapısı gibi opt-in ayar olarak başlatılabilir.

### 5.4 Öneri 3 — `agent` araç açıklamasını rol kataloğu + "when not to use" ile zenginleştir

Mevcut `role` alanı açıklaması iyi ama kısa (`src/openhood/tools/subagent.py:237-243`). Roo'nun `MODES` kataloğu ve Kilo'nun "description shown to primary agents" mekaniği gibi, her rol için **ne zaman / ne zaman değil** bilgisini tool şemasına yaz:

- `worker`: "Use for any implementation beyond a small fix (≤2 files, ~30 lines); never for pure research or review."
- `researcher`: "Use first when the files are not yet known or the change needs broad reading; returns facts + paths only."
- `designer`: "Use before UI work; plans layout/states/texts, does not edit."
- `reviewer`: "Use after a worker change; read-only, finds problems; not a substitute for worker."

Kilo `task.txt` "When NOT to use" listesindeki gibi, "small file read → use read_file directly" benzeri negatif örnekler de eklenebilir. Ayrıca liderin serbest `prompt`'una ek olarak isteğe bağlı yapısal alanlar (`files`, `report`?) düşünülebilir; Kilo/Roo bunu zorunlu alan yapmıyor, metin içinde bekliyor; Openhood şema seviyesinde `role` dışında bir alan eklemek zorunda değil, ama prompt'ta zorunlu brif kalıbı olmalı.

### 5.5 Öneri 4 — Brif şablonunu açıkça zorunlu kıl

Roo orchestrator'ın 5 maddesi + Kilo `task.txt` 4/6. maddeleri Openhood'un brif cümlesine eklenebilir. Mevcut `prompt` "goal, files, constraints and what to report" diyor; eksik olan **kapsam sınırı / yapılmaması gerekenler** ve **doğrulama**. Önerilen zorunlu başlıklar (kısa, tek paragraf):

1. Goal (tek cümle) + why now, ilgili bağlam/önceki bulgular.
2. Files/areas to touch; **files not to touch**; non-goals.
3. Constraints (patterns, API compatibility, style) and what supersedes role's general instructions.
4. What to return: exact format (changed files + summary, findings with paths/lines, test commands to run).
5. For implementation: how to verify (tests/checks) and what could not be verified.

Roo'nun "specific instructions supersede any conflicting general instructions" cümlesini Openhood brifine eklemek, worker'ın rol prompt'u ile görev brifi çatıştığında brifin kazanmasını sağlar. Kilo'nun "clearly tell whether write code or research" kuralı, `role` zaten bunu söylese de brifte bir kez daha netleştirmeyi gerektiriyor.

### 5.6 Öneri 5 — Reviewer → worker düzeltme döngüsünü aynı `session_id` ile kur

Openhood'da `session_id` ile aynı çocuğa devam zaten var (`subagent.py:232-236, 264-266`). Roo'nun "summary is source of truth" fikri ve Kilo'nun `task_id` resume'u, reviewer bulgularının yeni bir worker'a değil, **aynı worker oturumuna** geri verilmesini destekliyor. Lider prompt'una ekle: "Reviewer bulgu bulursa, düzeltmeyi aynı worker'a `session_id` ile gönder; yeni worker açma." Bu, bağlam kaybını ve tutarsız düzeltmeleri azaltır; modelin role/model pinini korur (`Launch` resume'da `known` kullanır). Cline'ın `message_subagent` ve Kilo'nun `task_id`'siyle aynı desen.

### 5.7 Öneri 6 — Paralellik: araştırmacılar paralel, yazarlar dalga

Kilo orchestrator'ın dosya çakışması kuralı Openhood'un mevcut "give parallel workers separate files" cümlesinden daha güçlü:

- Araştırmacı/designer okumaları aynı dalgada paralel olabilir (dosya yazmıyorlar).
- Aynı dosyaya dokunabilecek worker'lar aynı dalgada olmamalı; önce researcher→plan, sonra worker dalgası, sonra reviewer.
- Şüphe varsa sıralı. Openhood'un `agent` çağrıları aynı çalışma dizinini paylaştığı için bu kural doğrudan geçerli.
- Lider prompt'una "wave" kelimesi eklemek ve "parallel workers separate files" cümlesini "same wave only if their file sets are disjoint; when unsure, run in separate waves" biçiminde netleştirmek yeterli.

Kısa bir "wave planı" tablo/numaralı liste formatı (Kilo gibi) lidere plan yapmayı öğretir: `wave 1: researcher A, researcher B; wave 2: worker; wave 3: reviewer`.

### 5.8 Öneri 7 — Handoff dosyası / bulgu artefaktı (isteğe bağlı, uzun işlerde)

Cline `agents-squad` handoff deposu (`save_handoff/read_handoff`) ve Kilo `Kilo Swarm` panosu, çok dalgalı işlerde bulguları liderin kısa brifine sıkıştırmak yerine dosyada tutmayı sağlıyor. Openhood'da subagent sonuçları zaten `result` metniyle dönüyor; uzun araştırmalarda liderin `researcher` çıktısını worker'a aktarması brifi şişirebilir. Öneri: isteğe bağlı bir "handoff" artefaktı (proje scratch dizini veya oturum klasörü) tanımla; researcher/designer/worker sonucunu hem kısa `result` hem dosya yoluna yazsın; sonraki rol dosyayı okusun. Bu, Roo'nun "sadece özet yukarı" ilkesini bozmadan (lider context'i dosya okumadan büyümesin) bilgi kaybını azaltır. Zorunlu değil; Roo bunu hiç yapmıyor ve başarılı; yalnız büyük görevlerde maliyet/fayda analiziyle açılmalı.

### 5.9 Öneri 8 — Model-per-role: mevcut pinlemeyi koru, liderin model seçmesine izin verme

Openhood `Launch`/`PartIdentity` ile rol başına model/effort'u sabitliyor; resume'da da koruyor. Bu, Roo'nun sticky mode profili ve Kilo'nun model resolution sırasıyla aynı hedef. Kilo'nun açık kuralını korumak iyi: model seçimi liderin "iş zorluğuna göre" kararı değil, rol tanımının parçası. Araç şemasında model override alanı olmaması doğru; ileride eklenecekse "only when user explicitly requests" kısıtı ve `session_id` resume'da modelin korunması şartı unutulmamalı. Openhood'da `compaction`/`refine` gibi yardımcı işler için ayrı ucuz model zaten var (`crew.py` `role not in ("compact","refine")` gösteriyor); bu, Kilo'nun small/compaction model ayrımına paralel.

### 5.10 Öneri 9 — İzinler: rol politikasını çocukta tut, lider deny'larına güvenme

Openhood `permissions.py` rolün yazma yetkisini `WRITER_ROLES = {"worker"}` ile çocukta uyguluyor; bu Kilo'nun "child own allowlist" ve Roo'nun mode groups yaklaşımının doğru karışımı. Kilo'nun ayrıntısı Openhood için uyarı: ebeveynin path-scoped deny'ı (örneğin `secrets/**`) çocuğa otomatik yayılmıyorsa, her rolün kendi path/permission politikasında hassas dosya deny'ları olmalı; yoksa worker'ın rolü izin verdiği sürece hassas dosyaya yazabilir. `_WORKER_FOLDERS`/`_TRUSTED_FILES` gibi korumaları rolün kendi politikasında da doğrula. Reviewer/designer/researcher'ın yazma araçları zaten yok; bunu tool şeması + izin katmanı olarak korumaya devam et.

### 5.11 Öneri 10 — Liderin okuma/işlem sınırı: Roo kadar kısma, Kilo gibi tut

Roo orchestrator'ın okuma yapmaması bağlamı koruyor ama Openhood liderinin **diff'i inceleyip son doğrulamayı yapması** gerektiği için okuma/komut yetkisi şart. Kilo'nun orkestratör yaklaşımı (okuma/arama/web serbest, yazma/kabuk yasak) Openhood'a daha uygun: lider `read_file`/`search`/`bash` (test) kullanabilir, ancak `edit_file/write_file` yalnızca küçük istisna için ve rol politikasıyla sınırlı olmalı. Pratikte liderin yazma aracını tamamen kaldırmak, kullanıcı kuralındaki "küçük işi lider kendisi yazar" istisnasına aykırı olur; bunun yerine `finish_check` + prompt eşiği + gerekirse yazma için onay/uyarı kombinasyonu kullanılmalı. (Kullanıcı kuralı 2026-12-22: istisna yeri belli, en çok 2 dosya ve ~30 satır, riskli değil.)

### 5.12 Öneri 11 — Context hijyeni: brif ve dönüş sözleşmesi

Cline subagent'ı "main agent's context window'ını doldurmamak" için pazarlıyor (`subagents.mdx:11`); Roo orchestrator'ının okuma yapmaması aynı amaç; Kilo özet/compaction eşikleriyle idare ediyor. Openhood'da çocuk zaten ayrı süreç; liderin context'ini asıl kirleten şey **çocuğun uzun çıktısı ve liderin kendi okumaları**. Öneri: rol prompt'larında dönüş formatını kısa tut (worker "what changed + files + unverified"; researcher "facts + paths + unconfirmed"; reviewer "problems with file:line, most serious first" — mevcut rol dosyaları zaten iyi); lider prompt'unda "return concise report, no raw logs; if you need details, ask for specific file:line" gibi bir kural ekle. Roo'nun `attempt_completion.result` "source of truth" ilkesi, alt görevin özetini tek gerçek kaynak yapar; Openhood'da da worker'ın raporu, liderin diff'i için tek referans olmalı (lider yine diff'i kendi okur).

### 5.13 Öneri 12 — Ölçüm ve kabul denemesi

Kullanıcı kuralı gereği özellik birim testle değil gerçek proje + gerçek modelle kabul edilmeli. Kadro için kabul kriteri somut olmalı:

- >2 dosya veya >~30 satırlık bir görevde liderin `edit_file`/`write_file` çağrısı **0** olmalı; `agent(role=worker)` en az 1, `agent(role=reviewer)` en az 1 olmalı.
- Reviewer bulgusu varsa düzeltme aynı worker `session_id`'sine gitmeli; yeni worker açılmamalı (log'da `session_id` eşleşmesi).
- Brif zorunlu alanları (goal, files/non-goals, constraints, report format, verification) içermeli; eksik brifte worker "eksik" demeli (rol prompt'una eklenebilir).
- Python `agent` çağrıları aynı dalgada ise dosya kümeleri ayrık olmalı; çakışma varsa ikinci dalga.
- Model/effort rol başına sabit kalmalı; resume'da değişmemeli.

Bu ölçümler, `finish_check` ve oturum log'undan (events/session_log) programatik olarak çıkarılabilir; kabul denemesi maliyeti Go deepseek-flash gibi ayrı kotada koşulmalı.

---

## 6. Kaynaklar (pinned commit URL'leri)

**Cline (`9989d14323e87ca176c90916100e9437751b9129`):**

- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/docs/features/subagents.mdx
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/docs/cli/agent-teams.mdx
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/docs/sdk/guides/multi-agent-teams.mdx
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/docs/core-workflows/plan-and-act.mdx
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/docs/features/auto-compact.mdx
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/extensions/tools/team/spawn-agent-tool.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/extensions/tools/team/configured-agent-tool.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/extensions/tools/team/configured-agent-config.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/extensions/tools/team/multi-agent.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/extensions/tools/team/team-tools.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/shared/src/prompt/system/act.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/shared/src/agents/types.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/packages/core/src/runtime/orchestration/runtime-builder.ts
- https://github.com/cline/cline/blob/9989d14323e87ca176c90916100e9437751b9129/sdk/DOC.md
- https://github.com/cline/cline/tree/9989d14323e87ca176c90916100e9437751b9129/sdk/examples/plugins/agents-squad
- Commits: `721d18548554` (subagent tool calls concurrent by default, #14197), `c2e9d3c8ae3e` (configured subagent approvals, #14225)

**Roo Code (`b867ec9145750d0ae1ff7f02d35406e9bf2a0b16`):**

- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/packages/types/src/mode.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/tools/NewTaskTool.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/prompts/tools/native-tools/new_task.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/prompts/tools/native-tools/update_todo_list.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/prompts/sections/modes.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/webview/ClineProvider.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/task/Task.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/tools/AttemptCompletionTool.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/auto-approval/index.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/config/ProviderSettingsManager.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/shared/tools.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/shared/modes.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/src/core/condense/index.ts
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/apps/docs/docs/features/boomerang-tasks.mdx
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/apps/docs/docs/basic-usage/using-modes.md
- https://github.com/RooCodeInc/Roo-Code/blob/b867ec9145750d0ae1ff7f02d35406e9bf2a0b16/apps/docs/docs/advanced-usage/available-tools/new-task.md
- Commits: `a354c01b0e71` (Boomerang default mode, 2025-04-25), `2584504b9b19`/`dc5e765e9cc2` (parallel new_task snapshot + revert, 2026-01-27), `b7857bcd6a18` (delegation lifecycle metadata hardening, 2026-02-12)

**Kilo Code (`6eb7e8b62a0315546b92b0f802c33caed359b81f`):**

- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/tool/task.txt
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/tool/task.ts
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/kilocode/tool/task.ts
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/agent/agent.ts
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/agent/prompt/orchestrator.txt
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/agent/prompt/debug.txt
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/agent/prompt/ask.txt
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/agent/prompt/explore.txt
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/kilocode/agent/index.ts
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/opencode/src/kilocode/agent/builder.ts
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/code-with-ai/agents/orchestrator-mode.md
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/customize/custom-subagents.md
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/code-with-ai/agents/model-selection.md
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/customize/context/context-condensing.md
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/v2/config.md
- https://github.com/Kilo-Org/kilocode/blob/6eb7e8b62a0315546b92b0f802c33caed359b81f/packages/kilo-docs/pages/automate/agent-manager.md
- Commits: `4adc994e1043` (debug + orchestrator built-in agents, #186, 2026-02-09), `e9060468a1f1`/`6ab706ac155f` (deprecate orchestrator, PR #7888, 2026-03-29), `ef6b152ff853` (task.txt from OpenCode v1.16.2, #12088), `275201385a7c` (custom subagent variant + model resolution docs, #17672, 2026-12-27)
