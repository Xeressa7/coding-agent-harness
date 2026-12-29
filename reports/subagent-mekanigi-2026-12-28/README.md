# Alt ajan mekaniği — 7 açık kaynak harness + araştırma ilkeleri

**Tarih:** 28 Aralık 2026 · **Kapsam:** 13 açık kaynak harness + Claude Code (docs/prompt) + 7 çapraz kaynak
**Yöntem:** 7 paralel araştırma ajanı; repolar shallow clone edilip prompt'lar ve kod okundu; her biri ayrıntılı not yazdı (`notlar/`). Toplam ~4.000 satır not; bu dosya sentezdir.

> **Kısa cevap:** Açık kaynak harness'ların çoğu alt ajanı "varsayılan iş bölümü" değil, **tetikleyicisi ölçülebilir bir karar** olarak kullanıyor. En olgun mekanikler: temiz bağlam + kısa/şemalı rapor (izolasyon), taze denetçi, rol başına araç/model, adım/bütçe tavanı, arka plan + uyandırma, devam ettirilebilir işçi oturumu ve maliyetin **tüm ajanlar dahil** muhasebesi. Openhood'un mevcut lider prompt'unda ("a researcher, then you edit" ↔ "Only workers change files") açık bir çelişki var; temiz koşuda liderin işi kendisi yapmasının doğrudan kaynağı bu.

---

## 1. On madde — kanıtın özeti

1. **Delege etmek, iş büyük olduğu için değil; iş gerçekten paralelleşebilir veya bağlam sıkıştırması gerektirdiği için kazandırır.** Anthropic'in araştırma ajanında +%90,2 kazanç var ama ~15× token; Anthropic "kodlama işlerinin çoğunda araştırmadaki kadar paralelleşebilir parça yok" diyor. Google'ın 180 konfigürasyonlu çalışması: paralelleşebilir görevde +%80,9, sıralı görevde −%39 ila −%70. Bağımsız paralel ajanlar hata amplifikasyonunu 17,2×'e çıkarırken merkezî orkestrasyon 4,4×'te kalıyor. [Anthropic-MAS; Google-Scaling]
2. **En güçlü kodlama kullanımı: taze bir reviewer + ucuz bir researcher.** Claude Code'un kendi listesi: bağımsız paralel iş, uzun çıktıyı ana bağlamdan uzak tutmak, kodu yazanın görmediği taze bir göz, daha az araç. [CC-Best] Temiz Openhood koşusunda denetçinin Windows'ta 2 hata bulması bunun somut örneği.
3. **Bağlam izolasyonu bir sıkıştırmadır, hafıza kaybı değil; ama kararlar paylaşılmalı.** Araştırma/okuma → izole taze bağlam (1–2k token özet). Uygulama → brief'teki **kararlar/arayüzler** (veya fork) çocuğa taşınmalı; yoksa Cognition'ın "implicit decisions" çatışması doğar. [Anthropic-CE; Cognition; Google-ADK]
4. **Brief bir kontrattır, görev başlığı değil.** Hedef + done-when (kabul), dosyalar/sahiplik, kararlar/arayüzler, kısıtlar, kanıt, rapor şeması, bütçe, "takılırsan dur ve raporla". Anthropic'in ilk sistemindeki belirsiz brief'ler işi çift yaptı, boşluk bıraktı; MAST'ta tasarım/şart hataları %44, ajanlar arası uyumsuzluk %32. [Anthropic-MAS; MAST]
5. **Doğrulama bağımsız ve çalıştırılabilir olmalı; tartışma değil.** Reviewer kodu yazanın akıl yürütmesini görmemeli; test/komut kanıtı alınmalı; "skip style"; sadece blokoyan bulgular; en fazla 1 düzeltme turu. Homojen tartışma 2,1–3,4× token yakıp doğruluğu artırmıyor. [CC-Best; Cost-of-Consensus; MAST]
6. **Rol başına model yönlendirmesi kanıta dayalı bir maliyet kaldıracı.** Heterojen ekip kost-accuracy sınırında +%44 doğruluk veya en iyi homojen ekiple eşit doğrulukta 12× daha düşük maliyet; yanlış rol-model eşleşmesi −%36. Aynı modelden reviewer "taze göz" verir, "daha zeki cevap" vermez. [AgentCARD; CC-Best]
7. **Bütçe ve muhasebe delegasyon tasarımının parçası.** Sadece orkestrasyon değişikliği kalite eşdeğerliğinde maliyeti %41, token'ı %38, süreyi %44 kesebiliyor. **Openhood'un oturum özeti alt ajanları saymıyor**: başlıkta `$0,59`, gerçek `$1,23`; token/adım da yanlış kıyaslama üretiyor. [Harness-Effect; Openhood raporu]
8. **Sıralı iş ajan zincirine bölünmez.** araştırmacı → işçi → denetçi → işçi → denetçi bir "fan-out" değil; her halka bekleme + devir maliyeti. Bağımlı adımlar tek bağlamda ya da tek ve **resume edilebilir** işçide kalmalı. [Google-Scaling; Anthropic-MAS]
9. **Proaktif delegasyon model/efor hassastır.** Claude Code'un bazı sürümleri "kullanıcı istemeden spawn etme" der; Codex V2 ancak Ultra eforla proaktif moda geçer; OpenCode'un GPT prompt'larında "kullanıcı açıkça istemedikçe alt ajan açma" kuralı var. Ürün prompt'u tek kopya değil; model ailesi başına ayrı test edilmeli. [Task1; Task2]
10. **Tek koşu kanıt değil.** SWE-bench Verified tek koşuda 2,2–6,0 puan sapabiliyor; eşleştirilmiş, ≥3 tekrarlı ve görev çeşitliliği olan deney ile maliyet dahil ölçüm gerekir. [Randomness; AI-Agents-Matter]

