# PR-2 — Worker-fit guardrail sensitivity & objective trade-off (lab-only)

**Durum:** lab-only exploratory characterization (`crew-tradeoff-lab-v1`); production policy veya eşik seçimi değil.  
**Frozen baseline commit:** `ebeaf6c` (PR-1)  
**Tarih:** 2026-12-30  
**Protokol:** `reports/crew-optimizer-pr2-2026-12-30/protokol.md`  
**Tasarım kapısı:** `reports/crew-optimizer-pr2-2026-12-30/astra-tasarim-degerlendirmesi.md`  
**Sürümler:** base policy `legacy-v1`; legacy objective `legacy-lab-objective-v1`; worker-first objective `worker-fit-first-lab-v1`; guardrail `worker-fit-guardrail-lab-v1`; reference population `legacy-admissible-v1`; analysis `crew-tradeoff-lab-v1`.

Bu PR-2 yalnızca lab / exploratory karakterizasyondur: worker-fit guardrail duyarlılığı ve objective trade-off ölçümü. Yeni bir production policy, objective veya eşik seçmez; `/model advise`, `check()`, `reference_answer()`, capability snapshot, LLM probe ve 27 Aralık ürün kararı değişmedi. Varsayılan `openhood scenario run` / `build_report` çıktısı aynen korunur; trade-off analizi yalnız açık opt-in `openhood scenario tradeoff [--json]` (veya `scenario.evaluate.tradeoff_report()` / `format_tradeoff_markdown()`) ile çalışır.

## 1. Dondurulmuş protokol özeti

- 17 dondurulmuş senaryo (`openhood scenario list`), snapshot ve legacy girdileri `ebeaf6c`teki gibi; hiçbir senaryo, grid değeri veya profil sonuçlardan sonra değiştirilmedi.
- **Referans evreni C_s:** legacy hard constraint'lerini sağlayan, `crew_proposal.check()` ile geçerli, tamamlanmış (complete) assignment'lar; FEASIBLE ve DEGRADED dahil, INVALID/INFEASIBLE (eksik çekirdek rol) değil. Yeni guardrail ve objective sıralamasından bağımsız; tüm yapısal olarak mümkün primary assignment'lar (shared structural prefilter yalnız completion ile onarılamayan entry/capability problemlerini eler) + zorunlu legacy fallback'ler için canonical completion ile tam sayılır. Legacy objective'a özel pruning, dominance filtering veya early best-only yoktur; her sonuç `check()` ile ayrıca doğrulanır.
- **w(c):** worker rol-fit'i centi integer (0–100 puan ×100, mevcut scoring). Bilinmeyen worker-fit NULL/UNKNOWN'dır; 0/50/floor/pass değildir. `B_s = max w(c)` over `C_s^K` (`best_known_admissible_worker_fit_centi`), `F_s* = max w(c)` over known FEASIBLE (`best_known_feasible_worker_fit_centi`), `R_s* = B_s - F_s*` (`minimum_worker_regret_for_feasible_centi`, yoksa null, asla negatif değil), `max_absolute_floor_preserving_feasible_centi = F_s*`, `minimum_relative_tolerance_for_feasible_centi = R_s*`.
- **Guardrail:** absolute floor `w(c) >= F`; relative tolerance `B_s - w(c) <= T`. Üç değerli sonuç: bilinen&eşiği sağlıyor `PASS`, bilinen&sağlamıyor `FAIL`, bilinmiyor `UNKNOWN`. `known_required` yalnız bilinen worker-fit'li assignment'ları aday yapar; guardrail yalnız `PASS` seçer. Guardrail bir constraint'tir, objective değildir; main/leader-göreli guardrail ve birleşik absolute+relative guardrail grid'i kapsam dışıdır.
- **Seçim durumu ayrı eksen:** `SELECTED`, `BASE_INFEASIBLE`, `INSUFFICIENT_EVIDENCE`, `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`; legacy outcome ayrı `FEASIBLE`/`DEGRADED` veya `null` (BASE_INFEASIBLE için legacy `INFEASIBLE`). Eksik search negatif yokluk iddiası üretmez: `optimality_proven=false`, sınır metrikleri null, uygun değilse seçim durumu null kalır.
- **Objective:** `legacy-lab-objective-v1` PR-1 tuple'ı aynen; `worker-fit-first-lab-v1` yalnız bilinen worker-fit desteğinde `(-w, legacy objective tamamı, legacy canonical tie-break)`. Yeni balanced/weighted/assurance-first objective yok.
- **Girdi bütünlüğü:** kanonik listed sırası + profil config digest'i + sürümler + `max_nodes` üzerinden sha256 `input_digest`; girdi permütasyonundan bağımsız; saat/ağ/LLM/global cache yok.

### Profiller (12 benzersiz anlam + 3 görünür alias)

| Profil | Evidence | Guardrail | Objective | Alias |
|---|---|---|---|---|
| `L` | legacy | yok | `legacy-lab-objective-v1` | - |
| `K` | known_required | yok | `legacy-lab-objective-v1` | - |
| `W` | known_required | yok | `worker-fit-first-lab-v1` | - |
| `A(2000)` | known_required | absolute 2000 centi (20 fit pts) | `legacy-lab-objective-v1` | - |
| `A(4000)` | known_required | absolute 4000 centi (40 fit pts) | `legacy-lab-objective-v1` | - |
| `A(6000)` | known_required | absolute 6000 centi (60 fit pts) | `legacy-lab-objective-v1` | - |
| `A(8000)` | known_required | absolute 8000 centi (80 fit pts) | `legacy-lab-objective-v1` | - |
| `A(10000)` | known_required | absolute 10000 centi (100 fit pts) | `legacy-lab-objective-v1` | - |
| `R(2000)` | known_required | relative 2000 centi (20 fit pts) | `legacy-lab-objective-v1` | - |
| `R(4000)` | known_required | relative 4000 centi (40 fit pts) | `legacy-lab-objective-v1` | - |
| `R(6000)` | known_required | relative 6000 centi (60 fit pts) | `legacy-lab-objective-v1` | - |
| `R(8000)` | known_required | relative 8000 centi (80 fit pts) | `legacy-lab-objective-v1` | - |
| `A(0)` | known_required | absolute 0 centi (0 fit pts) | `legacy-lab-objective-v1` | K |
| `R(10000)` | known_required | relative 10000 centi (100 fit pts) | `legacy-lab-objective-v1` | K |
| `R(0)` | known_required | relative 0 centi (0 fit pts) | `legacy-lab-objective-v1` | W |

