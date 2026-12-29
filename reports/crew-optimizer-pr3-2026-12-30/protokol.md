# PR-3 protokolü — Independently constructed, protocol-frozen synthetic evaluation suite

**Durum:** Phase A — sonuçlardan önce dondurulmuş protokol (2026-12-30). Bu dosya hiçbir fixture, senaryo dosyası, değerlendirme veya sonuç üretmez; yalnızca Phase B'nin uygulayacağı sözleşmeyi tanımlar.  
**Frozen referanslar:** PR-1 `ebeaf6c`, PR-2 `69ac163`.  
**Suite sürümü:** `synthetic-suite-v1` (`suite_schema_version = synthetic-suite-schema-v1`, `protocol_version = crew-optimizer-pr3-protocol-v1`).  
**Kapsam:** yalnızca lab-only değerlendirme ve evidence framework; production policy veya threshold seçimi değildir.

## 0. Terminoloji ve sınır cümlesi

Bu set raporlarda ve kodda yalnızca şu adla anılır:

> **Independently constructed, protocol-frozen synthetic evaluation suite.**

Bu set **independent holdout değildir**. Tasarım PR-2 sonuçlarını bilen ekip tarafından yapılmıştır; araştırma sorusu PR-2 gözlemlerinden türetilmiştir. Set ne gerçek kullanıcı görevlerindeki başarı olasılığını, ne popülasyon geçerliliğini, ne gerçek model kalitesini, ne kullanıcı tercihlerini, ne production threshold doğrulamasını, ne de assurance kazancının gerçek dünyadaki parasal/karşılık değerini sağlar.

Zorunlu rapor/limitation cümlesi aynen korunur:

> **Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of task success or output quality.**

## 1. Araştırma soruları

1. Bir assurance iyileştirmesi (bir gap'in kaldırılması) hangi yapısal koşullarda worker-fit kaybı gerektirir, hangi koşullarda gerektirmez ve hangi koşullarda mevcut kanıtla belirlenemez?
2. Gap-specific opportunity cost — `same_model_critical_roles` başta olmak üzere — aday/alternatif topolojisi, kritik rol model kimliği, worker-fit girdisi ve kaynak/cost baskısına göre nasıl değişir?
3. PR-2'de gözlenen davranışlar (frozen 5 DEGRADED→FEASIBLE geçişi, 5/5 pozitif exact minimum regret, 0/11 objective-selection gap, geçişlerde kaldırılan gap kodları) farklı yapısal koşullarda hangi girdiler altında tekrarlanır ya da tekrarlanmaz? Bu bir replikasyon iddiası değil, betimsel karşılaştırmadır.
4. Kanıt eksikliği (cost unknown, worker unscored, quota unreadable, reviewer admissibility yok) admissibility, guardrail kararları, denominator'lar ve sonuç sınıflarını nasıl değiştirir? Matched pair'lerde tek bir temel girdi değiştiğinde hangi kanıt states'i değişir?
5. Hangi sorular mevcut sentetik kanıtla cevaplanabilir, hangileri gerçek task-success kalibrasyonu veya ürün risk tercihi gerektirir? Evidence map bu sınırı görünür kılar; öneri veya karar üretmez.

## 2. Frozen baseline ve hard invariant'lar

Frozen PR-2 (17 senaryo) ile yeni suite ayrı raporlanır; 588 sonuç tek başarı oranına indirgenmez. Aşağıdakiler Phase B'de regresyonsuz korunur:

| Invariant | Beklenen |
|---|---:|
| Legacy reference (frozen PR-2) | 6 FEASIBLE / 10 DEGRADED / 1 INFEASIBLE / 0 INVALID |
| PR-1 optimizer / profil `L` | 11 FEASIBLE / 5 DEGRADED / 1 INFEASIBLE / 0 INVALID |
| Frozen senaryo | 17 |
| Complete enumeration + optimality | 17/17 |
| Benzersiz profil | 12 |
| Frozen değerlendirme | 204 |
| Admissible assignment (toplam) | 2056 |
| DEGRADED→FEASIBLE transition | 5 |
| Pozitif exact minimum regret | 5/5 |
| 2500 centi vakası | 2 |
| 4141 centi vakası | 3 |
| L'nin `F_s*`'a ulaştığı seçim | 11/11 |
| Objective-selection gap | 0/11 |
| Unknown worker-fit assignment | 288 |
| Unknown worker-fit içeren senaryo | 4 |
| L vs K seçim farkı | 1 senaryo |

Ek zorunluluk: frozen PR-2'nin **tüm** profil sonuçları, guardrail kararları ve assignment seçimleri mevcut canonical golden çıktılarla karşılaştırılır; yalnız aggregate sayı eşitliği yetmez (iki farklı senaryoda ters yöndeki regresyon aggregate'te gizlenemez). Frozen artifact'lar yeniden üretilerek yeni golden kabul edilmez. Yalnızca timestamp gibi anlamsız metadata canonicalization ile dışarıda bırakılabilir. PR-2 `crew_optimizer.py`/`crew_proposal.py`/`crew_tradeoff.py` production/default yolları ve public API'leri değişmez; `L`, `K` ve legacy reference birbirinin yerine kullanılamaz.

## 3. Kod gerçekleri (Phase A'da doğrulanan)