---

## 2. Harness haritası

| Harness | Delegasyon yüzeyi / prompt duruşu | Bağlam aktarımı | Araç / izin / model | Sınırlar, paralellik | Sonuç & optimizasyon |
|---|---|---|---|---|---|
| **Claude Code** | `Agent` (eski `Task`); hızlı `Explore`/`Plan`/`general-purpose`; "subagent'lar şu durumlarda kazandırır" rehberi; model bazlı promptlar | Varsayılan **taze izole** bağlam (CLAUDE.md + git status alır, konuşmayı almaz); **fork** tüm konuşmayı ve parent prompt cache'ini paylaşır; `SendMessage` ile resume | Subagent `tools`/`disallowedTools`, `model`, `effort`, `permissionMode`, `isolation: worktree`, `maxTurns`; onaylar parent'a düşer; `SubagentStart/Stop` hook'ları | Derinlik 3; eşzamanlılık 64/32; aynı yanıtta çoklu çağrı paralel; fork fork açamaz; `maxBudgetUsd` | Rapor istemci tarafında "talimat içerebilir" diye taranır ve güvenilmeyen konuşmacı işaretlenir; `/usage` alt ajan maliyetini ayrı gösterir; fork parent cache'ini paylaşır |
| **Codex CLI** (açık kaynak) | `spawn_agent`, `send_message`, `followup_task`, `wait_agent`, `interrupt_agent`; V1/V2 runtime; role TOML | V2 varsayılan `fork_turns=all` (tüm geçmiş + parent bağlam temeli); `none` taze; workspace ortak | Rol başına `developer_instructions`, model, effort, bazı araçlar kapatılabilir; review alt ajanı ayrı, web yok, onay istemez | V2 4 thread (root dahil); V1 varsayılan 6; derinlik V1 1; subagent spawn'ları asenkron; worktree izolasyonu yok | Her thread kendi compaction'ını yapar; `task_name` path-adresli (`/root/task1/task_3`); model kataloğu multi-agent metinleri taşır |
| **OpenCode** (sst/opencode) | `subagent` aracı; agent modları (primary/subagent); GPT promptlarında bazı sürümlerde "kullanıcı istemedikçe spawn etme" | Çocuk taze bağlam + AGENTS/skills/MCP talimatları; konuşma geçmişi yok | Özel ajanlar kendi izin setini kullanır (parent alt kümesi değil); model tanımdan; `sessionID` ile devam | Varsayılan derinlik 2; `general` spawn edebilir, `explore` edemez; arka plan her zaman açık | Rapor `<background-result>` sentetik mesajıyla gelir; çıktı limiti/kompaksiyon; Kod Modu JSON şema + `Promise.all` ile fan-out (varsayılan kapalı) |
| **Crush** | Tek `task` ajanı (read/write varyantı) | Çocuk yalnız brief + env görür; AGENTS/skills otomatik gitmez | Alt ajan alt ajan açamaz; TUI'de `agent_dispatch/send/status/stop`, headless `agent` | Varsayılan 350 adım; araçsız wrap-up turu; hata sınıfları | Son mesaj = teslimat; delta maliyet; pruning'de `agent` raporları korunur |
| **Gemini CLI** | Tek `invoke_agent(agent_name, prompt)`; prompt'ta eşik: **>3 dosya / yüksek hacimli çıktı / spekülatif araştırma → delege; 1–2 turluk cerrahi iş → kendin** | Tamamen izole (proje hafızası + brief) | `complete_task` zorunlu bitiş; araç registry'si klonlanır; alt ajan adı politika motorunda sanal araç adı; yazma araçlı paralel ajan **yasak** | Alt ajan alt ajan açamaz; limit vurunca kurtarma turu | Delegasyon davranışını ölçen eval seti (should / should NOT delegate) var; `/stats` cache tasarrufu |
| **Qwen Code** (fork) | `Agent` aracı; `agent-delegation` skill'i talep üzerine yüklenir (≈586 token/istek tasarrufu); "Delegation is an efficiency tool..." | Regular izole; **fork** tüm konuşmayı paylaşır, prompt cache'i paylaşır; `fork_turns` | `send_message` ile resume; fork asla spawn etmez; `bubble` onay modu | Varsayılan arka plan; eşzamanlılık 10; derinlik 5 | `<task-notification>` XML'i (status, result, usage, remaining); "Don't peek / Don't race / Don't relaunch" |
| **OpenHands V1** | `task` aracı (bloklayan) + `workflow` (`wf.map_agents`, default 8) + `start_child_conversation` (worktree) + Projects coordinator/worker | Çocuk parent geçmişini görmez; yalnız brief; parent'a yalnız final response (stop'ta reason + partial) | Rol profilleri + `SubAgentScope` (parent tool alt kümesi); MCP mirası; onay yoksa fail-closed | `max_iteration_per_run`/`max_budget_per_run` tanımla veya parent'tan miras; tool concurrency default 1 | `LLMSummarizingCondenser` 240 event/keep_first 4; STATIC/DYNAMIC prompt blokları; `max_message_chars=30k`; `task:<id>` metrikleri |
| **SWE-agent** | Delegasyon yok | — | RetryAgent (bütçe), Reviewer/Chooser ayrı model | `per_instance_call_limit`, `max_requeries`, blocklist, timeout'lar | `LastNObservations`, `CacheControl`, `ClosedWindowHistoryProcessor` — bağlam/maliyet dersleri |
| **Cline** | `spawn_agent(systemPrompt, task)` serbest; configured `subagent_<name>`; Agent Teams task board | Çocuk kendi bağlamında; ekip mailbox | Subagent başına model; onay tüm çocuğu kapsar | `maxConcurrentRuns=2`, `maxParallelToolCalls=8` | Sistem promptunda delege doktrini yok; Agent Teams kalıcı ekip |
| **Roo Code** (arşivli) | Orchestrator modu (grupsuz, tool yok) + `new_task`; sıralı | Parent diske yazılıp kapatılır; çocuk bitince özet sentetik tool_result ile enjekte edilir | Mode = rol; `modeApiConfigs` ile mode başına sticky model | Paralel yok (denenmiş, geri alınmış); single-open | Condense, onay kapıları |
| **Kilo Code** | `task` aracı (ajan tipi seçimi) + `task_id` resume | `subagent_depth=1`; alt ajan kullanıcıya soru soramaz | İzinlerde deny tavanı miras; model çözümleme sırası | Orchestrator Mart 2026'da deprecated; dalga planı | `task_id` resume; dalga prompt'u |
| **Goose** | `summon` eklentisi: `delegate`/`load`; tool açıklaması kuralları taşır | Çocuk minimal `subagent_system.md` + brief; sadece şema doğrulamalı `final_output` ebeveyne döner | Roster 160 karakterlik açıklama + "when to call" ile system prompt'a basılır; model öncelik zinciri | Varsayılan eşzamanlılık 5; alt ajan alt ajan açamaz; resume var | Şema doğrulamalı sonuç; context vs instructions ayrımı |
| **Aider** | Delegasyon yok; **architect/editor** iki model | Editor boş geçmiş + repo map'siz başlar | Architect plan üretir, editor uygular; model metadata'ya göre "smart" seçim | — | Repo map bütçesi `clamp(max_input/8, 1024, 4096)`; özet bütçesi `clamp(max_input/16, 1024, 8192)`; cache-sıralı prompt |

