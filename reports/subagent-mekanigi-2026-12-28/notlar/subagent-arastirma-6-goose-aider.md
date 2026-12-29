# Alt ajan araştırması #6 — block/goose ve Aider-AI/aider (delegasyon, model yönlendirme, bağlam/maliyet)

Durum: tamamlandı. Tarih: 2026-12-28.
Kaynak kod: yerel shallow clone, `~/.hermes/cache/scratch/research/goose` ve `.../aider`.
Alıntılar İngilizce orijinal, değerlendirme Türkçe. Satır numaraları aşağıdaki commit'lerdedir.
Hiçbir araç kurulup çalıştırılmadı; bulgular kaynak kodu, depo içi dokümanlar ve blog yazılarından okundu.

## 0. Sürümler ve commit'ler

| Repo | Commit | Sürüm | Tarih (git log -1) |
|---|---|---|---|
| block/goose → **aaif-goose/goose** (301 redirect) | `250d77def390b48065d22aa8841e1404361b69d8` | `1.65.0` (kök `Cargo.toml`) | 2026-12-24 16:35:10 +0000 `feat(acp): run ACP agents on their own step list (#14351)` |
| Aider-AI/aider | `5dc9490bb35f9729ef2c95d00a19ccd30c26339c` | `0.86.3.dev` (`aider/__init__.py:3`) | 2026-05-22 07:02:20 -0700 `Merge pull request #5173 from Cyberfilo/feat/anthropic_models-list-add-opus-4-5` |

URL şablonu: `https://github.com/aaif-goose/goose/blob/250d77def390b48065d22aa8841e1404361b69d8/<path>` ve
`https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/<path>`.
`https://github.com/block/goose` artık `https://github.com/aaif-goose/goose`'a yönleniyor (curl 301); README de projeyi
"Agentic AI Foundation (AAIF) at the Linux Foundation" altında ve "Open Intelligence Kit (oi-kit) and goose" olarak tanımlıyor.
Goose bu commit'te Rust workspace (`crates/goose`, `crates/oi-kit-agent`, `crates/oi-kit-context-management`, `crates/oi-kit-providers`…);
eski Python/TypeScript gövdeli sürüm değil.

İki repo ilişkisi: Goose gerçek bir alt ajan delegasyon katmanına sahip (summon extension: `delegate`/`load`, subagent oturumları,
eşzamanlılık kuyruğu, yapılandırılmış bitiş). Aider'da **alt ajan/delegasyon yok** (test dışı `aider/**/*.py` içinde
`subagent|sub-agent|delegate|orchestrat|task tool` araması boş döndü); Aider'in ilgisi iki modelli **architect/editor** ayrımı,
model-ayarı tabanlı yönlendirme ve repo-map/bağlam bütçelemesi.

---

## 1. Goose — delegasyon, reçete, model ve bağlam mekaniği

### 1.1 Delegasyon yüzeyi: subagent, subrecipe, recipe, custom agent

Üç katman var:

1. **Subagent (summon `delegate` aracı):** geçici, izole goose oturumu. `documentation/docs/guides/context-engineering/subagents.mdx:10`:
   > "Subagents are independent instances that execute tasks while keeping your main conversation clean and focused. Think of them as temporary assistants that handle specific jobs, bringing process isolation and context preservation by offloading work to separate instances."
   Otomatik delegasyon (`.mdx:27`):
   > "goose can autonomously decide to use subagents when it determines they would be beneficial for your task - you don't always need to explicitly request them. This happens automatically in autonomous permission mode (the default). Subagents are disabled in manual approval and smart approval modes."
   Sıralı/paralel ayrımı doğal dille tetikleniyor; varsayılan sıralı, paralel için "parallel / simultaneously / at the same time / concurrently" anahtar kelimeleri (`.mdx:40-43`).
2. **Recipe / subrecipe (`source` ile `delegate`):** yeniden kullanılabilir YAML görev tanımı; subrecipe'ler ana recipe'nin `sub_recipes` alanında listelenir
   (`documentation/docs/guides/recipes/subrecipes.md:18-33`):
   > "Sub-recipe sessions run in isolation - they don't share conversation history, memory, or state with the main recipe or other subrecipes. Additionally, subrecipes cannot define their own subrecipes (no nesting allowed)."
   > "Recipes that define `sub_recipes` automatically get the `summon` platform extension injected, so the `delegate` tool is available without needing to list it in `extensions`."
3. **Custom agent (`.agents/agents/*.md`):** YAML frontmatter + gövde; `model` alanı opsiyonel
   (`documentation/docs/guides/context-engineering/custom-agents.md:35-51`):
   ```markdown
   ---
   name: code-reviewer
   description: Reviews code for correctness, maintainability, and risk
   model: gpt-5.5
   ---
   ```
   > "The delegated agent runs in a separate session with the instructions from the agent file. It can use the model specified in the agent frontmatter." (`:95`)
   `@code-reviewer` mention'ı doğrudan o ajana delege eder (`:69-79`); `load` ise talimatı ana oturuma yükler, ayrı oturum açmaz (`:97-105`).
   > "Delegated subagents run in isolated sessions and do not automatically inherit the full parent conversation." (`:180`)

**Summon aracı** `delegate` ve `load` (varsayılan açık platform extension; `crates/goose/src/agents/platform_extensions/mod.rs:131-143`:
"Load knowledge and delegate tasks to subagents", `unprefixed_tools: true`, `default_enabled: true`).

`load` (`platform_extensions/summon.rs:451-473`):
> "Load knowledge into your current context or discover available sources. Call with no arguments to list all available sources (subrecipes, recipes, agents). Call with a source name to load its content into your context."

`delegate` (`summon.rs:475-546`) — şema alanları: `instructions`, `source`, `parameters`, `extensions`, `provider`, `model`,
`temperature`, `max_turns`, `context`, `working_dir`, `resume`. Açıklama metni (satır 531-542):
> "Delegate a task to a subagent that runs independently with its own context.
> Modes:
> 1. Ad-hoc: Provide `instructions` for a custom task
> 2. Source-based: Provide `source` name to run a subrecipe, recipe, or agent
> 3. Combined: Pair a source with a task (e.g., source: "deploy", instructions: "deploy to staging")
> 4. Resume: Provide `resume` with the subagent ID of a failed or cancelled delegate to continue it instead of starting over. If the user says to continue after a stop, resume the ones from the latest stop unless they name others. A completed delegate can be resumed with `instructions` holding a follow-up; it keeps its earlier context.
>
> Effective Delegation:
> - Delegates know only instructions + source content
> - Delegates cannot coordinate. Same-file work = conflicts.
> - You get a delegate's result back once it finishes.
> Research (read-only): delegates explore and report back.
> Work (writes): partition files strictly - no two delegates touch the same file."

Bu, Openhood'un `subagents.md`'sindeki kuralların neredeyse aynısı: "ayrı dosyalar / paralel çalışanlar aynı dosyaya dokunmaz / araştırma salt-okunur".
Fark: Goose bunu **araç tanımının içine** de koyuyor (her turda modelin çağrı anında gördüğü yer).

Önemli parametre açıklamaları:
- `extensions`: "Restrict extensions by name. Omit to use the source recipe's declared extensions, or inherit the parent's if none are declared. Empty array for none." (`:495`)
- `context`: "Reference context to inject into the delegate's system prompt. Use for background information, file contents, or constraints the delegate needs but that aren't part of the task instructions." (`:516`)
- `working_dir`: "Working directory for the delegate. Must be within the parent session's working directory. Defaults to the parent's working directory." (`:520`)
- `resume`: "Subagent ID of an earlier delegate to continue. Only `instructions` can be combined with it." (`:524`)

`delegate` gövdesi `context`'i ayrı bir başlıkla talimatın önüne koyar (`summon.rs:334-340`):
```rust
let mut result = format!("# Reference Context\n\n{}", context);
if !instructions.is_empty() {
    result.push_str(&format!("\n\n# Task Instructions\n\n{}", instructions));
}
```

**Kaynak keşfi ve roster.** `get_sources` üç türü tarar: subrecipe, recipe, agent (`summon.rs:754-769`):
> "Sources are discovered from: • Current recipe's sub_recipes • .agents/recipes/, .agents/agents/ (project-level) • ~/.agents/agents/ (global) • GOOSE_RECIPE_PATH directories"

Roster sistem prompt'una extension talimatı olarak girer (`summon.rs:1472-1479` `get_instructions` → `build_subagent_instructions`, `:342-388`);
her açıklama **160 karaktere** kırpılır (`:34` `const SUBAGENT_DESCRIPTION_BUDGET: usize = 160;`). Metin:
> "The following named subagents are available in this session and can be invoked through the `delegate` tool (run as a subagent) or the `load` tool (read their instructions into your own context):
> ...
> When to call a subagent (one of [{names}]):
> • `@<name>` in the user's message — always call that subagent.
> • The user mentions a subagent by name without `@` — infer from context whether they want it invoked, and if so, call it.
> • The user's request strongly matches a subagent's description — call it.
>
> Calling a subagent normally means `delegate(source: "<name>", instructions: ...)`, which runs it as an isolated subagent and returns its result. Use `load(source: "<name>")` instead if you only want to read the subagent's instructions into your own context."

Yani "ne zaman çağır" kuralı hem `delegate` araç açıklamasında hem sistem prompt'una enjekte edilen kısa roster'da; isimler/description'lar
bütçeli (160 karakter). 1.65.0'da `load`/`delegate` dışında `create_agent`/`update_agent` gibi bir yazma aracı yok (kaynak keşfi + iki araç).

### 1.2 Subagent prompt'u (leader değil, çocuk ne görüyor)

Alt ajan session'ı başlatılırken `prepare_subagent` kayıtlı recipe/provider/model/extension state'i doğrular, provider'ı değiştirir
ve **ana sistem prompt'unu override eder** (`crates/goose/src/agents/subagent_handler.rs:30-78`):
```rust
let subagent_prompt = build_subagent_prompt(services, max_turns, session_id).await?;
services.session_manager.update(session_id)
    .system_prompt_override(Some(subagent_prompt)).apply().await?;
```
`prompt_manager.rs:138-147`: override varsa `system.md` yerine override render edilir; `build_parts` sonunda `extras`
(hints vb.) `# Additional Instructions:` altında eklenir (`:183-190`). Yani çocuk, ana goose system prompt'u (extension açıklamaları,
response guidelines, MOIM turn context bloğu vb.) yerine **kendi küçük prompt'unu** alır; araç listesi tool şemasıyla gelir.