Alias eşdeğerlikleri: `A(0)=K`, `R(10000)=K`, `R(0)=W`; bunlar selection-equivalent alias'lardır (seçim/outcome/worker-fit eşdeğerliği), admissible population eşdeğerliği değildir. 12 benzersiz profil × 17 senaryo = **204** benzersiz değerlendirme; alias sonuçları raporda ayrıca görünür (3×17) fakat benzersiz semantik sayılmaz. Grid değerleri: absolute floor 0/2000/4000/6000/8000/10000 centi; relative tolerance 0/2000/4000/6000/8000/10000 centi (0/20/40/60/80/100 fit puanı). Audit notu: `protokol.md` içindeki kısa etiketler `A(20)…A(100)`, `R(20)…R(80)`, `R(100)=K` fit-puanı cinsindendir; kod/rapor/CLI ise centi cinsinden `A(2000)…A(10000)`, `R(2000)…R(8000)`, `R(10000)=K` kullanır. Aynı griddir (1 fit puanı = 100 centi); benzersiz profil kimlikleri centi sürümüdür.

## 2. Frozen baseline parity

- **Legacy reference:** 6 FEASIBLE / 10 DEGRADED / 1 INFEASIBLE / 0 INVALID (17 senaryo); değişmedi.
- **PR-1 legacy optimizer / profil `L`:** 11 FEASIBLE / 5 DEGRADED / 1 INFEASIBLE / 0 INVALID; 17/17 `search_complete=true`, `optimality_proven=true`; `L` seçimleri PR-1 `optimize()` sonuçlarıyla birebir aynı (seçim sırası, worker-fit, objective/cost alanları).
- Legacy `input_digest`, objective/tie-break, `OptimizationRequest` sürüm doğrulaması ve public API değişmedi; `crew_optimizer.py` ve varsayılan evaluation akışı değiştirilmedi. Production/default yollar lab profillerini seçemez; `worker-fit-first-lab-v1` PR-1 `OptimizationRequest` tarafından reddedilir.
- Beş DEGRADED→FEASIBLE geçişi (legacy worker-fit → PR-1 optimizer worker-fit, centi):
  - `claude-api-opencode-go`: 5079 → 2579 (`lab-anthropic-api/claude-haiku-5-5`)
  - `goat-opencode-go-claude-api`: 5079 → 2579
  - `plus-opencode-go-cold`: 6213 → 2072 (`lab-chatgpt-plus/gpt-6-luna`)
  - `plus-opencode-go-tight-quota`: 6213 → 2072
  - `pro200-opencode-go`: 6213 → 2072
- `legacy_degradation_avoidable` PR-1 semantiği korunur (true = legacy DEGRADED için geçerli FEASIBLE witness; false = tam aramada FEASIBLE yok; null = legacy DEGRADED değil / truncated witness yok). Bu 5 geçişte true; diğer legacy DEGRADED senaryolarda tam aramada FEASIBLE yoktur.

## 3. Tablo A — Profil matrisi (17 senaryo, denominator sabit)

`Worker regressions` seçilen worker role-fit'in değişmemiş legacy reference'a göre negatif olduğu senaryo sayısıdır; paydası `Comparable n` sütunudur. Her profilde Selected F + Selected D + Base I + Evidence blocked + Guardrail blocked = 17; seçilemeyen senaryolar status dağılımında kalır. `Comparable n` ise şu kurala göre hesaplanır: seçim yapılan ve hem seçilen hem legacy reference worker-fit'i bilinen senaryolar; base infeasible (`both-held-no-fallback`, 1), legacy reference worker-fit'i unknown (`google-ultra-opencode-go`, 1) ve guardrail/evidence ile seçilemeyen senaryolar payda dışıdır. Örn `A(4000)` 15−2 blocked = 13, `A(6000)` 15−7 = 9, `A(8000)` 15−16 = 0. Blocked senaryolar “regression'sız başarılı seçim” sayılmaz; ayrı `Guardrail blocked` / `Evidence blocked` sütunlarında raporlanır. `Worker regressions / Comparable n` sabit evren içinde regression incidence'tır, seçim başarısı değildir. `Complete` = `search_complete` ve `optimality_proven` sayısı.

| Profil | Selected F | Selected D | Base I | Evidence blocked | Guardrail blocked | Worker regressions | Comparable n | Worst delta centi | Median delta centi | Complete |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `legacy_reference` | 6 | 10 | 1 | - | - | - | - | - | - | - |
| `L` | 11 | 5 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `K` | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `W` | 0 | 16 | 1 | 0 | 0 | 0 | 15 | 0 | 0 | 17/17 |
| `A(2000)` | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `A(4000)` | 4 | 10 | 1 | 0 | 2 | 4 | 13 | -1134 | 0 | 17/17 |
| `A(6000)` | 0 | 9 | 1 | 0 | 7 | 0 | 9 | 0 | 615 | 17/17 |
| `A(8000)` | 0 | 0 | 1 | 0 | 16 | 0 | 0 | - | - | 17/17 |
| `A(10000)` | 0 | 0 | 1 | 0 | 16 | 0 | 0 | - | - | 17/17 |
| `R(2000)` | 4 | 12 | 1 | 0 | 0 | 5 | 15 | -1134 | 0 | 17/17 |
| `R(4000)` | 7 | 9 | 1 | 0 | 0 | 8 | 15 | -2500 | -194 | 17/17 |
| `R(6000)` | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `R(8000)` | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `A(0)` (alias of `K`) | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `R(10000)` (alias of `K`) | 10 | 6 | 1 | 0 | 0 | 9 | 15 | -4141 | -239 | 17/17 |
| `R(0)` (alias of `W`) | 0 | 16 | 1 | 0 | 0 | 0 | 15 | 0 | 0 | 17/17 |