---

## 3. "İdeal" mekanik — sentez

### 3.1 Karar filtresi
Delege etmeyi tek bir "kullan" veya "kendin yap" cümlesine bırakma; **gözlenebilir tetikleyiciler** koy:

| Tetik | Aksiyon | Tavan |
|---|---|---|
| Bağımlı olmayan, ayrık dosya işleri (2+ dosya/~30 satır üstü veya riskli) | 1–N worker, her biri ayrık yazma seti | 1–4 worker, toplam ≤5 parça |
| Geniş keşif / çok okuma gerektiren araştırma | 1–N researcher, paralel, salt-okuma, 1–2k özet | 1–3 researcher |
| Önemsiz olmayan değişiklik bitti | 1 taze reviewer (riskli işte ayrı güçlü model) | 1 inceleme + en fazla 1 blokaj düzeltme turu |
| UI kararı netleşmemiş | designer → worker | 1 + 1 |
| Soru, tek dosya, bağımlı adımlar | Lider tek başına veya aynı worker'ı resume | 0 |
| Riskli iş (para, güvenlik, veri izolasyonu, geri alınamaz yazma) | Güçlü worker + ayrı güçlü reviewer | Ucuz worker yok |

**Sert kural:** "Dosyalar farklı diye bölme." İki parça ancak (a) biri diğerinin çıktısını beklemiyorsa, (b) yazma setleri ayrıksa ve (c) ortak arayüz brief'te yazılabiliyorsa bağımsızdır. "Diğer taraf ne bilmeli?" sorusunun cevabı birkaç satıra sığmıyorsa bölme; tek bağlamda yap ya da fork et.

