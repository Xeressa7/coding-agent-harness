# CrewOptimizer PR-1 — legacy politikada lab-only deterministik exact referans (beyan edilen arama alanı)

## Karar ve kapsam

Astra'nın tasarım kapısı kararı: **deterministik CrewOptimizer geliştirilmesi onaylı; üretimde
kadro seçme yetkisinin bu motora devredilmesi henüz onaylı değil.** PR-1 yalnızca lab / gölge
referans motorunu ekler; `/model advise` davranışı, ürün seçicisi, `crew_proposal.check()`,
`reference_answer()`, capability snapshot'ı, LLM probe'u ve 27 Aralık ürün kararı değişmedi.
Commit atılmadı.

Bu PR-1 hardening pass'i Astra'nın uygulama kapısı koşullarını uygular: fallback exactness
kanıtı ve bağımsız oracle, pruning allowlist gerekçesi, `optimality_proven` ve `alternatives`
sözleşmeleri, `declared_domain` sınırı, `legacy_degradation_avoidable` terminolojisi, beş
outcome geçişi için worker/role-fit/assurance ayrıntıları, `objective_delta` yönü, historical
`legacy_llm` provenance'ı, search stats ve doğru kapsam/etiket dilidir.

PR-1 kapsamı: `core/crew_optimizer.py` minimal sürümlü sözleşme; beyan edilen legacy arama
alanında primary + zorunlu fallback tamamlama; bağımsız `check()` doğrulaması; sürümlü basit
lab objective'i; `scenario/evaluate.py` raporunda `legacy_reference` / `optimizer_reference` /
`legacy_llm` karşılaştırması; testler ve bu README.