Not: `L` satırı PR-1 legacy optimizer'dır. `L`ın legacy reference'a göre 9 worker regression'ının 5'i DEGRADED→FEASIBLE geçişleri, 4'ü legacy reference'ın DEGRADED olduğu diğer senaryolarda legacy reference'ın seçtiği worker'ın daha yüksek role-fit'li olmasıdır; legacy reference beyan edilen domain dışında cevap seçebilir. `W` (worker-fit-first) `known_required` olduğundan ve en yüksek bilinen worker-fit assignment'ları DEGRADED olduğundan 0 FEASIBLE / 16 DEGRADED seçer (1 BASE_INFEASIBLE). `A(4000)` ve `R(2000)` FEASIBLE sayısını sırasıyla 4/17 ve 4/17'ye düşürür; `A(6000)` 0 FEASIBLE / 9 DEGRADED verir, 7 senaryoda seçim engellenir. Alias satırları kanonik satırlarla seçim/outcome/worker-fit düzeyinde aynıdır; bunlar selection-equivalent alias'lardır, admissible population eşdeğerliği değildir (`R(0)` guardrail admissible kümesi max worker-fit ile sınırlı olduğu için admissible sayısı `W`dan farklıdır; seçim sonucu aynıdır).

## 4. Tablo C — Duyarlılık eğrileri

X eşik/tolerans (centi ve fit puanı); `F/17` toplam evren, `F/selected` seçilen alt küme denominator'ıdır. `Admissible-FEASIBLE` = guardrail altında en az bir bilinen FEASIBLE assignment bulunan senaryo sayısı. `Evidence blocked` = `INSUFFICIENT_EVIDENCE`; `Guardrail blocked` = `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`. Monotonicity: absolute floor artışı admissible küme ve FEASIBLE varlığını genişletemez; relative tolerance artışı daraltamaz (test invariant).

### C1 — Absolute floor

| Eşik centi (fit pts) | Profil | Selected F | Selected D | Selected total | F/17 | F/selected | Admissible-FEASIBLE senaryo | Evidence blocked | Guardrail blocked | Worker regressions | Comparable n | Worst delta | Median delta |
|---:|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0 (0) | `A(0)` | 10 | 6 | 16 | 10/17 | 10/16 | 10 | 0 | 0 | 9 | 15 | -4141 | -239 |
| 2000 (20) | `A(2000)` | 10 | 6 | 16 | 10/17 | 10/16 | 10 | 0 | 0 | 9 | 15 | -4141 | -239 |
| 4000 (40) | `A(4000)` | 4 | 10 | 14 | 4/17 | 4/14 | 4 | 0 | 2 | 4 | 13 | -1134 | 0 |
| 6000 (60) | `A(6000)` | 0 | 9 | 9 | 0/17 | 0/9 | 0 | 0 | 7 | 0 | 9 | 0 | 615 |
| 8000 (80) | `A(8000)` | 0 | 0 | 0 | 0/17 | - | 0 | 0 | 16 | 0 | 0 | - | - |
| 10000 (100) | `A(10000)` | 0 | 0 | 0 | 0/17 | - | 0 | 0 | 16 | 0 | 0 | - | - |

### C2 — Relative tolerance

| Eşik centi (fit pts) | Profil | Selected F | Selected D | Selected total | F/17 | F/selected | Admissible-FEASIBLE senaryo | Evidence blocked | Guardrail blocked | Worker regressions | Comparable n | Worst delta | Median delta |
|---:|---|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 0 (0) | `R(0)` | 0 | 16 | 16 | 0/17 | 0/16 | 0 | 0 | 0 | 0 | 15 | 0 | 0 |
| 2000 (20) | `R(2000)` | 4 | 12 | 16 | 4/17 | 4/16 | 4 | 0 | 0 | 5 | 15 | -1134 | 0 |
| 4000 (40) | `R(4000)` | 7 | 9 | 16 | 7/17 | 7/16 | 7 | 0 | 0 | 8 | 15 | -2500 | -194 |
| 6000 (60) | `R(6000)` | 10 | 6 | 16 | 10/17 | 10/16 | 10 | 0 | 0 | 9 | 15 | -4141 | -239 |
| 8000 (80) | `R(8000)` | 10 | 6 | 16 | 10/17 | 10/16 | 10 | 0 | 0 | 9 | 15 | -4141 | -239 |
| 10000 (100) | `R(10000)` | 10 | 6 | 16 | 10/17 | 10/16 | 10 | 0 | 0 | 9 | 15 | -4141 | -239 |