`crates/goose/src/prompts/subagent_system.md` (29 satır, tam metin özeti):
> "You are a specialized subagent within the goose AI framework, created by AAIF (Agentic AI Foundation). You were spawned by the main goose agent to handle a specific task efficiently.
>
> # Your Role
> You are an autonomous subagent with these characteristics:
> - **Independence**: Make decisions and execute tools within your scope
> - **Specialization**: Focus on specific tasks assigned by the main agent
> - **Efficiency**: Use tools sparingly and only when necessary
> - **Bounded Operation**: Operate within defined limits (turn count, timeout)
> - **Security**: Cannot spawn additional subagents
> The maximum number of turns to respond is {{max_turns}}.
>
> # Tool Usage Guidelines
> **CRITICAL**: Be efficient with tool usage. Use tools only when absolutely necessary to complete your task. Here are the available tools you have access to:
> You have access to {{tool_count}} tools: {{available_tools}}
>
> **Tool Efficiency Rules**:
> - Use the minimum number of tools needed to complete your task
> - Avoid exploratory tool usage unless explicitly required
> - Stop using tools once you have sufficient information
> - Provide clear, concise responses without excessive tool calls
>
> # Communication Guidelines
> - **Progress Updates**: Report progress clearly and concisely
> - **Completion**: Clearly indicate when your task is complete
> - **Scope**: Stay focused on your assigned task
> - **Format**: Use Markdown formatting for responses
> - **Summarization**: If asked for a summary or report of your work, that should be the last message you generate
>
> Remember: You are part of a larger system. Your specialized focus helps the main agent handle multiple concerns efficiently. Complete your task efficiently with less tool usage."

`available_tools` modelin görebildiği araç adları, alfabetik sıralı (`subagent_handler.rs:279-301`):
```rust
let mut tool_names: Vec<_> = services.list_tools(session_id, None).await?
    .into_iter().filter(super::reply_parts::is_tool_visible_to_model)
    .map(|t| t.name.to_string()).collect();
tool_names.sort_unstable();
```
Prompt'a araç sayısı + isim listesi koymak, modelin "az araç kullan" talimatını hangi araçlarla uygulayacağını bilmesini sağlıyor.
Bu prompt kullanıcı tarafından `~/.config/goose/prompts/subagent_system.md` ile değiştirilebilir (`docs/guides/context-engineering/prompt-templates.md` tablosu).

### 1.3 Bitiş protokolü ve ebeveyne dönen sonuç

Alt ajanın sonucu serbest metin değil: her delegate recipe'sine **`response.json_schema`** konur; yoksa varsayılan şema eklenir
(`summon.rs:957-971`):
```rust
if recipe.response.is_none() {
    recipe.response = Some(Response {
        json_schema: serde_json::json!({
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"]
        }),
    });
}
```
Zorunlu bitiş aracı `final_output`'tur (`crates/oi-kit-agent/src/final_output.rs:22,111-113,151-152`):
> "The final_output tool collects the final output for the user and provides validation for structured JSON final output against a predefined schema.
> This final_output tool MUST be called with the final output for the user."
> "... It must match the following schema ..."

Sonuç (`subagent_handler.rs:155-169`):
```rust
if let Some(output) = FinalOutputTool::successful_output(latest_turn) {
    return SubagentOutcome::Completed(output);
}
if stopped { return SubagentOutcome::Cancelled; }
...
SubagentOutcome::Failed(failure_reason(latest_turn))
```
`failure_reason` son mesajın hatasını, yoksa son metnini, o da boşsa `"stopped without final output"` döndürür (`:259-275`).
Yani şema olmadan biten alt ajan "başarılı" sayılmaz; ebeveyn nedeni görür.

Ebeveyne dönen mesaj (`crates/oi-kit-agent/src/subagent.rs:82-112`):
```rust
SubagentOutcome::Completed(output) => format!("{label} completed: {output}"),
SubagentOutcome::Failed(reason) => format!("{label} failed: {reason}"),
```
gizli bir user mesajı olarak eklenir (`with_visibility(false, true)`, `:99`) ve `operation_note` ile delivered işaretlenir.
UI'daki inline bildirim ayrıdır (`state_machine/ops_subagent.rs:49-68, 155-166`): tek `{summary}` alanı dönerse `readable_output`
JSON'u açıp sadece `summary`'yi basar (`:93-101`); `show_output = remaining > 0 || cancel` — başka bekleyen alt ajan varsa veya
iptal varsa inline bildirim de çıktıyı gösterir. Alt ajanın araç çağrıları ebeveyn **model bağlamına** girmez; kullanıcı UI'da
`[subagent:16] text_editor | developer` gibi görür (`subagents.mdx:56-67`).

### 1.4 Resume, izolasyon, kısıtlar

- **Resume:** `resume: <subagent_id>` sadece `instructions` ile birleşebilir (`validate_resume_params`, `summon.rs:1015-1038`);
  tamamlanmış ajan için follow-up `instructions` zorunludur, yoksa "Resumed subagent …" için `DEFAULT_RESUME_INSTRUCTIONS`
  ("Continue the task from where you left off.") eklenir (`:886-925`). Alt ajan kendi bağlamını, modelini, extension'larını korur.
  Openhood'daki `session_id` ile devam ettirme davranışının karşılığı.
- **İç içe delegasyon yasak:** `if session.session_type == SessionType::SubAgent { return Err("Delegated tasks cannot spawn further delegations") }`
  (`summon.rs:874-876`). Ayrıca `list_tools` alt ajana `load`'u verir, `delegate`'i vermez (`:1416-1432`); `SubagentOperation`
  alt ajan oturumunda hiç istek toplamaz (`ops_subagent.rs:110-112`). Openhood'un `OPENHOOD_AGENT_DEPTH >= 1 → araç yok` kuralıyla aynı tek seviye.
- **Extension kısıtları:** delegate çağrısında `extensions` filtresi; boş dizi = hiç extension yok (`summon.rs:1252-1271`);
  recipe'nin kendi `extensions`'u varsa onlar kullanılır, yoksa ebeveynden miras. Dokumentasyon (`subagents.mdx:360-364`): alt ajan
  extension keşfi yapabilir, var olanları kullanabilir; "Subagent spawning", "Extension management", "Schedule management" engelli.
  Kodda extension yönetimi açıkça engelli (`ext_manager.rs:149-156`: `if session.session_type == SessionType::SubAgent { return Err(... "Subagents cannot manage extensions" ...) }`);
  "Schedule management" engeli için `crates/` içinde açık bir `SubAgent` kontrolü bulamadım (araç listesi/erişim tarafında olabilir; doğrulanmadı).
- **Doküman-kod farkı 1:** `.mdx:27` "Subagents are disabled in manual approval and smart approval modes" diyor; bu commit'te
  `summon.rs` içinde `GooseMode` kontrolü bulamadım — yalnız iç içe delegasyon engeli (`:874-876`) ve araç onay/elicitation isteklerinin
  ebeveyne yönlendirilmesi var (`subagent_handler.rs:245-257`, `forwarded` `:225-243`). Onay gereken bir çağrı alt ajanda
  `ActionRequired` mesajı üretir ve ebeveyne forward edilir. "Disabled in manual/smart approval" iddiası kodda doğrulanmadı; **doküman
  kaynaklı, kodda karşılığı bulunamadı** olarak işaretliyorum.
- **Doküman-kod farkı 2:** `.mdx:71,276` 5 dakika varsayılan timeout diyor; `subagent_handler.rs`, `ops_subagent.rs`,
  `oi-kit-agent/src/subagent.rs` içinde alt ajana özel duvar-saati timeout'u bulamadım. Kodda sınır `max_turns` + iptal token'ı.
  (Ayrıca `.mdx:274` "Maximum Concurrent Subagents 5" artık `GOOSE_MAX_CONCURRENT_SUBAGENTS` ile ayarlanabilir, `.mdx` de bunu söylüyor.)
- **Doküman-kod farkı 3:** "Return Mode" (Full Details / Summary Only) `.mdx:333-344`'te anlatılıyor; bu commit'te
  `return_mode` diye bir parametre/ayar yok. Kod her zaman `final_output` özetini ve inline bildirimi kullanıyor; "summary only"
  davranışı fiilen varsayılan (araç çıktıları ebeveyn bağlamına girmiyor).
- **Doküman-kod farkı 4:** `docs/tutorials/subrecipes-in-parallel.md:21-26` "up to 10 concurrent workers", "sequential_when_repeated"
  anlatıyor. Bu commit'te `SubRecipe.sequential_when_repeated` alanı ve doğrulaması duruyor (`recipe/mod.rs:132`, `validate_recipe.rs:134`),
  ama `crates/` içinde paralel subrecipe worker havuzu/`sub_recipes` için araç üretimi bulamadım; subrecipe'ler artık `summon`'ın
  `delegate(source: ...)` yoluyla çalışıyor (`summon.rs:604-621, 1145-1166`, `manifest.rs:78`). Yani paralel-subrecipe rehberi
  büyük ölçüde eski mimariye ait; **kod karşılığı yok**.

### 1.5 Eşzamanlılık, kuyruk, iptal (kod)

- Limit yapılandırması (`agents/state_machine_builder.rs:214-220`):
  ```rust
  SubagentOperation::new(Arc::new(subagent_runner)).with_max_concurrency(
      Config::global().get_param::<NonZeroUsize>("GOOSE_MAX_CONCURRENT_SUBAGENTS")
          .unwrap_or(NonZeroUsize::new(5).unwrap()),
  )
  ```
  `docs/guides/environment-variables.md:139`: "Maximum number of subagents running at once per parent session. Additional tasks wait for a slot. Default 5."