### 3.2 Topoloji
- **Okuma/araştırma:** paralel, izole, salt-okuma, kısa yapılandırılmış rapor.
- **Bağımsız yazma:** paralel ama ayrık dosya seti + dondurulmuş arayüz; ortak dosya varsa worktree.
- **Bağımlı yazma:** tek worker, sıralı; follow-up'lar **aynı oturumu resume** eder (yeni worker brif yazma maliyeti yok).
- **Review:** bütün parçalar birleşip lider testleri koştuktan sonra; taze bağlam; diff + kabul ölçütleri + test kanıtı; yazarın gerekçesi verilmez.
- **Arka plan:** yalnız liderin yapabileceği başka iş varsa; yoksa turu bitir, rapor gelince uyan; **polling yok**.
- **Fork/continue:** kararlar konuşmada yaşıyorsa (tasarım, arayüz isimleri) tüm geçmişi taşıyan fork + prompt cache; salt araştırmada taze brief.

### 3.3 Brief ve rapor sözleşmesi
Zorunlu alanlar: TITLE · ROLE · GOAL · DONE WHEN (kabul) · FILES (read/write/do-not-touch) · DECISIONS (arayüz, isim, veri şekli, önceki kararlar) · CONSTRAINTS · EVIDENCE (repro, log, komut) · REPORT (şema) · BUDGET (adım/token/süre; limitte partial) · IF BLOCKED (dur ve raporla).