Gözlem: absolute floor 20 fit puanı (`A(2000)`) `K` ile aynıdır (tüm bilinen worker-fit'ler >=2000); 40 fit puanı (`A(4000)`) FEASIBLE sayısını `K`ya göre 10→4 (**−6**) ve `L`a göre 11→4 (**−7**) düşürür; 2 senaryoda hiç admissible assignment bırakmaz. `A(4000)` ve `R(2000)` aynı 4 FEASIBLE sayısına sahip olsa da aynı politika davranışı değildir: `A(4000)` 4F/10D/2 guardrail-blocked, `R(2000)` 4F/12D/0 blocked; guardrail-induced non-selection bağımsız bir politika maliyetidir ve DEGRADED ile birleştirilmez. 60 fit puanı (`A(6000)`) FEASIBLE'ı tamamen kaldırır (0/17) ve 7 senaryoyu engeller; 80/100 fit puanında tüm senaryolar engellenir (16 blocked + 1 base infeasible). Relative tolerance 20 fit puanı 4 FEASIBLE korur; 40 fit puanı 7 FEASIBLE; 60/80 fit puanı `K` düzeyine (10 FEASIBLE / 6 DEGRADED) döner; tolerance 0 (`W` ile seçim-eşdeğer) 0 FEASIBLE verir. Worst/median deltalar en kötü regresyonu ortalamada gizlemeden raporlanır.

## 5. Tablo B — Exact trade-off boundary

`B_s`: bilinen tüm admissible assignment'lar (FEASIBLE+DEGRADED) üzerinden max worker-fit; `F_s*`: bilinen FEASIBLE'lar üzerinden max worker-fit; `R_s* = B_s - F_s*`; `Max floor = F_s*`; `Min tolerance = R_s*`. Centi = puan ×100; null = kanıt yok, sıfır değil.

| Senaryo | Legacy ref | L optimizer | B_s | F_s* | Min regret R_s* | Max floor | Min tolerance | Known assignment | Unknown assignment | Known FEASIBLE | Unknown FEASIBLE |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `both-held-no-fallback` | INFEASIBLE | - | - | - | - | - | - | 0 | 0 | 0 | 0 |
| `claude-api-local-ollama` | DEGRADED | DEGRADED | 4667 | - | - | - | - | 15 | 18 | 0 | 0 |
| `claude-api-opencode-go` | DEGRADED | FEASIBLE | 5079 | 2579 | 2500 | 2579 | 2500 | 90 | 0 | 78 | 0 |
| `goat-opencode-go-claude-api` | DEGRADED | FEASIBLE | 5079 | 2579 | 2500 | 2579 | 2500 | 396 | 0 | 324 | 0 |
| `goat-opencode-go-vision-gap` | DEGRADED | DEGRADED | 3743 | - | - | - | - | 8 | 0 | 0 | 0 |
| `goat-plus` | FEASIBLE | FEASIBLE | 6213 | 3743 | 2470 | 3743 | 2470 | 140 | 56 | 49 | 0 |
| `google-ultra-opencode-go` | FEASIBLE | FEASIBLE | 5079 | - | - | - | - | 4 | 60 | 0 | 20 |
| `plus-claude-api` | FEASIBLE | FEASIBLE | 6213 | 5598 | 615 | 5598 | 615 | 168 | 0 | 48 | 0 |
| `plus-google-ultra-claude-api` | FEASIBLE | FEASIBLE | 6213 | 5598 | 615 | 5598 | 615 | 266 | 154 | 147 | 28 |
| `plus-opencode-go-cold` | DEGRADED | FEASIBLE | 6213 | 2072 | 4141 | 2072 | 4141 | 90 | 0 | 66 | 0 |
| `plus-opencode-go-tight-quota` | DEGRADED | FEASIBLE | 6213 | 2072 | 4141 | 2072 | 4141 | 90 | 0 | 66 | 0 |
| `pro200-claude-api` | FEASIBLE | FEASIBLE | 6213 | 5598 | 615 | 5598 | 615 | 168 | 0 | 48 | 0 |
| `pro200-leader-exhausted-fallback` | DEGRADED | DEGRADED | 4667 | - | - | - | - | 36 | 0 | 0 | 0 |
| `pro200-mid-task-handover` | FEASIBLE | FEASIBLE | 6213 | 5598 | 615 | 5598 | 615 | 168 | 0 | 48 | 0 |
| `pro200-opencode-go` | DEGRADED | FEASIBLE | 6213 | 2072 | 4141 | 2072 | 4141 | 90 | 0 | 66 | 0 |
| `single-chatgpt-plus` | DEGRADED | DEGRADED | 6213 | - | - | - | - | 36 | 0 | 0 | 0 |
| `single-opencode-go` | DEGRADED | DEGRADED | 3743 | - | - | - | - | 3 | 0 | 0 | 0 |

Exact boundary bulguları:

- Beş DEGRADED→FEASIBLE geçişinde `minimum_worker_regret_for_feasible_centi` pozitiftir: `claude-api-opencode-go` ve `goat-opencode-go-claude-api` 2500 centi (25.00 puan); `plus-opencode-go-cold`, `plus-opencode-go-tight-quota`, `pro200-opencode-go` 4141 centi (41.41 puan). `observed_worker_delta_centi` bu değerlerin negatifine eşittir; `B_s` legacy worker-fit'e, `F_s*` PR-1 optimizer worker-fit'ine eşittir.
- Bu 17 senaryoda `L`/PR-1 optimizer, bilinen FEASIBLE assignment varsa her zaman `F_s*` değerini seçer (seçilen worker-fit < `F_s*` olan senaryo sayısı 0). Bu, **assignment selection düzeyinde** aynı FEASIBLE outcome ve declared domain içinde objective-selection gap olmadığını gösterir; gözlenen geçiş regresyonları bu evrende outcome/assurance constraint bedelidir. Bu, **policy preference** sorusunu kapatmaz: FEASIBLE olmak için 2500/4141 centi worker-fit kaybının kabul edilmesi gerekip gerekmediği ve `same_model_critical_roles` assurance kazancının buna değip değmediği açık bir ürün politikası tercihidir; ayrıca optimal olmak yeterince iyi olmak değildir. 5 geçiş dışındaki 4 worker regression'ı legacy reference'ın kendi seçiminden kaynaklanır.
- `R_s*` null olan senaryolarda bilinen FEASIBLE assignment yoktur (`claude-api-local-ollama`, `goat-opencode-go-vision-gap`, `pro200-leader-exhausted-fallback`, `single-chatgpt-plus`, `single-opencode-go`); bu null “worker-fit düşük” anlamına gelmez.

### Beş DEGRADED→FEASIBLE geçişi ayrıntısı

| Senaryo | Legacy worker-fit | PR-1 optimizer worker-fit | B_s | F_s* | Gözlenen delta | Min regret | Worker-first outcome / fit | Max floor | Min tolerance | Assurance gaps removed | Main delta | Total delta | Cost delta |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---|---:|---:|---:|
| `claude-api-opencode-go` | 5079 (50.79) | 2579 (25.79) | 5079 | 2579 | -2500 | 2500 | DEGRADED / 5079 | 2579 | 2500 | same_model_critical_roles | 527 | -1883 | 0 |
| `goat-opencode-go-claude-api` | 5079 (50.79) | 2579 (25.79) | 5079 | 2579 | -2500 | 2500 | DEGRADED / 5079 | 2579 | 2500 | same_model_critical_roles | 527 | -1883 | 0 |
| `plus-opencode-go-cold` | 6213 (62.13) | 2072 (20.72) | 6213 | 2072 | -4141 | 4141 | DEGRADED / 6213 | 2072 | 4141 | same_model_critical_roles | 0 | -4141 | -2 |
| `plus-opencode-go-tight-quota` | 6213 (62.13) | 2072 (20.72) | 6213 | 2072 | -4141 | 4141 | DEGRADED / 6213 | 2072 | 4141 | same_model_critical_roles | 0 | -4141 | -2 |
| `pro200-opencode-go` | 6213 (62.13) | 2072 (20.72) | 6213 | 2072 | -4141 | 4141 | DEGRADED / 6213 | 2072 | 4141 | same_model_critical_roles | 0 | -4141 | -2 |

| Senaryo | legacy_degradation_avoidable | feasible_under_guardrail | feasible_with_no_known_worker_regret | feasible_without_worker_regression_vs_legacy | worker_regression_avoidable_at_same_outcome |
|---|---|---|---|---|---|
| `claude-api-opencode-go` | true | true | false | false | false |
| `goat-opencode-go-claude-api` | true | true | false | false | false |
| `plus-opencode-go-cold` | true | true | false | false | false |
| `plus-opencode-go-tight-quota` | true | true | false | false | false |
| `pro200-opencode-go` | true | true | false | false | false |

`feasible_under_guardrail` = en az bir bilinen FEASIBLE assignment frozen non-alias guardrail profillerinden en az birini PASS ediyor (existential ölçüt; her guardrail altında veya güçlü bir guardrail altında feasible ya da kabul edilebilir bir kayıpla feasible anlamına gelmez). `feasible_without_worker_regression_vs_legacy` = legacy worker-fit'ini koruyan bilinen FEASIBLE assignment var mı; `worker_regression_avoidable_at_same_outcome` = PR-1 optimizer seçiminden daha yüksek worker-fit'li bilinen FEASIBLE assignment var mı. Beş geçişte de: legacy degradation önlenebiliyor (`true`), FEASIBLE bir guardrail altında mümkün (`true`), ancak tarihsel worker-fit korunamıyor (`false`) ve PR-1 optimizer'ın seçiminden daha yüksek worker-fit'li FEASIBLE alternatif yok (`false`) — declared domain içinde gözlenen kayıp assignment selection açısından constraint trade-off'tur. Assurance kazancı her geçişte `same_model_critical_roles` gap'inin kaldırılmasıdır; cost rank değişimi ilk iki geçişte 0, üçüncü grupta -2'dir.

## 6. Tablo D — Pareto frontiers (kapsam ayrımı)

- **Birincil eksen:** legacy outcome (FEASIBLE > DEGRADED), worker role-fit (maximize). `exact_assignment_pareto_frontier` tüm geçerli C_s assignment'ları üzerinden hesaplanır; `observed_profile_pareto_frontier` yalnız 12 benzersiz profil kazananı üzerinden hesaplanır ve exact frontier **değildir**.
- **İkincil eksen:** outcome, worker role-fit (maximize), karşılaştırılabilir cost rank sum (minimize). Yalnız karşılaştırılabilir cost'u olan (tüm gerekli roller seçili ve bilinen cost band'ı) ve worker-fit'i bilinen assignment'lar dominance'a girer; unknown worker-fit ve karşılaştırılamayan cost dominance dışıdır ve coverage'da sayılır. Unknown maliyet sıfır/free sayılmaz.
- Assurance gap'leri için keyfi sayısal utility yoktur; gap kümeleri ayrıca raporlanır.