- `Scenario` alanları: `name`, `description`, `now`, `providers` (her biri `windows`), `web`, `tier`, `held`, `main`, `fallbacks`, `roles`, `fallback_policy`, `handover_stage`, `mid_task_failure`, `capability_mode`, `tags`, `notes`. `roles`/`fallbacks`/`fallback_policy`/`handover_stage` fallback simülasyonu içindir; optimizer/`crew_tradeoff` değerlendirmesi yalnız `listed` snapshot'ını kullanır.
- Model alanları: `name`, `family` (display metadata; `crew_proposal.family()` model id'sinden türetir), `release_date`, `description`, `price` (opsiyonel), `context`, `inputs`, `efforts`, `training`, `synthetic`, `bench` (`aa_intelligence`, `aa_coding_agent`, `terminal_bench`, `design_arena_elo`, `design_arena_categories`). Mevcut `schema._parse_model` yalnız `sim-` ile başlayan modellerde explicit `bench/price/context/inputs` kabul eder; diğer modeller snapshot'tan okunur.
- Provider alanları: `label`, `plan`, `kind` (`subscription`/`metered`/`local`), `monthly_usd`, `pool_usd`, `usage`, `uncertain`, `entitlement`, `windows`, `models`, `allowances`, `unlimited_models`, `tiers`, `efforts`, `local`, `default_model`, `notes`.
- `world(scenario)` global `PROVIDERS`, `plan_table`, `plans`, `roles.PROFILES`, `live_plans`, `pricing.META` üzerine overlay uygular ve `finally` ile geri yükler; dosya/ağ/home yazımı yapmaz. Production modüller `scenario` paketini import etmez; yalnız CLI `openhood scenario` alt komutuna bağlar.
- Worker-fit: `CapabilityFacts.role_score("worker") = weighted(terminal_bench 0.45, aa_coding_agent 0.35, aa_intelligence 0.20) * shrink`, `shrink = 0.60 + 0.40 * coverage`; `coverage < 0.5` ise skor `None`. Coverage 1'de skor ağırlıklı ortalamadır. Skorlar 0–100; objective centi = `int(round(score * 100))`.
- `check()` validation problem'ları serbest metin üretir; **gap kodu üretmez**. Gap kodları `assess_outcome` ve `assess_legacy` içindeki `degraded_reasons` listesidir ve `ASSURANCE_GAP_ORDER` ile eşleşen 12 koddan oluşur. Ayrıntılı kod-doğrulamalı envanter: `reports/crew-optimizer-pr3-2026-12-30/gap-envanteri.md`.
- Kritik roller `assess_legacy`'de `main`, `worker`, `reviewer`'dır; `same_model_critical_roles` seçilen bu roller arasında **aynı model id string'inin** tekrar etmesiyle oluşur (provider farkı sayılmaz; aile eşitliği değildir). Reviewer bağımsızlığı `crew_proposal.family()` ile model id'sinin ilk küçük harf dizisine göre kontrol edilir; provider etkisi yoktur.
- `quota_unreadable` bir `Listed` satır flag'idir: subscription provider'da hiçbir okunabilir (`used_pct` dolu) pencere yoksa true olur. Bir gap kodu değildir. `unknown_cost_roles` ve `unscored_required_roles` objective sayaçlarıdır; `unknown_cost` / `cost_unknown` / `unscored_role` / `quota_unreadable` gap kodu olarak kodda **yoktur**.
- Cost band mekanizması: subscription + allowance satırlarında `month_pct`, metered/local satırlarında `task_usd` provider medyanına göre `free/cheap/mid/expensive/unknown` üretir. Price yoksa `unknown`. Cost band relative olduğundan tek bir price/cap değişimi diğer satırların bandını da değiştirebilir; bu türetilmiş bir sonuçtur, ikinci bir girdi değişikliği sayılmaz.

## 4. Frozen profiller (12 benzersiz, değişiklik yok)

Yeni objective, yeni threshold veya yeni policy grid **yoktur**. 12 benzersiz profil `crew_tradeoff.UNIQUE_PROFILES`'tan aynen alınır; 3 alias (`A(0)=K`, `R(10000)=K`, `R(0)=W`) raporda görünebilir fakat 384 değerlendirmeye sayılmaz ve benzersiz profil semantiği taşımaz. Phase B `crew_tradeoff.analyze_scenario(..., profiles=UNIQUE_PROFILES)` kullanır.

| ID | Label (code) | Evidence | Guardrail | Objective | `profile_digest` (sha256) |
|---|---|---|---|---|---|
| `L` | legacy (legacy evidence, no guardrail, legacy objective) | legacy | none | `legacy-lab-objective-v1` | `d05457e95f74605d85fcdedd915abe57b6049516e01fde090be9d8613c8da862` |
| `K` | known_only (known_required, no guardrail, legacy objective) | known_required | none | `legacy-lab-objective-v1` | `397ee214343fab557621fa8472baaa95253134e72a711a906903a8a6c4f05f9f` |
| `W` | worker_fit_first (known_required, no guardrail, worker-fit-first) | known_required | none | `worker-fit-first-lab-v1` | `38afc8a63efee69ba6d7f0c3e9027d70f1e80dd4df81298c78354b1208a74173` |
| `A(2000)` | absolute floor 2000 centi (20 fit points) | known_required | absolute 2000 | `legacy-lab-objective-v1` | `587871e54d453959caa62e9dca558aa2be7163bc71d3d0e2b89a0542e1f60418` |
| `A(4000)` | absolute floor 4000 centi (40 fit points) | known_required | absolute 4000 | `legacy-lab-objective-v1` | `a3677487f5c8130a5f186b317a14290e3951abf12b9339981098fda9ce59a3af` |
| `A(6000)` | absolute floor 6000 centi (60 fit points) | known_required | absolute 6000 | `legacy-lab-objective-v1` | `c5d4de60015bfa1427f33c6c9684b6bcd28aed1b552ceec7c0392337ba021329` |
| `A(8000)` | absolute floor 8000 centi (80 fit points) | known_required | absolute 8000 | `legacy-lab-objective-v1` | `ba14cff787164d77fb73228cca1807fd6178327a98fe50008560505df9a255f2` |
| `A(10000)` | absolute floor 10000 centi (100 fit points) | known_required | absolute 10000 | `legacy-lab-objective-v1` | `f6f6dae45d0e191be2eb068e0c67263bbc9d4b819d8c04d3453f96d64c0dc943` |
| `R(2000)` | relative tolerance 2000 centi (20 fit points) | known_required | relative 2000 | `legacy-lab-objective-v1` | `4a2565cebb192082fe65de4900e56aee57f55ed07b2ca97459abb6eb55523547` |
| `R(4000)` | relative tolerance 4000 centi (40 fit points) | known_required | relative 4000 | `legacy-lab-objective-v1` | `13c6e1538d85e7bdf93173129bd89ca33f55572f4c1fcf2b54c91accce53d2a9` |
| `R(6000)` | relative tolerance 6000 centi (60 fit points) | known_required | relative 6000 | `legacy-lab-objective-v1` | `444627c624d52d6dd1b60dc21d48efe246fef390c3e6b97345cd4b944cec4bb8` |
| `R(8000)` | relative tolerance 8000 centi (80 fit points) | known_required | relative 8000 | `legacy-lab-objective-v1` | `86f5570f1a6aad1458cb0d8cb4c1bf572e4a2180cc684c97bfabdfad1132bb4f` |

Digest algoritması: `profile_digest(profile)` = `sha256(json.dumps(_profile_payload(profile), sort_keys=True, separators=(",", ":")))`. Phase B'de bu 12 digest birebir doğrulanır; herhangi bir fark `profile_definition_drift > 0` demektir ve acceptance blocker'dır.

## 5. Senaryo üretim kuralları ve suite mimarisi

### 5.1 Üretim yöntemi

- Deterministic, parametrik ve **explicit manifest**; rastgele örnekleme yok, seed yok.
- İki kaynak template: `factorial-template-v1` (24 hücre) ve `pair-template-E1-v1` … `pair-template-E4-v1` (4 matched pair / 8 senaryo). Template'ler frozen input tanımlarıdır; manifest bu template'lerden deterministik olarak türetilir ve repo'ya explicit olarak yazılır. Manifest yeniden üretildiğinde hash aynı olmalıdır.
- Seviyeler yalnız **girdi** üzerinden tanımlanır: aday satırların model id/family ilişkisi, documented bench vektörleri, fiyat listesi/bant girdisi, pencere kullanımı, subscription allowance, provider model listesi. Hiçbir seviye beklenen çıktı, gap oluşması, BLOCKED sonucu veya seçilecek assignment üzerinden tanımlanmaz.
- PR-2 regret değerleri (`2500`, `4141`, `4000` centi) fixture girdisi yapılmaz; worker-fit seviyeleri bu değerlerin etrafına yerleştirilmez.
- Frozen 17 senaryo kopyalanmaz, yeniden adlandırılmaz, model isimleri değiştirilerek türetilmez. Production provider/model kayıtları kullanılmaz.
- Monkeypatch, sahte optimizer çıktısı, elle gap enjeksiyonu, solver sonucu override'ı, gerçek `check()` dışında validity veya sahte `optimality_proven` yoktur. Tüm evidence durumları gerçek desteklenen girdi alanlarından doğar (price yok, bench yok/değişik, windows yok, model family/bench seçimi).
- Bütün senaryolarda `capability_mode = "synthetic"`, `web = false`, `held = []`, `handover_stage = "none"`, `fallbacks = {}`, `roles = {}`, `fallback_policy = {}`, sabit `now = "2026-12-30T12:00:00Z"`.

### 5.2 Sentetik model/provider namespace — kod sınırı ve Phase B çözümü

Mevcut lab loader'da `SYNTHETIC_PREFIX = "sim-"`; explicit bench yalnız `sim-*` modellerde kabul edilir. Ancak `crew_proposal.family()` model id'sinin ilk küçük harf dizisini alır; tüm `sim-*` modellerin ailesi `"sim"` olur. Bu nedenle yalnız `sim-*` ile bağımsız reviewer family'si üretilemez ve tüm geçerli crew'lar `reviewer_not_independent` gap'iyle DEGRADED'e zorlanır. Bu, PR-3 synthetic suite'in ayırt edici evidence eksenlerini (reviewer admissibility, shared/distinct ile birlikte FEASIBLE/DEGRADED) gerçek domainde kuramaz.

Phase B çözümü (yeni lab-only, production'a dokunmaz): `openhood.scenario.synthetic` paketi kendi frozen manifest'inden `ModelSpec`/`ProviderProfile`/`Scenario` nesnelerini doğrudan materialize eder; model id'leri farklı harf aileleri taşıyabilen yeni sentetik namespace'dedir (`solaris-*`, `vega-*`, `orion-*`, `aster-*`, `brine-*`, `wren-*`, `cinder-*`, `yarrow-*`, `dusk-*`, `zephyr-*`) ve `ModelSpec(synthetic=True, bench_source="synthetic-scenario", evidence=(...))` olarak işaretlenir. `compile_capabilities` bu modelleri `synthetic-scenario` kaynağıyla kabul eder. Provider id'leri `syn-*`/`px-*` olup `REAL_PROVIDER_IDS`, `PROVIDERS`, mevcut `models.toml` ve snapshot modelleriyle çakışmaz; default `load_models`/`load_scenarios`/`list_scenarios` bunları görmez. Production PROVIDERS/UI, schema kuralları veya capability snapshot değiştirilmez.

### 5.3 Factorial model ve provider girdileri

Tüm factorial modelleri: `context = 200000`, `inputs = ["text", "image"]`, `efforts = ["low", "medium", "high"]`, `training = false`, `design_arena_elo = 1330.0`, `design_arena_categories = 10`, synthetic provenance (`source = synthetic-protocol-v1`, not verified third-party data). Tek provider: `synlab-meter`, `kind = "metered"`, `plan = "synth"`, `usage = "metered"`, `windows = []`, `efforts = []`, `allowances = {}`.

Bench vektörleri `(aa_intelligence, aa_coding_agent, terminal_bench)`:

| Model ID (family = ilk harf dizisi) | Vektör | Not |
|---|---|---|
| `solaris-main-1` | `(55.0, 55.0, 50.0)` | designated main (distinct), baseline main fit 54.00, core 52.75 |
| `solaris-shared-low` | `(55.0, 55.0, 50.0)` | shared identity, worker-fit lower |
| `solaris-shared-high` | `(59.75, 34.75, 74.75)` | shared identity, worker-fit higher; main fit ve core lower ile aynı (54.00, 52.75) |
| `solaris-worker-low` | `(55.0, 55.0, 50.0)` | distinct worker, worker-fit lower (52.75) |
| `solaris-worker-high` | `(59.75, 34.75, 74.75)` | distinct worker, worker-fit higher (57.75) |
| `solaris-worker-alt` | `(55.0, 40.0, 62.0)` | worker alternative row; worker fit 52.90, main fit 51.15, core 49.90 |
| `vega-review` | `(55.0, 55.0, 45.0)` | independent reviewer family; reviewer fit 51.50, core 50.50 |
| `orion-review` | `(55.0, 52.0, 50.0)` | other-critical-role (reviewer) alternative; reviewer fit 51.90, core 51.10 |

Bu vektörlerin türetilmiş skorları yukarıdaki notlardadır; hiçbiri 2500/4141/4000 centi regret değerlerine göre seçilmemiştir. Worker-fit `lower`/`higher` seviyeleri `solaris-worker-low/high` ve `solaris-shared-low/high` documented bench girdileriyle tanımlanır (`lower` worker role-fit 52.75, `higher` 57.75; fark 500 centi).

Fiyatlar (loose baseline): `solaris-main-1` = `(2.0, 0.2, 10.0)`; `solaris-shared-low/high`, `solaris-worker-low/high`, `solaris-worker-alt`, `vega-review`, `orion-review` = `(1.0, 0.1, 4.0)`. Resource constrained: **designated worker model satırının** fiyatı `(5.0, 0.5, 25.0)` olur (designated worker = shared hücrelerde `solaris-shared-*`, distinct hücrelerde `solaris-worker-*`); diğer satırlar değişmez. Bu, mevcut cost-band mekanizmasına daraltılmış cost girdisidir; BLOCKED garantisi değildir. Shared hücrelerde aynı satır main adayıdır; bu nedenle main satırının cost bandı da türetilmiş olarak değişebilir ve manifestte `interaction_notes` olarak kaydedilir.

### 5.4 Factorial eksen tanımları (girdi-tarafı)

| Eksen | Seviye | Girdi tanımı |
|---|---|---|
| `candidate_topology` | `narrow` | Pool yalnız designated critical aday satırlarıdır (shared'da shared model + reviewer; distinct'te main + worker + reviewer). Ek alternatif model satırı yok. |
| | `worker_alternative` | Pools'a `solaris-worker-alt` satırı eklenir (aynı `solaris` ailesi, worker role-fit alternative'ı; main/reviewer adayı değil). |
| | `other_critical_alternative` | Pools'a `orion-review` satırı eklenir (bağımsız `orion` ailesi, reviewer role alternative'ı; worker değildir). |
| `critical_role_identity` | `shared` | Manifest designated adayları: `main_candidate == worker_candidate` (aynı model id; `solaris-shared-low` veya `solaris-shared-high`); reviewer `vega-review`. Model aile ilişkileri shared/distinct arasında sabit tutulur (main/worker family `solaris`, reviewer family farklı). |
| | `distinct` | Manifest designated adayları: `main_candidate = solaris-main-1`, `worker_candidate = solaris-worker-low|high`, `reviewer_candidate = vega-review`; üç ayrı model id. |
| `worker_fit_input` | `lower` | Designated worker modelin documented bench vektörü `(55.0, 55.0, 50.0)` (worker role-fit 52.75). |
| | `higher` | Designated worker modelin documented bench vektörü `(59.75, 34.75, 74.75)` (worker role-fit 57.75; main fit ve core sabit). |
| `resource_pressure` | `loose` | Designated worker satırı baseline fiyat `(1.0, 0.1, 4.0)`. |
| | `constrained` | Designated worker satırı fiyatı `(5.0, 0.5, 25.0)` (aynı model/bench/provider; yalnız price girdisi değişir). |

