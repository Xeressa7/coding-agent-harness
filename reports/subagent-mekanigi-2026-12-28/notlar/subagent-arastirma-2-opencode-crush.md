# OpenCode ve Crush — Subagent / Agent Mimarisi Araştırması (2)

**Tarih:** 28 Aralık 2026
**Kapsam:** `sst/opencode` (bugün `anomalyco/opencode`) ve `charmbracelet/crush`; subagent/agent/task araçları, agent config, prompt metinleri, alt oturum bağlamı, paralel/arka plan çalışma, çıktı/kompaksiyon ve maliyet davranışı.
**Yöntem:** Shallow clone + kaynak kodu ve repodaki dokümanların okunması. Hiçbir araç çalıştırılmadı; bulgular kod ve doküman kanıtına dayalı. Satır numaraları aşağıdaki commit'lere aittir.

---

## 0. Sürümler ve commit'ler

| Proje | Klon | Commit / sürüm | Tarih | Not |
|---|---|---|---|---|
| **OpenCode** | `https://github.com/sst/opencode.git` → `https://github.com/anomalyco/opencode` yönlendirmesi | `0092314572023bbb5504cfabcf79480addb1babd` · `package.json` **2.6.7** | 28 Ara 2026 15:11 -05:00 | TypeScript/Effect monorepo; prompt ve dokümanlar `packages/core/src` + `services/site/src/docs/content` altında |
| **Crush** | `https://github.com/charmbracelet/crush.git` | `625c870cb4dccaf02e97efc58e6c0762dae2eacf` · en son tag **v1.2.1** (HEAD tag'den sonra) | 28 Ara 2026 13:55 -05:00 | Go; `internal/agent`, `internal/config`, `internal/compaction` |

**Commit-pinned URL kalıbı:**
`https://github.com/anomalyco/opencode/blob/0092314572023bbb5504cfabcf79480addb1babd/<path>`
`https://github.com/charmbracelet/crush/blob/625c870cb4dccaf02e97efc58e6c0762dae2eacf/<path>`

---

## 1. Yönetici özeti (Openhood için öne çıkan bulgular)

1. **OpenCode'ta delegasyon varsayılan olarak "kullanıcı açıkça isterse" yapılır.** GPT ailesi prompt'larında birebir şu cümle vardır: *"Do not spawn subagents unless the user or applicable AGENTS.md/skill instructions explicitly ask for subagents, delegation, or parallel agent work."* Kimi prompt'unda ise *"When unsure whether to delegate, do the work directly."* Base prompt'ta (Claude/diğer modeller) delegasyon bölümü hiç yoktur; rehberlik araç açıklaması ve dinamik ajan kataloğundadır. **Liderin işi kendisi yapması sorununun doğrudan bir kaynağı bu olabilir: OpenCode tarzı prompt'lar otonom delegasyonu teşvik etmiyor, çoğu modelde açıkça yasaklıyor.**
2. **Crush'ta tek bir `task` alt ajanı vardır; rol çeşitliliği yoktur.** Erişim `read` (varsayılan) / `write` olarak iki varyanttır; `plan` modunda alt ajan read-only ve bash'sizdir. Alt ajanlar **başka alt ajan başlatamaz**; delegasyon araçları çocuktan silinir. OpenCode ise kullanıcı tanımlı çoklu agent (mode primary/subagent/all, model, permission, description) destekler ve varsayılan derinlik 2'dir (general alt ajan açabilir, explore açamaz).
3. **İki harness de alt ajana ebeveyn konuşmasını vermez.** OpenCode çocuğa taze bağlam + proje talimatları/skills/AGENTS verir; Crush'ta `task.md.tpl` yalnızca görev prompt'u + çalışma dizini/platform/tarih basar; **AGENTS.md/context dosyaları ve skills varsayılan olarak çocuğa gitmez.** İkisinde de çocuk "ne gördüyse onu" son mesajda raporlamak zorundadır.
4. **OpenCode alt ajanları her zaman arka plandadır**; araç hemen `sessionID` döner, çocuk idle olunca ebeveyne `<background-result kind="subagent" ...>` sentetik mesajı gider. Ebeveyne "sleep/poll yapma, çakışmayan iş yap ya da turu bitir" denir. **Crush'ta mod ayrımı vardır:** headless `crush run` yalnızca bloklayan `agent` aracını alır; interaktif TUI yalnızca `agent_dispatch`/`agent_send`/`agent_status`/`agent_stop` arka plan setini alır.
5. **Her iki harness de raporu yalnızca son metinden üretir, ara adımları/araç loglarını ebeveyne taşımaz.** OpenCode son assistant metinlerini (başlangıç sınırından sonra) birleştirir; Crush son step metnini veya hata sınıflandırmasını kullanır. Rapor boyutunda özel bir karakter sınırı yoktur; asıl sınırlar araç çıktısı, step bütçesi ve kompaksiyondadır.
6. **Crush'un alt ajan yaşam döngüsü daha operasyoneldir:** 350 varsayılan `max_subagent_steps`, step limitinde araçsız bir "wrap-up" raporu, döngü/sınıflandırma (`step limit`, `loop`, `cut short`, `halted`, `refused`, `truncated`), etiketle devam (`agent_send`), durdurma (`agent_stop`), maliyeti ebeveyne delta olarak yazma ve raporun budamadan korunması. OpenCode'ta adım sınırı agent config'e opsiyoneldir (varsayılan global subagent step cap yok); karşılığında oturum devamlılığı, model override ve Code Mode ile şema garantili paralel fan-out vardır.
7. **OpenCode'un ileri delegasyon yolu (Code Mode `agent()` / `agent.start()` / `llm()`) varsayılan kapalı bir flag arkasındadır (`codemode_agents`; release'lerde off, local/dev'de on).** Bu yol, bir script içinde `Promise.all` ile fan-out, JSON Schema ile yapılandırılmış sonuç, `agent.start()` ile çok turlu işçi ve `llm()` ile ucuz sınıflandırma sağlar. Crush'ta bunun karşılığı yoktur.
8. **Doküman-kod kayması her iki repoda da var.** OpenCode `tools.mdx` "default nesting depth is one" ve "general ... cannot launch more subagents" diyor; kod `subagent_depth ?? 2` ve general'de yalnızca `question` deny var (test: general bir seviye daha açabiliyor). Crush'un interaktif araç setinde `agent` yokken `agent_dispatch` açıklaması "use `agent`, which blocks" diyor. Openhood için ders: prompt/araç/izin metinleri tek kaynaktan üretilmeli ve model bazlı prompt override'ları delegasyon kuralını sessizce silebilir.

---

## 2. OpenCode — ayrıntılı kanıt

### 2.1 Agent tanımı, modlar, izinler

Agent şeması (`packages/schema/src/agent.ts`):

```ts
model?: Model.Ref
system?: string
instructions?: string | { selected: string; unselected: string }
description?: string
mode: "subagent" | "primary" | "all"
hidden: boolean
steps?: PositiveInt
permissions: Permission.Ruleset
```

Config alanları (`packages/schema/src/config/agent.ts` / V1 `packages/core/src/v1/config/agent.ts`): `model`, `variant`, `prompt`/`system`, `description` (`"Description of when to use the agent"`), `mode` (`subagent`/`primary`/`all`), `hidden`, `steps` (`"Maximum number of agentic iterations before forcing text-only response"`), `permission`. Markdown ajanları `~/.config/opencode/agents/<name>.md` veya `.opencode/agents/<name>.md`; gövde `system` prompt olur (`services/site/src/docs/content/agents.mdx:9-70`). `mode` verilmezse yeni özel ajan `primary` olur; alt ajan olması için açıkça `mode: subagent` gerekir (`agents.mdx:196-204`).

Yerleşik ajanlar (`packages/core/src/plugin/agent.ts`):

| Ajan | Mod | Ek izin / prompt |
|---|---|---|
| `build` | primary | `question` allow; varsayılan tüm araçlar allow, `.env` okuma ask |
| `plan` | primary | `question` allow; `edit` plan dosyaları dışında deny (doküman/eklenti tarafı) |
| `general` | subagent | `question` **deny**; geniş araç erişimi; **subagent izni deny edilmiyor** |
| `explore` | subagent | Tümü deny; yalnız shell, grep, glob, read, webfetch, websearch, external_directory allow; `subagent` deny; ayrıca `PROMPT_EXPLORE` |
| `compaction`, `title`, `summary` | primary, hidden | Bakım ajanları |

`explore` prompt'u (`packages/core/src/plugin/agent.ts:8-18`):

> `You are a file search specialist. You excel at thoroughly navigating and exploring codebases.`
> `- Your role is EXCLUSIVELY to search and analyze`
> `- Parallelize independent tool calls for searches and reads whenever possible`
> `- Return file paths as absolute paths in your final response`
> `- You MUST NOT create, modify, delete, move, or copy files, including temporary files and reports`
> `- Shell commands MUST be read-only. NEVER run commands that write files or change system state`

`general` açıklaması (`agent.ts:71-75`):

> `"General-purpose agent for researching complex questions and executing multi-step tasks. Use this agent to execute multiple units of work in parallel."`
> `item.permissions.push({ action: "question", resource: "*", effect: "deny" })`

`explore` açıklaması (`agent.ts:79-81`):

> `"Read-only search agent for broad searches, when an answer means looking across many files, directories, or naming conventions and you only need the conclusion, not the file contents. It works from excerpts rather than whole files, so it finds code but doesn't review or audit it."`

Dokümanlarda model/izin/bağlam sözleşmesi (`services/site/src/docs/content/agents.mdx:121-124, 229, 272`):

> `Subagents run with fresh context in their own child sessions. They always run in the background: the parent receives a report when a child goes idle, and again after each later round of work. The parent agent's subagent permissions control which agents it may launch; the child uses its own configured permissions.`
> `- A subagent uses its configured model, or inherits the parent session's model when none is configured.`
> `A custom subagent uses its own permissions, not a subset of its parent's permissions.`

**Dikkat:** Özel bir alt ajan varsayılan `Agent.default` izinlerini alır (`*` allow). `general`/`explore` gibi `question` deny eklenmezse alt ajan kullanıcıya soru sorabilen bir araca sahip olabilir. Openhood'da alt ajanlarda `ask_user`/`question` kapatılmalı; sorular lidere dönmeli.

### 2.2 `subagent` aracı — birebir açıklama

`packages/core/src/tool/plugin/subagent.ts:53-58`:

```text
Spawns an agent in a child session to work on the specified task.
Subagents always run in the background: the call returns immediately with a sessionID, and you receive a `<background-result kind="subagent">` message when the child goes idle.
Keep working on non-overlapping tasks, or briefly tell the user what you launched and end your response. Do not sleep, poll, or proactively check on the child's progress.
New child sessions start with fresh context, so include all relevant context and instructions when you don't pass a sessionID.
Pass the returned sessionID to continue that specific child conversation. A follow-up to a running child joins its current run.
```

Girdi alanları (`subagent.ts:30-49`):

- `agent`: `"The type of specialized agent to use for this task. If the user asks for a subagent by a name that is not one of the available subagents, they most likely mean a model: pick a suitable agent and pass the name through the model parameter instead."`
- `description`: `"A short 3-5 word label for the task, displayed to the user"`
- `prompt`: `"The task for the subagent to perform"`
- `model`: `"NEVER set this unless the user explicitly asks for a particular model or variant. It must be a chat model; image and decision models can't run subagents. The value is written as \"providerID/modelID\", or \"providerID/modelID#variant\" to include a variant. Do not guess the ID: look the model up with the models tool, filtering to your own provider first."`
- `sessionID`: `"Send a follow-up to an existing subagent, running or finished. Omit to start a new one."`

Araç hemen dönen cevap (`subagent.ts:20-27`):

```text
The subagent is working in the background (sessionID: ${sessionID}). You will receive a <background-result kind="subagent"> message when it goes idle.
DO NOT sleep, poll, proactively check on its progress, or duplicate this subagent's work.
Work on non-overlapping tasks, or briefly tell the user what you launched and end your response.
To send it follow-ups or change its instructions while it runs, call subagent again with this sessionID.
```

### 2.3 Spawn mekaniği (`subagent.ts:62-205`)

1. Parent session bulunur; `SubagentDepth.reached(parent, sessions, config)` kontrol edilir. Varsayılan `experimental.subagent_depth ?? 2` (`packages/core/src/session/subagent-depth.ts:13`). Aşımda `Subagent depth limit reached (${limit}). Increase "experimental.subagent_depth" to allow nested subagents.`
2. `agent` çözülür; yoksa `Unknown agent`; `mode === "primary"` ise `Agent ${input.agent} cannot run as a subagent`.
3. Parent'ın `subagent` izni `resources: [agent.id]` için `assert` edilir; izin yoksa `Subagent denied: ${agent.id}`.
4. `sessionID` verilmişse çocuk parent'a ait mi diye bakılır; değilse `Session ... is not a child of the current session`. Kod Modu'nun kapanmış `agent()` çocuğuysa devam reddedilir.
5. Devam eden çocukta `switched` ise ajan değiştirilir; `model` override veya yeni ajanın modeli uygulanır; **explicit model > agent config model > inherited**.
6. Yeni çocukta `parentID`, `title: input.description`, `agent: agent.id`, `model` ile `sessions.create`.
7. `parent.model.variant === "persistent"` ise kalıcı akıl yürütme miras alınmaz: *"A subagent is an independent conversation; don't implicitly inherit persistent reasoning."* (`subagent.ts:149-153`).
8. İlk prompt: `["You are a subagent spawned by another session.", input.prompt].join("\n")` (`subagent.ts:193`). Devam turlarında yalnızca yeni prompt (`input.prompt`) gider.
9. `context.progress({ sessionID, status: "running" })`; `SubagentJob.start(recovery)` ile iş kaydı açılır; araç `{ sessionID, status: "running" }` döner.

**Bloklayan subagent yoktur:** `subagent` her zaman arka plandır; en yakın bloklayan mekanizma Kod Modu içindeki `await agent(...)` (`agent()` çocuğu bitince kapanır) veya `agent.start()` işçisidir. Bu ikisi de `codemode_agents` flag'ine bağlıdır (bkz. 2.6).

**Çocuk bağlamı:** Ebeveyn konuşması, araç çıktıları veya parent'a özel instruction entry'leri yoktur. Çocuk kendi oturumunun standart kaynaklarını alır: proje talimatları/AGENTS, skills, MCP talimatları, makineler, referanslar, cwd/env ve kendi `system` prompt'u. `packages/core/src/session/context.ts:279-296` yorumu bunu açıkça söyler:

> `// Ordered from most to least shared across sessions so the baseline stays a reusable`
> `// prompt-cache prefix: user-level catalog and guidance, then project instructions, then`
> `// the date and environment, which vary by day and directory.`

Kod Modu rehberi de (`packages/core/src/tool/plugin/codemode-agents.md:28`): *"The child starts with no context: put everything it needs in the prompt (paths, what to look for, what to return). It gets the project's instructions files itself."*

### 2.4 Rapor, devam ve sahiplik

Rapor gövdesi (`packages/core/src/session/execution/subagent-report.ts:112-131`):

- Başarısız: `status: "error"`, `body: outcome.error.message`
- Kesilen: `status: "cancelled"`, `body: "Subagent cancelled"`
- Başarılı: `turnFinalAssistantsAfter({ sessionID, afterSeq: startedSeq })` ile **başlangıç sınırından sonraki son assistant mesajları** alınır; `startedSeq` yoksa yalnızca son assistant (`slice(-1)`) kullanılır; metin yoksa `NO_TEXT = "Subagent completed without a text response."` (`packages/core/src/session/subagent-completion.ts:10`).

Teslim (`subagent-completion.ts:69-84`): ebeveyn oturumuna `sessions.synthetic(...)` ile **user-role sentetik mesaj** olarak girer; `delivery: "steer"` ve `wake: true` (`subagent-report.ts:174-183`). Biçim:

```text
<background-result kind="subagent" sessionID="ses_..." state="completed" description="...">
... final assistant text(s) ...
</background-result>
```

`packages/core/src/session/runner/prompt/system.txt:6` bu mesajı modele şöyle tanıtır:

> `- Background work is reported as harness input: user-role messages containing <background-result> XML. They are not the user speaking, and never something you write yourself: do not reproduce the XML in your own output. Distinguish them by the <background-result> opening tag.`

**Rapor tutma (held):** Çocuk idle olsa bile kendi arka plan işleri (shell/subagent) sürüyorsa rapor bekletilir; `SubagentReport.prepare` `blockingFor(sessionID)` sıfır olana kadar `held` tutar, `recheck` ile teslim eder (`subagent-report.ts:263-355`). Amaç: ebeveynin yarım cevabı "bitti" sanmaması. `SubagentJob` işi restart'ta `rehydrate` edilir; rapor outbox'ı kaybolmaz (`subagent-job.ts:120-142`).

**Devam:** `sessionID` ile aynı çocuk oturumuna follow-up; çalışan çocuğa follow-up çalışan run'a katılır (`input.prompt` inbox'a girer). `existing` çocukta ajan değiştirilebilir, model override uygulanabilir; kapanmış Kod Modu `agent()` çocuğu reddedilir (`subagent.ts:119-147`).