Kapsam dışı (PR-1'e dahil edilmedi): `/model advise` varsayılanı, UI, provider adapter, canlı
kota, yeni benchmark, effort getiri tahmini, effort merdiveni araması, policy v2 / worker
capability floor, FEASIBLE-first sıralamayı veya objective bileşen sırasını değiştirme, Luna'ya
özel ceza, `check()` kurallarını değiştirme, otomatik apply, 27 Aralık kararının değiştirilmesi.
Worker için zayıf seçim **hata olarak düzeltilmedi**; `legacy-v1 + legacy-lab-objective-v1`
altında bu trade-off'u belgeleyen karakterizasyon testi olarak korundu.

## Legacy baseline (dondurulmuş)

- `legacy_reference`: **6 FEASIBLE / 10 DEGRADED / 1 INFEASIBLE / 0 INVALID** (17 senaryo;
  `tests/test_scenario_lab.py` ve `tests/test_crew_optimizer.py` sabitleri). Cevaplar, `check()`
  semantiği ve snapshot aynen korundu.
- `legacy_llm`: **Historical documented LLM probe; not rerun for PR-1.** Kaynak
  `reports/senaryo-lab-2026-12-29/README.md` (artifact tarihi 2026-12-29), proposer
  `opencode-go/deepseek-v4.1-flash#high`, dokümanlı toplam **4 FEASIBLE / 12 DEGRADED / 1
  INFEASIBLE / 0 INVALID**. Bu PR-1'de canlı çağrı yapılmadı; yalnızca dokümanlı outcome
  alanı ithal edildi. Artifact tablosu seçili picks ve kısmi degraded-reason notları da
  gösteriyor; bunlar PR-1'de doğrulanmadığı/yeniden koşulmadığı için ithal edilmedi.
  `picks`, `objective`, `degraded_reasons`, `validation_problems`, `input_digest`,
  `policy_version`, `objective_version` `null`'dur; `valid` `null`, `validator_result`
  `HISTORICAL_OUTCOME_ONLY`'dir. PR-1 `input_digest`'i veya policy/objective doğrulaması
  iddia edilmez (`documented_probe` içinde açıkça işaretlenir).
- Legacy baseline "no worse" sonucu 17 senaryoda **gözlemlenmiş** bir sonuçtur; legacy reference
  beyan edilen domain dışında effort veya optional fallback seçebiliyorsa bu genel bir
  matematiksel teorem değildir (`declared_domain.legacy_no_worse`).

## Optimizer sözleşmesi (PR-1)

`OptimizationRequest(listed, policy_version="legacy-v1", objective_version="legacy-lab-objective-v1", max_nodes=200_000, max_alternatives=2)` → `OptimizationResult`.

- Girdi: dondurulmuş `Listed` snapshot'ı + sürümler; listed satırları kanonik sıralanır.
  `input_digest` = sha256(canonik listed + sürümler + arama ayarları); girdi sırasından bağımsız.
- Çıktı: `best` (FEASIBLE/DEGRADED geçerli kadro veya `None`), `alternatives`, `status`,
  `search_stats`, `search_complete`, `optimality_proven`, `policy_version`,
  `objective_version`, `validation_problems`, `declared_domain`, `input_digest`.
- Saf ve deterministik: ağ/LLM çağrısı yok, saat okunmaz, global cache kullanılmaz.
  Tüm dönen kadrolar gerçek `crew_proposal.check()` ile doğrulanır. `elapsed_ms` yalnızca
  scenario evaluation katmanında ölçülür; optimizer çıktısının/digest'inin parçası değildir.

### Beyan edilen arama alanı (`declared_domain`)

PR-1 optimumu **beyan edilen legacy lab arama alanı içindeki validator-kabul edilmiş en iyi
atamadır**; effort merdivenleri, policy v2 veya listed snapshot dışındaki deployment'lar
üzerinde global en iyi iddiası değildir.

| Karar değişkeni | Arama kapsamı |
|---|---|
| Primary model seçimi | Rol-uygun satırlar üzerinde, sesli main+worker pruning ve `max_nodes` primary-node bütçesine tabi |
| Effort | Legacy `effort_hints` ile sabit; desteklenmiyorsa `None` |
| Reviewer omission | Legacy domain kapsamında `check()` tarafından doğrulanır |
| Mandatory fallback | Cross-provider uygun satırlar: main + okunamayan kotadaki roller; canonical constraint-directed backtracking |
| Readable-quota optional fallback | Domain dışı; hiç emit edilmez |
| Pruning | Yalnızca sabit-primary entry/capability problem allowlist'i; dominance pruning yok |
| Node limiti | `max_nodes` yalnızca primary node'ları sınırlar; fallback completion attempts bu limit dışındadır |
| Policy / objective | `legacy-v1` / `legacy-lab-objective-v1` |

### Exactness: fallback non-tie-break invariance ve canonical completion

Her `ObjectiveScore` `O(P,F)` iki parçaya ayrılır:

- `A(P)`: outcome, sabit sıralı assurance gap vektörü, gerekli rollerde skorsuz rol sayısı,
  role-fit toplamı (centi), unknown cost rol sayısı ve cost band rank toplamı. Bu bileşenler
  yalnızca primary pick'lerden hesaplanır (`assess_legacy` ve `objective_for` fallback'lere
  bakmaz; fallback yalnızca `tie_break` içindedir).
- `T(P,F)`: sabit rol sırasıyla deployment/model/effort ve fallback tuple'ı kanonik tie-break.

Kod varsayımları doğrulandı: `check()` içinde non-reviewer fallback yalnızca kendi entry
geçerliliğini (liste kimliği, rol reddi, effort, reason, farklı provider) etkiler; reviewer
fallback geçerliliği yalnızca sabit primary main/worker satırları ve aday satırın kendisine
bağlıdır. Dolayısıyla sabit `P` için rollerin fallback seçimleri birbirinden bağımsız olarak her rolün ilk kanonik geçerli
adayı lexicographic-minimum `F*(P) = argmin T(P,F)`'dir; `argmin_P O(P,F*(P))` global optimumu
verir. Solver'ın canonical constraint-directed backtracking'i ilk kanonik geçerli completion'ı
döndürür ve non-tie-break bileşenleri değiştirmez.