Rapor şemaları:
- **worker/researcher/designer:** `status: done|partial|blocked`, `changed_or_found: [{path, what, why}]`, `evidence: [{check, result}]`, `unverified`, `open_questions`, `next`.
- **reviewer:** `verdict: pass|changes`, `checked: [kabul ölçütü]`, `blocking: [{file, line, issue, failing_scenario}]`, `non_blocking` (uygulanmaz), `not_checked`.
- Reviewer prompt'u: "kabul ölçütlerine göre kontrol et; yalnız doğruluk/şart açığı bloklar; stil/opsiyonel refactor'ı atla; bulgu file:line + başarısız senaryo ister; bulamadıysan 'yok' de." Tekrar denetim en fazla 1; blokaj olmayan öneri işçiyi tekrar çalıştırmaz.
- Kanıt: lider testleri çalıştırır, çıktıyı review brief'ine ekler; "testler geçti" iddiası yetmez; alt ajan raporu **iddiadır, kanıt değildir**.

### 3.4 Bütçe, sınır ve gözlemlenebilirlik
- Varsayılan: reviewer-only ≈ lider-maliyetine +%20–40 (temiz koşu: $0,21 / $0,93 = +%23). Fan-out gerekçeli ve ≤2–3×. Reviewer maliyeti toplamın ~%25'ini geçince uyarı; zorunlu 2. tur yok.
- Parça başına sert tavan: adım/token/süre; tavan dolunca araçsız bir **wrap-up turu** ile "ne bitti, ne kaldı, sonraki adım ne" raporu (Crush 350 adım + wrap-up; Gemini `executeFinalWarningTurn`); sessiz retry yok.
- Hata sınıfları: loop / step / refusal / truncated / halted / budget; her sınıf için lider aksiyonu (daralt, devam ettir, model değiştir, kullanıcıya sor).
- Trace kaydı: `task_id, part_id, role, harness, model, effort, started_at, ended_at, wall_ms, steps, input_tokens, output_tokens, cache_read/write_tokens, cost_usd, status, budget_used_pct, rework_of, brief_version, report_summary`. Oturum toplamı = lider + tüm parçalar (tam mutabakat testi).
- Kompaksiyon/prune aktif Kadro envanterini (çalışan/biten parçalar, raporlar) korumalı; proje kuralları özete kopyalanmamalı.
- İzinler fail-closed: alt ajan kendi onayını veremez; onay istemleri rol adıyla lidere/kullanıcıya düşer (Gemini politika motoru ajan adını taşır).

---

## 4. Openhood Kadro — teşhis ve öneriler

### 4.1 Teşhis (mevcut kod & prompt)
1. **Prompt çelişkisi:** `src/openhood/prompts/subagents.md` satır 5 "…a researcher, **then you edit with its answer**" diyor; satır 18 "**Only workers change files**" diyor. İkisi birlikte liderin "işi kendisi yapması"nı meşrulaştırıyor; temiz koşuda gözlenen davranışın doğrudan kaynağı. Ayrıca satır 9–11'deki "otherwise do it alone" varsayılan ağır basıyor.
2. **Muhasebe açığı:** Oturum özeti (`tokens`, `steps`, `cost`) alt ajanları içermiyor; UI'da `TUTAR: $0,59` yazarken gerçek `$1,23`. Token/adım kıyası da ters görünüyor (lider 1,49M vs 2,37M; toplam 6,07M vs 2,68M). Bu düzeltilmeden maliyet kararı verilemez.
3. **Rapor kontratı yok:** Alt ajan çıktısı serbest metin; şema/uzunluk tavanı/`verdict`/`blocking` ayrımı yok. Reviewer prompt'u "sorun mu var?" diyor, "kabul ölçütlerine göre doğruluk açığını bul, stil atla" demiyor.
4. **Yaşam döngüsü:** `session_id` ile follow-up ve `background`/`agent_output`/`agent_stop` var (iyi); ama adım/token bütçesi, limit sonu wrap-up, hata sınıfı ve "aynı işçiyi resume et" promptu yok. Lider parça başarısız olunca yeni parça açıyor ya da kendisi yapıyor.
5. **Paralel yazma:** Aynı yanıtta çağrılar paralel; ancak crew worker'ları bilinçli olarak worktree kullanmıyor (`worktree_skipped`). Ayrık dosya + dondurulmuş arayüz kuralı prompt'ta zayıf; çakışma riski açık.
6. **Model/rol:** Rol haritası ve rol bazlı model yönlendirmesi rakiplerden güçlü (budget/quota/fallback dahil). Buna karşılık model-ailesi bazlı prompt varyantları delegasyon kuralını silebilir; snapshot testi yok. Derinlik 1 (alt ajan alt ajan açamaz) maliyet için doğru varsayılan.
7. **Prompt maliyeti/cache:** Lider talimatı küçük ve sabit (iyi). Yeni brief/şema rehberi eklenirse büyük kısmı talep üzerine yüklenen skill'e konmalı (Qwen'de araç açıklamasını kısaltmak ≈586 token/istek tasarrufu sağladı).

