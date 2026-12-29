# PR-2 deney protokolü — worker-fit guardrail sensitivity & objective trade-off

**Durum:** sonuçlardan önce dondurulmuş deney spesifikasyonu (2026-12-30).  
**Frozen baseline commit:** `ebeaf6c` (PR-1; `legacy-v1` + `legacy-lab-objective-v1`).  
**Analysis version:** `crew-tradeoff-lab-v1`.  
**Kapsam:** yalnızca lab / exploratory characterization; production policy veya eşik seçimi değil.

## Araştırma soruları

1. PR-1'deki 11 FEASIBLE sonucundan hangileri worker-fit kaybı olmadan elde edilebilir; kaybın ne kadarı constraint trade-off, ne kadarı objective selection trade-off?
2. Absolute worker-fit tabanı ve relative worker-fit regresyon toleransı FEASIBLE/admissible assignment kümesini ve worker regresyonlarını nasıl değiştirir?
3. Worker-fit öncelikli objective assurance/outcome açısından ne kaybettirir?
4. Unknown worker-fit kanıtı seçim ve trade-off yorumunu nasıl sınırlar?
5. Hangi politika seçenekleri 17 senaryoda dominated; PR-3 için hangi karar girdileri oluşur?

## Frozen girdi ve referans evreni

- 17 frozen senaryo (`openhood scenario list`), capability snapshot ve legacy girdileri commit `ebeaf6c`'teki gibi.
- **C_s:** legacy hard constraint'lerini sağlayan, yapısal olarak geçerli/complete crew assignment'ları; FEASIBLE ve DEGRADED dahil, INVALID değil.
- **w(c):** assignment'ın worker role-fit'i (centi integer, mevcut scoring; 0–100 puan ×100).
- **C_s^K:** C_s içinde worker-fit'i bilinen assignment'lar. **B_s = max w(c)** over C_s^K; adı `best_known_admissible_worker_fit_centi`.
- Referans evreni yeni guardrail'lardan veya objective sıralamasından bağımsızdır; sadece FEASIBLE'lar üzerinden hesaplanmaz; unknown sıfır/pozitif kalite sayılmaz.

## Profiller (12 benzersiz anlam)

| ID | Evidence mode | Guardrail | Objective |
|---|---|---|---|
| `L` / legacy | legacy | yok | `legacy-lab-objective-v1` |
| `K` / known_only | known_required | yok | legacy |
| `W` / worker_fit_first | known_required | yok | `worker-fit-first-lab-v1` |
| `A(20)…A(100)` | known_required | absolute floor `F∈{2000,4000,6000,8000,10000}` | legacy |
| `R(20)…R(80)` | known_required | relative tolerance `T∈{2000,4000,6000,8000}` | legacy |

Alias'lar (raporda görünür, ayrı semantik sayılmaz): `A(0)=K`, `R(100)=K`, `R(0)=W`.
Absolute/relative sweep tam grid: 0, 20, 40, 60, 80, 100 fit puanı (=0, 2000, ..., 10000 centi).
Bu değerler ürün eşiği değildir; sonuçlardan sonra değiştirilmeyecektir.

## Guardrail ve unknown semantiği

- Absolute floor: `w(c) >= F`. Relative tolerance: `B_s - w(c) <= T` (eşdeğer `w(c) >= B_s - T`).
- Worker-fit üç değerli: bilinen & eşiği sağlıyor `PASS`; bilinen & sağlamıyor `FAIL`; bilinmiyor `UNKNOWN`.
- `known_required` modda yalnızca bilinen worker-fit'li assignment'lar seçilebilir; guardrail varsa yalnızca `PASS`.
- Unknown → 0/50/floor/otomatik PASS değildir; unknown aday rapordan silinmez; FAIL ile UNKNOWN ayrı raporlanır.
- `selection_status`: `SELECTED`, `BASE_INFEASIBLE`, `INSUFFICIENT_EVIDENCE`, `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`.
- `legacy_outcome_status`: seçilen crew'un değiştirilmemiş legacy outcome'u (`FEASIBLE/DEGRADED`); seçim yoksa `null` (base infeasible istisnası protokolde açık: legacy outcome `INFEASIBLE`). `selection_status` legacy enum'una eklenmez.
- Negatif varlık/yokluk iddiaları yalnızca complete declared-domain search'te; incomplete search'te `null` ve `optimality_proven=false`.

## Objective

- `legacy-lab-objective-v1`: PR-1'deki tuple aynen.
- `worker-fit-first-lab-v1`: önce worker-fit maksimize (`-w`), eşitse legacy objective'ın tamamı, sonra legacy deterministic tie-break. Yalnızca bilinen worker-fit destek kümesinde tanımlı.
- Yeni balanced/weighted objective veya assurance-first objective yok. Guardrail bir objective değildir; constraint'tir.