Bağımsız test oracle'ı optimizer'ın completion veya pruning kodunu çağırmaz: küçük fixture'da
tüm primary assignment'ları ve mandatory fallback'lerin tam Cartesian product'ını üretir,
her tam kadroyu doğrudan `check()` ile değerlendirir ve objective'in tamamı ile seçilen
primary+fallback kadrosunu karşılaştırır. Ayrıca tek mandatory fallback'in en küçük geçerli
tie-break'i seçmesi, ilk kanonik aday geçersizse sonraki geçerli aday, geçerli completion
yoksa sahte çözüm üretmemesi, girdi permütasyonlarının aynı digest/optimumu vermesi,
cross-provider domain tamamlığı, birden fazla geçerli completion'ın non-tie-break objective'i
koruması ve readable-optional vs unreadable-mandatory ayrımı ayrı testlerle sabitlendi.

**Search strategy**

The optimizer performs exhaustive primary-assignment search within the declared legacy domain, subject to sound pruning and the configured search budget.

Mandatory fallback assignments are resolved through canonical constraint-directed backtracking. The optimizer does not enumerate every fallback Cartesian product. For a fixed primary assignment, valid fallback choices are required to preserve all non-tie-break objective components. The first valid completion in objective tie-break order is therefore sufficient to retain the optimal completion for that primary assignment.

Optional fallbacks for readable quotas are outside the declared search domain.

### Main+worker partial pruning allowlist

`_primary_worker_valid_pairs` yalnızca `_prunable_primary_problem` içindeki sabit-primary
problem türlerini prune eder; hiçbir completion bunları düzeltemez:

- `main: missing` / `worker: missing`: domainde uygun satır yoksa zorunlu çekirdek rol eksikliği.
- Primary satır entry hataları (unknown id, refused role, unsupported effort, missing/unsupported
  reason, unreadable quota promise): sabit primary satırın kendi geçerliliği.
- `main:` capability kuralları (leader weaker than worker, leader too far below best scored,
  leader has no verified benchmark score): sabit main+worker satırlarına ve statik skorlu
  aday havuzuna bağlı.
- `worker:` capability kuralları (same-cost higher-fit aday, cheaper close-fit aday): sabit
  worker satırına ve statik worker havuzuna bağlı.

Missing reviewer/designer/researcher, missing fallback ve reviewer independence/capability
problemleri bilinçli olarak prune edilmez; bunlar tam cevap tamamlanınca çözülür veya reddedilir.
Sesli prune'a karşı bağımsız brute-force oracle eşitliği testi ve `pruned_primary > 0` kontrolü
vardır.

### `optimality_proven` sözleşmesi

| Durum | `search_complete` | `optimality_proven` |
|---|---:|---:|
| Exact search tamamlandı (desteklenen policy/objective, truncation yok) | true | true |
| Primary node bütçesi nedeniyle kesildi | false | false |
| Kesilmiş aramada geçerli incumbent var | false | false; incumbent status'u korunur |
| Unsupported policy/objective | — | `OptimizerError` (sonuç nesnesi ve optimum iddiası yok) |
| Geçerli legacy INFEASIBLE sonucu (`both-held-no-fallback`) tam exact aramada | true | true (optimum sonuç INFEASIBLE) |

`optimality_proven` yalnızca **best solution/objective** için beyan edilen domain kapsamındadır;
alternatiflerin tam sıralama bütünlüğünü veya optimality'sini iddia etmez. Truncated aramada
`best` bulunmuşsa status korunur fakat `optimality_proven=false` kalır. `budget_exhausted_reason`
truncation'da `primary_node_limit`, aksi halde `null`'dur.

### `alternatives` sözleşmesi