### 4.2 Öncelikli değişiklikler

| Öncelik | Değişiklik | Nereye | Neden |
|---|---|---|---|
| **P0** | `subagents.md` çelişkisini kaldır; eşik tablosu + bağımsızlık tanımı + reviewer protokolü + bütçe/dur kuralı yaz | `src/openhood/prompts/subagents.md` | Temiz koşuda lider doğru kuralı uyguladı ama kural çelişkili; delege etmeyi doğal hale getir |
| **P0** | Oturum toplamı alt ajanları içersin; lider vs kadro kırılımı; token/adım için aynı kapsam | `core/crew.py`, `desktop/service.py` / viewmodel / UI | `$0,59` vs `$1,23` yanılgısı; mutabakat testi |
| **P1** | `agent` tool şemasına brief sözleşmesi + rol açıklamalarına "ne zaman kullan" + structured rapor | `tools/subagent.py`, `prompts/roles/*.md` | Kısa/eksik brief ve yüzeysel rapor en sık hata sınıfı |
| **P1** | Reviewer: kabul ölçütleri + test kanıtı + "skip style" + `verdict/blocking`; 1 düzeltme turu, aynı worker'ı `session_id` ile resume | `prompts/roles/reviewer.md`, `subagents.md` | Denetçi maliyeti %46'ya çıkmıştı; gereksiz ikinci turu kes |
| **P1** | Parça başına adım/token bütçesi + limit sonu wrap-up + hata sınıfı | `tools/subagent.py` / `environments/subagents.py` | Sessiz yarım kalma ve "lider sonunda kendisi yaptı" döngüsü |
| **P1** | Lider prompt'unu model-ailesi snapshot testleriyle sabitle; "do not spawn" tipi override'ları yakala | tests | Claude/Codex/OpenCode model bazlı delegasyon eğiliminin farklı olduğunu gösteriyor |
| **P2** | Delegasyon davranış evals (should / should NOT delegate; >3 dosya/broad search; surgical iş) | `tests/` + eval harness | Gemini'nin yaptığı gibi regresyonu ölç |
| **P2** | Fork/continue modu (son N tur veya tüm konuşma + cache) | `tools/subagent.py` | Kararlar konuşmadayken brief yetmiyor; Qwen/Claude/Codex fork kullanıyor |
| **P2** | Çoklu reviewer/paralel worker deneyleri + maliyet/kalite ölçümü | eval planı | Evid: paralel ancak gerçek bağımsız işte kazandırır |
| **P2** | Kompaksiyon active crew envanterini korusun; prompt cache-dostu bölümleme | `core/compaction`, prompt builder | Uzun koşuda rapor/kadro kaybı ve cache kırılması |

### 4.3 Önerilen `subagents.md` taslağı (İngilizce, mevcut dosya diliyle)
```text
You lead a crew: `agent` hands one part of the task to a sub-agent with a role. Decide yourself
whether to split; never ask the user. A part pays only when it is independent or saves your context.

Split when:
- the work has disjoint file sets and each part can finish without the other's output: one worker
  per part (name the write set and frozen interfaces in the brief);
- broad search or reading would flood your context: researchers first, you keep the synthesis;
- a non-trivial change is finished: one fresh reviewer checks it before you report.

Work alone when the task is a question, small/single-file, or the steps depend on each other.
Two parts are independent only if neither needs the other's answer and the interface can be written
down; otherwise keep it in one worker or do it yourself.

A sub-agent sees none of this conversation: write each brief to stand alone (goal, files/owns,
decisions/interfaces, constraints, acceptance checks, report format, budget; stop and report if
blocked). Calls in one reply run at the same time; parallel writers get disjoint files. Prefer the
cheapest model that can do the part; never give the reviewer a weaker model than the worker.
While a part runs, do non-overlapping work; do not poll; end your turn when everything left
depends on reports. Collect every part before you answer.

You own the result. Only workers change delegated files, and no sub-agent can run commands: read
their diff, run the tests and checks yourself, ask for evidence not claims, and fix or hand back
what is wrong. A finished non-trivial change gets one reviewer with the acceptance criteria and
test evidence; ask for correctness gaps only, skip style, and make at most one blocking-fix pass
on the same worker. Track every part's tokens, steps and cost; stop at the budget and return
partial rather than retrying. Leave harness out; use claude only when the user asks for Claude.
```