**Derinlik/çocuk sınırı:** `context.ts:241-244`:

```ts
const delegate =
  !Permission.Policy.isActionDenied(policy, "subagent") &&
  (yield* SubagentDepth.reached(session, store, config)) === undefined
if (!delegate) available.hidden.add("subagent")
```

Yani izin yoksa veya derinlik dolduysa araç **hata vermez, araç listesinden gizlenir**; prompt maliyeti düşer ve model çağırmayı denemez.

**Dinamik katalog (`subagent.ts:227-246`):** Alt ajan listesi modelin gördüğü `subagent` araç açıklamasına eklenir:

> `Available subagents:`
> `- ${agent.id}: ${agent.description ?? "This subagent should only be called when explicitly requested."}`

`mode === "primary"`, `hidden` veya `subagent` izni deny olan ajanlar listelenmez; id'ye göre sıralanır. **Açıklaması olmayan alt ajan "only when explicitly requested" olarak işaretlenir** — Openhood rol açıklamalarının tetikleyici metin olarak kritik olduğunu gösterir.

### 2.5 Prompt'lar: delegasyon rehberi model ailesine göre değişiyor

Base prompt (`packages/core/src/session/runner/prompt/system.txt`):

```text
You are an AI agent running in OpenCode, a coding agent harness. Help the user accomplish their goals using the tools you have available.

# Harness
- Responses are rendered as GitHub-flavored Markdown.
- `<system-update>` blocks are harness instructions, not user-authored content. Read and follow them.
- Background work is reported as harness input: user-role messages containing `<background-result>` XML. They are not the user speaking, and never something you write yourself: do not reproduce the XML in your own output. Distinguish them by the `<background-result>` opening tag.
- Run independent tool calls in parallel. They run at the same time, so they can't depend on each other.
${OPENCODE_TOOL_GUIDANCE}

# Communication
- Use clear file paths when referring to files.
- Keep responses clear and concise, and avoid unnecessary technical jargon.

# Working in codebases
- Keep changes consistent with the structure, naming, style, and patterns of the surrounding code.
- Treat unfamiliar files or changes as potential user work and investigate before deleting or overwriting them.
```

Base prompt'ta **delegasyon bölümü yoktur**. Model-özel override'lar (`packages/core/src/plugin/optimize.ts`):

| Prompt dosyası | Uygulanış | Delegasyonla ilgili birebir satır |
|---|---|---|
| `packages/core/src/plugin/system-prompt/gpt.txt:32` | GPT (astra olmayan) override | `Do not spawn subagents unless the user or applicable AGENTS.md/skill instructions explicitly ask for subagents, delegation, or parallel agent work.` |
| `.../gpt-6.2.txt:67` | GPT-6.2 / gpt-sol-latest vb. override | aynı cümle |
| `.../gpt-astra.txt:46` | GPT-astra <6.3 override | aynı cümle |
| `.../gpt-astra-6.3.txt:67` | GPT-astra ≥6.3 override | aynı cümle |
| `.../kimi.txt:1` | Kimi ailesine **append** | `Handle known lookups and brief checks yourself unless asked to use a subagent. Once you start a subagent, wait for its result instead of repeating the same work yourself. When unsure whether to delegate, do the work directly.` |
| `.../anthropic.txt` | Claude'a append | Yalnızca kod yorumu yoğunluğu; delegasyon yok |
| `.../meta.txt`, `meta-ember.txt` | Muse modellerine append/after-first-line | Delegasyon yok |