Not: Hiçbir seviye "`same_model_critical_roles` üretir", "FEASIBLE olur" veya "BLOCKED olur" diye tanımlanmaz. Shared yalnız designated adayların model id ilişkisidir; alternatif satırlar veya reviewer omission gibi girdi durumları çıktıyı değiştirebilir. Constrained yalnız fiyat girdisini daraltır. Higher yalnız worker'ın documented skor girdisini yükseltir; worker'ın seçilmesini garanti etmez.

### 5.5 24 factorial hücresi (explicit ID ve eksen değerleri)

Tüm 24 hücre aynı provider/model/provider kurallarını kullanır; yalnız aşağıdaki eksen girdileri ve onlardan türeyen model listesi/fiyatı değişir.

| # | Scenario ID | Topology | Identity | Worker-fit | Resource | Designated main | Designated worker | Reviewer | Extra row |
|---:|---|---|---|---|---|---|---|---|---|
| 1 | `syn-f01-nar-shd-low-loose` | narrow | shared | lower | loose | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | - |
| 2 | `syn-f02-nar-shd-low-constr` | narrow | shared | lower | constrained | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | - |
| 3 | `syn-f03-nar-shd-high-loose` | narrow | shared | higher | loose | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | - |
| 4 | `syn-f04-nar-shd-high-constr` | narrow | shared | higher | constrained | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | - |
| 5 | `syn-f05-nar-dst-low-loose` | narrow | distinct | lower | loose | `solaris-main-1` | `solaris-worker-low` | `vega-review` | - |
| 6 | `syn-f06-nar-dst-low-constr` | narrow | distinct | lower | constrained | `solaris-main-1` | `solaris-worker-low` | `vega-review` | - |
| 7 | `syn-f07-nar-dst-high-loose` | narrow | distinct | higher | loose | `solaris-main-1` | `solaris-worker-high` | `vega-review` | - |
| 8 | `syn-f08-nar-dst-high-constr` | narrow | distinct | higher | constrained | `solaris-main-1` | `solaris-worker-high` | `vega-review` | - |
| 9 | `syn-f09-walt-shd-low-loose` | worker_alternative | shared | lower | loose | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | `solaris-worker-alt` |
| 10 | `syn-f10-walt-shd-low-constr` | worker_alternative | shared | lower | constrained | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | `solaris-worker-alt` |
| 11 | `syn-f11-walt-shd-high-loose` | worker_alternative | shared | higher | loose | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | `solaris-worker-alt` |
| 12 | `syn-f12-walt-shd-high-constr` | worker_alternative | shared | higher | constrained | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | `solaris-worker-alt` |
| 13 | `syn-f13-walt-dst-low-loose` | worker_alternative | distinct | lower | loose | `solaris-main-1` | `solaris-worker-low` | `vega-review` | `solaris-worker-alt` |
| 14 | `syn-f14-walt-dst-low-constr` | worker_alternative | distinct | lower | constrained | `solaris-main-1` | `solaris-worker-low` | `vega-review` | `solaris-worker-alt` |
| 15 | `syn-f15-walt-dst-high-loose` | worker_alternative | distinct | higher | loose | `solaris-main-1` | `solaris-worker-high` | `vega-review` | `solaris-worker-alt` |
| 16 | `syn-f16-walt-dst-high-constr` | worker_alternative | distinct | higher | constrained | `solaris-main-1` | `solaris-worker-high` | `vega-review` | `solaris-worker-alt` |
| 17 | `syn-f17-calt-shd-low-loose` | other_critical_alternative | shared | lower | loose | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | `orion-review` |
| 18 | `syn-f18-calt-shd-low-constr` | other_critical_alternative | shared | lower | constrained | `solaris-shared-low` | `solaris-shared-low` | `vega-review` | `orion-review` |
| 19 | `syn-f19-calt-shd-high-loose` | other_critical_alternative | shared | higher | loose | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | `orion-review` |
| 20 | `syn-f20-calt-shd-high-constr` | other_critical_alternative | shared | higher | constrained | `solaris-shared-high` | `solaris-shared-high` | `vega-review` | `orion-review` |
| 21 | `syn-f21-calt-dst-low-loose` | other_critical_alternative | distinct | lower | loose | `solaris-main-1` | `solaris-worker-low` | `vega-review` | `orion-review` |
| 22 | `syn-f22-calt-dst-low-constr` | other_critical_alternative | distinct | lower | constrained | `solaris-main-1` | `solaris-worker-low` | `vega-review` | `orion-review` |
| 23 | `syn-f23-calt-dst-high-loose` | other_critical_alternative | distinct | higher | loose | `solaris-main-1` | `solaris-worker-high` | `vega-review` | `orion-review` |
| 24 | `syn-f24-calt-dst-high-constr` | other_critical_alternative | distinct | higher | constrained | `solaris-main-1` | `solaris-worker-high` | `vega-review` | `orion-review` |

### 5.6 Evidence matched pairs (8 senaryo: E1–E4)

Her çiftin kendi **pair base** template'i vardır; böylece control'ler birbirinin veya factorial hücrelerinin kopyası olmaz. Tüm pair base'lerde: designated critical roller **distinct** (main/worker/reviewer ayrı model id; main/worker aynı family, reviewer farklı independent family), topology `narrow` (pool = designated main + worker + reviewer), worker-fit pair-specific documented değerdir, tüm modeller `context=200000`, `inputs=["text","image"]`, `efforts=["low","medium","high"]`, `training=false`, `design_arena_elo=1330.0`, `design_arena_categories=10`. Pair base'lerde worker adayları designated ve diğer iki satırdan rol-fit olarak düşük tutulmaz; aşağıdaki vektörler explicit'tir.

**E1 — cost known / cost unknown** (`syn-e1-control`, `syn-e1-intervention`)
- Provider: tek `px-e1-meter`, `kind=metered`, `windows=[]`.
- Modeller: `aster-main` `(58.0, 58.0, 48.0)`, `aster-worker` `(52.0, 52.0, 54.0)`, `vela-review` `(54.0, 56.0, 44.0)`.
- Control fiyatları: main `(2.0, 0.2, 10.0)`, worker `(1.0, 0.1, 4.0)`, reviewer `(0.8, 0.08, 3.0)`; tüm satırlarda cost bilinir.
- Intervention: yalnız `aster-worker` model spec'inden `price` alanı kaldırılır (diğer tüm alanlar aynı). Bu satırda cost band `unknown` olur; relative median nedeniyle diğer satırların türetilmiş bandı değişebilir, manifest bunu `derived_effects` olarak kaydeder.
- Evidence state: control `cost_known=true` (designated worker dahil), intervention `cost_known=false` (designated worker).

**E2 — worker scored / worker unscored** (`syn-e2-control`, `syn-e2-intervention`)
- Provider: tek `px-e2-sub`, `kind=subscription`, plan `synth`, windows `5 saat`/`hafta`/`ay` (`span=5h/7d/30d`, `share=0.20/0.50/1.00`), scenario windows `used_pct=10.0` (`resets_in` sabit pozitif), allowances main 200 / worker 100 / reviewer 100.
- Modeller: `brine-main` `(56.0, 56.0, 50.0)`, `brine-worker` `(50.0, 50.0, 56.0)`, `wren-review` `(52.0, 54.0, 44.0)`; fiyatlar `(1.0, 0.1, 4.0)`.
- Control: üç modelde bench bloğu dolu. Intervention: yalnız `brine-worker` model spec'inin `bench` bloğu kaldırılır; model snapshot'ta yoktur, capability facts yoktur, `core_score` ve tüm `role_scores` `null` olur.
- Evidence state: control `worker_scored=true`; intervention `worker_scored=false` (worker fit unknown; diğer satırlar scored).

**E3 — quota readable / quota unreadable** (`syn-e3-control`, `syn-e3-intervention`)
- Provider'lar: `px-e3-meter` (`kind=metered`, `windows=[]`) main + reviewer; `px-e3-sub` (`kind=subscription`, plan `synth`, `5 saat`/`hafta`/`ay`, allowances worker 120) worker.
- Modeller: `cinder-main` `(57.0, 57.0, 49.0)` + `yarrow-review` `(53.0, 55.0, 43.0)` meter üzerinde; `cinder-worker` `(51.0, 51.0, 53.0)` sub üzerinde. Fiyatlar `(1.0, 0.1, 4.0)`.
- Control: `px-e3-sub` scenario windows üç pencere `used_pct=10.0` (okunabilir). Intervention: yalnız `px-e3-sub` scenario `windows` listesi boş `[]` yapılır; provider profile windows tanımı aynı kalır. Bu provider'daki satırlar `quota_unreadable=true` olur; okunabilir penceresi olmayan subscription'da quota state `unreadable` olur. Quota bir gap kodu değildir; check fallback zorunluluğunu ve worker cost kuralını etkileyen bir evidence flag'idir.
- Evidence state: control `quota_readable=true`; intervention `quota_readable=false` (designated worker satırı `quota_unreadable=true`).