| Senaryo | Exact primary (outcome:worker-fit) | Exact secondary (outcome:worker-fit:cost) | Observed profile primary | Observed profile secondary | Unknown worker excluded | Incomparable cost |
|---|---|---|---|---|---:|---:|
| `both-held-no-fallback` | - | - | - | - | 0 | 0 |
| `claude-api-local-ollama` | 1:4667 | 1:2579:4, 1:4473:5, 1:4667:7 | 1:4667 | 1:4473:8, 1:4667:9 | 18 | 0 |
| `claude-api-opencode-go` | 0:2579, 1:5079 | 0:2579:5, 1:5079:5 | 0:2579, 1:5079 | 0:2579:8, 1:5079:8 | 0 | 0 |
| `goat-opencode-go-claude-api` | 0:2579, 1:5079 | 0:2579:4, 1:5079:5 | 0:2579, 1:5079 | 0:2579:8, 1:5079:8 | 0 | 0 |
| `goat-opencode-go-vision-gap` | 1:3743 | 1:3743:6 | 1:3743 | 1:3743:6 | 0 | 0 |
| `goat-plus` | 0:3743, 1:6213 | 0:3504:5, 0:3743:6 | 0:3743, 1:6213 | 0:3743:9 | 56 | 105 |
| `google-ultra-opencode-go` | 1:5079 | - | 1:5079 | - | 60 | 44 |
| `plus-claude-api` | 0:5598, 1:6213 | 0:2072:5, 0:5598:8, 1:5598:7 | 0:5598, 1:6213 | 0:5598:11 | 0 | 72 |
| `plus-google-ultra-claude-api` | 0:5598, 1:6213 | 0:2579:5, 0:5598:8, 1:5598:7 | 0:5598, 1:6213 | 0:5598:11 | 154 | 189 |
| `plus-opencode-go-cold` | 0:2072, 1:6213 | 0:2072:5, 1:6213:8 | 0:2072, 1:6213 | 0:2072:8, 1:6213:10 | 0 | 18 |
| `plus-opencode-go-tight-quota` | 0:2072, 1:6213 | 0:2072:5, 1:6213:8 | 0:2072, 1:6213 | 0:2072:8, 1:6213:10 | 0 | 18 |
| `pro200-claude-api` | 0:5598, 1:6213 | 0:2072:5, 0:5598:8, 1:5598:7 | 0:5598, 1:6213 | 0:5598:11 | 0 | 72 |
| `pro200-leader-exhausted-fallback` | 1:4667 | 1:2579:5, 1:4473:7, 1:4667:9 | 1:4667 | 1:2579:9, 1:4667:12 | 0 | 0 |
| `pro200-mid-task-handover` | 0:5598, 1:6213 | 0:2072:5, 0:5598:8, 1:5598:7 | 0:5598, 1:6213 | 0:5598:11 | 0 | 72 |
| `pro200-opencode-go` | 0:2072, 1:6213 | 0:2072:5, 1:6213:8 | 0:2072, 1:6213 | 0:2072:8, 1:6213:10 | 0 | 18 |
| `single-chatgpt-plus` | 1:6213 | 1:2072:5, 1:5598:7, 1:6213:9 | 1:6213 | 1:2072:9, 1:6213:12 | 0 | 0 |
| `single-opencode-go` | 1:3743 | 1:3743:8 | 1:3743 | 1:3743:8 | 0 | 0 |