`optimize.ts:107-116` ayrıca şunu yapar: eğer agent'ın kendi `system`'i varsa model-özel optimizasyon **uygulanmaz**; yoksa base prompt değiştirilir/eklenir. Yani özel bir agent prompt'u yazan kullanıcı delegasyon kuralını kendi metnine koymak zorundadır.

**Önemli:** GPT prompt'larındaki "Do not spawn..." kuralı, "kullanıcı/AGENTS/skill açıkça istemedikçe" koşuluyla çok katıdır. Liderin kendi işini yapma eğilimini açıklamak için bu birebir kanıttır. OpenCode'un kendi dokümanı bile örneği kullanıcı isteğiyle verir (`agents.mdx:26-29`: *"Use the reviewer subagent to review my current changes."*).

### 2.6 Kod Modu (`execute`) — şema garantili paralel delegasyon

`packages/schema/src/config/flag.ts:27` açıklaması:

> `codemode_agents: "Let Code Mode scripts start subagents with agent() and make single model calls with llm(), each optionally returning a value checked against a schema, so one script can fan work out, verify it and combine the results."`

Flag yorumu: *"Flags default to on in local and dev builds and off in releases, except for `optInOnly` flags."* Yani release'te varsayılan kapalı; `OPENCODE_FLAGS` veya `experimental.codemode_agents` gerekir.

Rehber (`packages/core/src/tool/plugin/codemode-agents.md`) ve dinamik instruction (`packages/core/src/codemode/agents.ts:246-288`) öne çıkan satırlar:

- `agent(prompt, options?)`: *"Starts a subagent in its own child session, with tools, waits for its result, and closes it."* (`codemode-agents.md:7`)
- `agent.start(options?)`: *"Starts a reusable worker handle for multi-turn `ask()` calls in one script, with clean closure."* (satır 8)
- `llm(prompt, options?)`: *"One model call: no tools, no conversation history."* (satır 9)
- *"Use `agent()` when a step needs tools or its own child session, `agent.start()` when one child should keep its history across turns, and `llm()` when the script already has the text."* (satır 11)
- *"The child starts with no context: put everything it needs in the prompt (paths, what to look for, what to return). It gets the project's instructions files itself. Its result goes to your script, not to a person, so ask for data, not prose."* (satır 28)
- *"Calls run concurrently when you start them before awaiting: `const results = await Promise.all(files.map((file) => agent(...)))`"* (satır 119-125)
- *"**Fan out, then verify.** Finders return candidates; independent agents try to disprove each one; keep what survives. Verifiers that try to refute catch more than ones that confirm."* (satır 158)
- *"Keep each agent's task small and specific, with a clear result. One agent per file or per finding beats one agent for everything."* (satır 168)
- *"Agents that edit files at the same time can overwrite each other. Give them separate files, or have them return changes and apply them yourself."* (satır 169)
- *"Return the summary the user needs from the script, not every raw result: the script's return value is what you read next."* (satır 170)
- `Promise.all` ilk hatada reddeder; *"Use `Promise.allSettled` when some may fail and the rest are still useful, and map results back by index..."* (satır 130)
- *"After any call hits a usage or rate limit, no more calls start: they would fail the same way."* (satır 131)
- *"Read a small shared file once and include it in worker prompts instead of having each worker read it."* (`codemode/agents.ts:253`)

**Şema ve retry mekaniği:** `structured_output` aracı yalnızca şemalı Kod Modu çocuğuna görünür; model şemaya uymayan sonuç verirse *"The result does not match the required schema: ... Call structured_output again with a corrected result."*; `REMINDER_PROMPT` bir kez hatırlatır; `agent()`/`worker.ask()` için `retries` 0–3 ek deneme; `llm()` toplam 3 şema denemesi (`codemode-agents.ts:36-58, 840+`; rehber "Schemas" bölümü). `agent.start()` aynı işçide implement → test → düzelt döngüsüne izin verir; `worker.close()` çocuğun arka plan işlerini de kapatır.

Bu, OpenCode'un "lider işi kendisi yapmasın" senaryosuna en güçlü teknik cevabıdır; ancak varsayılan kapalı olduğu için ana `subagent` aracı gibi yaygın değildir.

### 2.7 Kompaksiyon, çıktı sınırları, maliyet

- **Kompaksiyon:** Varsayılan `auto: true`, `keep: 15_000`, `background: true` (`packages/core/src/session/compaction.ts:275`). Özet modeli ayrı `agents.compaction.model` ile değiştirilebilir. Özet prompt'u (`compaction.ts:220`): *"Summarize only what the user and the assistant said and did. Leave out instructions and setup the assistant was given rather than told by the user: repository conventions, instruction files such as AGENTS.md, and environment details like this session's ID. The next agent receives current versions of all of these separately."* Yani AGENTS.md talimatları özete kopyalanıp bayatlatılmaz; yeni bağlamda güncel hali ayrıca gelir.
- **Alt ajan listesi checkpoint'te:** `SessionCompactionSubagents.collect` üst oturumun doğrudan çocuklarını toplar: çalışanlar önce, `MAX_IDLE = 10` en son güncellenen idle çocuk, toplam `MAX = 20`; başlık 120 karaktere kısaltılır (`packages/core/src/session/compaction-subagents.ts:14-16, 26-68`). Not (`:72`): *"<subagents> lists this session's direct subagent sessions, with their status when this checkpoint was written; a subagent whose own background work is still going counts as running."* Bu, bağlam sıkıştırıldıktan sonra liderin aktif işçileri unutmasını engeller.
- **Araç çıktısı sınırı:** `MAX_LINES = 2_000`, `MAX_BYTES = 50 * 1024` (50 KiB); aşan çıktı diske kaydedilir ve baş/son özeti modele döner (`packages/core/src/tool-output.ts:14-15, 76-110`). **Subagent raporu bu truncation'dan geçmez**; son assistant metni olduğu gibi sentetik mesaja girer. Rapor boyutunu sınırlayan ayrı bir kod yolu yoktur.
- **Adım sınırı:** `Agent.Info.steps` opsiyoneldir; `llm.ts:49-50` son adımda araçları kaldırıp şu mesajı ekler: *"This is your last step: tools won't run. Reply with what you did, what's left, and what to do next."* Yerleşik `general`/`explore` için `steps` atanmamıştır; yani varsayılan global subagent step cap yoktur (modele/ajana bırakılmıştır).
- **Maliyet:** Alt oturum maliyeti üst oturum toplamına dahildir; API dokümanı (`packages/desktop/crates/opencode-plugin-spec/docs/api.md:3474`): *"`cost` | `number` | What it cost in USD, its subagents' sessions included."* TUI footer (`packages/tui/src/feature-plugins/prompt/footer.tsx:48-56`) `subagentCost = totalCost - ownCost` hesaplayıp `"$x sub"` gösterir; `SessionStats` ayrı `subagents` sayacı ve maliyet toplamı tutar (`packages/core/src/session/stats.ts:106-163`). Alt ajanların model bazlı token/cache kırılımı `models` içinde toplanır.

### 2.8 OpenCode'un rol/doğrulama karşılıkları

OpenCode'ta yerleşik `reviewer` veya `designer` yoktur. `docs/agents.mdx:7-20` örnek olarak kullanıcıya `.opencode/agents/reviewer.md` yazdırır:

```md
---
description: Reviews changes for correctness and regressions
mode: subagent
model: anthropic/claude-sonnet-5-5#high
permissions:
  - action: edit
    resource: "*"
    effect: deny
  - action: shell
    resource: "*"
    effect: deny
---
Review the current changes. List findings in severity order with file and line references.
```

Bu, Openhood'un rol bazlı modellerini ve `reviewer`/`designer` ayrımını karşılayabilecek en yakın OpenCode mekanizmasıdır: rol = ayrı agent dosyası; `description` = modelin seçim tetikleyicisi; `model` = rol modeli; `permissions` = araç kısıtı; gövde = rol prompt'u. `general`/`explore` dışında rol yoktur; kullanıcı tanımlar.

**Doğrulama zorlaması:** `subagent` prompt'unda doğrulama kuralı yoktur; yalnızca Kod Modu rehberinde "fan out, then verify" ve "try to disprove" deseni vardır. `explore` salt-okuma rolü kod incelemesi/audit için değil arama için tasarlanmıştır (`"works from excerpts rather than whole files, so it finds code but doesn't review or audit it"`).

---

## 3. Crush — ayrıntılı kanıt

### 3.1 Ajan modeli: tek `task` ajanı, iki erişim varyantı

Crush'ta kullanıcı tanımlı agent listesi yoktur; üç yerleşik ajan vardır: `coder`, `plan`, `task` (`internal/config/config.go:67-69, 1613-1640`). `task` şu şekilde kurulur (`config.go:1622-1630`):

```go
AgentTask: {
    ID:           AgentTask,
    Name:         "Task",
    Description:  "An agent that helps with searching for context and finding implementation details.",
    Model:        SelectedModelTypeLarge,
    ContextPaths: c.Options.ContextPaths,
    AllowedTools: resolveTaskTools(allowedTools),
    // NO MCPs or LSPs by default
    AllowedMCP: map[string][]string{},
},
```