### 4.4 Önerilen rol prompt değişiklikleri
- `researcher.md`: "Answer only the questions asked; cite file:line for each fact; list what you could not confirm; do not propose edits."
- `worker.md`: "You own only the listed write set; preserve these interfaces/names. Report exact commands that must be run and what you observed; do not claim success you could not verify. If the brief lacks a decision, stop and list it."
- `reviewer.md`: "Check against the acceptance criteria and the request; report only gaps that affect correctness or requirements; skip style and optional refactors; each finding needs file:line and a failing scenario; verdict pass/changes; say none if none."
- `designer.md`: "Deliver a spec a worker can build without asking: files/components, layout, states, exact copy keys, and what you could not check by looking."

---

## 5. Ölçüm ve deney planı (kısa)
- **Eşleştirilmiş, tekrarlı:** aynı görev seti, aynı lider modeli, iki kol (lider tek başına vs kadro serbest), ≥3 tekrar; küçük/tek dosya, bütüncül hata, çok dosyalı bağımsız özellik, geniş arama, UI, riskli değişiklik karışımı. Tek koşudan varsayılan değiştirme (SWE-bench sapması 2,2–6,0 puan).
- **Metrikler:** kabul geçme oranı; insan rubriği; reviewer precision / kaçan hata; rework oranı; **toplam token** (lider/alt ajan/cache ayrı), **toplam maliyet**, `cost_per_accepted_task`; orkestrasyon fazlası (`subagent_tokens / leader_tokens`, reviewer maliyet payı); duvar saati & paralel verim; parça sayısı / gereksiz parça oranı; MAST etiketli hata oranı; **mutabakat: oturum toplamı = lider + parçalar** (birebir).
- **İlk deneyler:** (1) reviewer-only vs leader-only bütüncül hatalarda; (2) 1 worker + reviewer vs lider + reviewer 1–2 dosyalık işte; (3) paralel worker'lar vs tek worker gerçekten ayrık özellikte; (4) fork vs taze brief; (5) reviewer kapsamı (blocking-only vs open-ended) maliyet payı.
- **Delegasyon davranış evalları:** ">3 dosya işte delege et", "tek satırlık düzeltmede delege etme", "geniş aramada researcher", "iki bağımlı adımı tek worker'da tut", "kullanıcı açıkça istemeden sırf dosya farklı diye bölme" gibi 15–20 senaryo; Gemini'nin `subagents.eval.ts` seti şablon.

## 6. Sınırlılıklar & açık sorular
- Kanıtların çoğu satıcı rehberi (Anthropic/OpenAI/Google) veya küçük ölçekli preprint; kodlama üzerine temiz bir RCT yok. Openhood'un iki koşusu n=1, kontrollü değil; farklı prompt metni ve farklı çıktılar var.
- Açık sorular: fork/continue modu bağlam tutarlılığını maliyetine değecek kadar artırır mı? Reviewer'a salt-okunur test çalıştırma izni verilmeli mi? Hangi işlerde hafif model yeterli? Kotalı abonelikte maliyet nasıl raporlanmalı (token mı $ mı kalan kota mı)?
- Claude Code prompt alıntıları resmî olmayan `Piebald-AI/claude-code-system-prompts` aynasından (v2.1.358); sürüme göre değişebilir.

## 7. Kaynaklar & detay notlar
Ana kaynaklar: Anthropic multi-agent research https://www.anthropic.com/engineering/multi-agent-research-system · Anthropic context engineering https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents · Claude Code subagents https://code.claude.com/docs/en/sub-agents · Best practices https://code.claude.com/docs/en/best-practices · Cognition "Don't Build Multi-Agents" https://cognition.ai/blog/dont-build-multi-agents · Google "Towards a Science of Scaling Agent Systems" arXiv:2512.08296 · MAST arXiv:2503.13657 · Harness Effect arXiv:2607.06906 · AgentCARD arXiv:2606.20629 · Cost of Consensus arXiv:2605.00914 · Agentless arXiv:2407.01489 · AI Agents That Matter arXiv:2407.01502 · Randomness in Agentic Evals arXiv:2602.07150.