**E4 — reviewer admissible / reviewer inadmissible** (`syn-e4-control`, `syn-e4-intervention`)
- **Astra brifindeki "reviewer unavailable" doğal olarak role-refused ile kurulamaz:** rol refusal kodları (`training`, `not_included`, `exhausted`) rol-bağımsızdır (designer image, researcher web hariç) ve yalnız reviewer'ı refusal'a sokmak main/worker'ı da refusal'a sokar; bu base-infeasible üretir. Bu nedenle E4, desteklenen evidence ekseniyle değiştirilmiştir: **reviewer-admissible candidate present/absent** — `check()`'in belgelenmiş capability/family admissibility kuralına göre geçerli bağımsız reviewer adayı olup olmaması. Bu, doğal olarak `missing_reviewer` omission yolunu ve reviewer capability evidence'ını temsil eder; monkeypatch veya sahte gap enjeksiyonu yoktur.
- Provider: tek `px-e4-sub`, subscription, readable windows `10.0`; allowances main 200 / worker 100 / reviewer 100.
- Modeller: `dusk-main` `(58.0, 56.0, 48.0)`, `dusk-worker` `(48.0, 49.0, 55.0)`, `zephyr-review`.
- Control `zephyr-review` bench `(53.0, 56.0, 45.0)` (core 51.05 ≥ worker_core − 12; bağımsız family `zephyr`). Intervention: yalnız `zephyr-review` bench bloğu `(20.0, 20.0, 20.0)` yapılır (core 20.0 < worker_core − 12); model id/family/adımlar fiyat/windows/allowances/main/worker aynı kalır. Bu durumda bağımsız family'deki tek aday capability floor'un altında kalır ve `_reviewer_possible` false olur; omitted reviewer `missing_reviewer` assessment'ına yol açar.
- Evidence state: control `reviewer_admissible=true`; intervention `reviewer_admissible=false`. Diğer evidence durumları (cost known, worker scored, quota readable) her iki tarafta da aynıdır.

Pair base'lerin model vektörleri/provider düzenleri factorial hücrelerinden farklıdır; böylece 8 pair senaryosu 24 factorial hücresinin veya birbirinin yapısal kopyası olmaz.

| # | Scenario ID | Pair | Role | Evidence axis / state | Template | `changed_input_path` |
|---:|---|---|---|---|---|---|
| 25 | `syn-e1-control` | E1 | control | `cost_known=true` | `pair-template-E1-v1` | `models.aster-worker.price` |
| 26 | `syn-e1-intervention` | E1 | intervention | `cost_known=false` | `pair-template-E1-v1` | `models.aster-worker.price` |
| 27 | `syn-e2-control` | E2 | control | `worker_scored=true` | `pair-template-E2-v1` | `models.brine-worker.bench` |
| 28 | `syn-e2-intervention` | E2 | intervention | `worker_scored=false` | `pair-template-E2-v1` | `models.brine-worker.bench` |
| 29 | `syn-e3-control` | E3 | control | `quota_readable=true` | `pair-template-E3-v1` | `scenario.providers.px-e3-sub.windows` |
| 30 | `syn-e3-intervention` | E3 | intervention | `quota_readable=false` | `pair-template-E3-v1` | `scenario.providers.px-e3-sub.windows` |
| 31 | `syn-e4-control` | E4 | control | `reviewer_admissible=true` | `pair-template-E4-v1` | `models.zephyr-review.bench` |
| 32 | `syn-e4-intervention` | E4 | intervention | `reviewer_admissible=false` | `pair-template-E4-v1` | `models.zephyr-review.bench` |

### 5.7 Matched-pair minimal-change kuralı

Her çift için manifest `matched_pair: {pair_id, role: control|intervention, counterpart_id, changed_input_path, atomic_change_scope}` taşır. Kural:

- Control ve intervention tüm evaluation-relevant alanlarda aynıdır; yalnız `changed_input_path` ile belirtilen tek atomic evidence girdisi farklıdır:
  - E1: `models.<worker>.price` (present ↔ absent);
  - E2: `models.<worker>.bench` (present ↔ absent; alt sinyaller atomic bloktur);
  - E3: `scenario.providers.<sub>.windows` (okunabilir pencere listesi ↔ boş liste);
  - E4: `models.<reviewer>.bench` (capability floor üstü vektör ↔ altı vektör; atomic blok).
- `description`, `name`, `tags`, `notes` kozmetik metadata dışıdır; structural fingerprint karşılaştırmasında dışarıda bırakılır.
- Pair testi: normalize edilmiş input objelerinde farklı alan yolları tam olarak `[changed_input_path]` olmalı; `changed_input_path` çıkarıldığında iki tarafın canonical fingerprint'i eşit olmalıdır.
- Türetilmiş alanlar (ör. cost band medyanı, reviewer_possible, quota_unreadable, listed rows) manifestte "derived" olarak işaretlenir; bunların değişmesi minimal-change ihlali sayılmaz, ancak ayrıca raporlanır.
- E2/E4 bench bloğu değişimi modelin tüm rol skorlarını etkiler; bu modelin role-specific skorlarının ayrı ayrı enjekte edilmesi kabul edilmez.

## 6. Manifest ve fingerprint alanları

Her senaryo manifest kaydı en az şu alanları taşır (Astra zorunlulukları + provenance):

| Alan | İçerik |
|---|---|
| `scenario_id` | `syn-f01…syn-f24`, `syn-e1-control`…`syn-e4-intervention`; 32/32 benzersiz. |
| `suite_id` / `suite_version` / `suite_schema_version` | `synthetic-suite-v1` / `synthetic-suite-schema-v1`. |
| `scenario_family` | `factorial` veya `evidence_pair`. |
| `axis_values` | factorial'de 4 eksen (`candidate_topology`, `critical_role_identity`, `worker_fit_input`, `resource_pressure`); pair'de `pair_id`, `role`, `evidence_axis`, `evidence_state`. |
| `source_template_id` | `factorial-template-v1`, `pair-template-E1-v1`…`E4-v1`. |
| `declared_candidates` | `main_candidate`, `worker_candidate`, `reviewer_candidate` model id'leri; `critical_identity_relation` (`same_id`/`distinct_ids`). |
| `models` | Explicit model spec: id, family (derived), bench/vektör, price (varsa/absent), context, inputs, efforts, design arena, synthetic=true, `bench_source="synthetic-scenario"`, synthetic provenance. |
| `providers` | Explicit provider spec: lab id, kind, plan, usage, windows (profile + scenario kullanımı), allowances, models listesi, efforts; provider/model rollerinin explicit girdileri. |
| `evidence_availability` | Girdiden türetilen durum: `cost_known`, `worker_scored`, `quota_readable`, `reviewer_admissible`; pair'lerde declared input-side state. |
| `matched_pair` | Pair ID, role, counterpart, `changed_input_path`, `atomic_change_scope`, `derived_effects` notu; factorial'de `null`. |
| `interaction_notes` | Shared identity/resource veya topology etkileşimleri (ör. shared satırda price→main cost band) açıkça yazılır. |
| `input_fingerprint` | Kanonik full scenario input JSON (cosmetic description/notes/tags hariç, sabit now dahil) sha256. |
| `structural_fingerprint` | Kozmetik id/etiket/kullanıcı metni çıkarılıp model id eşitlik/aile ilişkileri ve provider/model rolleri normalize edilmiş canonical input sha256. Frozen 17 ve yeni suite karşılaştırmaları bu fingerprint ile yapılır. |
| `synthetic_provenance` | `source="synthetic-protocol-v1"`, `no_production_records=true`, `no_frozen_scenario_copy=true`, `regret_values_not_inputs=true`, `generator_version="synthetic-suite-v1"`, `protocol_version`. |

Suite düzeyinde manifest ayrıca: `suite_id`, `suite_schema_version`, `protocol_version`, `protocol_commit` (Phase B freeze commit; rapor öncesi doldurulur), `scenario_count=32`, `scenario_ids` (sıralı 32), `main_factorial_cells=24`, `matched_pair_count=4`, `evidence_scenario_count=8`, `templates`, `profile_definitions` (12 `profile_digest`), `manifest_sha256`, `result_fingerprint` (evaluation sonrası), `created_at` (sabit metadata, canonical dışı) taşır.

Structural fingerprint normalizasyonu: model id'leri, kanonik model spec imzalarına (bench/price/context/inputs/design) göre sıralanıp eşit spec'lerde id ilişki sınıflarına göre deterministik yeniden adlandırılır; böylece yalnız isim değişikliği fingerprint'i değiştirmez, ancak model eşitliği/aile ilişkisi korunur. Provider id'leri provider spec + satır model sınıfları sırasına göre normalize edilir. Kozmetik `name/description/label/notes/tags/release_date/description` alanları dışarıda bırakılır.

## 7. Bağımsızlık, leakage ve benzerlik kuralları

1. Frozen 17 senaryo kopyalanamaz, rename edilemez, model adları değiştirilerek türetilemez; yeni suite ID'leri farklıdır.
2. Production provider veya model kayıtları yeni fixture'larda kullanılamaz (`PROVIDERS`, real provider id'leri, snapshot modelleri, mevcut lab `models.toml` real-named/sim-* kayıtları kullanılmaz).
3. Canonical `structural_fingerprint` karşılaştırması yapılır; ID, açıklama ve kozmetik model isimleri çıkarıldıktan sonra yapısal eşdeğerlik kontrol edilir.
4. Frozen suite ile **zero exact structural duplicate** zorunludur; yeni suite içinde de exact structural duplicate 0'dır (matched pair'ler farklıdır, pair control'leri birbirinin kopyası değildir).
5. Zero structural similarity gerçekçi veya gerekli değildir; ölçülen yapısal yakınlıklar (ör. ortak family/vector/provider style) raporda betimsel olarak raporlanır. Yeniden adlandırılmış eski fixture bağımsız kanıt sayılmaz.
6. Yeni suite içindeki bilinçli matched pair ilişkileri manifestte açıkça listelenir (`matched_pair`).
7. PR-2'nin ölçülen regret değerleri (`2500`, `4141`, `4000`) generator girdisi olamaz; fixture seviyeleri bu değerlerin etrafına yerleştirilmez.
8. Bu suite "Independently constructed, protocol-frozen synthetic evaluation suite" olarak adlandırılır; "independent holdout", "out-of-sample", "population sample" denemez.

## 8. Karşılaştırma kuralları ve denominator disiplini

Her delta/karşılaştırma kaydı aşağıdaki alanların tamamını açıkça taşır; `−6 FEASIBLE` gibi tek başına satır yasaktır:

- `target`: hedef profil veya metrik; `reference`: explicit referans; `reference_type` bunlardan biri olmalıdır:
  - `legacy_reference` = değişmemiş `reference_answer` değerlendirmesi (profil değildir);
  - `profile:L` = legacy evidence + no guardrail + legacy objective (PR-1 optimizer eşdeğeri);
  - `profile:K` = known_required + no guardrail + legacy objective;
  - diğer profil id'si.
  `L`, `K` ve `legacy_reference` birbirinin yerine kullanılamaz; rapor her satırda hangisi olduğunu yazar.