Pareto coverage toplamları: 2056 assignment'ın 1768'i bilinen worker-fit, 288'i unknown (primary dominance dışı); 1448'i comparable cost, 608'i incomparable cost (secondary dominance dışı). Ayrıntılı representative assignment ve profil id listeleri JSON raporundadır.

## 7. Tablo E — Evidence coverage ve provenance

Toplam: **2056** base admissible assignment (17 senaryo); **1768** bilinen worker-fit, **288** unknown worker-fit; **988** FEASIBLE, **1068** DEGRADED; bunların **940** known FEASIBLE / **48** unknown FEASIBLE. Comparable cost **1448**, incomparable cost **608**. Unknown worker-fit içeren senaryo: **4/17**; tam/optimal arama: **17/17**. Assignment sayıları bağımsız model sayısı değildir.

| Senaryo | Input digest (12) | Base | Known w | Unknown w | Known F | Unknown F | Comparable cost | Incomparable cost | Complete | Optimality |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| `both-held-no-fallback` | `ce3671e579f6` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | true | true |
| `claude-api-local-ollama` | `ed1d78ce5576` | 33 | 15 | 18 | 0 | 0 | 33 | 0 | true | true |
| `claude-api-opencode-go` | `a706b636560a` | 90 | 90 | 0 | 78 | 0 | 90 | 0 | true | true |
| `goat-opencode-go-claude-api` | `f1680f26a81b` | 396 | 396 | 0 | 324 | 0 | 396 | 0 | true | true |
| `goat-opencode-go-vision-gap` | `be8396fc561b` | 8 | 8 | 0 | 0 | 0 | 8 | 0 | true | true |
| `goat-plus` | `29f32b4bda71` | 196 | 140 | 56 | 49 | 0 | 91 | 105 | true | true |
| `google-ultra-opencode-go` | `c831317a0232` | 64 | 4 | 60 | 0 | 20 | 20 | 44 | true | true |
| `plus-claude-api` | `41ce75c854be` | 168 | 168 | 0 | 48 | 0 | 96 | 72 | true | true |
| `plus-google-ultra-claude-api` | `937893b85c23` | 420 | 266 | 154 | 147 | 28 | 231 | 189 | true | true |
| `plus-opencode-go-cold` | `61973e7e8393` | 90 | 90 | 0 | 66 | 0 | 72 | 18 | true | true |
| `plus-opencode-go-tight-quota` | `cc5b2ca0050e` | 90 | 90 | 0 | 66 | 0 | 72 | 18 | true | true |
| `pro200-claude-api` | `6a63fd9036a7` | 168 | 168 | 0 | 48 | 0 | 96 | 72 | true | true |
| `pro200-leader-exhausted-fallback` | `7b38e11b420c` | 36 | 36 | 0 | 0 | 0 | 36 | 0 | true | true |
| `pro200-mid-task-handover` | `6a63fd9036a7` | 168 | 168 | 0 | 48 | 0 | 96 | 72 | true | true |
| `pro200-opencode-go` | `89623bba6ef2` | 90 | 90 | 0 | 66 | 0 | 72 | 18 | true | true |
| `single-chatgpt-plus` | `bdb75ae2d2e5` | 36 | 36 | 0 | 0 | 0 | 36 | 0 | true | true |
| `single-opencode-go` | `2881bc6a5494` | 3 | 3 | 0 | 0 | 0 | 3 | 0 | true | true |

Guardrail PASS/FAIL/UNKNOWN sayıları (her senaryoda base assignment sayısına eşit toplam; ayrıntı CLI/JSON):

| Senaryo | `A(2000)` | `A(4000)` | `A(6000)` | `A(8000)` | `A(10000)` | `R(2000)` | `R(4000)` | `R(6000)` | `R(8000)` |
|---|---|---|---|---|---|---|---|---|---|
| `both-held-no-fallback` | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 | 0/0/0 |
| `claude-api-local-ollama` | 15/0/18 | 9/6/18 | 0/15/18 | 0/15/18 | 0/15/18 | 9/6/18 | 15/0/18 | 15/0/18 | 15/0/18 |
| `claude-api-opencode-go` | 90/0/0 | 12/78/0 | 0/90/0 | 0/90/0 | 0/90/0 | 12/78/0 | 90/0/0 | 90/0/0 | 90/0/0 |
| `goat-opencode-go-claude-api` | 396/0/0 | 72/324/0 | 0/396/0 | 0/396/0 | 0/396/0 | 72/324/0 | 396/0/0 | 396/0/0 | 396/0/0 |
| `goat-opencode-go-vision-gap` | 8/0/0 | 0/8/0 | 0/8/0 | 0/8/0 | 0/8/0 | 8/0/0 | 8/0/0 | 8/0/0 | 8/0/0 |
| `goat-plus` | 140/0/56 | 42/98/56 | 7/133/56 | 0/140/56 | 0/140/56 | 42/98/56 | 119/21/56 | 140/0/56 | 140/0/56 |
| `google-ultra-opencode-go` | 4/0/60 | 4/0/60 | 0/4/60 | 0/4/60 | 0/4/60 | 4/0/60 | 4/0/60 | 4/0/60 | 4/0/60 |
| `plus-claude-api` | 168/0/0 | 72/96/0 | 6/162/0 | 0/168/0 | 0/168/0 | 72/96/0 | 96/72/0 | 168/0/0 | 168/0/0 |
| `plus-google-ultra-claude-api` | 266/0/154 | 126/140/154 | 7/259/154 | 0/266/154 | 0/266/154 | 126/140/154 | 196/70/154 | 266/0/154 | 266/0/154 |
| `plus-opencode-go-cold` | 90/0/0 | 24/66/0 | 6/84/0 | 0/90/0 | 0/90/0 | 24/66/0 | 24/66/0 | 90/0/0 | 90/0/0 |
| `plus-opencode-go-tight-quota` | 90/0/0 | 24/66/0 | 6/84/0 | 0/90/0 | 0/90/0 | 24/66/0 | 24/66/0 | 90/0/0 | 90/0/0 |
| `pro200-claude-api` | 168/0/0 | 72/96/0 | 6/162/0 | 0/168/0 | 0/168/0 | 72/96/0 | 96/72/0 | 168/0/0 | 168/0/0 |
| `pro200-leader-exhausted-fallback` | 36/0/0 | 18/18/0 | 0/36/0 | 0/36/0 | 0/36/0 | 18/18/0 | 36/0/0 | 36/0/0 | 36/0/0 |
| `pro200-mid-task-handover` | 168/0/0 | 72/96/0 | 6/162/0 | 0/168/0 | 0/168/0 | 72/96/0 | 96/72/0 | 168/0/0 | 168/0/0 |
| `pro200-opencode-go` | 90/0/0 | 24/66/0 | 6/84/0 | 0/90/0 | 0/90/0 | 24/66/0 | 24/66/0 | 90/0/0 | 90/0/0 |
| `single-chatgpt-plus` | 36/0/0 | 18/18/0 | 6/30/0 | 0/36/0 | 0/36/0 | 18/18/0 | 18/18/0 | 36/0/0 | 36/0/0 |
| `single-opencode-go` | 3/0/0 | 0/3/0 | 0/3/0 | 0/3/0 | 0/3/0 | 3/0/0 | 3/0/0 | 3/0/0 | 3/0/0 |