## Ölçümler ve analitik teslimat

- 12 benzersiz profil × 17 senaryo = **204** değerlendirme (+ aliaslar).
- Exact trade-off boundary: `best_known_admissible_worker_fit_centi`, `best_known_feasible_worker_fit_centi`, `minimum_worker_regret_for_feasible_centi = B_s - max_{known FEASIBLE} w(c)` (yoksa null; asla negatif değil), `max_absolute_floor_preserving_feasible_centi`, `minimum_relative_tolerance_for_feasible_centi`.
- Metrikler: worker/fit main/total ayrı; `worker_delta_vs_legacy_reference`, `worker_delta_vs_legacy_optimizer`, `worker_regret_vs_best_known`; assurance gap değişimleri; cost/missing cost; worker regressions (legacy reference ve PR-1 optimizer'a göre); selection status dağılımı; evidence coverage.
- Beş DEGRADED→FEASIBLE geçişi için ayrıntı tablosu: legacy worker-fit, PR-1 optimizer worker-fit, best known admissible, best known feasible, observed delta, minimum regret, worker-first outcome, max floor preserving feasible, min tolerance preserving feasible, assurance gaps removed, main-fit delta, total role-fit delta, cost delta. Ek alanlar: `feasible_under_guardrail`, `feasible_with_no_known_worker_regret`, `feasible_without_worker_regression_vs_legacy`, `worker_regression_avoidable_at_same_outcome`.
- `legacy_degradation_avoidable` PR-1 semantiği korunur.
- Pareto: birincil frontier (legacy outcome FEASIBLE>DEGRADED, worker-fit max) exact assignment evreni üzerinden `exact_assignment_pareto_frontier`; ikincil varsa outcome/worker-fit/cost (min) ve yalnız karşılaştırılabilir maliyet; unknown worker-fit/cost dominance dışı ve coverage'da. Profil kazananları üzerinden ayrı `observed_profile_pareto_frontier`. Assurance gap'ler için keyfi sayısal utility yok.
- Sensitivity curves: absolute floor ve tolerance ayrı; X eşik; Y FEASIBLE/17 (selected ve total evren ayrı), worker regression sayısı, worst/median delta, seçim engellenen sayısı; karşılaştırılabilir n. Monotonicity invariant'ları test edilir.
- Tüm 17 senaryo aggregate'e dahil; seçilemeyen senaryolar denominator'dan çıkarılmaz.

## Acceptance / invariant

- Frozen baseline: legacy reference 6/10/1/0; PR-1 optimizer 11/5/1/0; 17/17 complete+optimality; beş transition birebir; legacy API/digest/objective/tie-break/production davranışı değişmez; mevcut 3208 test regresyonu yok.
- 12 profil, 17 senaryo, 204 değerlendirme; alias eşdeğerlikleri (`A(0)=K`, `R(100)=K`, `R(0)=W`).
- Absolute floor artışı admissible küme genişletemez; tolerance artışı admissible küme daraltamaz; sıkı guardrail unknown seçemez.
- Independent small brute-force oracle: winner ve minimum regret exact eşleşmesi; dominated assignment frontier dışı; unknown cost bedava değil; valid FEASIBLE yoksa null.
- Unit/metamorphic/golden testler; `crew_tradeoff` lab-only; default evaluation çıktısı değişmez; trade-off explicit opt-in / ayrı artifact.
- Rapor dili: `worker role-fit regression/improvement`, `assurance gap reduction`, `legacy outcome improvement`, `minimum worker-fit sacrifice`, `unknown evidence`, `policy-induced selection change`; "better model", "higher task quality", "safer crew", "production-ready" yasak. Role-fit limitations notu zorunlu.
- PR-3'e `Decision inputs for policy-v2` bölümü; "önerilen production floor = X" yok; eşik seçimi ürüne bırakılır.
- Non-goals: production integration, `/model advise`, check()/reference_answer()/snapshot/probe değişikliği, 27 Aralık kararının değişmesi, model/provider özel kuralı, yeni benchmark, task quality iddiası.

## Sonuç sonrası disiplin

Grid/profil/senaryo değiştirilmez; başarısız profil saklanmaz; FEASIBLE sayısı en yüksek profil kazanan ilan edilmez; mean fit worst regression'ı örtmez; main-fit kazancı worker kaybının telafisi sayılmaz; sonuçlar exploratory characterization'dır, holdout değildir.