- `suite`: `frozen-pr2-17` veya `synthetic-suite-v1`; suite'ler birleştirilmez, 588 tek başarı oranına çevrilmez. Frozen sonuçlar yalnız baseline verification olarak raporlanır; yeni 384 ayrı raporlanır. Frozen gözlemlerle karşılaştırma descriptive'dir ve farklı suite/scenario olduğu belirtilir.
- `scenario_set`: explicit senaryo listesi veya filtre tanımı (ör. tüm 32, factorial 24, tek matched pair, eligible subset).
- `eligible_denominator`: payda tanımı ve sayısı; `exclusions`: her dışlama nedeni ve sayısı (asla sessiz çıkarma yok).
- `direction`: `higher_better`, `lower_better` veya `neutral`; `unit`: scenario/evaluation/assignment/centi/cost_rank_sum/count.
- Delta = `target - reference` (işaretli); yön ve birim açıkça yazılır; mümkünse hem mutlak sayı hem oran; `null` asla 0 değildir.

**Blocked/base-infeasible kuralları:**

- `BASE_INFEASIBLE`: declared domainde complete search ile hiçbir legacy-check-valid assignment yoksa; seçim yoktur, worker-fit değeri yoktur, comparable denominator'dan çıkarılır, ayrı `base_infeasible` satırında sayılır; optimality alanı `NOT_APPLICABLE` olur (sahte PASS/true üretilmez). PR-2'deki 16/17 gibi payda durumları bu semantikle açıklanır.
- `INSUFFICIENT_EVIDENCE` (K/W/known_required/guardrail profilleri): known worker-fit admissible assignment yok; `evidence_blocked` olarak ayrı sayılır; seçim başarısı sayılmaz; scenario denominator'ında kalır; comparable worker-fit denominator'ından çıkarılır ve nedeni yazılır.
- `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`: guardrail hiçbir bilinen assignment'ı PASS etmiyor; `guardrail_blocked` ayrı sayılır; seçilemeyen senaryo "regressionsız başarılı seçim" sayılmaz.
- Incomplete search (`search_complete=false`) varsa `unresolved_incomplete` ayrı sayılır; exact iddia yok; PR-3 primary acceptance'da tüm 32 senaryoda complete enumeration hedeflenir; tamamlanamayan senaryo varsa sonuç exact diye sunulmaz.
- Guardrail bloklaması seçim başarısızlığı değil, `guardrail_blocked` nedeniyle ayrı raporlanan bir durumdur.

**Unknown/null semantiği:**

- `null` = absent/bilinmiyor/uygulanamaz; asla 0, free, floor, boş küme, PASS veya FAIL değildir.
- Worker-fit unknown → 0 veya floor sayılmaz; strict guardrail UNKNOWN → PASS/FAIL değildir; unknown adaylar silinmez, `unknown_worker_fit` sayısı ve denominator dışı gerekçesi yazılır.
- Cost unknown → free değildir; `unknown_cost_roles` / `cost_comparable` / cost unknown ayrı sayılır.
- `quota_unreadable` bilinmeyen quota değildir; `quota_readable=false` durumu ayrı raporlanır.
- Eksik enumeration exact sonuç diye sunulmaz; exact iddia yalnız complete search'te.

## 9. Metrik tanımları — Layer A / B / C evidence framework

### 9.1 Layer A — Gözlenen sonuçlar (profil başına ayrı)

Her 12 benzersiz profil için `synthetic-suite-v1` üzerinde ayrı ayrı raporlanır; profiller arası birleşik skor/ranking üretilmez:

- **Outcome counts:** tüm outcome kategorileri (`FEASIBLE`, `DEGRADED`, `INFEASIBLE`, `INVALID` legacy outcome; ayrıca profile selection status'ları `SELECTED`, `BASE_INFEASIBLE`, `INSUFFICIENT_EVIDENCE`, `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`, `null`/incomplete). Seçilen outcome FEASIBLE/DEGRADED sayıları ayrı; base infeasible ve blocked sayıları ayrı.
- **Selection blocked:** mutlak sayı ve neden dağılımı (evidence vs guardrail vs base infeasible).
- **FEASIBLE transitions / DEGRADED transitions:** explicit referans profiline göre (`reference_type` ve `reference_id` yazılır); outcome geçiş yönü belirtilir; population `scenario_set` ve eligible denominator verilir.
- **Worker-fit regret:** exact ve best-known ayrımı yapılır; `best_known_admissible_worker_fit_centi - selected.worker_fit_centi`; selected yoksa veya worker-fit unknown ise `null`; search incomplete ise `best_known` etiketi, exact denmez. PR-2 `minimum_worker_regret_for_feasible_centi` tanımı aynen korunur ancak PR-3 raporu bunu gap-specific opportunity cost ile karıştırmaz.
- **Positive regret count / zero-regret count:** geçerli denominator açıkça tanımlanır: seçim yapılan, selected worker-fit known ve best-known boundary known senaryolar; unknown/blocked/base-infeasible dışlanır ve sayısı yazılır.
- **Worker-fit unknown:** ayrı sayı (selection'da unknown worker fit taşıyan assignment/selection); 0 sayılmaz.
- **Gap removed / introduced:** explicit referansa göre gap kodu bazında; `G(a) \ G(ref)` introduced, `G(ref) \ G(a)` removed; assignment-level gap set farkı; kodlar `ASSURANCE_GAP_ORDER`'da sıralı ve canonical.
- **Gap substitution:** önceki ve sonraki gap kümeleri çifti olarak raporlanır (removed + added aynı karşılaştırmada); tek bir severity puanına indirgenmez.
- **Cost delta:** yalnız iki taraf da `cost_comparable` ise; `cost_rank_sum` farkı işaretli; birim açık. Cost unknown ayrı sayı; incomparable cost ayrı.
- **Guardrail decisions:** PASS / FAIL / UNKNOWN sayıları assignment veya guardrail kapsamına göre; UNKNOWN PASS/FAIL'e karıştırılmaz.
- **Enumeration completeness:** senaryo bazında `search_complete`; ayrıca PR-3 rapor alanı `optimality_status`: `PROVEN` (complete enumeration ve ≥1 assignment), `NOT_APPLICABLE` (complete enumeration, 0 assignment / base-infeasible), `NOT_PROVEN` (incomplete/truncated). Mevcut `optimality_proven` alanı değiştirilmeden korunur; rapor bu türetilmiş durumu ayrı sunar; asla sahte PASS üretilmez.
- **Selected assignment difference:** explicit baseline'a göre assignment seçimi farkı (kaç senaryoda farklı, hangi alanlarda); bu bir başarı metriği değildir.
- **Worker-fit dağılımı:** ham centi değerleri, minimum, median, maximum, pozitif kayıp sayısı, unknown sayısı; küçük sentetik gruplarda istatistiksel anlamlılık/popülasyon tahmini yapılmaz. Mean tek başına worst regression'ı örtmez; rapor worst/median ve raw dağılımı birlikte verir.

### 9.2 Layer B — Trade-off certificates

Tartışmalı/geçiş senaryoları için assignment-level açıklama kayıtları:

- Hangi alternatif seçildi, hangi alternatif reddedildi (assignment signature, model id/effort, gap set'i, worker/main fit, cost band).
- Worker-fit farkı (centi, işaretli), cost farkı biliniyor mu, cost comparable mı.
- Hangi gap kaldırıldı/eklendi; önceki/sonraki gap set'leri.
- Daha düşük kayıplı karşılaştırılabilir alternatif var mıydı; minimum kayıp exact olarak kanıtlanabiliyor mu (witness/domain completeness).
- Guardrail hangi nedenle engelledi (PASS/FAIL/UNKNOWN ve parametre/semantik); engelleme yoksa neden yok.
- Bu karşılaştırmanın açık kalan ürün tercihi nedir; hangi kısım kanıt, hangisi normatif tercih.
- Certificate üretimi yeni objective/utility/sıralama değildir; mevcut frozen canonical sonuçlardan ve opportunity-cost kayıtlarından türetilir.

### 9.3 Layer C — Açık ürün kararları / evidence map

Versioned evidence map (Astra tablosunun genişletilmiş hali) en az şu satırları taşır; `decision_status` değerleri `Undecided` olup `Undecided` kalmak başarısızlık değildir:

| Ürün sorusu | Mevcut kanıt | Eksik kanıt | Karar durumu |
|---|---|---|---|
| Model independence hangi worker-fit kaybına değer? | Synthetic gap-specific opportunity cost | Gerçek assurance faydası | `Undecided` |
| Missing reviewer hard requirement mı? | Mevcut outcome semantiği + E4 pair | Ürün risk politikası | `Undecided` |
| Unknown evidence nasıl ele alınmalı? | Frozen guardrail davranışı + E1–E3 | Ürün risk toleransı | `Undecided` |
| Task-type farklı eşik gerektiriyor mu? | Worker-fit sensitivity (task-type yok) | Task-success kalibrasyonu | `Undecided` |
| Blocking tercih edilebilir mi? | Profile blocking/count dağılımı | Kullanıcı ve operasyon maliyeti | `Undecided` |
| Cost artışı kabul edilebilir mi? | Known cost deltas / cost-rank | Ürün maliyet bütçesi | `Undecided` |

Evidence map; ağırlıklı skor, composite utility, politika rankı, önerilen threshold, default policy adayı, otomatik GO/NO-GO, Pareto winner ilanı veya fiilî lexicographic ranking **üretmez**. Kanıt ile tercih arasındaki sınırı korur.

## 10. Gap-specific worker-fit opportunity-cost sözleşmesi

Bu, PR-3'ün temel yeni analitik çıktısıdır; mevcut frozen domain içindeki bir **opportunity-cost ölçümüdür**, gerçek dünyadaki assurance faydasının ölçüsü değildir.

### 10.1 Referans ve karşılaştırma kapsamı

- Her senaryoda referans assignment, **frozen `W` (worker_fit_first) seçimidir**: `reference_profile_id = "W"`. Referans semantiği açıkça yazılır: W, `known_required` evidence altında bilinen worker-fit'i maksimize eden (eşitlikte legacy objective + tie-break) seçilmiş assignment'tır; "tüm domainde maksimum worker-fit" olduğu varsayılmaz, unknown/evidence kısıtı taşır. W seçimi yoksa (`selection_status != SELECTED`) referans assignment yoktur; record `NOT_APPLICABLE` + `reference_status` (`base_infeasible` / `insufficient_evidence` / `incomplete`) döner, sayısal iddia üretilmez.
- Hedef gap `g`, referans assignment'ın `assurance_gap_codes` kümesindeki her koddur. Referans gap taşımıyorsa `NOT_APPLICABLE`.
- Alternatifler aynı senaryonun **declared legacy assignment universe `C_s`** içinden gelir (legacy-check-valid complete, outcome FEASIBLE/DEGRADED; PR-2'nin profilsiz referans evreni). Profile admissibility'ı (guardrail/known_required) alternatif filtresi olarak kullanılmaz; böylece target profile'ın kendi kısıtı opportunity cost'u gizlemez. Alternatif için koşullar:
  1. aynı scenario ve declared domain (`C_s`) içinde olmalı;
  2. hedef gap `g`'yi taşımamalı (`g` not in `G(a')`);
  3. başka gap eklememeli (`G(a') \ G(a) = ∅`; başka gap kaldırması serbesttir, removed/added olarak ayrıca raporlanır; eklenen gap "ücretsiz iyileştirme" sayılmaz);
  4. strict worker-fit evidence: referans ve alternatifin worker role-fit'i **bilinen** olmalı (`worker_fit_centi` not null);
  5. cost karşılaştırma koşulu: iki ayrı scope ayrı ayrı hesaplanır ve **asla birbirine karıştırılmaz**:
     - `cost_scope = "unconstrained"`: cost koşulu yok; alternatif cost bilinmese de kabul edilebilir;
     - `cost_scope = "non_increasing"`: alternatif ve referans `cost_comparable=true` ve `alternative.cost_rank_sum <= reference.cost_rank_sum` olmalı; cost unknown/comparable değil ise strict karşılaştırmaya kabul edilmez.
  6. gerekli evidence alanları bilinmiyorsa strict karşılaştırmaya kabul edilmez; ilgili durum `UNKNOWN_EVIDENCE` olarak raporlanır (aşağıdaki öncelik).

### 10.2 Sonuç sınıfları (7 sınıf) ve öncelik sırası

Sınıflandırma öncelik sırası (belirsizliği önler):

1. `NOT_APPLICABLE` — referans assignment yok veya referans hedef gap'i taşımıyor.
2. `INCOMPLETE_DOMAIN` — declared domain enumeration'ı tamamlanmamış (`search_complete=false`); exact sonuç iddia edilmez. Bilinen bir witness olsa bile yalnız `best_known_witness` olarak bilgi amaçlı saklanabilir, `exact=false`.
3. `UNKNOWN_EVIDENCE` — referans worker-fit'i veya (strict cost scope'ta) gerekli cost evidence'ı bilinmiyor; ya da gap-compatible adaplar var fakat gerekli worker-fit/cost evidence'ı unknown olduğu için strict karşılaştırmaya giremiyor.
4. `NO_COMPARABLE_ALTERNATIVE` — complete domainde tanımlı koşulları sağlayan hiçbir karşılaştırılabilir alternatif yok (unknown evidence engeli olmaksızın).
5. `FIT_IMPROVEMENT_AVAILABLE` — karşılaştırılabilir alternatifler içinde en yüksek worker-fit referanstan **yüksek** (`delta = ref_fit - best_alt_fit < 0`); gap giderilirken worker-fit de iyileşir.
6. `ZERO_FIT_LOSS` — en yüksek alternatif worker-fit referansa **eşit** (`delta = 0`); gap worker-fit kaybı olmadan giderilebilir.
7. `POSITIVE_FIT_LOSS` — en yüksek alternatif worker-fit referanstan **düşük** (`delta > 0`); karşılaştırılabilir alternatifler içinde minimum pozitif kayıp `delta = reference_fit - max_alt_fit` centi olarak raporlanır.

`delta` işaretli raporlanır; `best_alt_fit` altında deterministik tie-break ile seçilen witness assignment saklanır. Hiçbir exact iddia `exact=false` veya incomplete domain ile yapılmaz. Alternatif yoksa regret sonsuz sayılmaz; unknown evidence sıfır kayıp sayılmaz; eklenen gap kabul edilmez; cost scope'lar birbirine karıştırılmaz.

### 10.3 Witness ve domain completeness kuralları

Her opportunity-cost kaydı en az şunları taşır:

`scenario_id`, `reference_profile_id` (`W`), `reference_assignment` (primary signature + picks + gap set + `worker_fit_centi` + `cost_comparable`/`cost_rank_sum`), `target_gap_code` (registry'deki kod), `cost_scope`, `outcome_class`, `delta_centi` (`null` sınıflarda), `best_alt_fit_centi` (`null`), `witness_assignment` (exact/known varsa), `witness_gap_set`, `witness_cost`, `comparison_domain` (`C_s`), `search_complete`, `exact` (yalnız complete + bilinen evidence + karar sınıfları için true; `NOT_APPLICABLE`/`INCOMPLETE_DOMAIN`/`UNKNOWN_EVIDENCE`/`NO_COMPARABLE` için uygun şekilde false/null), `eligible_assignment_count`, `comparable_candidate_count`, `excluded_unknown_worker_fit_count`, `excluded_unknown_cost_count`, `excluded_added_gap_count`, `exclusion_reasons`.

Witness doğrulama (M7): witness gerçekten `check()`-valid/admissible olmalı, declared domain'e ait olmalı, hedef gap'i taşımamalı, ek gap eklememeli, cost scope koşulunu sağlamalı; daha iyi karşılaştırılabilir assignment bulunmadığı bağımsız enumeration/brute-force mantığıyla doğrulanmalıdır. Witness yoksa exact iddia yoktur.

### 10.4 Raporlama

Opportunity-cost sonuçları gap kodu × cost_scope × senaryo kırılımında; sınıf sayıları, signed delta dağılımı (raw/min/median/max), exact/false sayıları, unknown/incomplete sayıları ve witness örnekleri olarak raporlanır. Bu ölçüm "assurance gap'in gerçek değeri" değildir; frozen domain içinde worker-fit cinsinden tanımlı bir opportunity-cost ölçümüdür. `same_model_critical_roles` için özellikle raporlanır; ancak tek gap'e özel sonuç önceden garanti edilmez.

## 11. Gap semantics registry

Registry `gap-envanteri.md` dosyasında tam ayrıntılıdır; protokol sözleşmesi:

- Canonical kod listesi yalnız `crew_optimizer.ASSURANCE_GAP_ORDER`'daki 12 koddur: `missing_main`, `missing_worker`, `same_model_critical_roles`, `reviewer_not_independent`, `reviewer_family_conflict`, `missing_verified_benchmark_leader`, `missing_verified_benchmark_worker`, `leader_worker_unverified`, `missing_verified_benchmark_reviewer`, `missing_reviewer`, `missing_designer`, `vision_missing`.
- `unknown_cost`, `cost_unknown`, `unscored_role`, `quota_unreadable`, `leader_fallback_unused`, `orphan_designer` kodda gap kodu olarak yoktur; registry bunları ayrı "non-gap evidence/objective alanları" bölümünde listeler, uydurma kod üretmez.
- Her kayıt: canonical code, üretildiği kaynak/koşul (`assess_outcome`/`assess_legacy`), assignment-level mi scenario-level mi (tümü assignment-level assessment; bazıları listed pool'una bağlı), etkilenen roller/kaynaklar, mevcut outcome etkisi, admissibility/`check()` ilişkisi, guardrail davranışı (gap'ler guardrail değildir; yalnız objective `assurance_gaps` bileşenidir), betimleyici kategori, evidence state, `product_severity: null`/`undetermined`, açık ürün sorusu.
- Kategori betimleyicidir; normatif severity değildir. `same_model_critical_roles` / `missing_reviewer` gibi karşılaştırmalarda kanıtsız üstünlük ilan edilmez; "incomparable / product preference required."
- Gap-set inclusion kısmi sırası yalnız aynı kapsam ve evidence koşullarında A kümesi B'nin alt kümesi ise betimsel olarak raporlanır; ürün üstünlüğü iddiası değildir.
- Kod değişikliği olmadan yeni gap kodu eklenemez; `validate_gap_registry()` ve suite acceptance `unregistered_emitted_gap_codes == 0` bunu garanti eder.
- `researcher_unavailable_no_web` informational reason'dır, gap değildir; ayrı raporlanır.

## 12. Task-type deferral ve zorunlu limitation

PR-3'te task-type politikası **yoktur**: `bugfix/refactor/docs/research` gibi etiketler, task-type başına minimum worker-fit/role-fit eşikleri veya sezgisel görev gereksinimleri tanımlanmaz ve değerlendirilmez. Yalnız mevcut girdilerin (worker alternatifi, role-fit farkı, yüksek fit adayının assurance yapısıyla ilişkisi, worker skoru bilinip bilinmemesi, aday topolojileri) duyarlılık analizi yapılır. Task-type politikası için gerekli gelecek kanıt (görev sınıfı/karmaşıklığı, seçilen worker/role-fit, gerçek görev başarı ölçütü, test/bağımsız doğrulama, review bulguları, retry/düzeltme, maliyet/süre, assurance config, karşılaştırılabilir alternatif sonuçlar) PR-3 kapsamı dışındadır ve yalnız limitation/evidence-map notu olarak listelenir. Zorunlu cümle her raporda aynen yer alır:

> **Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of task success or output quality.**

## 13. Production fallback ve backward-compatibility checklist (dokümantasyon; implementasyon yok)

PR-3 teslimatı yalnız karar girdisi ve risk envanteridir. Production'da **hiçbir** davranış, config, flag, default, fallback, import zinciri veya schema değişikliği yoktur. Checklist en az şu konuları kapsar (Phase B artifact `PRODUCTION_DECISIONS`):

| Konu | PR-3 teslimatı / mevcut referans |
|---|---|
| Default behavior | Mevcut `crew_proposal`/`reference_answer` lab reference ve production LLM proposal akışı değişmez; optimizer/PR-3 synthetic modülleri production seçim yolunda yoktur. |
| Policy opt-in | Gelecekteki olası aktivasyon sınırı tanımlanır; PR-3'te opt-in config/flag yoktur. |
| Configuration absence | Eski config/plan dosyası yokluğunda mevcut davranış korunur; yeni anahtar eklenmez. |
| Unknown evidence | Açık ürün sorusu olarak kalır; mevcut davranış unknown'u 0/free/PASS saymaz; gelecek politika tercihi gerektirir. |
| Guardrail blocking | Olası fallback davranışları ve riskleri listelenir; PR-3'te yeni fallback yoktur. |
| No admissible assignment | Mevcut davranış (lab/base infeasible ve production valid proposal yokluğu) ile gelecekteki ürün kararı ayrılır. |
| Cost unknown | Olası risk ve compatibility etkisi; mevcut relative cost-band davranışı ve unknown'un free sayılmaması. |
| Existing API/schema | Değişiklik yok; public lab API'leri korunur, production schema/CLI'ye yeni production yeteneği eklenmez. |
| Rollback | Gelecekteki geri dönüş gereksinimleri (config/flag kaldırma, eski seçim yoluna dönüş) dokümante edilir. |
| Observability | Production öncesi ihtiyaç duyulacak telemetry (seçim/gap/unknown/blocking/cost) listelenir; PR-3'te telemetry eklenmez. |

Ayrıca: yeni config key yok, yeni production feature flag yok, yeni default yok, yeni fallback yok, production import zincirine lab modülü ekleme yok, production schema değişikliği yok; gelecekte gerekecek diye kullanılmayan abstraction eklenmez.

## 14. Acceptance kriterleri, suite invariant'ları ve test kapısı

### 14.1 Suite invariant'ları

| Test | Beklenen |
|---|---:|
| Manifest boyutu | 32 |
| Main factorial hücreleri | 24/24 |
| Evidence pair / scenario | 4 pair / 8 scenario |
| Unique scenario ID | 32/32 |
| Frozen structural exact duplicate | 0 |
| Yeni suite içi exact structural duplicate | 0 |
| Profil sayısı | 12 benzersiz |
| Yeni değerlendirme | 384 (32 × 12) |
| Profile definition drift | 0 (12 digest birebir) |
| Unexpected evaluation errors | 0 |
| Missing evaluation records | 0 |
| Unexplained exclusions | 0 |
| Strict UNKNOWN→PASS violations | 0 |
| Unregistered emitted gap codes | 0 |
| Production writes | 0 |
| Network access | 0 |
| User configuration writes | 0 |
| Complete enumeration / optimality | Phase B acceptance: tüm senaryolarda complete enumeration; optimality `PROVEN` veya base-infeasible ise `NOT_APPLICABLE`; incomplete/truncated varsa `NOT_PROVEN` ve exact iddia yok |
| Toplam yeni admissible assignment sayısı | Önceden dayatılmaz (deney çıktısı) |

Admissible assignment bulunmayan senaryoda `NOT_APPLICABLE` ortak kullanılır; sahte optimality PASS üretilmez. `optimality_proven` mevcut semantiği korunur; PR-3 türetilmiş `optimality_status` bunu base-infeasible durumda `NOT_APPLICABLE` yapar.

### 14.2 Metamorphic testler

- **M1 — Determinism:** Aynı manifest ve aynı frozen profillerle iki çalışma aynı canonical evaluation, selected assignments, evidence classification ve result fingerprint'i üretir.
- **M2 — Input order permutation:** Mevcut tie-break sözleşmesinin sıralamadan bağımsız olduğu alanlarda candidate listesi sırası değişince objective ve sonuçlar değişmez; assignment enumeration sırası değişince exact minimum değişmez. Eşitliklerde input order bilinçli tie-break bileşeni ise test bunu açıkça hesaba katar.
- **M3 — Identity-preserving relabel:** Kozmetik lab isimleri değişirken model eşitlik ilişkileri ve tie-break semantiği korunursa sonuç semantiği değişmez; model identity ile display label karıştırılmaz (family ayrımı ve aynı-id ilişkisi korunur).
- **M4 — Domain expansion:** Aynı objective ve mevcut assignment'lar korunarak domain genişletildiğinde maksimum bilinmeyen/bilinen worker-fit optimum'u düşmez; seçilen assignment outcome'unun her profilde otomatik iyileşmesi beklenmez (iki farklı invariant).
- **M5 — Evidence removal:** Bir guardrail'in zorunlu tuttuğu evidence bilinmez hale gelirse strict guardrail bunu PASS olarak yorumlamaz; bütün outcome'ların monoton kötüleşmesi beklenmez.
- **M6 — Gap opportunity-cost correctness:** Ayrı küçük oracle fixture'larıyla 7 sınıf doğrulanır: `ZERO_FIT_LOSS`, `POSITIVE_FIT_LOSS`, `FIT_IMPROVEMENT_AVAILABLE`, `NO_COMPARABLE_ALTERNATIVE`, `UNKNOWN_EVIDENCE`, `NOT_APPLICABLE`, `INCOMPLETE_DOMAIN`; her iki cost scope ayrı test edilir. Bu oracle fixture'ları 32'lik evaluation suite'e eklenmez; yalnız analizin doğruluğunu test eder.
- **M7 — Exact result witness:** Her exact opportunity-cost kaydı için witness gerçekten admissible, hedef gap'tan arınmış, comparison constraint'lerini sağlıyor ve daha iyi karşılaştırılabilir assignment olmadığı bağımsız test mantığıyla doğrulanır.
- **M8 — Isolation:** Lab suite çalıştırılması production provider registry'yi (`PROVIDERS`) değiştirmez, UI listelerine sentetik model eklemez, `~/.openhood` altında dosya oluşturmaz, ağ erişimi gerektirmez, production seçimlerini değiştirmez; plan table/allowance/profiles/live_plans/pricing.META snapshot'ları context öncesi/sonrası eşittir; default `openhood scenario run/list` ve PR-2 tradeoff çıktıları değişmez.

### 14.3 Full suite

Mevcut referans `3241 passed / 24 skipped`. PR-3 yeni testler eklediği için final passed sayısının tam olarak 3241 olması beklenmez; beklenen: full suite yeşil, frozen test regresyonu yok, açıklanmayan yeni skip yok, kapsam artmış, önceden çalışan testlerin kaldırılması/zayıflatılması yok. Frozen PR-2 golden karşılaştırması yalnız aggregate değil canonical full output düzeyinde yapılır.

## 15. Rapor yapısı ve artifact schema (Phase B teslimatı)

İnsan tarafından okunabilir raporun bölüm sırası (Astra):

1. Scope and non-goals
2. Frozen baseline verification
3. Synthetic protocol and provenance
4. Structural coverage
5. Profile-by-profile results
6. Gap-specific opportunity costs
7. Unknown evidence and blocking
8. Matched-pair analysis
9. Comparison with frozen observations
10. Evidence limitations
11. Open product decisions
12. Production compatibility considerations
13. Reproduction instructions

Mantıksal artifact'lar (Phase B'de mevcut proje yapısına göre tek veya birkaç dosyada birleştirilebilir):

| Artifact | İçerik | Minimum alanlar |
|---|---|---|
| `PROTOCOL` | Bu dosya + gap envanteri | version, frozen refs, hard invariants, rules |
| `SCENARIO_MANIFEST` | 32 senaryo ve provenance | suite metadata, 32 records, fingerprints, pair relations, profiles/digests |
| `GAP_REGISTRY` | Kod-doğrulamalı 12 gap + non-gap alanlar | code, source, level, outcome/admissibility/guardrail effect, category, product_severity=null, open question |
| `EVALUATIONS` | 384 machine-readable değerlendirme | scenario_id, profile_id, input_digest, selection_status, selected assignment summary, outcome, gaps, worker_fit_centi, cost, guardrail counts, search_complete, optimality_status, oracle fields |
| `TRADEOFF_CERTIFICATES` | Assignment-level karşılaştırmalar | scenario, profiles/references, witness/alternatives, fit/cost delta, gap changes, guardrail reason, exactness, open product preference |
| `EVIDENCE_MAP` | Layer C tablo | question, current_evidence, missing_evidence, decision_status=`Undecided`, version |
| `REPORT` | İnsan raporu | 13 bölüm sırası, anomaly/limitation, no promotion |
| `PRODUCTION_DECISIONS` | Checklist | 10 konu, current behavior, compatibility, rollback/observability needs |

`SCENARIO_MANIFEST` ve `EVALUATIONS` ayrı dosya veya tek JSON kökü altında `manifest`/`evaluations`/`gap_registry`/`tradeoff_certificates`/`evidence_map`/`production_decisions`/`metrics`/`limitations`/`provenance` olabilir. Zorunlu provenance alanları: `protocol_commit`, `protocol_sha256`, `manifest_sha256`, `profile_definitions_sha256`, `evaluation_code_revision` (git rev), `schema_version`, `suite_version`, `result_fingerprint` (deterministic canonical results SHA-256). İnsan raporu conclusion bölümü önceden belirlenmiş adayı haklı çıkarmaz; `A(4000)` için ayrı promotional conclusion yoktur.

## 16. Reproducibility, provenance ve Phase B freeze-commit kuralı

- Phase A bu commit/dosya seti dondurulur (parent commit'ler); Phase B değerlendirmesi bu protocol freeze commit'ini referans almalıdır ve raporda `protocol_commit` + `protocol_sha256` taşır.
- Phase B, fixture/değerlendirme öncesi manifest hash'ini, profil digest'lerini ve evaluation code revision'ını kaydeder; sonuçlar bu dondurulmuş girdilerle deterministik olarak üretilir. Aynı komut iki kez aynı canonical sonucu ve aynı `result_fingerprint`'i verir.
- Sonuçlar görüldükten sonra tasarım hatası bulunursa `v1` sessizce değiştirilmez; hata ve etkisi belgelenir, gerekirse `v1.1` veya yeni protokol sürümü oluşturulur ve önceki sonuçların neden superseded olduğu açıklanır. Git geçmişi/hash kontrolü sonradan değişikliği matematiksel olarak kanıtlamaz; değişiklikleri görünür ve denetlenebilir kılar.
- Reproduksiyon komutları Phase B'de CLI/lab API ile verilir; PR-3 testleri saat/ağ/LLM/global cache kullanmaz; sabit `now` ve deterministik canonical ordering kullanılır.

## 17. Planned implementation file/API surface (Phase B için)

Aşağıdaki yüzey, tasarım kaymasını önlemek için Phase B'de implemente edilir; Phase A'da kod yoktur:

- `src/openhood/scenario/data/synthetic/suite.json` — frozen manifest (models, providers, scenarios, axes, pair metadata, fingerprints, profile digests) + `templates.json` (veya aynı manifestte templates). Explicit, deterministic; `list_scenarios()` bu dizini görmez.
- `src/openhood/scenario/synthetic/__init__.py` — `SUITE_VERSION = "synthetic-suite-v1"`, `SUITE_SCHEMA_VERSION`, `PROTOCOL_VERSION`, frozen exports; production importu yok.
- `synthetic/manifest.py` — `SyntheticSuite`, `SyntheticScenarioSpec`, `SyntheticModelSpec`, `SyntheticProviderSpec`, `MatchedPairSpec`; `load_suite(path: Path | None = None) -> SyntheticSuite`; `materialize_models(entry) -> dict[str, ModelSpec]`; `materialize_profile(...) -> ProviderProfile`; `manifest_hash(suite)`; `scenario_input_fingerprint(entry)`; `structural_fingerprint(entry)`; `validate_manifest(suite)`; `profile_definition_digests()`. `materialize_models` `ModelSpec(synthetic=True, bench_source="synthetic-scenario", evidence=(...))` üretir; model id'leri suite namespace'inde validate eder; production/snapshot/mevcut lab kayıtlarıyla çakışmayı reddeder.
- `src/openhood/scenario/world.py` — lab-only opsiyonel `world(scenario, *, models=None, profiles=None)` parametreleri; verilmezse mevcut davranış birebir aynı. Alternatif olarak `synthetic/runner.py` içinde aynı `_Snapshot`/`builder.apply`/`build_listed` mantığını kullanan `suite_world(scenario, models, profiles)` tercih edilebilir; production etkilenmez.
- `synthetic/runner.py` — `SuiteEvaluation` dataclass; `evaluate_suite(suite, *, profiles=crew_tradeoff.UNIQUE_PROFILES, max_nodes=None) -> SuiteEvaluation`; her senaryo için `world`/`suite_world` + `reference_answer(listed)` + `crew_tradeoff.analyze_scenario(listed, scenario_name=scenario_id, profiles=UNIQUE_PROFILES, legacy_reference_answer=answer)`; 32×12=384 kayıt; `result_fingerprint(evaluation)`; `frozen_baseline_verification()` (mevcut `tradeoff_report()` canonical karşılaştırması); `evaluate` saati/ağı/home'u yazmaz.
- `synthetic/gap_registry.py` — `GAP_REGISTRY` tuple/dict (12 kod, `ASSURANCE_GAP_ORDER` ile aynı sıra), `NON_GAP_FIELDS` (unknown_cost_roles, unscored_required_roles, quota_unreadable, informational reasons, validator problem classes), `validate_gap_registry()`, `emitted_gap_codes(listed, picks, problems)` (mevcut `assess_legacy`/`assess_outcome` üzerinden; yeni gap semantiği yok), `validate_no_unregistered_gap(codes)`.
- `synthetic/opportunity_cost.py` — `CostScope = Literal["unconstrained", "non_increasing"]`; `OPPORTUNITY_OUTCOMES` sabitleri (7 sınıf); `OpportunityRecord`, `OpportunityWitness`; `analyze_opportunity_cost(analysis: crew_tradeoff.TradeoffAnalysis, *, reference_profile_id="W") -> list[OpportunityRecord]`; referans W; C_s alternatives; öncelik sırası; witness/domain sayaçları; `validate_witness(record, analysis)`.
- `synthetic/certificates.py` — `build_tradeoff_certificates(evaluation, opportunities, references)` Layer B; yeni objective yok.
- `synthetic/evidence_map.py` — `build_evidence_map(...)` Layer C versioned rows; `decision_status="Undecided"`; ranking/recommendation yok.
- `synthetic/analysis.py` / `metrics.py` — Layer A hesapları; explicit comparison record (`target`, `reference_type`, `reference_id`, `suite`, `scenario_set`, `eligible_denominator`, `exclusions`, `direction`, `unit`); transition/regret/gap diff/distribution/guardrail/optimality-status hesapları; mevcut `crew_tradeoff` aggregate'lerini bozmaz.
- `synthetic/report.py` — `synthetic_report() -> dict`, `format_synthetic_markdown(report) -> str`; 13 bölüm; `REPORT_LIMITATION_SENTENCE` sabiti; JSON artifact schema export; `production_checklist()` 10 konu; `manifest_artifact()`, `gap_registry_artifact()`, `evaluations_artifact()`.
- `src/openhood/scenario/cli.py` — lab-only `openhood scenario synthetic run|report|manifest` (opsiyonel; production komutu değil, default `scenario run/list/tradeoff` çıktıları değişmez).
- `tests/test_synthetic_protocol.py`, `tests/test_synthetic_suite.py`, `tests/test_synthetic_gap_registry.py`, `tests/test_synthetic_opportunity_cost.py`, `tests/test_synthetic_metamorphic.py`, `tests/test_synthetic_report.py`, `tests/test_synthetic_isolation.py` — aşağıdaki test listesi.

**Planlanan test listesi (Phase B):**

1. `test_synthetic_protocol.py`: 32 ID seti tablo ile birebir; 24 factorial hücreleri 3×2×2×2 tam; 4 pair/8 scenario; axis değerleri input-side; 2500/4141/4000 centi fixture seviyesi olarak bulunmaz; manifest zorunlu alanları; profile digest'ler 12 tabloyla eşit; protokol metni zorunlu ifadeleri içerir; snapshot/regret leakage yok.
2. `test_synthetic_suite.py`: manifest size/unique IDs/structural duplicate 0 vs frozen 17 ve suite içi; evidence availability girdiden türetilenle eşit; pair minimal-change diff testi (`changed_paths` tek); 384 evaluation, 0 error/missing/unexplained exclusion; complete enumeration ve `optimality_status` kuralı; strict UNKNOWN PASS yok; production writes/network/user config yok; frozen 17 report değişmez.
3. `test_synthetic_gap_registry.py`: registry kodları `ASSURANCE_GAP_ORDER` ile eşit; 12 kodun kaynak koşulları mevcut assessment ile tutarlı (ör. `same_model_critical_roles` aynı id; `reviewer_not_independent` vs conflict; `vision_missing` precondition); unknown_cost/unscored/quota gap kodu değildir; suite'te unregistered emitted gap 0; product_severity hepsi null; kategori normatif sıralama değil.
4. `test_synthetic_opportunity_cost.py`: M6 yedi sınıf × iki cost scope; M7 witness doğrulama; referans W semantiği; W yoksa NOT_APPLICABLE; incomplete domain; unknown cost/worker davranışı; added gap exclusion; delta işareti; `cost_scope` karışmaz; denominator/sayaçlar; `NOT_APPLICABLE` referans gap yok.
5. `test_synthetic_metamorphic.py`: M1–M5, M8; determinism/fingerprint; input permutation; relabel; domain expansion max fit non-decrease; evidence removal guardrail UNKNOWN not PASS; isolation snapshot/restore; no network; UI/provider registry unchanged.
6. `test_synthetic_report.py`: 13 bölüm sırası; Layer A/B/C alanları; explicit comparison alanları (`reference_type` vs `L`/`K`/`legacy_reference` ayrımı); baseline/denominator/exclusion/unknown-null; evidence map `Undecided`; production checklist 10 konu; zorunlu limitation cümlesi; yasaklı ifadeler yok; frozen 204 ve yeni 384 ayrı; no promotional conclusion; artifact provenance hash'leri.
7. Frozen regression testleri: mevcut `test_crew_tradeoff.py`, `test_crew_optimizer.py`, `test_crew_proposal.py`, `test_scenario_lab.py` değişmeden yeşil; full suite yeşil.

## 18. Non-goals / NO-GO

- `A(4000)` merkezli policy tasarımı veya promotional conclusion.
- Yeni threshold araması/grid'i, yeni objective, yeni guardrail, yeni profile grid'i.
- Assurance gap'lerine keyfi ağırlık/severity/lexicographic ürün sıralaması, composite utility, policy ranking, “recommended threshold”, default policy adayı, otomatik GO/NO-GO, Pareto winner ilanı.
- Task-type politikası, task-type etiketleri veya sezgisel minimum worker-fit skorları.
- Synthetic sonuçlardan gerçek task-quality/görev başarısı çıkarımı; synthetic grid'i gerçek holdout/independent holdout olarak sunmak.
- Frozen PR-2 sonuçlarının yeniden tanımlanması, frozen 204'ün yeni 384 ile birleştirilmesi veya tek başarı oranına indirgenmesi.
- Production policy-v2 implementasyonu; production davranış/config/feature flag/default/fallback/import zinkiri/schema değişikliği; `/model advise` değişikliği; 27 Aralık ürün kararının değiştirilmesi; provider/model-specific kural; yeni benchmark; `check()`/`reference_answer()`/snapshot/probe değişikliği.
- Fake optimizer output, monkeypatch'li solver sonucu, elle gap enjeksiyonu, sahte optimality PASS, incomplete domain üzerinden exact iddia.
- Sonuçlar görüldükten sonra protokol/grid/fixture değiştirme; başarısız profili saklama; en yüksek FEASIBLE sayısını kazanan ilan etme; mean fit'in worst regression'ı örtmesi; main-fit kazancının worker kaybının telafisi sayılması.

## 19. Başarı tanımı ve sonuç-sonrası disiplin

PR-3'ün başarı ölçütü istenen sonucu bulmak değil, elde edilen sonucun neyi kanıtlayıp neyi kanıtlamadığını güvenilir biçimde göstermektir. Synthetic suite'te L'nin en fazla FEASIBLE üretmesi, W'nun beklenenden farklı sonuç vermesi, A(4000)'in iyi/kötü sonuç vermesi, hiçbir profilin açıkça üstün olmaması, pozitif regret azlığı/olmaması, bazı gap türlerinin görünmemesi, çok sayıda karşılaştırmanın UNKNOWN kalması, PR-2 gözlemlerinin tekrarlanmaması, yeni threshold önerilememesi veya ürün kararının açık kalması başarısızlık değildir (coverage/evidence limitation veya bulgu olarak raporlanır).

Başarısızlık: frozen baseline drift; sonuçlara bakarak protokolün sessiz değişimi; geçersiz/anlamsız sentetik girdi; manifestte vaat edilen yapısal eksenlerin girdilere yansımaması; explicit baseline olmadan delta; unknown evidence'ın biliniyor gibi değerlendirilmesi; incomplete domain üzerinden exact claim; gap ağırlıklarının mühendislik kararıyla icat edilmesi; sentetik role-fit'in gerçek görev başarısı gibi sunulması; production davranışına müdahale; yeniden üretilemeyen sonuç.

Sonuç sonrası disiplin: protokol v1 sessizce değiştirilmez; hata varsa belgelenir ve `v1.1`/yeni sürümle supersede edilir; başarısız profil saklanmaz; sonuçlar exploratory/descriptive'dır; `v1` kapsamında production threshold önerilmez.