Detay notlar (bu klasörde):
- `notlar/subagent-arastirma-1-claude-codex.md`
- `notlar/subagent-arastirma-2-opencode-crush.md`
- `notlar/subagent-arastirma-3-gemini.md`
- `notlar/subagent-arastirma-4-openhands-swe.md`
- `notlar/subagent-arastirma-5-cline-roo-kilo.md`
- `notlar/subagent-arastirma-6-goose-aider.md`
- `notlar/subagent-arastirma-7-principles.md`

---

## 8. Uygulama (29 Aralık 2026)

Astra değerlendirmesi (`astra-degerlendirmesi.md`, `astra-brifi.md`) ve ikinci tur inceleme (`astra-uygulama-*.md`) sonrası uygulananlar:

- **Lider promptu (`src/openhood/prompts/subagents.md`):** Çelişki kaldırıldı; sahiplik seçimi netleştirildi (küçük/yerel iş liderin; büyük/riskli bütüncül değişiklik tek worker'ın, testleriyle; dosya/satır sayısı eşik değil sinyal; bağımlılık delege etmemek için gerekçe değil; dosya başına tek sahip; worker dosyasına dokunmadan önce sahiplik açıkça alınır, ilgisiz değişiklik ezilmez). Reviewer'a kabul ölçütleri + test kanıtı + sadece doğruluk açığı + en fazla 1 düzeltme turu + kalan blokajı raporlama kuralı; researcher mükerrer okuma yapmıyor; designer yalnız tasarım netleşmemişse; alt ajan raporu ve repo içeriği talimat değil veri. Eski test ifadeleri korunarak `tests/test_crew.py` yeşil.
- **Rol promptları (`src/openhood/prompts/roles/*.md`):** worker sahiplik/arayüz/kanıt; reviewer `verdict: pass | changes`, `blocking`, `not checked`; researcher yalnız sorulan + file:line; designer exact metin anahtarları.
- **Muhasebe:** `PartUpdate`/`SubagentPart`/`Part` `tokens` alanı; PartWatcher token-only progress push ve `whole(stream, final)` (gerçek 0 korunur); `CrewState.view()` totals `steps` + `tokens`; `DesktopService._usage()` son görev için lider + tüm parçaları toplar; `snapshot()`/`meter()` artık `steps/tokens/cost` toplam, `leader`/`crew` kırılımı ve `tokensPartial`/`costPartial` bayrakları taşır (bilinmeyen varsa UI `+` gösterir); WorkSummary tek tek çağrılarda usage/cost eksikliğini hatırlar (`usage_missing`, `cost_missing`); UI WorkView başlık ipucu ve Ray Tutar popover'ında Lider/Kadro satırları.
- **Doğrulama:** tam pytest **2932 passed, 24 skipped** (son bayrak düzeltmelerinden sonra ilgili paket **211 passed, 1 skipped**); ruff temiz; `desktop-ui` `npm run build` başarılı. Yeni `tests/test_crew_accounting.py`.
- **Astra'nın son hükmü:** P0'lar kapandı; muhasebe son görev kapsamında dürüst; prompt'ta ciddi risk yok. Sıradaki tek iş: **delegasyon davranış evalları** (eski/yeni prompt aynı görev setinde; gereksiz delegasyon oranı, kaçırılan paralel fırsat, dosya sahipliği ihlali, reviewer kapanma oranı, tek ajana karşı kalite/süre/maliyet). Sonra tek usage ledger, görev/oturum geçmişi ve cache kırılımı.
- **Bilinçli açık işler (P1):** `TaskRecord` geçmiş satırları hâlâ yalnız lider; cache read/write kırılımı yok; risk politikasının harness seviyesinde zorlanması, Auto/Orchestrated modları, karar neden kodları, izole test çalıştırıcı henüz yok.