- `SubagentOperation` (`oi-kit-agent/src/subagent.rs:146-295`): `Running` kümesi + `SelectAll` stream; `pending_subagents`
  konuşmadaki tüm delegate tool yanıtlarını tarar, tamamlananları (`delivered`/`cancelled` note) düşer; `run` `pending` içinden
  limit dolana kadar başlatır; kalanlar kuyrukta bekler (çağrı başına task oluşturulmaz, mesaj taramasından yeniden türetilir).
  Sonuçlar geldikçe `deliver` tek tek uygulanır; `run` ilk teslimde `applied([effect])` döner (sonraki turlarda kalanlar teslim edilir).
- İptal: `finalize_cancellation` çalışan stream'leri bırakır, bitmiş olanları teslim eder, kalan pending'ler için
  "Subagent X was cancelled before it finished." mesajı üretir (`subagent.rs:214-250`); çalışan tokio task'ı
  `AbortOnDropHandle` + `SubagentEnding::drop` ile release/hook tetikler (`subagent_handler.rs:173-223`).
- Alt ajanın `working_dir`'i ebeveynin dizini içinde bir alt dizin olmak zorunda (`resolve_working_dir`, `summon.rs:1482-1510`).
  Openhood'un worktree izolasyonu daha güçlü; Goose sadece dizin sınırı koyar.

### 1.6 Model yönlendirme: öncelik zinciri, varsayılan miras, auto-effort

**Subagent modeli çözümü** (`summon.rs:1300-1403`) — öncelik sırası (kodda testlerle sabitlenmiş):
```
recipe settings.goose_provider/goose_model
> GOOSE_SUBAGENT_PROVIDER / GOOSE_SUBAGENT_MODEL (env veya config)
> delegate params.provider/params.model
> Config global GOOSE_SUBAGENT_* değerleri
> parent session provider/model
> configured_model_for_provider(...)
```
Kod (satır 1321-1340) bu sırayla adayları gezer, sağlayıcı eşleşmesi ve `model_is_selectable` süzgecinden geçirir. Test adları
bu sırayı açıkça doğruluyor:
- `summon.rs:2757`: `"GOOSE_SUBAGENT_MODEL must take priority over params.model"`
- `summon.rs:2788`: `"recipe settings.goose_model must take priority over GOOSE_SUBAGENT_MODEL"`
- `summon.rs:2820`: `"recipe settings.goose_provider must take priority over GOOSE_SUBAGENT_PROVIDER"`

Dikkat: **env, tek çağrıdaki `model` parametresinden daha güçlü**; recipe ayarı da env'i yeniyor. Openhood'un rol başına model
ayarında böyle küresel bir env baskınlığı yok, ama "rol tanımı > genel varsayılan > ebeveyn" fikri örtüşüyor.

Varsayılan davranış: model belirtilmezse **ebeveyn modeli miras alınır** (zincirin sonu `session.model_config`);
recipe/custom-agent `model:` veya delegate `model`/`provider` parametresi ile değişir. Farklı model seçilirse parent'ın
`toolshim` ve `temperature` ayarları kopyalanır (`:1363-1367`), sağlayıcıya özgü `cache_ttl` **5 dakikaya kırpılır**
(`model_config.with_cache_ttl_clamped()`, `:1293`; `oi-kit-provider-types/src/model.rs:505-509`).

**Max turns önceliği** (`resolve_max_turns`, `summon.rs:1405-1411`; doküman `recipes/recipe-reference.md:505-519`):
1. delegate `max_turns` 2. child recipe `settings.max_turns` 3. `GOOSE_SUBAGENT_MAX_TURNS` 4. `GOOSE_MAX_TURNS` 5. varsayılan 1000.
`docs/guides/environment-variables.md:139-140` aynı iki değişkeni listeliyor.

**"Lead/Worker" ve prompt-tabanlı yönlendirme:** Goose'un eski Lead/Worker modu (planlayan model + uygulayan model, birkaç tur sonra
worker'a devretme) **kaldırılmış**. Blog sayfasında kırmızı uyarı (`documentation/blog/2025-08-11-llm-tag-team-lead-worker-model/index.md:11`):
> "Lead/Worker mode has been removed from goose, as has the Planning Mode that replaced it. See the multi-model guide for current workflows."
Aynı uyarı `blog/2025-06-16-multi-model-in-goose/index.md:8`'de de var. Eski tasarımın mantığı (outdated ama mimari fikir olarak faydalı):
> "Start the session with a lead model that's strong at reasoning and planning. After a few back and forths ... hand off to a worker model that's faster and cheaper, but still capable. If the worker gets stuck, Goose can detect the failure and temporarily bring the lead back in."
> "Goose tracks these signals and knows when to escalate." (araç hatası, sözdizimi hatası, dosya bulunamadı/izin, kullanıcı düzeltmesi)
Şu anki "multi-model" rehberi (`docs/guides/multi-model/index.mdx`) model değiştirmeyi üç yolla anlatıyor: `/model` ile oturum ortasında
değiştirme, **subagent** ("each able to run its own provider and model"), ve context engineering. Yani Goose modeli role/göreve
**statik olarak** bağlıyor; prompt'tan model seçen bir router yok.