`alternatives`, **farklı primary assignment'ların** objective sırasına göre sıralanmış listesidir;
her biri kendi canonical optimal mandatory-fallback completion'ı ile temsil edilir. Global
"sonraki en iyi tam kadrolar" değildir: aynı primary'nin ikinci farklı fallback completion'ı
alternatif olarak listelenmez. `max_alternatives` üst sınırı uygulanır; `both-held-no-fallback`
için sahte alternatif üretilmez. Truncated aramada alternatifler yalnızca görülen primary'lerle
sınırlıdır; `optimality_proven` bunları kapsamaz.

### Objective (`legacy-lab-objective-v1`, leksikografik)

1. Outcome: FEASIBLE < DEGRADED < INFEASIBLE.
2. Anlamlı güvence eksikleri: sabit önem sırasına göre 0/1 vektörü (`same_model_critical_roles`,
   `reviewer_not_independent/conflict`, eksik doğrulanmış benchmark, `missing_reviewer/designer`
   vb.); `len(degraded_reasons)` optimize edilmez.
3. Gerekli rollerin rol uyumu: önce skorsuz gerekli rol sayısı, sonra sabit hassasiyetli
   (centi-puan) rol-fit toplamı; eksik/unknown skor sıfır kalite sayılmaz.
4. Karşılaştırılabilir maliyet: bilinmeyen maliyet bandı sayısı, sonra bilinen band sırası
   (free<cheap<mid<expensive); abonelik aylık bedeli kullanım maliyeti sayılmaz.
5. Kanonik tie-break: sabit rol sırasıyla deployment id, model id, effort sırası; sonra fallback
   tuple'ı. Alfabetik sıralama kalite tercihi değildir.

Effort high'a kalite bonusu yoktur; `unknown` kanıt sıfır veya pozitif kaliteye çevrilmez.
Objective bileşen sırası, eşikler ve policy v1 bu PR-1'de değiştirilmedi.

## 17 senaryo sonuçları

Optimizer dağılımı: **11 FEASIBLE / 5 DEGRADED / 1 INFEASIBLE / 0 INVALID**; 17/17
`search_complete=true`, `optimality_proven=true`. Bu dağılım üretim başarısı değildir; PR-1'in
başarısı legacy politikanın kendi kuralları altında hangi sonuçları teşvik ettiğini dürüstçe
gösterebilmesidir.