Provenance: her senaryo için input digest kanonik listed + tüm profil config'leri + `max_nodes` içerir; profil sürüm/parametre digest'leri JSON'dadır. Comparator provenance: legacy reference = değişmemiş `reference_answer`; legacy optimizer = profil `L` (PR-1 `optimize()` ile eşdeğer doğrulandı); guardrail/objective sürümleri yukarıdaki gibi versiyonludur.

## 8. Limitations

> Role-fit, mevcut değerlendirme sisteminin ürettiği bir seçim sinyalidir. Daha yüksek role-fit, gerçek görev başarısında ölçülmüş bir iyileşme anlamına gelmez. Bu çalışma politika tercihlerinin etkisini karakterize eder; görev performansı doğrulaması veya production policy önerisi değildir.

Role-fit limitation: role-fit is a selection signal produced by the current evaluation system. Higher role-fit is not a measured improvement in real task success. This study characterizes policy trade-offs; it is not a task-performance validation and does not recommend a production policy.

Bu 17 senaryo PR-1 bulguları bilindiği için bağımsız holdout değildir; sonuçlar exploratory characterization'dır. Sonuçlardan sonra grid/profil/senaryo değiştirilmedi; başarısız veya 0 FEASIBLE üreten profiller saklanmadı; FEASIBLE sayısı en yüksek profil kazanan ilan edilmedi; mean fit worst regression'ı örtmedi; main-fit kazancı worker kaybının telafisi sayılmadı. Role-fit görev kalibrasyonu, assurance gap severity semantiği ve yeni bağımsız senaryolar PR-3'e bırakıldı.

## 9. Decision inputs for policy-v2

Aşağıdaki maddeler yalnız yukarıdaki dondurulmuş verilerden türetilmiş karar girdileridir; production policy veya eşik önerisi değildir. **Eşiğin ürün açısından kabul edilebilirliği henüz kararlaştırılmadı.**

- **1. Of the current FEASIBLE gains, in how many is worker role-fit loss unavoidable?** 5 of 5 DEGRADED->FEASIBLE transitions have a positive exact minimum worker-fit regret for FEASIBLE: ['claude-api-opencode-go', 'goat-opencode-go-claude-api', 'plus-opencode-go-cold', 'plus-opencode-go-tight-quota', 'pro200-opencode-go'].
- **2. In how many scenarios does the current objective lose more worker role-fit than needed?** 0 scenarios select a known worker role-fit below the best known FEASIBLE worker role-fit; this is an objective-selection gap, not a constraint requirement: [].
- **3. How many FEASIBLE outcomes are lost if worker role-fit is fully preserved?** W selects FEASIBLE in 0 of 17 scenarios vs L in 11; 11 L-FEASIBLE scenarios are not FEASIBLE under W: ['claude-api-opencode-go', 'goat-opencode-go-claude-api', 'goat-plus', 'google-ultra-opencode-go', 'plus-claude-api', 'plus-google-ultra-claude-api', 'plus-opencode-go-cold', 'plus-opencode-go-tight-quota', 'pro200-claude-api', 'pro200-mid-task-handover', 'pro200-opencode-go'].
- **4. Where does the absolute floor expose candidate-pool insufficiency?** Absolute floor sweep: A(0)=0 guardrail-blocked, 10/17 scenarios with an admissible FEASIBLE assignment; A(2000)=0 guardrail-blocked, 10/17 scenarios with an admissible FEASIBLE assignment; A(4000)=2 guardrail-blocked, 4/17 scenarios with an admissible FEASIBLE assignment; A(6000)=7 guardrail-blocked, 0/17 scenarios with an admissible FEASIBLE assignment; A(8000)=16 guardrail-blocked, 0/17 scenarios with an admissible FEASIBLE assignment; A(10000)=16 guardrail-blocked, 0/17 scenarios with an admissible FEASIBLE assignment.
- **5. Where does relative tolerance prevent abandoning a strong worker alternative?** Relative tolerance sweep: R(0)=0 FEASIBLE, 0 worker regressions, 15 comparable; R(2000)=4 FEASIBLE, 5 worker regressions, 15 comparable; R(4000)=7 FEASIBLE, 8 worker regressions, 15 comparable; R(6000)=10 FEASIBLE, 9 worker regressions, 15 comparable; R(8000)=10 FEASIBLE, 9 worker regressions, 15 comparable; R(10000)=10 FEASIBLE, 9 worker regressions, 15 comparable.
- **6. Exactly which assurance gaps are removed in the FEASIBLE transitions?** Resolved gap codes per transition: claude-api-opencode-go=same_model_critical_roles; goat-opencode-go-claude-api=same_model_critical_roles; plus-opencode-go-cold=same_model_critical_roles; plus-opencode-go-tight-quota=same_model_critical_roles; pro200-opencode-go=same_model_critical_roles; aggregate counts: {'same_model_critical_roles': 5}.
- **7. In which scenarios do cost and worker role-fit conflict?** 12 scenarios have a comparable-cost assignment whose maximum worker role-fit requires a strictly higher cost rank than the minimum available cost rank: ['claude-api-local-ollama', 'goat-opencode-go-claude-api', 'goat-plus', 'plus-claude-api', 'plus-google-ultra-claude-api', 'plus-opencode-go-cold', 'plus-opencode-go-tight-quota', 'pro200-claude-api', 'pro200-leader-exhausted-fallback', 'pro200-mid-task-handover', 'pro200-opencode-go', 'single-chatgpt-plus'].
- **8. Which policy decisions does unknown evidence make unreliable?** 4 scenarios contain assignments with unknown worker role-fit: ['claude-api-local-ollama', 'goat-plus', 'google-ultra-opencode-go', 'plus-google-ultra-claude-api']; 288 assignments lack worker role-fit evidence in total. L vs K selection changes in 1 scenarios: ['google-ultra-opencode-go'].
- **9. Which policy options are dominated on the current criteria?** Observed profile Pareto dominance (not an exact assignment frontier): per-profile dominated-scenario counts are {'L': 4, 'K': 4, 'A(2000)': 4, 'A(4000)': 5, 'R(2000)': 6, 'R(4000)': 6, 'R(6000)': 4, 'R(8000)': 4}; profiles never on the observed primary frontier across all selected scenarios: ['A(10000)', 'A(8000)']. Dominance excludes unknown worker role-fit and incomparable cost and is not a product preference.
- **10. What additional evidence is needed before a production threshold decision?** Threshold acceptability is not decided here; no production floor or tolerance is recommended. Needed evidence includes: role-fit calibration against real task outcomes (not available in this lab); independent or new scenarios (these 17 scenarios are not a holdout); assurance-gap severity semantics (undefined); a product justification for acceptable worker role-fit sacrifice; and resolution of unknown evidence in 4 scenarios (288 unknown assignment worker-fit values). Cost was incomparable in 608 assignments.