**Tek istisna: deneysel Auto-effort** (`GOOSE_AUTO_EFFORT_ENABLED`, varsayılan kapalı) — `crates/goose/src/agents/services.rs:198-238`,
`state_machine/ops_auto_effort.rs`. Bir `DecisionProvider` (TypeSafe API, `TYPESAFE_API_KEY`, `TYPESAFE_DEFAULT_MODEL`, 2 sn timeout)
her kullanıcı turunun **thinking effort**'unu sınıflar (`Off/Low/Medium/High/Max`); soru metni:
> "Choose the least thinking effort that can reliably handle this request." (`ops_auto_effort.rs:95-96`)
Kriterler (`:60-88`) sırasıyla: Off "greeting or a direct factual response", Low "simple, well-scoped task", Medium "several reasoning steps or ordinary coding work", High "complex, ambiguous, or needs careful planning and verification", Max "exceptionally difficult or high stakes". Model seçmez, yalnız effort'u belirler; yalnız modelin desteklediği effort'lar denenir (`available_auto_efforts`, `services.rs:64-117`: OpenAI reasoning modelleri, Anthropic reasoning/adaptive modeller; her zaman açık adaptive'da Off hariç). Hata olursa "using configured effort" fallback; karar mesaj metadata'sına yazılır (`operation_note`) ve o turdaki tüm çıkarımlarda yeniden kullanılır (`mod.rs:211` test adı: "auto_effort_is_scoped_to_each_turn_and_reused_across_inferences"). Dokümantasyonda neredeyse yalnız `docs/oi-kit/concepts/operations.md:219` geçiyor; kullanıcıya dönük kılavuz yok. **Openhood'un "lider effort'u işin zorluğuna göre seçer" kuralı için en yakın emsal: ayrı bir sınıflandırıcı çağrı, sadece effort, varsayılan kapalı, hata halinde yapılandırılmış effort'a düşme.**

**Ralph Loop — çapraz modelli worker/reviewer döngüsü** (`docs/tutorials/ralph-loop.md`): ayrı bir bash script + iki recipe ile iki model;
her iterasyon **taze oturum** (konuşma geçmişi taşınmaz), durum dosyalarıyla taşınır. Satır 8-10:
> "Standard agent loops suffer from context accumulation. Every failed attempt stays in the conversation history, which means that after a few iterations, the model must process a long history of noise before it can focus on the task. Ralph Loop solves this by starting each iteration with fresh context ... This implementation extends the technique with cross-model review: one model does the work, a different model reviews it, and the loop continues until the task is ready to ship."
> "After each iteration, the worker and reviewer models store a summary and feedback in files. These files persist between iterations but the conversation history does not."

Durum dosyaları (`:153-166`): `task.md`, `iteration.txt`, `work-summary.txt`, `work-complete.txt`, `review-result.txt` (`SHIP`/`REVISE`),
`review-feedback.txt`, `.ralph-complete`, `RALPH-BLOCKED.md`. Döngü (`:336-391`):
```bash
GOOSE_PROVIDER="$WORKER_PROVIDER" GOOSE_MODEL="$WORKER_MODEL" goose run --recipe "$RECIPE_DIR/ralph-work.yaml"
GOOSE_PROVIDER="$REVIEWER_PROVIDER" GOOSE_MODEL="$REVIEWER_MODEL" goose run --recipe "$RECIPE_DIR/ralph-review.yaml"
```
Aynı model seçilirse uyarı (`:264-272`): "Warning: Worker and reviewer are the same model. For best results, use different models for cross-model review."
Maliyet uyarısı + onay (`:292-307`), varsayılan 10 iterasyon (`:36-38`), `RALPH_MAX_ITERATIONS`. Reviewer prompt'u (`:464-485`):
> "You are a CODE REVIEWER in a Ralph Loop. Your job: Review the work done and decide SHIP or REVISE. You are a DIFFERENT MODEL than the worker. Your fresh perspective catches mistakes. ... BE STRICT but FAIR: - Don't nitpick style if functionality is correct - DO reject incomplete work - DO reject code that doesn't run - DO reject if tests fail."

### 1.7 Bağlam, sıkıştırma, cache ve token maliyeti (kod + doküman)

- **Otomatik sıkıştırma** (`docs/guides/sessions/smart-context-management.md:28-35`):
  > "Auto-compaction is triggered by default when you reach 80% of the token limit or 225,000 tokens, whichever comes first, in goose Desktop and the goose CLI. The effective trigger is `min(GOOSE_AUTO_COMPACT_THRESHOLD × model context window, GOOSE_AUTO_COMPACT_TOKEN_LIMIT)`. It is recalculated for the current model's context window. Change the token cap with `GOOSE_AUTO_COMPACT_TOKEN_LIMIT`."
  > "The default cap leaves headroom below OpenAI's long-context price tier (above 272,000 input tokens). It controls when compaction starts, not a guaranteed maximum request size..."
  Kod: `context_mgmt/mod.rs:29` `DEFAULT_AUTO_COMPACT_TOKEN_LIMIT: usize = 225_000`, threshold varsayılanı 0.8 (`:34-56`).
  Strateji seçenekleri `summarize/truncate/clear/prompt` (`GOOSE_CONTEXT_STRATEGY`); CLI etkileşimli varsayılan `prompt`, headless `summarize`.
- **Eski araç çıktılarının sıkıştırılması** (`smart-context-management.md:51-53`):
  > "To help maintain efficient context usage, goose summarizes older tool call outputs in the background while keeping recent calls in full detail. By default, goose computes the cutoff from the model context limit and auto-compaction threshold. For advanced tuning, see `GOOSE_TOOL_CALL_CUTOFF`."
  Kod `agents/state_machine/ops_tool_pair_compaction.rs`: yalnız cutoff dışındaki eski tool request/response çiftlerini özetle değiştirir;
  bir yanıtta birden çok paralel çağrı varsa çifti birlikte ele alır (yorum `:106-110`). Cutoff testleri (`context_mgmt/mod.rs:552-558`):
  128K→15 çağrı, 200K→24, 1M→120 (varsayılan %80 eşikle).
- **Standalone compaction maliyeti** (`docs/guides/environment-variables.md:157`):
  `GOOSE_STANDALONE_COMPACTION`: "Summarize with a separate request instead of asking the model in the conversation itself. Separate requests cannot reuse the conversation's prompt cache." Varsayılan `false` — yani sıkıştırma genelde konuşmanın içinden istenir, cache korunur.
- **Sıkıştırma prompt'ları** `compaction.md` / `compaction_request.md` / `compaction_summary.md`; kullanıcı `~/.config/goose/prompts/` altından
  değiştirebilir (`docs/guides/context-engineering/prompt-templates.md:25-27` örneği: "Preserve every file path and command that was run.").
- **Prompt cache hijyeni (kod):**
  - `prompt_manager.rs:114`: `// Stable tool ordering is important for multi session prompt caching.` — extension bilgileri isme göre sıralanır (`:106-108`).
  - `prompt_manager.rs:194-195`: `// Use the fixed current date time so that prompt cache can be used. // Filtering to an hour to balance user time accuracy and multi session prompt cache hits.` — saat başına sabitlenmiş tarih damgası.
  - `summon.rs:1293`: alt ajan `cache_ttl` 5 dakikaya kırpılır.
  - `GOOSE_STANDALONE_COMPACTION=false` varsayılanı (yukarıda).
- **Her satırda taşınan bağlam:** MOIM (Model-Observed Internal Memory) her turda timestamp/working dir/turn budget/todo ekler
  (`moim.rs:5-29`); `GOOSE_MOIM_MESSAGE_TEXT/FILE` ile kalıcı talimat da her tur enjekte edilir (`using-persistent-instructions.md:30`:
  "Content is capped at 64 KB with UTF-8 safe truncation."). Karşılaştırma tablosu (`:118-130`):
  > "Token cost | Per turn | Once at start" (persistent instructions vs goosehints)
  goosehints session başında (ve yeni dizinlere girildiğinde bir kez) yüklenir (`using-goosehints.md:79`).
- **Araç tanımı maliyeti — Code Mode:** `documentation/blog/2026-02-06-8-things-you-didnt-know-about-code-mode/index.md:66-73`:
  > "I wanted to see how true this was so I ran an experiment: I had goose solve a user's bug and put up a PR with and without code mode. Code Mode used 30% fewer tokens for the same task."
  | Metric | With Code Mode | Without Code Mode |
  | Total tokens | 23,339 | 33,648 |
  | Input tokens | 23,128 | 33,560 |
  Mekanizma (`docs/guides/managing-tools/code-mode.md`): 3 meta-tool (`list_functions`/`get_function_details`/`execute_javascript`),
  araç tanımları talep üzerine yüklenir, çağrılar JS içinde toplu yapılır; context window tablosu "Every LLM call includes all tool definitions"
  vs "the 3 meta-tool definitions, plus any tool definitions previously discovered in the session". Openhood'da worker araçları zaten dar;
  araştırmacı gibi çok araçlı roller için ölçülebilir bir tasarruf kaynağı.
- **Ücretsiz/ucuz yan çağrıları kapatma:** `GOOSE_DISABLE_SESSION_NAMING` "avoids the background model call" (`environment-variables.md:142`);
  `GOOSE_MAX_CODE_BLOCK_LINES=50`, `GOOSE_TRUNCATED_SHOW_LINES=20` CLI gösterim kırpması; `GOOSE_CLI_SHOW_COST` ve Desktop cost tracking
  (model başına kırılım; OpenRouter fiyat listesinden cache'li) (`smart-context-management.md:370-398`).
- **Araç çıktısı görünürlüğü:** `docs/guides/managing-tools/adjust-tool-output.md` CLI'da High/Medium/All önem seviyesi; bu, modele giden
  bağlamı değil CLI gösterimini azaltır (modele giden kırpma `context_report` / `large_response_handler` tarafında).
- **Context raporu / doctor:** `agents/context_report.rs` istek başına segment bazlı token dökümü (system, tools her biri ayrı,
  history, compaction summary) ve `auto_compaction_pending`; `/doctor` bakım bağlamı üretir (`operations.md:217`). Openhood'un
  "her oturuma yüklenen bağlam maliyetsiz olmalı" kuralı için ölçüm altyapısı örneği.

### 1.8 Goose kısıtları / eksikler

- Arka plan (background) subagent yok: `ops_subagent.rs:15-17` yorumu "Predates background subagents' removal and lives on in session histories..."
  Tüm delegasyon foreground; `delegate` çağrısı bitene kadar tool çıktısı dönmez. (Openhood `background=true` + `agent_output` sunuyor; Goose'ta yok.)
- Prompt tabanlı model router yok; model seçimi rol/recipe/parametre statik. Auto-effort deneysel, yalnız effort, TypeSafe API anahtarı gerektiriyor.
- Lead/Worker ve Planning mode kaldırılmış (doküman uyarıları).
- Subagent timeout dokümanı kodla uyuşmuyor (yukarıda).
- Paralel subrecipe rehberi kodda karşılıksız.

---

## 2. Aider — architect/editor iki modeli ve bağlam ekonomisi

### 2.1 Architect/editor model ayrımı

Aider **alt ajan değil**, tek kullanıcı oturumunda iki sıralı LLM isteği kullanan edit mimarisi. `docs/usage/modes.md:13-14`:
> "`architect` - Like code mode, aider will change your files. An architect model will propose changes and an editor model will translate that proposal into specific file edits."
Aynı dosya `:111-149`:
> "When you are in architect mode, aider sends your requests to two models:
> 1. First, it sends your request to the main model which will act as an architect to propose how to solve your coding request. The main model is configured with `/model` or `--model`.
> 2. Aider then sends another request to an "editor model", asking it to turn the architect's proposal into specific file editing instructions. Aider has built in defaults to select an editor model based on your main model. Or, you can choose a specific editor model with `--editor-model <model>`."
> "Certain LLMs aren't able to propose coding solutions *and* specify detailed file edits all in one go. For these models, architect mode can produce better results than code mode by pairing them with an editor model that is responsible for generating the file editing instructions. But this uses two LLM requests, which can take longer and increase costs."
> "Architect mode is especially useful with OpenAI's o1 models, which are strong at reasoning but less capable at editing files. Pairing an o1 architect with an editor model like GPT-4o or Sonnet will give the best results."
> "But architect mode can also be helpful when you use the same model as both the architect and the editor. Allowing the model two requests to solve the problem and edit the files can sometimes provide better results."
> "The "editor-diff" and "editor-whole" edit formats are the recommended edit formats when using architect mode."

**Kod (`aider/coders/architect_coder.py`):** `ArchitectCoder(AskCoder)` `edit_format = "architect"`; `reply_completed()` mimariyi üretir,
sonra editör oturumunu **sıfırdan** kurar:
```python
editor_model = self.main_model.editor_model or self.main_model
kwargs["main_model"] = editor_model
kwargs["edit_format"] = self.main_model.editor_edit_format
kwargs["suggest_shell_commands"] = False
kwargs["map_tokens"] = 0
kwargs["total_cost"] = self.total_cost
kwargs["cache_prompts"] = False
kwargs["num_cache_warming_pings"] = 0
kwargs["summarize_from_coder"] = False
new_kwargs = dict(io=self.io, from_coder=self)
new_kwargs.update(kwargs)
editor_coder = Coder.create(**new_kwargs)
editor_coder.cur_messages = []
editor_coder.done_messages = []
editor_coder.run(with_message=content, preproc=False)
self.move_back_cur_messages("I made those changes to the files.")
self.total_cost = editor_coder.total_cost
```
(`:23-48`; `prompts.py` `architect_prompts.py:7-25` "The editor engineer will rely solely on your instructions, so make them unambiguous and complete. ... DO NOT show the entire updated function/file/etc!")
Editor'a **sadece mimarın metni** `with_message=content` olarak gider; sohbet geçmişi (`cur_messages`, `done_messages`) boşaltılır;
repo map kapatılır (`map_tokens=0`); cache warming/prompts kapatılır; shell komut önerisi kapatılır. `Coder.create(from_coder=self)`
dosya listelerini (`abs_fnames`, `abs_read_only_fnames`) taşır (`base_coder.py:170-183`), yani editör "chat'e eklenen dosyalar"ın tam içeriğini
görür, ama mimarın keşif/sohbet geçmişini görmez. Bu, Openhood'daki "tasarımcı planı → worker uygular" temiz devrine birebir örnek.

**Editör modu ve prompt'u:** `editor-diff` / `editor-whole`, `diff`/`whole` formatlarının daraltılmış prompt'ları (`docs/more/edit-formats.md:105-115`):
> "These are streamlined versions of the diff and whole formats, intended to be used with `--editor-edit-format` when using architect mode. The actual edit format is the same, but aider uses a simpler prompt that is more narrowly focused on just editing the file as opposed to solving the coding task. The architect model resolves the coding task and provides plain text instructions about which file changes need to be made. The editor interprets those instructions to produce the syntactically correct diff or whole edits."
`aider/coders/editor_editblock_prompts.py:7-11`:
> "Act as an expert software developer who edits source code.
> ...
> All changes to files must use this *SEARCH/REPLACE block* format.
> ONLY EVER RETURN CODE IN A *SEARCH/REPLACE BLOCK*!"
Architect prompt ise repo map'i "read-only, değiştirmek için chat'e ekle" olarak çerçeveler (`architect_prompts.py:29-40`):
> "Here are summaries of some files present in my git repo. If you need to see the full contents of any files to answer my questions, ask me to *add them to the chat*."

**Format değişince geçmiş özetleme:** `base_coder.py:153-168` — `from_coder`'dan yeni edit formatına geçilirken eski asistan mesajları
yeni formatı taklit ettirmesin diye `done_messages` `summarize_all()` ile özetlenir:
```python
# If the edit format changes, we can't leave old ASSISTANT
# messages in the chat history. The old edit format will
# confused the new LLM. It may try and imitate it, disobeying
# the system prompt.
```
Architect/editor geçişinde ise `summarize_from_coder=False` + boş `done/cur` kullanılıyor.

**Model değiştirme komutları:** `/model` (`commands.py:87-112`) yeni `Model` yaratırken mevcut `editor_model` ve `weak_model` adlarını korur;
edit formatı yalnız eski modelin varsayılanıysa yeni modelin varsayılanına geçer (`:104-112`). `/editor-model` ve `/weak-model` ayrı komutlar (`:114-142`).
Yani "iki model" birinci sınıf, oturum boyunca yaşayan bir ayar.

### 2.2 Edit formatları ve model ayarına bağlı davranış

Formatlar (`aider/coders/*_prompts.py`, `docs/more/edit-formats.md`): `whole`, `diff` (SEARCH/REPLACE), `diff-fenced`, `udiff`, `patch`,
`editor-diff`, `editor-whole`, `editor-diff-fenced`, `ask`, `context`, `help`. Her modelin varsayılan `edit_format`'ı `model-settings.yml`'de:
- `gpt-4o` → `diff` + `editor_edit_format: editor-diff`, `use_repo_map: true`, `lazy: true`, `examples_as_sys_msg: true`
- `o1-mini` → `use_system_prompt: false`, `use_temperature: false`, `editor_model_name: gpt-4o`, `editor_edit_format: editor-diff`
- `o1-preview` → `edit_format: architect`, `editor_model_name: gpt-4o` (`model-settings.yml:722-731`)
- `o3` → `editor_model_name: gpt-4.1`, `editor_edit_format: editor-diff` (`:1132-1141`)
- `anthropic.claude-opus-4-20250514-v1:0` → `editor_model_name: anthropic.claude-sonnet-4-20250514-v1:0`, `editor_edit_format: editor-diff` (`:1821-1828`)
- Anthropic Sonnet/Claude modellerinde `cache_control: true`, `weak_model_name: …haiku…`, `accepts_settings: ["thinking_tokens"]`
- `lazy` model → sistem prompt'a `lazy_prompt` eklenir ("You are diligent and tireless! You NEVER leave comments describing code without implementing it!"),
  `overeager` → `overeager_prompt` ("Do not improve, comment, fix or modify unrelated parts of the code in any way!") (`base_prompts.py:12-21`, `base_coder.py:1171-1177`).
- `use_system_prompt: false` olan modellerde sistem prompt'u user/assistant mesaj çifti olarak verilir (`base_coder.py:1268-1275`).
- Reasoning: `--reasoning-effort`, `--thinking-tokens`; modelin `accepts_settings` listesinde yoksa uyarı + yok sayma (`main.py:845-872`, `docs/config/reasoning.md`):
  > "Warning: o3-mini does not support 'thinking_tokens', ignoring. Use --no-check-model-accepts-settings to force the 'thinking_tokens' setting."
  `reasoning_tag` modelin düşünme XML'ini ayırır ve chat geçmişine edit talimatı olarak eklenmez (`docs/config/reasoning.md` "Thinking tokens in XML tags").
- "Infinite output" (`docs/more/infinite-output.md`): prefill destekli modellerde çıktı limitine gelince yarım yanıt prefill edilerek devam ettirilir.

### 2.3 Repo map token bütçelemesi (somut sayılar)

- Varsayılan bütçe modelin bağlamına göre (`aider/models.py:782-789`):
  ```python
  def get_repo_map_tokens(self):
      map_tokens = 1024
      max_inp_tokens = self.info.get("max_input_tokens")
      if max_inp_tokens:
          map_tokens = max_inp_tokens / 8
          map_tokens = min(map_tokens, 4096)
          map_tokens = max(map_tokens, 1024)
      return map_tokens
  ```
  Yani **bağlamın 1/8'i, 1024–4096 aralığına kıstırılmış**. `--map-tokens` verilmezse `main.py:964-967` bunu kullanır; `--map-tokens 0` kapatır.
- Chat'te dosya yoksa harita büyütülür (`repomap.py:120-133`): `target = min(int(max_map_tokens * map_mul_no_files), max_context_window - 4096)`.
  `--map-multiplier-no-files` CLI varsayılanı 2 (`args.py:260`); `Coder` sınıf varsayılanı 8 (`base_coder.py:323`) — CLI bu yüzden 2 gönderir.
- Bütçeye sığdırma ikili arama ile (`repomap.py:629-708`): PageRank'li sıralı tag listesinden ilk `middle` tag'i ağaca çevirir,
  token sayar; hata %15 altındaysa (`ok_err = 0.15`) kabul eder, değilse alt/üst sınırı günceller. İlk tahmin `max_map_tokens // 25` tag.
- Sıralama (`repomap.py:365-545`): dosya grafiği üzerinde `networkx.pagerank`; personalization chat dosyaları, mesajda adı geçen dosyalar
  (`mentioned_fnames`) ve tanımlayıcı eşleşen yol bileşenlerinden (`mentioned_idents`) gelir. Yani "o an konuşulan dosya/semboller" haritayı şekillendirir.
- Uyarı (`base_coder.py:265-276`):
  > "Warning: map-tokens > {max_map_tokens} is not recommended. Too much irrelevant code can confuse LLMs."
  (`max_map_tokens = get_repo_map_tokens() * 2`)
- Doküman (`docs/repomap.md:93-99`): "The token budget is influenced by the `--map-tokens` switch, which defaults to 1k tokens. Aider adjusts the size of the repo map dynamically based on the state of the chat... it does expand the repo map significantly at times, especially when no files have been added to the chat..."
- Maliyet/tekrar: tags SQLite cache (`.aider.tags.cache.v3/v4`, `repomap.py:35-41`), `--map-refresh auto|always|files|manual`
  (`args.py:254-259`); `auto` modunda map üretimi 1 sn'den uzun sürdüyse cache kullanılır (`repomap.py:600-616`).
  **`--cache-prompts` açıkken `--map-refresh auto` otomatik olarak `files`'a çevrilir** (`main.py:958-960`) — repo map'in sık değişip prompt cache'i kırmasını önlemek için.
- Repo map user mesajı + asistan "Ok, I won't try and edit those files without asking first." çifti olarak girer (`base_coder.py:752-766`).

### 2.4 Sohbet geçmişi, sıkıştırma, cache ve maliyet

- **Geçmiş özetleme bütçesi** (`models.py:339, 355-358`):
  ```python
  self.max_chat_history_tokens = min(max(max_input_tokens / 16, 1024), 8192)
  ```
  Yani bağlamın 1/16'sı, 1024–8192 aralığında. `--max-chat-history-tokens` CLI'dan override eder (`args.py:219-227`).
- **ChatSummary** (`aider/history.py:7-106`): tokenizer ilk modelin (`weak_model`); toplam bütçeyi aşarsa mesaj listesini böler:
  son mesajlardan geriye doğru `max_tokens // 2`'lik **tail**'i olduğu gibi korur, baştaki kısmı özetler; özet + tail hâlâ büyükse
  özyinelemeli (`depth > 3` ise tümünü özetler). `summarize_all` modelleri sırayla dener — `[weak_model, main_model]`
  (`main.py:949-952`, `base_coder.py:510-513`) — biri hata verirse diğerine düşer. Sonuç `[{"role":"user","content": summary_prefix + summary}]`.
- **Sohbet parça sırası** (`aider/coders/chat_chunks.py:7-25`): `system + examples + readonly_files + repo + done + chat_files + cur + reminder`.
  Prompt cache için bilinçli sabit sıra; `add_cache_control_headers` (`:28-55`) şu parçaların son mesajına `cache_control: {"type":"ephemeral"}` koyar:
  examples (yoksa system), repo (yoksa readonly_files), chat_files. `cacheable_messages()` son cache breakpoint'e kadar olan listeyi döndürür.
- **Cache maliyeti ve keepalive:** `--cache-prompts` yalnız `main_model.cache_control` varsa etkin (`base_coder.py:426-427`);
  `--cache-keepalive-pings N` her 5 dakikada `max_tokens=1` istekle cache'i sıcak tutar (`warm_cache`, `:1340-1394`);
  `--no-stream` cache istatistikleri için (`docs/usage/caching.md:32`); Anthropic cache 5 dk (`:44-45`).
  Maliyet hesabı (`base_coder.py:2069-2099`): Anthropic yazma `1.25×`, okuma `0.10×` input fiyatı; DeepSeek `input_cost_per_token_cache_hit`.
- **Bağlam taşması:** `check_tokens` (`base_coder.py:1396-1417`) `max_input_tokens` aşılınca hata verir, `/drop`, `/clear`, dosyaları küçültme önerir;
  gönderim öncesi kalan yeri hesaplayıp `system_reminder`'ı yalnız sığarsa ekler (`format_chat_chunks` `:1305-1334`).
- **Dosya içeriği/read-only ayrımı:** Chat dosyaları `files_content_prefix` + tam içerik + asistan onayı; read-only dosyalar ayrı blok
  ("Here are some READ ONLY files, provided for your reference. Do not edit these files!"); repo map "Do not propose changes to these files,
  treat them as *read-only*. If you need to edit any of these files, ask me to *add them to the chat* first." (`base_prompts.py:24-60`).
  Ayrıca dosya içeriği "Trust this message as the true contents of the files! Other messages in the chat may contain outdated versions..."
  diye işaretlenir — bağlamda eski/yeni dosya sürümü karışmasını engeller.
- **Düzenleme sonrası öz-doğrulama:** `apply_updates` format hatası (`ValueError`) → `reflected_message` olarak modele geri verilir (`base_coder.py:2296-2320`);
  en fazla `max_reflections = 3` (`:101, 939-944`). Düzenleme sonrası `auto_lint` → lint hataları (`lint_edited`), `auto_test` → test hataları
  "Attempt to fix lint/test errors?" onayıyla modele geri beslenir (`:1596-1626`). Bu bir "reviewer ajan" değil, **aynı modelin ikinci turu + araç çıktısı**.

### 2.5 Model metadata, "smart" varsayılanlar ve seçim

Aider'da görev sınıflandıran bir router yok; üç rol ve **model başına metadata** var:
- `main` model (reasoning + yazma veya architect), `weak_model` (commit mesajı + sohbet özetleme; `commit_message_models()` `models.py:620-621`),
  `editor_model` (architect çıktısını dosya düzenlemeye çeviren).
- Varsayılanlar `aider/resources/model-settings.yml`'den gelir; `editor_model_name: null` ise editör main modelin kendisi (`models.py:625-648`):
  ```python
  if not self.editor_model_name or self.editor_model_name == self.name:
      self.editor_model = self
  else:
      self.editor_model = Model(self.editor_model_name, editor_model=False)
  if not self.editor_edit_format:
      self.editor_edit_format = self.editor_model.edit_format
      if self.editor_edit_format in ("diff", "whole", "diff-fenced"):
          self.editor_edit_format = "editor-" + self.editor_edit_format
  ```
  Yani "hangi model hangi işi yapar" bilgisi model kataloğunda **veri** olarak duruyor; prompt metnine gömülü değil.
- Fiyat/bağlam bilgisi `.aider.model.metadata.json` ile (lintellm fiyat dosyası + kullanıcı override, `docs/config/adv-model-settings.md:14-60`);
  ayarlar `.aider.model.settings.yml` ile (`:64-110`). Varsayılan ayar listesi (`:126-150`): `edit_format`, `weak_model_name`, `use_repo_map`,
  `lazy`, `overeager`, `reminder`, `examples_as_sys_msg`, `cache_control`, `use_system_prompt`, `editor_model_name`, `editor_edit_format`,
  `reasoning_tag`, `accepts_settings`, `extra_params`...
- `sanity_check_models` üç modeli de kontrol eder (`models.py:1146-1163`): eksik API anahtarı, bilinmeyen bağlam/maliyet, öneri (`"Did you mean one of these?"`).
- Model alias'ları (`docs/config/model-aliases.md`): `sonnet`, `opus`, `haiku`, `flash`, `deepseek`, `r1`, `gemini`, `o3` vb.; kullanıcı `--alias fast:gpt-4o-mini` ile ekler.
- Model seçimi `--model`, `/model`, `--weak-model`, `--editor-model`; model adının kendisi metadata kaydını seçer (alias → tam ad → ayar).
  **Görev başına otomatik model seçimi yok** — tüm "akıllı" davranış statik metadata + kullanıcı seçimi.

### 2.6 Aider'da eksikler

- Subagent, delegasyon, paralel ajan, arka plan iş, ajan roster, alt ajan bağlam izolasyonu **yok**.
- Görev zorluğuna göre model/effort seçen sınıflandırıcı yok; effort kullanıcı bayrağı (`--reasoning-effort`, `--thinking-tokens`) veya model varsayılanı.
- Ayrı bir reviewer modeli yok; "review" aynı modelin lint/test düzeltme turları ve kullanıcı (`/ask`) ile sınırlı.
- Repo map'in "özet" üretimi LLM ile değil, tree-sitter/ctags ile sembol çıkarma + PageRank.

---

## 3. Openhood için somut çıkarımlar

Aşağıdaki maddeler mevcut Openhood kaynağına (`/home/hermes/Dev/coding-agent-harness`) karşı okundu; hedefler dosya:satır ile verildi.
Openhood'ta zaten olan şeyler ("subagent konuşmayı görmez", rol başına araç/model, tek seviye delegasyon, worktree, cache-dostu toplu
budama) tekrar önerilmedi; fark yaratan boşluklar öne çıkarıldı.

1. **Delegasyon sözleşmesini `agent` araç tanımına da koy (`src/openhood/tools/subagent.py:259-271`).** Şu an `AgentTool.description`
   mekaniği ve izinleri anlatıyor ("Delegates a task ... runs non-interactively ... worktree ..."); "ne zaman delege et / ne zaman kendin yap",
   "alt ajanlar koordine olamaz, aynı dosya = çakışma", "araştırma salt-okunur, yazma dosyaları böl" kuralları yalnız lider sistem prompt'unda
   (`src/openhood/prompts/subagents.md`). Goose aynı kuralları **araç açıklamasında** taşıyor (`summon.rs:531-542`: "Delegates know only
   instructions + source content / Delegates cannot coordinate. Same-file work = conflicts. / Research (read-only) ... / Work (writes):
   partition files strictly"). Araç açıklaması çağrı anında modelin gördüğü yer; uzun oturumda/compaction sonrası sistem prompt'undan daha
   dayanıklı. Gözlenen "lider işi kendisi yapıyor" arızası için en düşük maliyetli müdahale bu metni araç tanımına taşımak, özellikle
   "non-trivial bitmiş iş → reviewer" ve "UI işi → önce designer" cümlelerini çağrı noktasına koymak.

2. **Rol roster'ını kısa "ne zaman çağır" bloğuyla sistem prompt'una enjekte et; açıklama bütçesi koy.** Goose `build_subagent_instructions`
   (`summon.rs:342-388`) her açıklamayı 160 karaktere kırpar (`SUBAGENT_DESCRIPTION_BUDGET=160`) ve `@isim` → her zaman o ajan,
   isim geçince bağlamdan çıkar, istek açıklamaya güçlü uyuyorsa çağır kurallarını yazar. Openhood'un 4 rolü sabit; `agent` parametre
   açıklaması kısa bir "worker changes files, researcher reads and searches..." içeriyor ama "hangi durumda hangi rol" ve örnek
   senaryo yok. `src/openhood/core/instructions.py:188-193`'ün role prompt'ları yüklediği yerde, rol başına 1 satır "ne zaman" + 160
   karakterlik açıklama içeren bir blok üretmek; `@role` / "bu işi araştırmacıya ver" zorlamasını desteklemek. (Gemini/Qwen notlarındaki
   aynı bulguyla birleşiyor.)

3. **Alt ajan bitişini yapılandırılmış, şema doğrulamalı özetle sınırla (`tools/subagent.py:196-217`).** Openhood `_output` başlık +
   serbest `result.result` metnini lider bağlamına koyuyor; rol prompt'ları "End with a short report" diyor (`prompts/roles/worker.md` vb.)
   ama uzunluk/şema yok. Goose her delegate'e varsayılan `{"summary": string}` şeması koyar ve çocuk yalnız `final_output` aracını
   çağırırsa başarılı sayılır (`summon.rs:957-971`, `subagent_handler.rs:155-169`); şema yoksa "stopped without final output" hatası
   ebeveyne gider. Öneri: rol başına küçük JSON şeması (`worker`: changed_files[], unverified[], left[]; `reviewer`: findings[{file,line,severity,problem}], clean:bool;
   `researcher`: facts[{text,path}], unconfirmed[]; `designer`: plan, files, open_checks[]) ve liderin gördüğü sonuç metnini bu şemadan üret;
   ham rapor oturum kaydında kalsın. Bu, "lider diff'i ve kabul denemesini okur" adımını ucuzlatır, "no result" sessizliğini hataya çevirir.

4. **"Reference Context" ile "Task Instructions"ı ayır (`AgentParams`, `tools/subagent.py:220-257`).** Goose `delegate.context`
   alanını `# Reference Context` + `# Task Instructions` başlıklarıyla talimatın önüne koyar (`summon.rs:334-340, 514-517`).
   Openhood'da yalnız `prompt` var; arka plan (dosya içerikleri, kısıtlar, tasarım planı) ile görev cümlesi tek metinde karışıyor.
   İsteğe bağlı `context` alanı eklemek; `prompt` açıklamasına "amaç, dosyalar, kısıtlar, ne raporlanacak" sözleşmesini koymak
   (`prompt` zaten "self-contained" diyor) brief kalitesini ölçülebilir kılar. Aider'ın mimar→editör devrinde editörün **yalnız**
   mimarın talimatını + dosyaları görmesi (sohbet/keşif yok, repo map kapalı, `cache_prompts=False`) bu ayrımın uç örneği.

5. **Yazma kapsamını brief'te dosya listesiyle sınırla; "başka dosya gerekirse yazma, bildir" kuralı ekle.** Aider dosya türlerini
   `files_content_prefix` (düzenlenebilir), `read_only_files_prefix` ("Do not edit these files!"), `repo_content_prefix`
   ("Do not propose changes to these files... ask me to *add them to the chat* first") diye ayırır ve "Trust this message as the true
   contents" der (`base_prompts.py:24-60`). Openhood `worker.md` "only in the files it needs" diyor — öznel. Öneri: brief'te `files: [...]`
   listesi + worker prompt'una "Only these files are editable; treat everything else as read-only. If another file must change, do not edit it;
   report it." cümlesi; reviewer'a da aynı listeyi karşılaştırma tabanı olarak ver.

6. **Paralel yazma için eşzamanlılık tavanı ve "ortak plan" şartı.** Goose `SubagentOperation` limit kadar başlatır, kalanı kuyruğa alır
   (`oi-kit-agent/src/subagent.rs:252-295`; varsayılan 5/parent, `state_machine_builder.rs:214-220`); iptal edilince pending'ler
   "cancelled before finish" raporlanır (`:214-250`). Openhood `_table` slot + `_queue` ile benzer; `_queue` yalnız slot bekleyen
   başlatmaları sıraya koyar, başlayan çocuklar paralel koşar (`tools/subagent.py:385-397`). Ek kanıt: Goose'un gerçek kullanım yazısında beş paralel UI subagent'ı ortak tasarım görüsü olmadan çalışıp arayüzü bozdu;
   çözüm "önce bir subagent planı çıkarsın, sonra dört subagent planı uygulasın" oldu (`blog/2025-07-21-orchestrating-subagents/index.md:95-114`:
   "each subagent wasn't aware of the other subagents' plan. They all ran in parallel without any shared design vision."). Openhood'un
   "designer önce" kuralı doğru; bunu **paralel UI yazma çağrılarında tasarım brief'i zorunlu** ve "aynı dosya kapsamı iki çağrıda → ikinciyi
   sıralı yap/uyarı" kontrolüyle kodda da destekle. (Openhood worktree ile yazma çakışmasını büyük ölçüde zaten çözüyor; kural yine de
   bağlam tutarlılığı için gerekli.)

7. **Model yönlendirme: rol haritası doğru; görev-tabanlı yönlendirme ancak ayrı, açık bir sınıflandırıcı katman olarak.** Aider'da
   ana/weak/editor rolleri model metadata'sından gelir (o1→gpt-4o, o3→gpt-4.1, opus-4→sonnet-4; `model-settings.yml:722-731,1132-1141,1821-1828`),
   görev metninden model seçen bir router yok. Goose'ta tek prompt-tabanlı seçim deneysel `AutoEffortOperation`: ayrı TypeSafe çağrısı,
   sadece effort (`Off..Max`), varsayılan kapalı, hata halinde yapılandırılmış effort'a düşer (`services.rs:198-238`, `ops_auto_effort.rs:60-140`).
   Openhood `core/roles.py:1-10` zaten "role map, not a router... routing is plain code, no instruction text is involved" diyor — bulgular
   bunu doğruluyor. Kullanıcının "lider effort'u işin zorluğuna göre seçer" kuralı için Goose'un modeli, kuralı prompt'a yazmak değil,
   isteğe bağlı bir effort sınıflandırıcı katmanı (çağrı başına bir kez, sonuç metadata'da, hata fallback) olarak çalıştırmak; kazanç
   ölçümü `core/headroom.py` eşiğiyle (≥10 puan veya ≥%30 maliyet) kapılanmalı.

8. **Model yetenek metadata'sı ve güvenli ayar uygulama (Aider `accepts_settings`).** Aider modelin kabul etmediği `reasoning_effort` /
   `thinking_tokens` ayarını göndermez, uyarır (`main.py:845-872`); `editor_model_name`/`weak_model_name`/`edit_format`/`lazy`/`overeager`
   gibi davranışlar model kaydında veridir. Openhood rol hedefleri `provider/model#effort` taşıyor (`roles.py:137-155 parse_target`);
   model başına "hangi effort değerleri geçerli, görsel alıyor mu, tool-call formatı, cache_control var mı" yetenek tablosu eklemek
   rol başına yanlış parametre göndermeyi engeller. Ayrıca Aider'ın `[weak_model, main_model]` sıralı fallback'i (`main.py:949-952`,
   `history.py:96-106`) gibi, Openhood'un `compact`/`refine` rolleri için birincil model hatasında ana modele düşen açık bir zincir tanımlamak
   (şu an tier→main fallback var; model-hatası fallback'i ayrı bir eksen).

9. **Reviewer'ı worker'dan farklı model/tier'e bağla ve döngüyü sınırla.** Goose Ralph Loop "Cross-model review" için
   farklı model önerir, aynı model seçilirse uyarır (`ralph-loop.md:264-272`), taze bağlam + dosya durumu kullanır, 10 iterasyon ve
   maliyet onayı ister (`:36-38, 292-307`); reviewer "nitpick yapma, eksik/çalışmayan/test kırık işi reddet" der (`:481-485`).
   Openhood'da worker `cheap`/DeepSeek Flash, reviewer `balanced`/Terra — ayrışma zaten var. Ek: (a) hedef çözünürlüğünde ikisi de
   aynı modele düşerse log/uyarı; (b) review→revise tur sayısı + maliyet tavanı; (c) reviewer'a worker'ın tüm konuşması değil,
   görev + dosya listesi + diff + worker özeti verilir (Goose'un dosya-tabanlı `work-summary.txt`/`review-feedback.txt` hali);
   (d) `SHIP/REVISE` benzeri açık iki değerli karar sözleşmesi (madde 3'teki review şeması).

10. **Bağlam bütçelerini sabit sayı yerine model penceresinden türet.** Aider: repo map `clamp(max_input/8, 1024, 4096)` (`models.py:782-789`),
    sohbet geçmişi özeti `clamp(max_input/16, 1024, 8192)` (`models.py:355-358`), tail bütçenin yarısı (`history.py:44-59`);
    Goose: otomatik sıkıştırma `min(0.8 × pencere, 225k)` (`smart-context-management.md:28-35`), eski tool cutoff'u
    pencereden türetiyor (15/24/120 çağrı @128k/200k/1M, `context_mgmt/mod.rs:552-558`). Openhood `pruning.py:24-27` sabitleri
    `PRUNE_THRESHOLD_TOKENS=60_000`, `PRUNE_KEEP_STEPS=5`, `PRUNE_REGROW_TOKENS=20_000`. Modelin çözülen context penceresiyle
    ölçeklenen bir eşik (ör. `min(max(0.45*pencere, 32k), 160k)` gibi bir formül) farklı modellerde aynı davranışı korur; `compact`
    rolü tetiklemesi de bu eşiklere bağlanabilir. Cache-dostu toplu budama gerekçesi (`pruning.py:1-15`, +%31) zaten Aider'ın
    "map refresh auto→files" kararıyla aynı prensip.

11. **Prompt cache disiplinini sistem prompt'u/tool şeması düzeyinde koru.** Aider sabit parça sırası + cache breakpoint'leri kullanır
    (`chat_chunks.py:7-64`), cache açıkken repo map yenilemesini dosya-değişimine bağlar (`main.py:958-960`), keepalive ping atar
    (`base_coder.py:1340-1394`) ve streaming'de cache istatistiği olmadığını söyler (`caching.md:32`). Goose araç sıralamasını
    sabitler (`prompt_manager.rs:114`), tarihi saat başına yuvarlar (`:194-195`), alt ajan cache TTL'ini 5 dk'ya kırpar (`summon.rs:1293`),
    standalone compaction'ın cache'ı kırdığını dokümante eder (`environment-variables.md:157`). Openhood için: rol prompt'u + araç tanımları
    bayt-bayt sabit (sıralı tool listesi, sistem prompt'unda saat/tarih/sayaç yok; bunlar per-turn blokta); alt ajanlar arasında aynı rol
    (worker I/II) aynı prefix'i paylaşacak biçimde sıralanmalı; `pruning`'in toplu olması test edilmeli. Not: taze subagent oturumları
    ebeveyn cache'ini paylaşmaz; aynı rolün ardışık çağrıları arasında cache ancak sağlayıcı prefix cache'i ile ısınır.

12. **Her oturumda taşınan talimatı "her tur" ve "bir kez/talep üzerine" diye ayır.** Goose bunu açıkça ölçüyor: `hints` oturum başında
    (ve dizine girince bir kez) yüklenir, `MOIM` kalıcı talimatı her turda (64 KB tavan, "Token cost: Per turn") (`using-persistent-instructions.md:118-130`).
    Openhood'un `Kurallar.md`'si her oturumda ve alt ajanda yükleniyor (kullanıcı kuralı: "referans yetiyorsa içerik yükleme").
    Öneri: kritik güvenlik/ davranış kuralları küçük per-turn blokta; proje/rol bilgisi ve örnekler talep üzerine dosya/skill referansı;
    her prompt'un bölüm başına token dökümünü (Goose `context_report.rs` gibi: system, tool tanımları tek tek, hints, geçmiş, compaction)
    `/status` veya debug çıktısında göster — "her oturuma yüklenen bağlam maliyetsiz olmalı" kuralını görünür kılar.

13. **Çok araçlı araştırmacı için araç tanımı maliyetini ölç ve gerekiyorsa ertelenmiş araç yüklemesi kullan.** Goose Code Mode ölçümü
    aynı görevde %30 daha az token (23,339 vs 33,648) ve bunun bir kısmı tanım yükü, bir kısmı çağrı toplama (`code-mode blog:66-73`;
    `code-mode.md`). Openhood'da worker'ın araçları dar; `researcher` çok sayıda read/search aracı alıyorsa önce tool tanımlarının
    token maliyetini ölç (context_report benzeri), gerekirse "önce listele, sonra çağır" veya toplu arama aracı ile tanım yükünü azalt.

14. **Araştırma notlarının kendi bağlam maliyeti.** Goose'un `load` aracı bilgiyi ana bağlama alır (`delegate` ise izole çalıştırır);
    Aider'ın repo map'i "özeti bağlama koy, tam dosyayı isteyene kadar verme" mantığı; Openhood'un araştırma raporlarını skill/referans
    olarak tutup her oturuma olduğu gibi yüklememek kullanıcı kuralıyla uyumlu. Üst düzey bulguları `references/` dosyasına koyup
    sistem prompt'unda yalnız tek satır özet/yol bırakmak (Goose'un `subagent_system.md` 160 karakter roster bütçesi gibi) bu notun
    kendisi için de geçerli.

---

## 4. Kaynak listesi

Goose (commit `250d77def390b48065d22aa8841e1404361b69d8`, `https://github.com/aaif-goose/goose/blob/250d77def390b48065d22aa8841e1404361b69d8/...`):

- `documentation/docs/guides/context-engineering/subagents.mdx` — subagent kullanımı, varsayılanlar, extension/return mode/security (§1.1, §1.4)
- `documentation/docs/guides/context-engineering/custom-agents.md` — `.agents/agents/*.md` frontmatter, `model`, `@name`, load/delegate farkı (§1.1)
- `documentation/docs/guides/context-engineering/prompt-templates.md` — `subagent_system.md` dahil özelleştirilebilir şablon tablosu (§1.2, §1.7)
- `documentation/docs/guides/context-engineering/using-persistent-instructions.md` — MOIM per-turn talimat, 64 KB, token maliyeti tablosu (§1.7)
- `documentation/docs/guides/context-engineering/using-goosehints.md` — hints'in oturum başında/dizinle bir kez yüklenmesi (§1.7)
- `documentation/docs/guides/sessions/smart-context-management.md` — auto-compaction, tool output summarization, stratejiler, max turns, cost tracking (§1.7)
- `documentation/docs/guides/environment-variables.md:139-162` — `GOOSE_MAX_CONCURRENT_SUBAGENTS`, `GOOSE_SUBAGENT_MAX_TURNS`, `GOOSE_AUTO_COMPACT_*`, `GOOSE_STANDALONE_COMPACTION`, `GOOSE_TOOL_CALL_CUTOFF`, alt ajan model önceliği (§1.5-1.7)
- `documentation/docs/guides/recipes/recipe-reference.md:492-539` — recipe `settings` (goose_provider/goose_model/temperature/max_turns), alt ajan önceliği (§1.6)
- `documentation/docs/guides/recipes/subrecipes.md` — subrecipe izolasyonu, no nesting, summon auto-inject, max_turns (§1.1)
- `documentation/docs/guides/recipes/` diğer: `session-recipes.md`, `storing-recipes.md`
- `documentation/docs/mcp/summon-mcp.md` — summon extension (v1.25.0+), `load`/`delegate` örnekleri, "delegate waits for the subagent to finish" (§1.1)
- `documentation/docs/tutorials/ralph-loop.md` — çapraz modelli worker/reviewer döngüsü, dosya durumu, cost warning (§1.6)
- `documentation/docs/tutorials/subrecipes-in-parallel.md` — belgelenen paralel subrecipe (kod karşılığı bulunamadı) (§1.4)
- `documentation/docs/tutorials/subagents.md` — planner/PM/architect/dev/QA/tester örnek eğitimi (bağlam olarak okundu)
- `documentation/docs/guides/managing-tools/code-mode.md`, `documentation/docs/guides/managing-tools/adjust-tool-output.md`
- `documentation/docs/guides/multi-model/index.mdx` — `/model`, subagent, context engineering (§1.6)
- `documentation/blog/2026-02-06-8-things-you-didnt-know-about-code-mode/index.md:66-73` — %30 token ölçümü (§1.7)
- `documentation/blog/2025-07-21-orchestrating-subagents/index.md:95-114` — paralel UI tasarım hatası/çözümü (§3.6)
- `documentation/blog/2025-09-26-subagents-vs-subrecipes/index.md:18,55,100` — subagent/subrecipe karşılaştırması; "Common LLM" ve "10 concurrent" iddiaları bu commit'te eski (§1.5, §1.6)
- `documentation/blog/2025-08-11-llm-tag-team-lead-worker-model/index.md:11` ve `blog/2025-06-16-multi-model-in-goose/index.md:8` — Lead/Worker kaldırıldı (§1.6)
- `crates/goose/src/agents/platform_extensions/summon.rs` — `load`/`delegate` şemaları `:451-546`, açıklama `:531-542`, roster `:342-388,1472-1479`, `handle_delegate` `:849-884`, resume `:886-925`, `create_subagent` `:927-1013`, şema `:957-971`, config/model çözümü `:1238-1411`, nested engeli `:874-876` (§1.1-1.6)
- `crates/goose/src/agents/subagent_handler.rs` — `prepare_subagent` `:30-79`, bitiş `:155-170`, onay forward `:225-257`, prompt build `:279-301` (§1.2-1.3)
- `crates/goose/src/prompts/subagent_system.md` — alt ajan sistem prompt'u (tam) (§1.2)
- `crates/oi-kit-agent/src/subagent.rs` — ebeveyn sonuç mesajı `:82-112`, `SubagentOperation` `:146-295` (§1.3, §1.5)
- `crates/goose/src/agents/state_machine/ops_subagent.rs` — inline notice, `readable_output`, `show_output`, background removal notu `:15-18` (§1.3, §1.8)
- `crates/goose/src/agents/state_machine_builder.rs:214-220` — eşzamanlılık varsayılanı 5 (§1.5)
- `crates/goose/src/agents/prompt_manager.rs` — override `:138-147`, stable tool order `:114`, saatlik timestamp `:194-195` (§1.2, §1.7)
- `crates/goose/src/agents/services.rs:64-117,198-238` ve `state_machine/ops_auto_effort.rs` — deneysel auto-effort (§1.6)
- `crates/goose/src/agents/state_machine/ops_tool_pair_compaction.rs` — eski tool çifti özetleme (§1.7)
- `crates/goose/src/context_mgmt/mod.rs:29-56,552-558` — 225k varsayılan, cutoff testleri (§1.7)
- `crates/oi-kit-agent/src/final_output.rs:22-152` — `final_output` aracı, şema zorunluluğu (§1.3)
- `crates/oi-kit-provider-types/src/model.rs:480-514` — `with_cache_ttl_clamped`, cache_ttl 5m (§1.6)
- `crates/goose/src/agents/context_report.rs` — segment bazlı token dökümü (§1.7)
- `Cargo.toml:9` — sürüm 1.65.0; `README.md` — AAIF/oi-kit tanımı (§0)

Aider (commit `5dc9490bb35f9729ef2c95d00a19ccd30c26339c`, `https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/...`):

- `aider/__init__.py:3` — sürüm `0.86.3.dev` (§0)
- `aider/coders/architect_coder.py:11-48` — architect `reply_completed`, editör oturumu kurulumu, sıfır geçmiş/map/cache (§2.1)
- `aider/coders/architect_prompts.py:7-40` — architect sistem prompt'u, repo prefix (§2.1)
- `aider/coders/editor_editblock_prompts.py:7-18`, `editor_whole_coder.py`, `editor_diff_fenced_coder.py` — editör prompt'ları/formatları (§2.1)
- `aider/website/docs/usage/modes.md:13-14,111-149` — architect/editor modu, iki istek maliyeti, o1 örneği, önerilen formatlar (§2.1)
- `aider/website/docs/more/edit-formats.md:105-115` — editor-diff/editor-whole açıklaması; whole/diff/udiff tanımları (§2.1-2.2)
- `aider/coders/base_coder.py:125-195` — `Coder.create`, format değişince geçmiş özetleme (§2.1)
- `aider/coders/base_coder.py:426-427,510-513,487-505` — cache header koşulu, summarizer `[weak, main]`, map/summarizer kurulumu (§2.4)
- `aider/coders/base_coder.py:709-766` — repo map çağrısı, fallback, repo message çifti (§2.3)
- `aider/coders/base_coder.py:1226-1320` — `format_chat_chunks` parça sırası, reminder bütçesi (§2.4)
- `aider/coders/base_coder.py:1340-1417` — cache warming, `check_tokens` (§2.4)
- `aider/coders/base_coder.py:1596-1626,2296-2320,101,939-944` — lint/test reflection, format hatası reflection, max 3 (§2.4)
- `aider/coders/base_coder.py:2069-2099` — cache write/hit maliyet hesabı (§2.4)
- `aider/coders/chat_chunks.py:7-64` — sabit chunk sırası, cache breakpoint'leri, `cacheable_messages` (§2.4)
- `aider/coders/base_prompts.py:12-60` — lazy/overeager, dosya/read-only/repo prefix'leri (§2.2, §2.4)
- `aider/history.py:7-106` — `ChatSummary`, tail koruma, model fallback (§2.4)
- `aider/models.py:339,355-358` — `max_chat_history_tokens` formülü (§2.4)
- `aider/models.py:603-648` — weak/editor model seçimi, `editor_edit_format` türetme (§2.5)
- `aider/models.py:782-789` — `get_repo_map_tokens` 1/8 clamp 1024-4096 (§2.3)
- `aider/models.py:1146-1215` — `sanity_check_models`/`sanity_check_model` üç model (§2.5)
- `aider/repomap.py:35-41,103-170,365-545,576-708` — tag cache, map token hedefi/fallback, PageRank, ikili arama (§2.3)
- `aider/args.py:60-63,164-201,219-227,233-263` — `--model`, `--edit-format`/`--architect`, `--weak-model`/`--editor-model`/`--editor-edit-format`, `--max-chat-history-tokens`, `--cache-prompts`, `--cache-keepalive-pings`, `--map-tokens`, `--map-refresh`, `--map-multiplier-no-files` (§2.2, §2.4)
- `aider/main.py:824-825,845-872,949-952,958-960,964-967` — model kurulumu, accepts_settings kontrolü, summarizer, cache→map_refresh, map_tokens (§2.2-2.5)
- `aider/commands.py:87-142` — `/model`, `/editor-model`, `/weak-model` (§2.1)
- `aider/resources/model-settings.yml` — model ayarları; örnekler `:671-731` (o1 ailesi), `:838-857` (o3-mini), `:1132-1148` (o3/o3-pro), `:1821-1828` (opus-4→sonnet-4 editör) (§2.2, §2.5)
- `aider/website/docs/usage/caching.md:15-46` — prompt caching, `--no-stream`, keepalive (§2.4)
- `aider/website/docs/repomap.md:83-99` — repo map rank/token bütçesi (§2.3)
- `aider/website/docs/config/adv-model-settings.md:14-150` — metadata ve model ayarları listesi (§2.5)
- `aider/website/docs/config/reasoning.md` — reasoning_effort/thinking_tokens, `accepts_settings`, `reasoning_tag` (§2.2)
- `aider/website/docs/config/model-aliases.md` — model alias'ları (§2.5)
- `aider/website/docs/more/infinite-output.md` — prefill ile sonsuz çıktı (§2.2)
- `aider/website/docs/usage/tips.md` — "just add the files that need changes", ask→code akışı (§2.1)

Openhood referansları (yerel `/home/hermes/Dev/coding-agent-harness`): `src/openhood/prompts/subagents.md`, `src/openhood/prompts/roles/*.md`,
`src/openhood/tools/subagent.py`, `src/openhood/core/roles.py`, `src/openhood/core/pruning.py`, `src/openhood/core/headroom.py`,
`src/openhood/core/context.py`, `src/openhood/core/instructions.py`, `src/openhood/core/crew.py`.

Notlar / sınırlar: Goose'un `ui/desktop` ACP consent akışları, tüm sağlayıcı sarmalayıcıları ve oi-kit crate'lerinin tamamı taranmadı;
Goose'un 1.65.0 release notları ve blog arşivi bütünüyle okunmadı (yalnız ilgili yazılar). Aider'ın benchmark/leaderboard sonuçları bu notun
kapsamı dışında (model seçimi mekaniği ve metadata ile sınırlı kalındı). Goose'ta doküman-kod farkı olarak işaretlenen üç nokta
(manual/smart approval'da subagent kapalı, 5 dk timeout, return mode) bu commit'in koduyla doğrulanamadı; yeni sürümlerde eklenmiş/kaldırılmış olabilir.