| Senaryo | legacy_ref | legacy_llm (historical) | optimizer | optimizer degraded | objective ilk fark | legacy_degradation_avoidable | node/primary | pruned | validator (full/total) | fallback attempts | ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `both-held-no-fallback` | INFEASIBLE | INFEASIBLE | INFEASIBLE | - | equal | - | 1/1 | 0 | 2/3 | 0 | 0 |
| `claude-api-local-ollama` | DEGRADED | DEGRADED | DEGRADED | missing_verified_benchmark_reviewer | assurance_gaps (same_model_critical_roles) improved (-1) | false | 240/240 | 135 | 138/154 | 105 | 27 |
| `claude-api-opencode-go` | DEGRADED | DEGRADED | FEASIBLE | - | outcome improved (-1) | true | 2352/2352 | 2112 | 330/379 | 240 | 113 |
| `goat-opencode-go-claude-api` | DEGRADED | DEGRADED | FEASIBLE | - | outcome improved (-1) | true | 13068/13068 | 11988 | 1476/1597 | 1080 | 832 |
| `goat-opencode-go-vision-gap` | DEGRADED | DEGRADED | DEGRADED | missing_designer, vision_missing, same_model_critical_roles, reviewer_not_independent | tie_break (tie_break_only) | false | 12/12 | 0 | 20/24 | 12 | 4 |
| `goat-plus` | FEASIBLE | DEGRADED | FEASIBLE | - | tie_break (tie_break_only) | - | 4032/4032 | 2898 | 2793/2857 | 2597 | 1518 |
| `google-ultra-opencode-go` | FEASIBLE | DEGRADED | FEASIBLE | - | equal | - | 1568/1568 | 1344 | 360/409 | 296 | 142 |
| `plus-claude-api` | FEASIBLE | FEASIBLE | FEASIBLE | - | tie_break (tie_break_only) | - | 1512/1512 | 756 | 1392/1428 | 1224 | 636 |
| `plus-google-ultra-claude-api` | FEASIBLE | FEASIBLE | FEASIBLE | - | tie_break (tie_break_only) | - | 5670/5670 | 3570 | 5985/6066 | 5565 | 3316 |
| `plus-opencode-go-cold` | DEGRADED | DEGRADED | FEASIBLE | - | outcome improved (-1) | true | 2352/2352 | 2016 | 606/655 | 516 | 256 |
| `plus-opencode-go-tight-quota` | DEGRADED | DEGRADED | FEASIBLE | - | outcome improved (-1) | true | 2352/2352 | 2016 | 606/655 | 516 | 255 |
| `pro200-claude-api` | FEASIBLE | FEASIBLE | FEASIBLE | - | tie_break (tie_break_only) | - | 1512/1512 | 756 | 1392/1428 | 1224 | 643 |
| `pro200-leader-exhausted-fallback` | DEGRADED | DEGRADED | DEGRADED | reviewer_not_independent | assurance_gaps (same_model_critical_roles) improved (-1) | false | 108/108 | 48 | 96/105 | 0 | 16 |
| `pro200-mid-task-handover` | FEASIBLE | FEASIBLE | FEASIBLE | - | tie_break (tie_break_only) | - | 1512/1512 | 756 | 1392/1428 | 1224 | 643 |
| `pro200-opencode-go` | DEGRADED | DEGRADED | FEASIBLE | - | outcome improved (-1) | true | 2352/2352 | 2016 | 606/655 | 516 | 260 |
| `single-chatgpt-plus` | DEGRADED | DEGRADED | DEGRADED | reviewer_not_independent | assurance_gaps (same_model_critical_roles) improved (-1) | false | 108/108 | 48 | 96/105 | 0 | 17 |
| `single-opencode-go` | DEGRADED | DEGRADED | DEGRADED | same_model_critical_roles | role_fit_sum_centi improved (+222) | false | 12/12 | 3 | 12/16 | 0 | 2 |

Metrikler:

- **FEASIBLE geçişi:** Legacy reference'ın DEGRADED olduğu 10 senaryonun 5'inde optimizer
  beyan edilen arama alanında validator-kabul edilmiş FEASIBLE atama buldu
  (`legacy_degradation_avoidable=true`); 5'inde tam aramada FEASIBLE yok (`false`); 7
  senaryoda legacy DEGRADED olmadığı için metrik `null`.
  > For 5 of 10 legacy DEGRADED scenarios, the optimizer found a validator-accepted FEASIBLE assignment within the declared search domain. This measures the avoidability of legacy degradation under the frozen policy, not operational crew quality.
- **`legacy_degradation_avoidable` semantiği:** `true` = geçerli legacy DEGRADED sonucuna karşı
  geçerli FEASIBLE witness bulundu (pozitif witness truncated aramada da `true` olabilir);
  `false` = tamamlanmış declared-domain araması FEASIBLE bulamadı (negatif için
  `search_complete` şarttır); `null` = legacy DEGRADED değil veya truncated aramada witness yok.
- **Objective farkları ayrı ayrı:** outcome farkı **5**; outcome dışı ve tie-break öncesi
  objective farkı **4** (3 assurance_gaps + 1 role_fit_sum_centi); yalnızca kanonik sıralama
  farkı **6** (tie-break; iyileşme değildir, `direction=tie_break_only`, `improved=null`);
  eşit **2**. Assurance farklarının 3'ü de improved (-1), role-fit farkı improved (+222 centi);
  outcome farkı objective sırasında improved (-1) olarak raporlanır fakat bu görev kalitesi
  iyileşmesi iddiası değildir.
- **Alternatifler:** 16 senaryoda 2 farklı primary alternatifi, `both-held-no-fallback` için yok;
  `INVALID=0`.