Ek özet (sayısal, aynı veriden): (1) Beş geçişin 5/5'inde pozitif exact minimum worker-fit regret vardır (2500–4141 centi); hiçbirinde bilinen FEASIBLE alternatifi legacy worker-fit'i korumaz. (2) 17 senaryonun hiçbirinde legacy optimizer bilinen FEASIBLE üst sınırının altında worker-fit seçmez; objective selection kaynaklı ek kayıp 0'dır. (3) Worker-fit'i tamamen koruyan `W` 11 FEASIBLE sonucunun 11'ini kaybeder (0 FEASIBLE). (4) Absolute floor 4000 centi 2 senaryoda seçim engeller ve FEASIBLE'ı 10'dan 4'e düşürür; 6000 centi FEASIBLE'ı 0'a düşürür, 7 senaryo engellenir. (5) Relative tolerance 2000 centi 4 FEASIBLE korur ve 5 worker regression bırakır; 4000 centi 7 FEASIBLE / 8 regression; 6000+ `K` düzeyine döner (10 FEASIBLE / 9 regression). (6) Beş geçişin tamamında assurance kazancı yalnız `same_model_critical_roles` gap'inin kaldırılmasıdır. (7) 12 senaryoda karşılaştırılabilir cost'ta maksimum worker-fit daha yüksek cost rank'ı gerektirir. (8) 4 senaryoda 288 assignment'ın worker-fit'i unknown'dır; `L` ile `K` seçimi bu senaryolarda farklılaşabilir. (9) Observed primary frontier'a hiç girmeyen profiller: `A(8000)`, `A(10000)`; diğer profil bazlı dominated senaryo sayıları JSON'da. (10) Production eşik kararı için rol-fit görev başarısı kalibrasyonu, bağımsız senaryolar, gap severity tanımı, kabul edilebilir minimum worker-fit sacrifice ürün gerekçesi ve unknown evidence çözümü gerekir.

## 10. Kapsam dışı (non-goals) ve sonuç

- Production entegrasyonu, `/model advise` değişikliği, `check()` / `reference_answer()` / snapshot / probe değişikliği yok; 27 Aralık kararı değişmedi.
- Provider/model bazlı kural, yeni benchmark, task quality iddiası, balanced/weighted/assurance-first objective, main-göreli birleşik guardrail grid'i, sonuç sonrası grid değişikliği yok.
- PR-2 başarı ölçütü “daha yüksek FEASIBLE sayısı” değildir; frozen baseline korunarak worker-fit, assurance, feasibility ve cost trade-off'larının tekrar üretilebilir, ölçülebilir ve kanıt kapsamı açık biçimde gösterilmesidir. Bu çalışma production için bir eşik önermez; “önerilen production floor = X” yoktur. Eşiğin ürün açısından kabul edilebilirliği henüz kararlaştırılmadı.

## 11. Üretim / yeniden üretme

- Lab modülü: `src/openhood/core/crew_tradeoff.py` (saf, deterministik, lab-only; saat/ağ/LLM/global cache yok). Rapor/CLI: `src/openhood/scenario/tradeoff_report.py`, `src/openhood/scenario/evaluate.py` (`tradeoff_report()`, `format_tradeoff_markdown()`), `src/openhood/scenario/cli.py` (`openhood scenario tradeoff [--json]`).
- Testler: `tests/test_crew_tradeoff.py` (golden compatibility, guardrail sınırları, unknown semantiği, metamorphic, bağımsız brute-force oracle, 204/12/17 sayıları, rapor dili). Varsayılan `openhood scenario run` / `build_report` çıktısı değişmedi.
- Komut: `uv run openhood scenario tradeoff` (Markdown) veya `uv run openhood scenario tradeoff --json` (tam JSON; tüm per-scenario result, coverage, Pareto ve digest alanları).
- Protokol ve Astra tasarım/uygulama değerlendirmesi bu dizinde korunur: `protokol.md`, `astra-tasarim-degerlendirmesi.md`, `astra-tasarim-brifi.md`, `astra-uygulama-brifi.md`, `astra-uygulama-degerlendirmesi.md`.