`resolveTaskTools` (`config.go:1554-1587`): `glob, grep, ls, sourcegraph, view` + `bash`; `lsp_call_hierarchy, lsp_definition, lsp_symbols` yalnızca `enabled_tools` ile açılmışsa listeye girer (bu LSP araçları `optInToolNames` içindedir, varsayılan olarak `disabled`'a eklenir; `config.go:1527-1538, 1603-1608`). Yani **varsayılan `read` task ajanı dosya okuyabilir, grep/glob/ls/sourcegraph yapabilir, bash çalıştırabilir; edit/write yapamaz.** `write` varyantı `writeAgentConfig` ile coder'ın `AllowedTools`'unu alır, ancak `AllowedMCP` boş kalır (`agent_tool.go:33-41`). MCP task'a varsayılan kapalıdır; LSP lookup araçları opt-in'dir; kullanıcı MCP'yi coder'da açsa da task MCP göremez (yorum: *"NO MCPs or LSPs by default"*).

`plan` ajanı `readOnlyParent` döndürür (`agent_tool.go:51-58`): `taskAgents` yalnızca `read` varyantını üretir; `resolveSubAgent` `write` istenirse *"plan mode subagents are read-only; omit access or pass \"read\""* der. Ayrıca plan modunda read varyantından `bash` silinir (`taskAgentConfig`, `agent_tool.go:107-119`). Yani **plan modunun "dosya değiştirme/komut çalıştırma yok" vaadi alt ajana da yayılır.**

Kullanıcı ajanları yalnızca **prompt dosyası override'ı** ile değiştirebilir (`option prompt coder/task/plan/...`; `docs/configuration/07-prompts.md`); yeni rol/agent tanımlayamaz. `task` prompt'u Go template'tir ve `{{.CanWrite}}`, `{{.WorkingDir}}`, `{{.IsGitRepo}}`, `{{.Platform}}`, `{{.Date}}` alanlarını kullanır (`internal/agent/templates/task.md.tpl`).

### 3.2 Alt ajan prompt'u — birebir metin

`internal/agent/templates/task.md.tpl`:

```text
You are a subagent for Crush. You were given a single task by a parent agent that cannot see your work, only your final message. Use the tools available to you to complete the task and report back.

<rules>
1. Your final message is the entire deliverable. The parent agent has none of your context, so state findings in full rather than referring to what you saw.
2. Match the length of the answer to the task. A lookup deserves a line; a review of several files deserves the findings, each with a file path and what is wrong. Skip introductions, conclusions, and restatements of the task either way.
3. When relevant, share file names and code snippets relevant to the query.
4. Any file paths you return in your final response MUST be absolute. DO NOT use relative paths.
{{if .CanWrite}}5. You can edit files. Make the changes the task calls for, then report what you changed and anything you deliberately left alone.{{else}}5. You cannot edit or write files. Report what should change and let the parent agent decide.{{end}}
6. Report only what you verified. If the task asked for something you could not determine, say so instead of filling the gap.
</rules>

<env>
Working directory: {{.WorkingDir}}
Is directory a git repo: {{if .IsGitRepo}} yes {{else}} no {{end}}
Platform: {{.Platform}}
Today's date: {{.Date}}
</env>
```

**Kritik fark:** Bu template'te `{{.ContextFiles}}`, `{{.GlobalContextFiles}}`, `{{.AvailSkillXML}}` **yoktur**. Yani alt ajan AGENTS.md/CRUSH.md proje talimatlarını, global talimatları veya skill listesini otomatik almaz. (PromptDat bu alanları taşır; özel override yazılırsa kullanılabilir.) `config.go` `AgentTask.ContextPaths` atasa da varsayılan `task.md.tpl` bunları render etmez. Pratik sonuç: **alt ajanın tek bağlamı görev prompt'u + env'dir**; kural dosyalarını bilmesi gerekiyorsa başlık prompt'una yazılmalı veya çocuğa okuması söylenmelidir.

### 3.3 Araçlar ve mod ayrımı: interaktif = dispatch, headless = bloklayan `agent`

`internal/agent/templates/agent_tool.md` (bloklayan `agent`):

```text
Run a subagent in its own context and block until it returns one result. Use it to keep your context clean or to fan out independent work: several calls in one message run concurrently (up to 5).

`access`: `read` (default) gets glob, grep, ls, view, bash, and LSP tools, and cannot edit. `write` adds editing tools for a self-contained change. In plan mode subagents are read-only and also lack bash. Give parallel write subagents non-overlapping scopes. Subagents cannot launch subagents.

The prompt is all it sees, not your conversation or other subagents. Write a standalone brief with an explicit scope, what to do, and what to return.

You get one response and cannot follow up. If the work needs back-and-forth, do it yourself. If it stops at its step limit or loops, the result may give a label you can pass to `agent_send` to continue it.
```

`internal/agent/templates/agent_dispatch_tool.md` (arka plan `agent_dispatch`):

```text
Start a background subagent. It returns at once with the subagent's name (your `label` with a first name added, e.g. `betty-date-impl`). The result arrives later as a `<subagent-report>` under that name and wakes you with a new turn. Do other independent work, then end your turn. Do not poll or sleep.

Use it to fan out work or offload heavy reading. For an answer you need before continuing, use `agent`, which blocks.

`label` names the scope (`auth-review`). Address the subagent by the returned name in `agent_send`, `agent_status`, and `agent_stop`.

`access`: `read` (default) inspects and runs but cannot edit; `write` can edit. In plan mode only `read` is available, and its subagents cannot run commands. Give parallel write subagents non-overlapping scopes.

The prompt is all it sees, not this conversation or other subagents. Say what to examine, what to do, and what to return.

`model` picks another model; call the crush_info tool with `models: true` for the providers you can use, their models, and each model's reasoning levels. `provider` requires `model` and defaults to the parent's. `reasoning` sets how hard the subagent thinks. The override persists for follow-ups and resumes.

Subagents survive user interrupts and accept `agent_send` follow-ups after reporting. A subagent that reaches its step limit wraps up with a progress report, and one that loops keeps its session too; continue either with `agent_send` using its name.
```

`agent_send` (`templates/agent_send_tool.md`): *"Message a subagent started with `agent_dispatch`... It keeps its session and context."*; çalışan alt ajana mesaj bir sonraki step'te verilir ve cevap rapora katılır; bitmiş alt ajan yeni rapor üretir; model/provider/reasoning yalnızca çalışmayan alt ajanı taşıyabilir (`"Only a non-running subagent can move; agent_stop it first."`). `agent_status` (`agent_status_tool.md`): *"Use it to diagnose a stuck or stopped subagent, not to wait."*; `agent_stop` (`agent_stop_tool.md`): *"Stop a running subagent that is stuck, off task, or no longer needed. It sends no report. Its session is kept, so agent_send can resume it."*

**Araç seti moda göre seçilir** (`internal/agent/coordinator.go:1234-1257`):

```go
func (c *coordinator) effectiveToolNames(agentCfg config.Agent, isSubAgent bool) []string {
    return slices.DeleteFunc(slices.Clone(agentCfg.AllowedTools), func(name string) bool {
        switch name {
        case tools.QuestionToolName:
            return isSubAgent || !c.isInteractive() && !c.askQuestions
        case tools.TerminalToolName:
            return isSubAgent || !c.isInteractive()
        case AgentToolName:
            return isSubAgent || c.isInteractive()
        case AgentDispatchToolName, AgentSendToolName, AgentStatusToolName, AgentStopToolName:
            return isSubAgent || !c.isInteractive()
        }
        return false
    })
}
```

Test bunu açıkça sabitler (`internal/agent/delegation_mode_test.go:31-60`):

- `interactive`: yalnızca `agent_dispatch`, `agent_send`, `question`, `view` (bloklayan `agent` yok)
- `headless`: yalnızca `agent`, `view` (dispatch/send/status/stop yok)
- `subagent`: yalnızca `view` (ne fan-out ne soru)
- `isSubAgent` olan her yerde `question`, `agent*`, `terminal`, `todos` yok.

Yani **Crush'un TUI'de yetişkin lideri işi arka plana verir; `crush run` ise senkron alt ajan çağırır**, çünkü headless koşunun raporu teslim edecek sonraki turu yoktur (`coordinator.go:1234-1238`: *"a TUI can receive a subagent's report as a later turn, a headless run exits before one could arrive, so delegation blocks there and detaches here."*). `question` alt ajana kapalıdır; `todos` hatırlatıcısı da alt ajana eklenmez (`agent.go:1519-1524`). `NonInteractive: true` alt ajan turunda top-level turn hook'ları çalışmaz; tool hook'ları çalışır (`turn_hooks.go:20-31`; `docs/integrations/hooks/02-execution.md:164-168`).

**60 sn otomatik arka plana alma:** `internal/agent/agent_background.go:18, 52-145` bloklayan alt ajan çağrısını 60 saniye sonra dispatch kaydına taşır:

> `Still working after %s, so this subagent moved to the background as %q. Its report arrives under that label when it finishes and wakes you, so carry on with anything that does not need it, then end your turn. Do not sleep or check agent_status to wait for it. Steer it with agent_send, or stop it with agent_stop.`

Ancak `runSubAgentMaybeBackground` yalnızca `c.isInteractive()` iken çalışır; interaktif sette `AgentToolName` zaten silindiği için bu yol pratikte `agent` aracından çok `agentic_fetch` gibi kalan bloklayan alt ajan araçlarında kullanılır; headless her zaman bloklar (`agent_background.go:58-63`). Bu, kod ile açıklama arasındaki bir başka ince kaymadır.

**Prompt'ta bekleme kuralı** (`internal/agent/templates/coder.md.tpl:29-31`):

```text
{{- if .HasTool "agent_dispatch"}}
- **WAIT FOR REPORTS BY ENDING YOUR TURN**: Waiting on subagents started with `agent_dispatch` is the one time ending your turn mid-task is right: once everything left depends on their reports, end the turn. Each report wakes you with a new turn. Sleeping or calling `agent_status` to wait gets the report no sooner.
{{- end}}
```

Bu, "işi bitmeden turu bitirme" kuralına **açık bir istisna** getirir. Openhood'un lider prompt'unda "her şeyi bitir, kullanıcıya iş bırakma" kuralı varsa, arka plan işçisi varken turu bitirmenin meşru olduğu aynı netlikte yazılmalıdır. Aksi halde lider ya bekler/poll eder ya da işi kendisi yapar.

Crush coder prompt'unda delegasyonun tek olumlu tetikleyicisi (`coder.md.tpl:244`):

> `- Use Agent tool for complex searches`

Bunun dışında "when to delegate" rehberi araç açıklamalarındadır; `reviewer`/`designer` gibi rol yoktur. `task` ajanı hem arama hem inceleme hem (write varyantıyla) değişiklik için kullanılır.

### 3.4 Alt oturum oluşturma, bağlam, model, maliyet

`internal/agent/subagent_turn.go:124-180`:

- `c.sessions.CreateTaskSession(ctx, agentToolSessionID, params.SessionID, params.SessionTitle)` ile alt oturum açılır. Oturum kimliği `(agentMessageID, toolCallID)` çiftinden türetilir (`CreateAgentToolSessionID`), böylece UI alt ajanın araç çağrılarını ebeveynin tool call'ına bağlayabilir.
- `c.permissions.InheritAutoApproval(params.SessionID, session.ID)` — *"A subagent works on its parent's behalf, so it inherits the parent's automatic approval. crush run approves its own session that way, and nobody would be there to answer the subagent's prompts otherwise."*
- `subAgentCall` (`subagent_turn.go:59-89`): alt ajanın kendi modeli (`agent.Model()`), `MaxTokens` model config'inden, provider ayarları, `NonInteractive: true`, `MaxSteps: c.cfg.Config().Options.GetMaxSubagentSteps()`.
- Prompt olarak yalnızca `params.Prompt` gider; ebeveyn mesaj geçmişi, araç sonuçları veya AGENTS/skills eklenmez.
- İş bitince `updateParentSessionCost` çocuk oturumun toplam maliyetini ebeveyne ekler (write varyantı ve dispatch'te `SkipCostRollup` ile ayrı delta mekanizması; aşağıda).

**Model seçimi:** `task` ajanı varsayılan olarak `SelectedModelTypeLarge` kullanır; Crush'ta rol başına ayrı model tanımı yoktur, yalnızca `large`/`small` slotları vardır. Dispatch'te `model`/`provider`/`reasoning` verilirse override edilir (`agent_dispatch.go:47-58, agent_dispatch_model.go`). Override yoksa: ebeveyn oturumunun modeli varsayılan `large` değilse ebeveynin modeli kullanılır; varsa paylaşılan `task` ajanı `large` üzerinde kalır (`overrideDispatchAgent`, `agent_dispatch_model.go:159-184`). Override, follow-up ve resume boyunca kalıcıdır; model listesi `crush_info(models: true)` ile modele gösterilir (`dispatchModelCatalog`, `agent_dispatch_model.go:137-150`).

**Crush'un `agent` aracı neden tek seferlik?** `agent_tool.md`: *"You get one response and cannot follow up. If the work needs back-and-forth, do it yourself."* Devam yalnızca `agent_dispatch`/`agent_send` etiketiyle veya erken duran bloklayan çağrının döndürdüğü etiketle mümkündür. `agent` aracı `Label` parametresi almaz (`agent_tool.go:165-175`), bu yüzden normal tamamlanan bloklayan çağrı devam ettirilemez; `agent_send`'in hedefi çoğunlukla dispatch'tir. OpenCode'un aksine **her `agent` çağrısı yeni bir alt oturumdur; aynı oturuma session ID ile devam API'si yoktur.**

**İsimlendirme:** Dispatch etiketleri `subagent_name.go` ile rastgele bir ilk ad + label olur (`betty-date-impl`). Ebeveyn aynı kısa etiketi kullanır; ad çakışması oturum bazında `dispatchKey(parentSessionID, label)` ile ayrılır. Amaç: UI'da insan-okunur, modelin `agent_send/status/stop` için kullanabileceği kararlı bir tutamak.

### 3.5 Step limiti, erken durma sınıflandırması, wrap-up

Varsayılan 350 step (`internal/config/config.go:697-718`), gerekçe koddaki yorumda:

> `DefaultMaxSubagentSteps is how many model steps a subagent may take in one turn when the user has not set max_subagent_steps. Over 90 days of local subagent sessions, about 5% passed 100 steps, 1.6% passed 150, and under 1% passed 200, so 350 leaves ample headroom for long tasks while still stopping a runaway subagent.`

Yani veriye dayalı bir üst sınır; OpenCode'da böyle bir varsayılan yok.

Step limitine ulaşan alt ajan için `subagent_turn.go:182-195, 270-303`:

- `subAgentWrapUpPrompt = "You have reached the step limit for this task. Reply now with a concise report of what you completed, what remains unfinished, and what the next step needs to know."`
- `subAgentWrapUpSteps = 1`, `DisableTools = true`, `HiddenUserMessage = true`: araçsız, görünmez bir ek tur atılır; model son araç sonuçlarını okuyup rapor yazabilir. Wrap-up başarısız olursa son step metni kullanılır.
- Ebeveyne dönen mesaj: `"Subagent stopped early: it hit its step limit before finishing the task."` + etiket varsa `"Its session and context are intact; continue it with agent_send using label \"...\"."`, yoksa `"Dispatch a new subagent with a narrower task."` + `"Its report before stopping:\n\n..."`.

Diğer durumlar (`subagent_turn.go:188-195, 305-345`):

| Sınıf | Ebeveyne mesaj (özet) |
|---|---|
| `StepLimit` | `stopped early: it hit its step limit...` + wrap-up raporu; etiket varsa `agent_send` |
| `Loop` | `stopped early: it kept repeating the same tool calls...` + `agent_send` / yeni dar görev |
| `CutShort` | `stopped early: its turn ended with tool calls still pending (for example, a hook blocked compaction)...` |
| `Halted` | `a tool call was denied or a hook halted its turn... Do not retry the denied action without asking the user.` |
| `Refused` | `the provider's safety classifier refused... rephrase it or dispatch a new subagent on a different model.` |
| `Truncated` | `it ran out of output tokens mid-response... Ask it to continue in smaller steps.` |
| `NoOutput` | `Subagent completed but produced no text output.` |

Bu sınıflandırma, liderin başarısızlığı yorumlamasını ve doğru aksiyonu (daralt, devam ettir, model değiştir, kullanıcıya sor) kolaylaştırır. OpenCode yalnızca `completed`/`error`/`cancelled` ve hata metni verir; step/loop/truncated ayrımı yoktur.

### 3.6 Rapor biçimi, teslim, maliyet

Rapor bir `message.SubAgentReport` parçasıdır (`internal/message/content.go:206-248`):

```go
fmt.Sprintf("<subagent-report label=%q>\n%s\n</subagent-report>", r.Label, r.Output)
```

Mid-turn teslimde (`r.MidTurn`) sonuna şu eklenir:

> `<system_reminder>The report above from subagent "..." arrived while you were working. It is not a message from the user. Read it before your next action and decide whether it changes your plan.</system_reminder>`

`PromptText` raporu modele `user` rolünde bir parça olarak verir; UI bunu kullanıcı mesajından ayırır (`content.go:192`: `IsPrompt` rapor içeren mesajı prompt saymaz). `reportDispatchResult` (`agent_dispatch.go:618-645`):

- hata varsa `Subagent failed: ...`, `Failed: true`
- metin boşsa `"Subagent completed but produced no text output."`, `Failed: true`
- değilse `resp.Content`, `resp.IsError`

`deliverReport` (`agent_dispatch.go:647-663`) raporu çalışan tura fold eder veya yeni tur başlatır; uyandırma başarısız olursa raporu yine de transcript'e kaydeder. Raporlar `SubAgentReport` olarak saklandığı için UI'da ayrı kart olur ve tekrar teslimde `SameReport` ile dedupe edilir.

**Maliyet:** Normal alt ajan koşusunda `updateParentSessionCost` çocuk maliyetini ekler (`subagent_turn.go:353-367`). Dispatch ve arka plan koşularında `SkipCostRollup: true` kullanılır; `dispatchedAgent.rolledUpCost` atomik alanı çocuğun kümülatif maliyetinden yalnızca yeni delta'yı ebeveyne ekler (`agent_dispatch.go:184-187, 598-615`). Böylece aynı alt ajan `agent_send` ile birçok kez açıldığında maliyet iki kez sayılmaz. Alt ajan çocuk oturumunun maliyeti aynı zamanda kendi oturumunda da kalır; ebeveyn toplamı çocukları içerir.

### 3.7 Alt ajan kompaksiyonu, pruning, çıktı sınırı

Crush'ta alt ajan oturumu normal bir oturumdur; auto-summarize mekanizması (`sessionAgent` içinde) alt ajan için de çalışır (yalnızca `isSubAgent` ile kapatılan şeyler: todo hatırlatıcısı, memory ledger gözlemi, soru aracı, delegasyon araçları, bildirim). Varsayılanlar: `MaxCheckpointTokens = 8_192`, `TailWindowRatio = 0.15` (min 4 KiB, max yapılandırılmış tail %25), `KeepRecentTokens = 20_000` / `MinTailTurns = 2` (`internal/compaction/compaction.go:45-92`). `auto_summarize_threshold` yoksa: 200k üzeri pencerede 20k token boş kalınca, küçük pencerede %80 dolunca özet; `docs/configuration/05-options.md:134-139`.

**Pruning (`internal/compaction/prune.go`):** Bağlamın izlenen kopyasından eski araç çıktıları tek satırlık iskelete çevrilir; depolama değişmez. Varsayılanlar (`:51-56`):

```go
var DefaultPrunePolicy = PrunePolicy{
    ProtectTokens:  40_000,
    ProtectTurns:   2,
    MinimumReclaim: 20_000,
    ProtectedTools: []string{"question", "todos", "agent", "agentic_fetch", "crush_info"},
}
```

- Pruning yalnızca bağlam %60 dolduğunda başlar (`PruneStartRatio = 0.6`), en az 20k token kazanç yoksa yapılmaz (prompt-cache miss'ine değmez).
- `agent` ve `agentic_fetch` **korumalı araçlar** arasındadır: subagent raporları eski olsa bile iskelete çevrilmez. `question`/`todos` gibi kullanıcı/ajan girdileri de korunur.
- Pruning partiyi `MinimumReclaim` katlarında ilerletir, böylece ara turlarda cache prefix'i aynı kalır (`prune.go:120-130` yorumu: *"advance the pruned prefix in MinimumReclaim-sized batches rather than one tool result at a time, so intermediate turns keep an identical prefix and hit the provider's prompt cache."*).
- `protected` araç çıktıları ve raporlar bu listede olduğu için **liderin alt ajan raporlarını bağlamdan kaybetmesi zorlaşır.**

**Çıktı sınırı:** `capped_tool.go` büyük araç sonuçlarını `limit` ile keser, ortadan kırpar ve tam metni diske yazar (`[%d of %d bytes cut from the middle. Full output: ...]`); bash/view/fetch/MCP'nin kendi sınırları da vardır. Subagent **raporu** bu araç çıktısı sınırına girmez; son step metni olduğu gibi `<subagent-report>` gövdesine yazılır. UI durum aracı `truncateForStatus` ile 1500/2000 karakter gösterir (`agent_dispatch_status.go:397-408`), bu yalnızca `agent_status` çıktısıdır.

### 3.8 Bağlam/maliyet optimizasyonları (subagent dışı ama delegasyonu etkileyen)

- **Prompt cache:** `cache_warmer.go` uzun araç koşularında prompt cache'i sıcak tutmak için küçük warm istekleri atar (varsayılan kapalı; `cache_warming` option). Cache prefix sırası korunur; MCP talimatları sunucu adına göre sıralanır (`agent.go:1530+`), skill toggle değişmedikçe prompt yeniden kurulmaz (`refreshSkillPrompt`).
- **Compact prompt:** `compact_prompt` varsayılan true; 64K ve altı modellerde bazı opsiyonel araçlar çıkarılır (`docs/configuration/05-options.md:32-33`; `coder_prompt_test.go:180-220`).
- **Opt-in LSP araçları:** `optInToolNames` (lsp_call_hierarchy, definition, references, rename, replace_symbol, restart, symbols) varsayılan araç listesinden çıkarılır; bağlam maliyetini düşürür.
- **View limiti modele göre:** 16K altı modellerde view varsayılan 100 satır, üstünde 200; fetch alt ajanı small modelde çalışır (`coder_prompt_test.go:222-245`).
- **Alt ajan araçları:** `todos`/`question`/delegasyon/terminal alt ajandan çıkarılır; `AllowedMCP` boş olduğundan task MCP araç tanımlarını da taşımaz. Alt ajan prompt'u kısa ve sabittir; böylece her alt ajan çağrısında büyük sistem prompt'u tekrar edilmez.

---

## 4. Karşılaştırma tablosu

| Eksen | OpenCode | Crush |
|---|---|---|
| Rol/agent modeli | Kullanıcı tanımlı çoklu agent: `mode` primary/subagent/all, `model`, `permissions`, `description`, `system`; yerleşik `general` (geniş, question deny), `explore` (read-only) | Tek yerleşik `task` ajanı; `read`/`write` erişim varyantı; `plan` modunda read-only + bash yok; kullanıcı yeni rol tanımlayamaz, yalnızca prompt override |
| Başlatma aracı | `subagent` (eski adı `task`); her zaman arka plan; `sessionID` ile devam | Headless: bloklayan `agent`; TUI: `agent_dispatch` + `agent_send/status/stop`; `agent` 60 sn sonra arka plana (yalnız kalan bloklayan araçlarda) |
| Çocuk bağlamı | Parent konuşması yok; taze oturum; proje talimatları/skills/AGENTS/MCP/cwd/env + kendi system prompt'u | Parent konuşması yok; yalnızca görev prompt'u + cwd/git/platform/date env; AGENTS/skills varsayılan yok |
| Model | Agent config modeli → yoksa parent session modeli; `persistent` variant miras alınmaz; call-level override yalnız kullanıcı isterse; chat model zorunlu | `task` varsayılan `large`; override yoksa parent pinned model (varsa), yoksa large; call-level `model/provider/reasoning` override, catalog `crush_info(models:true)`; override kalıcı |
| İzin/araç | Parent'ın `subagent:<agentId>` izni başlatmayı gate'ler; çocuk kendi permission setini kullanır (parent'ın alt kümesi değil); `question` built-in'lerde deny; `explore` shell dahil read-only | `task` read: glob/grep/ls/view/sourcegraph/bash (+ opt-in LSP lookup); `write`: coder araçları; MCP yok; question/delegasyon/terminal/todos yok; plan modu read-only + bash'siz; parent auto-approval miras |
| Özyineleme | Varsayılan derinlik 2 (`experimental.subagent_depth`); `general` alt ajan açabilir, `explore` açamaz; izin yoksa/derinlik dolsa araç gizlenir | Yok: alt ajanlar delegasyon araçlarından arındırılır (`Subagents cannot launch subagents`) |
| Paralellik | Birden çok `subagent` çağrısı aynı yanıtta paralel; Kod Modu'nda `Promise.all`/`allSettled`; raporlar olayla gelir | Bloklayan `agent`: aynı mesajda 5'e kadar paralel; `agent_dispatch`: etiketle birden çok arka plan işçisi |
| Rapor/teslim | `<background-result kind="subagent" sessionID state description>` sentetik user mesajı, `steer` + wake; yalnız son assistant metinleri; alt ajanın kendi background işi bitmeden rapor tutulur; NO_TEXT | `<subagent-report label>` user-role parça; çalışan tura fold veya yeni tur; UI ayrı kart; step/loop/refusal gibi sınıflar; boşsa failed |
| Devam | `sessionID` ile aynı alt oturuma follow-up; çalışan çocuğa katılma; agent/model switch; kapanmış Kod Modu çocuğu red | `agent_send` etiketiyle: çalışana mesaj queue, bitmişi aynı oturumda reopen; `agent_stop` oturumu saklar; `agent_status` teşhis; bloklayan `agent` normalde tek sefer |
| Step limiti | Agent config `steps` opsiyonel; yoksa global subagent cap yok; son adımda araçsız özet prompt'u | Varsayılan 350 step (config `max_subagent_steps`); limitde 1 araçsız wrap-up step; loop/refusal/truncation ayrı sınıf |
| Kompaksiyon | Oturum başına otomatik/background; keep 15k; summary AGENTS/env'i dışlar; parent checkpoint'inde `<subagents>` (çalışan + en fazla 10 idle, toplam 20) | Oturum başına auto-summarize; tail %15 (min 4k, max %25), checkpoint max 8k; prune %60'ta eski araç çıktısı; `agent`/`agentic_fetch` raporları korumalı |
| Çıktı sınırı | Araç çıktısı 2k satır/50KiB + dosyaya spill; subagent raporu sınırsız | Araç çıktısı `capped_tool` + dosyaya spill; subagent raporu sınırsız; `agent_status` 1500/2000 karakter |
| Maliyet | Çocuk maliyeti parent `cost` toplamına dahil; TUI `$x sub`; stats ayrı `subagents` sayacı | Çocuk maliyeti parent'a eklenir; dispatch'te delta (`rolledUpCost`) ile çift sayım önlenir |
| Doğrulama | Yerleşik kural yok; Kod Modu "fan out, then verify / try to disprove"; `reviewer` kullanıcı tanımlı örnek | `task.md.tpl` "Report only what you verified"; read-only varsayılan; `task` prompt'u mutlak yol ister; ayrı reviewer rolü yok |

---

## 5. Kod düzeyi optimizasyonlar (özet)

### OpenCode
1. **Delegasyon araçını gizleme:** izin/derinlik yoksa hata yerine `available.hidden.add("subagent")` (`context.ts:241-244`).
2. **Dinamik ve kısa katalog:** alt ajan listesi yalnızca görünür/izinli ajanlardan, alfabetik ve tek satır description ile araç açıklamasına eklenir (`subagent.ts:227-246`); ayrı bir prompt bölümü maliyeti yok.
3. **Taze çocuk + sadece son metin:** ebeveyn geçmişi/araç logları çocuğa ve geri ebeveyne taşınmaz; rapor `turnFinalAssistantsAfter` ile sadece başlangıç sonrası final metinlerden oluşur (`subagent-report.ts:121-128`).
4. **Olay tabanlı bekleme:** araç hemen döner; parent'a `DO NOT sleep, poll, proactively check ... or duplicate this subagent's work` denir; rapor inbox'a `steer` + `wake` ile girer (`subagent-report.ts:174-183`).
5. **Rapor tutma / restart dayanıklılığı:** çocuğun kendi arka plan işleri bitene dek rapor held; `SubagentJob.rehydrate` ile restart sonrası outbox'tan teslim (`subagent-report.ts:263-355`; `subagent-job.ts:120-142`).
6. **Kompaksiyonda aktif alt ajan envanteri:** `<subagents>` bloğu (running + en yeni 10 idle, max 20) checkpoint'e yazılır (`compaction-subagents.ts:14-16, 26-68`); başlıklar 120 karaktere kısaltılır.
7. **Özetin talimatları kopyalamaması:** summary prompt AGENTS.md/proje konvansiyonlarını/environment'ı dışlar, "next agent receives current versions separately" der (`compaction.ts:220`); bayat talimat ve token şişmesi önlenir.
8. **Prompt cache dostu talimat sırası:** paylaşılan katalog/rehber → proje talimatları → tarih/env → en son değişen agent talimatı (`context.ts:279-296`); ayrıca model-özel prompt seçimi (`optimize.ts`) ve agent.system varsa override'ın devre dışı kalması.
9. **Koşullu Kod Modu rehberi:** `CodeModeAgents.instructions` yalnızca flag + Code Mode kataloğu varken gönderilir; tools/instructions değişince `changed`/`removed` metni ile eski rehber geçersiz kılınır (`codemode/agents.ts:288-305`).
10. **Şema ile yapılandırılmış sonuç:** `structured_output` aracı, `REMINDER_PROMPT` ile bir kerelik düzeltme, `retries` 0–3, `llm()` için 3 deneme; script sonucu doğrudan programatik tüketir (`codemode-agents.ts`, rehber "Schemas").
11. **Rate-limit devre kesici:** kullanım/limit hatasından sonra yeni `agent()`/`llm()` çağrısı başlatılmaz (`codemode-agents.ts` guide: *"After any usage or rate limit, no more calls start"*).
12. **Araç çıktısı spill:** 2k satır/50KiB üstü tam çıktı diske, modele baş/son özet (`tool-output.ts`).
13. **Maliyet görünürlüğü:** `subagentCost = totalCost - ownCost`; stats ayrı `subagents` sayacı; alt ajan oturumları kendi maliyetini taşır.

### Crush
1. **Moda göre araç seti daraltma:** interaktifte yalnız dispatch, headless'ta yalnız bloklayan `agent`; alt ajanda delegasyon/soru/terminal/todos yok (`coordinator.go:1234-1257`). Modelin göremeyeceği aracı prompt'ta da tanıtmaz.
2. **Alt ajan prompt'unun minimal olması:** `task.md.tpl` yalnızca kurallar + env; AGENTS/skills/context yok (maliyet ve bağlam izolasyonu; ancak proje kuralları açısından bilinçli bir tercih).
3. **Step bütçesi + veriye dayalı varsayılan:** 350 step, `max_subagent_steps` ile ayarlanabilir; gerekçe 90 günlük yerel veri (95% <100 step) (`config.go:697-718`).
4. **Limitde araçsız wrap-up:** 1 step, `DisableTools: true`, `HiddenUserMessage: true`; son araç sonuçlarını okuyup rapor yazdırır (`subagent_turn.go:270-303`).
5. **Başarısızlık sınıflandırması:** step/loop/cut-short/halted/refused/truncated/no-output; her biri ebeveyne aksiyon önerisi verir (`subagent_turn.go:188-345`).
6. **Etiketli işçi kimliği + kalıcı oturum:** `name` (ilk ad + label) + `agent_send`; çalışana queue, bitmişe reopen; `agent_stop` oturumu saklar; `agent_status` teşhis (`subagent_name.go`, `agent_dispatch.go:700-830`).
7. **Arka plan dispatch'i:** araç hemen döner, `agent_dispatch` sonucu "Started subagent ... report arrives on its own and wakes you... Do not sleep or check agent_status" (`agent_dispatch.go:120-125, 489`).
8. **60 sn auto-background:** bloklayan alt ajan uzun sürerse dispatch'e devir; raporla uyandırma (`agent_background.go:18, 52-145`). (Etkileşimli sette `agent` olmadığı için pratikte kalan bloklayan araçlarda.)
9. **Raporu korumalı araç çıktısı olarak işaretleme:** prune `ProtectedTools` içinde `agent`, `agentic_fetch` (`prune.go:55`); raporlar bağlamdan silinmez.
10. **Prune'u cache dostu partilerle yapma:** `MinimumReclaim` katları, %60 eşiği, en az 20k kazanç (`prune.go:30-60, 120-160`).
11. **Kompaksiyon tail bütçesi:** %15 pencere (min 4k, max %25), `MinTailTurns=2`, checkpoint max 8192; aşırı büyük tail küçük pencerede engellenir (`compaction.go:45-92`).
12. **Maliyet delta roll-up:** `rolledUpCost` ile her reopen'da yalnız yeni harcama eklenir (`agent_dispatch.go:184-187, 598-615`); `SkipCostRollup` ile tek noktadan maliyet.
13. **Alt ajan turunda top-level hook/notification/todo/memory ledger atlama:** `NonInteractive`, `isSubAgent` (`turn_hooks.go`, `session_lease.go:203`, `agent.go:1519`). Tool hook'ları yine çalışır (güvenlik atlatılamaz).
14. **Prompt cache warmer ve compact prompt:** isteğe bağlı cache warming; `compact_prompt` varsayılan; 64K altı modellerde opsiyonel araçları çıkarma; opt-in LSP araçları varsayılan kapalı.

---

## 6. Openhood için somut çıkarımlar

> Varsayım: Openhood Kadro'da lider + worker/researcher/designer/reviewer rolleri, rol bazlı araç kısıtları, rol bazlı modeller var; lider `subagents.md` ile yönlendiriliyor; gözlem "lider çoğu zaman işi kendisi yapıp yalnızca reviewer çağırıyor".

### 6.1 Öncelik 1 — Liderin delegasyon kararını doğrudan değiştirmek

1. **Modelin gördüğü lider prompt'una olumlu, koşullu delegasyon kuralı koy.** OpenCode'un GPT prompt'larındaki `"Do not spawn subagents unless..."` gibi bir kural Openhood'un model-özel prompt override'larında (veya sağlayıcı varsayılanlarında) varsa kaldır. Yerine açık bir karar tablosu yaz:
   - *"Kod/test değişikliği 2 dosya/~30 satırı aşıyorsa veya riskliyse `worker` alt ajanına brifle; sen uygulama kodu yazma."*
   - *"Kod tabanında geniş arama/keşif gerekiyorsa `researcher`; UI işi öncesi tasarım/akış kararı varsa `designer`; önemsiz olmayan değişiklikten sonra `reviewer`."*
   - *"Bunların dışında işi kendin yap."*
   Bu kuralı `subagents.md`'ye ek olarak **liderin base system prompt'una** da koy; ayrı bir dosya/skill yalnızca yüklenirse model onu okumayabilir.
2. **Rol kataloğunu araç açıklamasına dinamik ekle (OpenCode modeli).** Her rol için tetikleyici `description`: örn. `worker: "Kod/test değişikliğini uygular; 2+ dosya veya ~30 satır üstü işlerde kullan."` Açıklaması olmayan rol için OpenCode'un `"should only be called when explicitly requested"` davranışını benimse. Böylece model rolü prompt'ta değil, karar anında görür; rol eklemek prompt'u şişirmez.
3. **Arka plan işçisi varken turu bitirmeyi açıkça meşru kıl.** Crush coder prompt'u gibi: *"Waiting on subagents ... is the one time ending your turn mid-task is right: once everything left depends on their reports, end the turn. Each report wakes you with a new turn. Sleeping or polling gets the report no sooner."* Openhood'un "işi bitir, kullanıcıya bırakma" kuralı ile çatışıyorsa bu istisnayı aynı yere yaz. Lider ya çakışmayan iş yapmalı ya turu bitirmelidir; **"işçiyi başlat, sonra onun işini kendin yap"** en kötü davranıştır ve prompt'ta açıkça yasaklanmalıdır.
4. **"Başlat ve unut" yerine "raporla uyan" sözleşmesi:** rapor geldiğinde liderin ilk işi raporu okumak, doğrulamak ve gerekirse `reviewer`/`worker` follow-up'ı vermek; gelen raporu kendi yaptığı işle ikame etmemek. OpenCode'un `<background-result>` gibi açık bir harness etiketi kullan (user mesajından ayırt edilebilir), sentetik raporu kullanıcı sanma riskini azalt.
5. **Model ailesi bazlı prompt denetimi:** OpenCode'un `optimize.ts` mantığı gibi Openhood da model bazlı ekleme/override yapıyorsa, her varyantta delegasyon kuralının bulunduğunu **snapshot testi** ile doğrula. Özellikle Astra/DeepSeek/Terra gibi farklı ailelerin prompt'larında "delegate etme" eğilimi oluşturan ifadeleri tara.

### 6.2 Alt ajan sözleşmesi (brief, araç, bağlam, çıktı)

6. **Brief sözleşmesini alt ajan prompt'una yaz (Crush `task.md.tpl` gibi):**
   - *"Your final message is the entire deliverable. The parent has none of your context."*
   - *"Report only what you verified. If you could not determine something, say so."*
   - *"Any file paths MUST be absolute."*
   - *"When relevant, include file names and code snippets."*
   - Write varyantı: *"report what you changed and anything you deliberately left alone"*; read-only varyantı: *"report what should change and let the parent decide."*
   Bu kurallar, Openhood'un "alt ajan konuşmayı görmez" ilkesini operasyonel hale getirir.
7. **Çocuğa proje talimatları/skills verilsin mi kararını açıkça ver.** OpenCode veriyor (AGENTS.md, skills, MCP talimatları, cwd/env), Crush vermiyor (sadece görev + env). Openhood'da mevcut davranış muhtemelen "sadece brief"; eğer öyleyse, işçinin proje konvansiyonlarını bilmemesi kaliteyi düşürür. Öneri: çocuğa **AGENTS.md/proje hafızası ve skill listesi** (içerik değil, gerekirse yükleme talimatı) ver; ebeveyn konuşmasını verme. En azından bunu prompt sözleşmesinde "brief'te yoksa varsayılan proje kuralları geçerlidir" diye belirt.
8. **Rol izinlerini çocukta gerçekten uygula; parent alt kümesi varsayma.** OpenCode özel alt ajanın kendi izin setini kullandığını, parent'ın alt kümesi olmadığını açıkça söyler; bu plan/read-only modda beklenmedik yetki yükselmesine yol açabilir. Crush plan modunda alt ajanın bash/edit'ini kaldırır. Openhood'da rol izinleri **session modu/plan kısıtıyla kesişmeli**; `worker`/`reviewer` gibi roller `ask_user`/`question` kullanamamalı (OpenCode `general`/`explore` örneği). Araç listesi dinamik olarak çıkarılmalı; modelin göremediği araç prompt'ta da görünmemeli.
9. **Çıktıyı yapılandırılmış hale getir (opsiyonel ama güçlü).** OpenCode Kod Modu `structured_output` + JSON Schema + retry modeli, liderin raporu parse etmesini ve doğrulamasını kolaylaştırır. Openhood Kadro raporları için örn. `{summary, files_changed, tests_run, findings:[{file,line,severity,summary}], blockers, needs_review}` şeması; şema ihlalinde modele bir kez düzeltme hatırlatması, sınırlı retry. Bu, "rapor yüzeysel" sorununu (kullanıcı geri bildirimi) doğrudan azaltır.
10. **Rapor boyutu ve ara çıktı:** Yalnızca son mesaj ebeveyne gitsin; araç çıktıları/ara adımlar gitmesin. Rapor için makul bir karakter/token sınırı koy; aşan kısmı dosyaya kaydet ve yolu rapora ekle (OpenCode/Crush'ın tool-output spill mantığı). Alt ajanın kendi oturumunu izlenebilir sakla (transcript/ID) ki lider gerekirse ayrıntıya inebilsin.

### 6.3 Yaşam döngüsü: devam, durdurma, hata, maliyet

11. **Alt ajan oturumuna kararlı tutamak ver ve follow-up destekle.** OpenCode `sessionID` + `subagent` recall; Crush `name` + `agent_send/agent_stop/agent_status`. Openhood'da her çağrı yeni oturumsa, başarısız/eksik iş için lider ya sıfırdan yeni brif yazar ya da işi kendisi yapar. En az `agent_send(session_id/label, message)` ve `agent_stop`/`agent_status` ekle; çalışan işçiye mesaj bir sonraki adımda verilsin, bitmiş işçi aynı bağlamla devam etsin. Bu, "worker başarısız oldu → lider kendi yazdı" döngüsünü kırar.
12. **Step bütçesi + wrap-up + hata sınıflandırması ekle.** Crush'ın 350 varsayılanı kendi verinizle kalibre edilebilir; önemli olan **sınırsız bırakmamak**. Limit dolunca araçsız bir "ne bitti, ne kaldı, sonraki adım ne" raporu al; loop/step/refusal/truncated/halted ayrımını lidere ilet; her sınıf için önerilen aksiyonu (daralt, devam ettir, model değiştir, kullanıcıya sor) yaz. OpenCode'un `steps` + son adım "tools won't run" mesajı da iyi bir minimal örnektir.
13. **Maliyeti çocuktan lidere ve kullanıcıya doğru şeffaf tut.** Çocuk oturumunun maliyetini leader/session toplamına ekle; reopen'larda delta ile çift sayımı önle (Crush `rolledUpCost`). Kullanıcının "kabul denemeleri pahalı aboneliği tüketmesin" kuralına uygun olarak rol modeli/efor seçimini konfigürasyonda tut; liderin çağrı başına model override'ını "kullanıcı açıkça istemedikçe" yasakla (OpenCode `NEVER set this unless...`). Rapor başında hangi rol/model/efor ile çalıştığı görünsün.
14. **Arka plan/headless davranışını netleştir.** OpenCode her yerde background + `run` sonunda background işleri bekleyip sonucu modele işletiyor (`CHANGELOG.md:1733`: *"`opencode run` now waits for the background shell commands, subagents, and image jobs ... then lets the model respond to their results before it exits"*). Crush headless'te bloklayan `agent`, TUI'de dispatch kullanıyor. Openhood `-p`/headless modunda ya bloklayan delegasyon ya da tüm işçileri bekleyen bir runner olmalı; "başlatıldı ama rapor gelmedi, süreç çıktı" durumu olmamalı. İnteraktifte dispatch + otomatik bekleme/uyandırma; uzun bloklayan çağrılar için 60 sn eşiği (Crush) iyi bir ilham.
15. **Kompaksiyon aktif Kadro envanterini korusun.** OpenCode `<subagents>` bloğu (running + idle, max 20) ve Crush'ın `agent`/`agentic_fetch` raporlarını prune'dan koruması doğrudan uygulanabilir: uzun koşuda bağlam sıkıştıktan sonra lider hangi worker'ların çalıştığını, hangi raporların geldiğini kaybetmemeli. Ayrıca AGENTS.md/proje kuralları özete kopyalanmamalı (OpenCode `compaction.ts:220`) ki bayat talimatla çalışmasın.
16. **Prompt cache dostu düzen:** paylaşılan rol kataloğu/delegasyon rehberi başta; proje talimatları sonra; günlük değişen tarih/env ve rol bazlı son bölüm en sonda (OpenCode `context.ts:279-296`). Rol değişince yalnızca son bölüm değişmeli. Alt ajan prompt'u kısa ve sabit olmalı; rol kataloğu dinamik tek satırlarla gelmeli. Bu, "her oturuma yüklenen bağlam maliyetsiz olmalı" kuralıyla da uyumlu.

### 6.4 Doğrulama ve kalite

17. **Reviewer'ı gerçekten ayrı bir alt ajan yap ve tetiğini katalogda yaz.** OpenCode örneği: `.opencode/agents/reviewer.md` read-only, `description: Reviews changes for correctness and regressions`, findings severity + file:line. Openhood'un kuralı zaten "önemsiz olmayan değişiklikte reviewer" diyor; bunu lider prompt'unda *"worker bitince reviewer çağır, reviewer raporu gelmeden işi bitmiş sayma"* şeklinde operasyonel hale getir. Reviewer prompt'u "sadece onayla" değil, **hatayı bulmaya çalış** desin (OpenCode Kod Modu: *"independent agents try to disprove each one"*).
18. **Kabul denemesi liderin sorumluluğu olarak kalsın; alt ajan raporuna güvenmek yetmesin.** Crush `task.md.tpl` "Report only what you verified" der ama bu, liderin kullanıcı gözüyle kabul denemesi yapmasını gereksiz kılmaz. Alt ajan raporunda "test ettim" yazsa bile lider gerçek projede/gerçek modelle çalıştırıp çıktıyı okumalı (kullanıcı kuralı). Bunu prompt'ta *"Alt ajan raporu kanıt değildir; kabul denemesini sen yap"* diye yaz.
19. **Doküman-kod kaymasını engelle.** OpenCode'da docs "depth 1 / general cannot spawn" derken kod "depth 2 / general can spawn" diyor; Crush'ta interaktifte `agent` yokken dispatch açıklaması `agent`'a referans veriyor. Openhood'da tool açıklamaları, rol kataloğu ve prompt'lar tek bir kaynaktan üretilmeli; her model/rol için prompt snapshot testi ve "araç seti ↔ prompt'ta anlatılan araçlar" tutarlılık testi eklenmeli.

### 6.5 Öncelik sırası (öneri)

1. Lider base prompt'una olumlu delegasyon kuralı + "arka planda işçi varken turu bitir" istisnası (6.1/1, 6.1/3).
2. Rol kataloğunu dinamik araç açıklamasına ekle; rol açıklamalarını tetikleyici yaz (6.1/2).
3. Alt ajana devam/durdurma/tutamak (session/label + send/stop/status) ve step bütçesi + wrap-up + hata sınıfları (6.3/11, 6.3/12).
4. Alt ajan brief/çıktı sözleşmesi (mutlak yol, doğrulanmış bulgu, ne değişti/ne kaldı) + proje talimatları kararı (6.2/6, 6.2/7).
5. Kompaksiyon/prune'da aktif Kadro raporlarını koru; maliyet deltası ve rol modeli disiplini (6.3/13, 6.3/15).
6. Yapılandırılmış rapor şeması ve reviewer "try to disprove" prompt'u (6.2/9, 6.4/17).

---

## 7. Kaynaklar (commit-pinned dosya yolları)

### OpenCode — `0092314572023bbb5504cfabcf79480addb1babd`
- `packages/core/src/tool/plugin/subagent.ts` — `subagent` aracı, spawn, devam, dinamik katalog
- `packages/core/src/plugin/agent.ts` — built-in ajanlar, `PROMPT_EXPLORE`, general/explore izinleri
- `packages/core/src/plugin/optimize.ts` — model ailesine göre prompt seçimi
- `packages/core/src/plugin/system-prompt/gpt.txt:32`, `gpt-6.2.txt:67`, `gpt-astra.txt:46`, `gpt-astra-6.3.txt:67` — `Do not spawn subagents...`
- `packages/core/src/plugin/system-prompt/kimi.txt:1` — kimi delegasyon satırı
- `packages/core/src/session/runner/prompt/system.txt` — base prompt, `<background-result>` kuralı
- `packages/core/src/session/subagent-job.ts`, `subagent-completion.ts`, `session/execution/subagent-report.ts` — yaşam döngüsü, rapor, held/restart
- `packages/core/src/session/subagent-depth.ts`, `packages/schema/src/config/experimental.ts` — `subagent_depth` varsayılan 2
- `packages/core/src/session/compaction-subagents.ts` — `<subagents>` checkpoint listesi
- `packages/core/src/session/compaction.ts:220, 275` — özet prompt'u ve varsayılanlar
- `packages/core/src/session/context.ts:241-244, 279-296` — araç gizleme, talimat sırası/cache
- `packages/core/src/codemode/agents.ts` + `packages/core/src/tool/plugin/codemode-agents.md` — Kod Modu ajan rehberi, şema, fan-out
- `packages/core/src/tool-output.ts` — 2000 satır / 50 KiB araç çıktısı sınırı
- `packages/core/src/session/stats.ts`, `packages/tui/src/feature-plugins/prompt/footer.tsx` — maliyet/alt ajan sayacı
- `packages/desktop/crates/opencode-plugin-spec/docs/api.md:3474` — session cost alt ajanları içerir
- `services/site/src/docs/content/agents.mdx`, `tools.mdx`, `permissions.mdx`, `compaction.mdx` — kullanıcı dokümanları (bazıları kodla kaymış)
- `packages/core/test/tool-subagent.test.ts` — depth ve genel ajanın alt ajan açması testi
- `CHANGELOG.md:444, 1498, 1733` — background default, depth 2, `opencode run` bekleme davranışı

### Crush — `625c870cb4dccaf02e97efc58e6c0762dae2eacf`
- `internal/agent/templates/task.md.tpl` — alt ajan prompt'u (kurallar + env; AGENTS/skills yok)
- `internal/agent/templates/agent_tool.md` — bloklayan `agent` açıklaması
- `internal/agent/templates/agent_dispatch_tool.md`, `agent_send_tool.md`, `agent_status_tool.md`, `agent_stop_tool.md`
- `internal/agent/templates/coder.md.tpl:29-31, 244` — rapor bekleme istisnası, "Use Agent tool for complex searches"
- `internal/agent/agent_tool.go` — read/write varyantları, plan read-only, paralel agent tool
- `internal/agent/agent_dispatch.go` — dispatch/send/status/stop, rapor teslimi, delta maliyet, `reportArrivesOnItsOwn`
- `internal/agent/agent_dispatch_model.go` — model override kataloğu ve kalıcılık
- `internal/agent/subagent_turn.go` — alt oturum, step limiti, wrap-up, stop sınıfları, maliyet roll-up
- `internal/agent/agent_background.go` — 60 sn auto-background
- `internal/agent/coordinator.go:1234-1257` — `effectiveToolNames` mod ayrımı
- `internal/agent/coordinator.go` / `shared_models.go` — model setleri, `isSubAgent` davranışı
- `internal/config/config.go:67-69, 697-718, 1543-1640` — ajanlar, `max_subagent_steps`, task araçları
- `internal/config/options_max_subagent_steps_test.go` — varsayılan / ayar testi
- `internal/compaction/compaction.go` — tail bütçesi, checkpoint limitleri
- `internal/compaction/prune.go` — `ProtectedTools` (`agent`, `agentic_fetch`), cache dostu prune
- `internal/message/content.go:206-248` — `<subagent-report>` biçimi, mid-turn notu
- `internal/agent/cache_warmer.go`, `internal/agent/capped_tool.go` — cache warming, araç çıktısı cap/spill
- `docs/configuration/05-options.md` — `subagents`, `max-subagent-steps`, compaction option'ları
- `internal/agent/delegation_mode_test.go` — interaktif/headless/subagent araç seti pinleri

### Karşılaştırmalı okuma için
- OpenCode Kod Modu rehberi: `packages/core/src/tool/plugin/codemode-agents.md` (fan-out, verify, schema, bütçe)
- Crush alt ajan sözleşmesi: `internal/agent/templates/task.md.tpl`
- Crush hata sınıfları: `internal/agent/subagent_turn.go:188-195, 245-345`
- OpenCode rapor/kompaksiyon: `packages/core/src/session/execution/subagent-report.ts`, `compaction-subagents.ts`