- **Search stats (toplam, bu koşu):** 38.763 primary node / 38.763 primary total, 30.462 pruned
  primary branch (ziyaret edilen primary node'lardan prune edilenler; truncated aramada yalnızca
  görülen node'lar sayılır), 662 main+worker prefilter validator çağrısı, 17.302 full validator
  çağrısı, 17.964 toplam `check()` çağrısı, 15.115 fallback completion attempt. Satır bazlı ms
  değerleri yalnızca scenario evaluation'da ölçülür ve deterministik digest'in parçası değildir.
  `max_nodes` yalnızca primary node'ları sınırlar; fallback backtracking işi bu limitin dışındadır.

### Beş DEGRADED → FEASIBLE geçişinin ayrıntıları

| Senaryo | Geçiş | Legacy worker | Optimizer worker | Worker role-fit (legacy → optimizer) | Worker fit regression | Toplam role-fit delta (centi) | Assurance gap değişimi |
|---|---|---|---|---|---|---:|---|
| `claude-api-opencode-go` | DEGRADED → FEASIBLE | `lab-opencode-go/deepseek-v4.1-flash` | `lab-anthropic-api/claude-haiku-5-5` | 50.79 → 25.79 | true | -1883 (regressed) | `same_model_critical_roles` çözüldü; eklenen yok |
| `goat-opencode-go-claude-api` | DEGRADED → FEASIBLE | `lab-commandcode-goat/deepseek-v4.1-flash` | `lab-anthropic-api/claude-haiku-5-5` | 50.79 → 25.79 | true | -1883 (regressed) | `same_model_critical_roles` çözüldü; eklenen yok |
| `plus-opencode-go-cold` | DEGRADED → FEASIBLE | `lab-chatgpt-plus/gpt-6.3-astra` | `lab-chatgpt-plus/gpt-6-luna` | 62.13 → 20.72 | true | -4141 (regressed) | `same_model_critical_roles` çözüldü; eklenen yok |
| `plus-opencode-go-tight-quota` | DEGRADED → FEASIBLE | `lab-chatgpt-plus/gpt-6.3-astra` | `lab-chatgpt-plus/gpt-6-luna` | 62.13 → 20.72 | true | -4141 (regressed) | `same_model_critical_roles` çözüldü; eklenen yok |
| `pro200-opencode-go` | DEGRADED → FEASIBLE | `lab-chatgpt-pro-200/gpt-6.3-astra` | `lab-chatgpt-pro-200/gpt-6-luna` | 62.13 → 20.72 | true | -4141 (regressed) | `same_model_critical_roles` çözüldü; eklenen yok |

Bu tablo yeni bir benchmark veya kalite değerlendirmesi değildir; mevcut kanıtı görünür kılar.
Beş geçişin tamamında worker role-fit düşer ve toplam role-fit negatiftir. Weak-worker sonucu
`legacy-v1 + legacy-lab-objective-v1` politikasının izin verdiği trade-off'un karakterizasyonudur,
optimizer hatası değildir; PR-1'de worker floor eklenmedi ve objective sırası değiştirilmedi.

**Interpretation of FEASIBLE improvements**

The optimizer measures compliance with the frozen legacy policy under the declared lab objective. A transition from DEGRADED to FEASIBLE does not establish an improvement in expected task quality, worker capability, reliability, or production suitability.

In `plus-opencode-go-cold`, the optimizer selects GPT-6-Luna as worker to satisfy the legacy policy without degradation, despite its lower worker capability relative to the legacy reference selection. This is permitted by the absence of an absolute worker capability floor and preferred by the FEASIBLE-first objective.

This is a documented policy/objective interaction, not evidence that the resulting crew is operationally superior.

## Historical LLM provenance

`comparison.selectors.legacy_llm` bir canlı PR-1 çağrısı değildir:

- Etiket: **Historical documented LLM probe; not rerun for PR-1**.
- Artifact: `reports/senaryo-lab-2026-12-29/README.md`, artifact tarihi `2026-12-29`.
- Proposer: `opencode-go/deepseek-v4.1-flash#high`.
- Toplam: **4 FEASIBLE / 12 DEGRADED / 1 INFEASIBLE / 0 INVALID**.
- `picks`, `objective`, `degraded_reasons`, `validation_problems`, `input_digest`,
  `policy_version`, `objective_version` ve `policy_validation` `null`'dur; `valid` `null`'dur.
  Artifact tablosu seçili picks ve kısmi notlar içerir, ancak PR-1 bunları yeniden
  doğrulamadığı için outcome dışındaki alanlar ithal edilmedi. PR-1 `input_digest`'i ile aynı
  girdi kimliği veya PR-1 policy/objective doğrulaması iddia edilmez. Bu nedenle bu satır
  canlı optimize edilmiş bir seçiciyle aynı koşullarda karşılaştırılmış gibi sunulmaz.

## Rapor alanları

Mevcut `reference`, `outcome`, `fallbacks`, `metrics` korunur; `comparison` altında üç seçici
(`legacy_reference`, `optimizer_reference`, `legacy_llm`), status, validator sonucu,
best-known/optimality, `legacy_degradation_avoidable` ve semantiği, `objective_delta`
(direction/improved/meaningful), `outcome_transition`, search completion, `search_stats`
(nodes/primary_total/primary_valid/pruned_primary/primary_prefilter_calls/validator_calls/
full_validator_calls/fallback_completion_attempts/node_limit/truncated/budget_exhausted_reason),
policy/objective sürümü, `input_digest`, elapsed ve alternatives bulunur. `metrics` özet
alanları eklendi; `format_markdown` karşılaştırma tablosu, search stats ve transition satırı
ekler.

## Testler ve doğrulama

- Yeni/güncellenen: `tests/test_crew_optimizer.py` — girdi sırası ve tüm permütasyonlar;
  deterministik tie-break; 17 senaryo legacy baseline + optimizer status dağılımı + gerçek
  `check()` kabulü; bağımsız Cartesian fallback oracle'ı (tam objective + primary/fallback
  pick'leri); tek mandatory fallback canonical seçimi; ilk kanonik fallback geçersiz → sonraki;
  geçerli completion yok → sahte çözüm yok; multiple mandatory fallback oracle eşitliği;
  cross-provider domain tamamlığı; birden fazla geçerli completion non-tie-break invariance;
  readable-optional vs unreadable-mandatory domain; pruning allowlist'in bağımsız oracle
  eşitliği; optimality/truncation/incumbent durumları; alternatives sözleşmesi; unknown kanıt
  dokunulmazlığı; LLM çağrısı yokluğu; 5 transition detayı; weak-worker karakterizasyonu;
  objective delta yön/dağılımı; historical provenance; search stats invariantları; outcome
  taksonomi eşleşmesi.
- Çalıştırma: `uv run pytest -q tests/test_crew_proposal.py tests/test_scenario_lab.py
  tests/test_scenario_probe.py tests/test_architecture.py tests/test_crew_optimizer.py`
  → **195 passed**.
- `uv run ruff format --check src/openhood/core/crew_optimizer.py
  src/openhood/scenario/evaluate.py tests/test_crew_optimizer.py` → geçti;
  `uv run ruff check` → geçti; `uv run pyright` (aynı üç dosya) → 0 hata.
- `uv run openhood scenario run --json` → 17 senaryo; legacy_reference `6/10/1/0`,
  optimizer `11/5/1/0`, INVALID yok; 17/17 `search_complete=true` ve `optimality_proven=true`;
  tüm optimizer cevapları gerçek `check()` ile kabul edilir.
- Bu README, brief/answer dosyaları (`astra-tasarim-brifi.md`,
  `astra-tasarim-degerlendirmesi.md`, `astra-uygulama-brifi.md`,
  `astra-uygulama-degerlendirmesi.md`) korunur; commit atılmadı.
