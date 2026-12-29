# Astra — PR-2 tasarım kapısı değerlendirmesi

**Karar: `CONDITIONAL GO` — PR-2'nin amacını onaylıyorum, fakat mevcut taslağın bazı tanımlarını uygulamadan önce daraltmanızı istiyorum.**

PR-1 doğru yerde durmuş. Worker regresyonlarını objective değiştirerek ortadan kaldırmaya çalışmak yerine mevcut politikanın davranışını görünür kılması, PR-2 için güvenilir bir kontrol grubu oluşturuyor.

Ancak PR-2'nin amacı daha iyi görünen bir optimizer üretmek olmamalı. Amacı, mevcut optimizer'ın hangi koşullarda hangi bedeli ödediğini ve alternatif politikaların bu bedeli nasıl değiştirdiğini ölçmek olmalı.

Özellikle şu ayrımı koruyalım:

> **PR-1:** Verilen politika ve objective altında doğru optimumu buluyor muyuz?
>
> **PR-2:** Bu optimumun tercih edilmesine yol açan politika ve objective hangi trade-off'ları üretiyor?
>
> **PR-3:** Bu trade-off'lardan hangilerini ürün politikası olarak kabul ediyoruz?

PR-2'nin PR-3 sorusunu cevaplamaya başlaması tasarım ihlali olur.

Aşağıdaki değerlendirmem paylaştığınız PR-1 karakterizasyonuna dayanıyor; repository veya commit içeriğini doğrudan inceleyemediğim için mevcut objective tuple'ının paylaşılmayan bileşenlerini varsaymıyorum.

---

# 1. PR-2 kapsamı ve teslimat

Önerdiğim başlık:

**PR-2 — Worker-fit guardrail sensitivity & objective trade-off characterization**

“Worker-quality” yerine özellikle “worker-fit” kullanmayı tercih ederim. Çünkü elinizde ölçülmüş görev başarısı değil, role-fit sinyali var. Bu ayrım raporun tamamına yansımalı.

## PR-2 kapsamında

| Bileşen | Karar |
|---|---|
| Frozen legacy policy/objective kontrolü | Zorunlu |
| Absolute worker-fit floor | Zorunlu |
| Relative worker-fit regression tolerance | Zorunlu |
| Worker-fit-first objective | Zorunlu |
| Unknown evidence davranışı | Zorunlu |
| Parametre sensitivity sweep | Zorunlu |
| 17 senaryonun tamamında karşılaştırma | Zorunlu |
| Beş geçişin ayrı trade-off analizi | Zorunlu |
| Pareto analizi | Zorunlu, kapsamı açıkça belirtilmeli |
| Exactness ve determinism doğrulaması | Zorunlu |
| Lab-only sürümlü deney konfigürasyonu | Zorunlu |
| Yeni weighted/balanced objective | Hayır |
| Production policy seçimi | Hayır |
| Production entegrasyonu | Hayır |

## PR-3 veya sonrasına bırakılacaklar

- `policy-v2` ürün semantiği.
- Üretimde uygulanacak gerçek worker-fit eşikleri.
- Görev türüne göre farklı minimum yetkinlik gereksinimleri.
- Provider/model bazlı istisnalar.
- Assurance ile worker-fit arasında ürün tarafından kabul edilmiş değişim oranı.
- Role-fit skorunun gerçek görev performansıyla kalibrasyonu.
- Yeni production fallback davranışları.
- `/model advise` entegrasyonu.
- `check()`, `reference_answer()`, snapshot ve probe semantiği değişiklikleri.
- 27 Aralık kararının yeniden açılması.

**Tek PR yeterli.** Fakat bunun şartı, PR-2'nin yeni bir genel amaçlı policy framework'üne dönüşmemesi.

Kullanıcının “hadi PR-2'ye geçelim” talebini karşılamak için laboratuvar trade-off analizi yeterlidir. Hatta şu aşamada production entegrasyonuna geçmek, eldeki kanıttan daha güçlü bir ürün kararı almak anlamına gelir.

---

# 2. Worker-quality guardrail tanımları

## 2.1. Önce karşılaştırma evrenini tanımlayın

Taslağınızdaki en önemli eksik bu.

`best_eligible_worker_fit` ifadesi tek başına yeterince kesin değil. “Eligible” hangi aşamaya göre?

Örneğin katalogdaki en yüksek worker-fit değerine sahip model, hard constraint'ler nedeniyle hiçbir geçerli crew'a atanamıyorsa onu referans almak anlamsız bir regresyon üretir.

Her senaryo için şu tanımları öneriyorum:

- \(C_s\): Legacy hard constraint'leri sağlayan, yapısal olarak geçerli ve tamamlanmış crew assignment'ları.
- \(w(c)\): Assignment'ın mevcut scoring sistemi tarafından üretilmiş worker role-fit değeri.
- \(C_s^K\): \(C_s\) içindeki worker-fit kanıtı bilinen assignment'lar.
- \(B_s\): Bu assignment'lar arasındaki en yüksek bilinen worker-fit.

\[
C_s^K = \{c \in C_s \mid w(c)\text{ is known}\}
\]

\[
B_s = \max_{c \in C_s^K} w(c)
\]

Burada özellikle:

- Hem FEASIBLE hem DEGRADED assignment'lar referans evrenine dahil edilmeli.
- Sadece FEASIBLE assignment'lar üzerinden referans hesaplanmamalı.
- Yeni worker guardrail'ları referans evrenini belirlememeli.
- Objective sıralaması referans evrenini belirlememeli.
- Geçersiz ve yapısal olarak mümkün olmayan assignment'lar dahil edilmemeli.

Aksi hâlde guardrail, kendi referans değerini değiştirerek kendi regresyonunu gizleyebilir.

Alan adı olarak da şunu tercih ederim:

`best_known_admissible_worker_fit_centi`

`best_eligible_worker_fit` kadar kısa değil ama neyi garanti ettiğini daha doğru anlatıyor.

---

## 2.2. Guardrail A — Mutlak worker-fit tabanı

**Onaylıyorum.**

Tanım:

\[
w(c) \geq F
\]

Burada \(F\), açıkça tanımlanmış deney parametresidir.

Örnek:

- \(F=30\) ise 20.72 geçmez.
- \(F=40\) ise 35.00 geçmez.
- \(F=60\) ise 62.13 geçer.

Bu guardrail'ın sorduğu ürün sorusu:

> Assurance açısından daha uygun bir crew oluşturulabiliyor olsa bile, worker rolüne belirli bir role-fit seviyesinin altında assignment yapmayı kabul ediyor muyuz?

Bu anlamlı bir sorudur.

Ancak **40, 50 veya 60 değerlerinden herhangi birinin gerçek yeterlilik sınırı olduğunu bugün söyleyemeyiz.**

0–100 aralığında bir skor olması şu anlamlara gelmez:

- 50 yeterlidir.
- 40 yetersizdir.
- 80 iki kat daha yetkindir.
- 10 puanlık değişim her bölgede aynı gerçek kalite farkına karşılık gelir.

Ölçek normalizasyonu ile skor kalibrasyonu aynı şey değildir.

Bu nedenle PR-2'de absolute floor bir **sensitivity parameter** olmalı; ürün standardı olmamalı.

---

## 2.3. Guardrail B — Göreli worker regresyon toleransı

**Bunu da onaylıyorum. Hatta PR-1 bulgusu açısından daha doğrudan ilgili guardrail bu.**

Tanım:

\[
B_s - w(c) \leq T
\]

Eşdeğer olarak:

\[
w(c) \geq B_s - T
\]

Burada \(T\), aynı senaryoda erişilebilir en yüksek bilinen worker-fit seviyesinden izin verilen maksimum kayıptır.

Örneğin, erişilebilir en yüksek worker-fit 62.13 ise:

| Tolerans | Minimum kabul edilen fit |
|---:|---:|
| 0 | 62.13 |
| 10 | 52.13 |
| 20 | 42.13 |
| 30 | 32.13 |
| 40 | 22.13 |
| 50 | 12.13 |

Bu örnekte 20.72'lik assignment, 40 puanlık toleransta bile kabul edilmez.

Burada 62.13'ün gerçekten ilgili senaryonun \(B_s\) değeri olduğu ayrıca doğrulanmalıdır. Legacy seçimin worker-fit değeri olması, otomatik olarak en yüksek erişilebilir değer olduğu anlamına gelmez.

### Neden legacy worker'a göre değil?

Çünkü iki farklı soruyu karıştırmak istemiyoruz:

1. Yeni assignment tarihsel referansa göre ne kadar geriledi?
2. Yeni assignment mevcut seçeneklerin en iyi worker-fit değerinden ne kadar uzaklaştı?

İkisini de raporlayın, fakat guardrail'ın referansı ikinci soru olsun.

Önerdiğim ayrı metrikler:

| Metrik | Anlam |
|---|---|
| `worker_delta_vs_legacy_reference` | Mevcut legacy seçiminden fark |
| `worker_delta_vs_legacy_optimizer` | PR-1 optimumundan fark |
| `worker_regret_vs_best_known` | Erişilebilir en iyi bilinen fit'e uzaklık |

Sonuncusu hiçbir zaman negatif olmamalı.

Bu ayrım PR-2'nin analitik değerini ciddi ölçüde artırır.

---

## 2.4. Guardrail C — Main/leader'a göre göreli taban

**Reddediyorum. PR-2'ye almayın.**

Örneğin:

\[
worker\_fit \geq main\_fit - 15
\]

veya:

\[
worker\_fit \geq 0.8 \times main\_fit
\]

Bu kurallar için mevcut durumda yeterli semantik dayanak yok.

Neden?

- Main ve worker farklı rol sinyalleri üzerinden değerlendiriliyor olabilir.
- Main'in çok güçlü olması worker'ın görev gereksinimini kendiliğinden artırmaz.
- Main daha zayıf seçildiğinde worker guardrail'ının gevşemesi ters teşvik oluşturabilir.
- İki farklı role-fit ölçüsünün sayısal olarak karşılaştırılabilir olduğu doğrulanmamış.

Main-worker farkı tanılayıcı bir metrik olabilir. Fakat guardrail olarak kullanılması için ürün gerekçesi gerekir.

---

## 2.5. Mutlak ve göreli guardrail birlikte mi uygulanmalı?

Matematiksel olarak birleşik eşik basit:

\[
w(c) \geq \max(F, B_s-T)
\]

Fakat PR-2'nin ana deney matrisine bunun tam kombinasyonlarını eklemeyin.

Önce iki guardrail'ın ayrı etkisini anlamamız gerekiyor.

- Absolute floor düşük kaliteli aday havuzlarını görünür kılar.
- Relative tolerance güçlü alternatif varken yapılan fedakârlığı görünür kılar.

Birleştirilmiş davranışın analizi, tekil davranışlardan sonra yapılabilir. PR-2'de kombinasyonun tanımı dokümante edilebilir; tam factorial sweep gereksiz.

---

# 3. Unknown evidence davranışı

Burada kesin bir kural istiyorum:

> **Unknown, kötü kalite kanıtı değildir. Fakat minimum kalite koşulunun sağlandığının kanıtı da değildir.**

Bu nedenle üç değerli değerlendirme kullanın:

| Worker-fit | Guardrail sonucu |
|---|---|
| Biliniyor ve eşik sağlanıyor | `PASS` |
| Biliniyor ve eşik sağlanmıyor | `FAIL` |
| Bilinmiyor | `UNKNOWN` |

Guardrail'ın zorunlu olduğu deneylerde yalnızca `PASS` assignment'lar seçilebilir.

Ancak `FAIL` ile `UNKNOWN` aynı gerekçeyle raporlanmamalı.

### Kabul etmediğim davranışlar

- Unknown → 0.
- Unknown → 50.
- Unknown → minimum floor.
- Unknown → guardrail'dan otomatik geçiş.
- Unknown adayın rapordan kaybolması.
- Kanıt eksikliğinin “worker düşük kaliteli” diye etiketlenmesi.

### Önerdiğim sonuç semantiği

| Durum | Lab seçim sonucu |
|---|---|
| Base assignment zaten yok | `BASE_INFEASIBLE` |
| Geçerli assignment var, worker-fit kanıtı hiçbirinde yok | `INSUFFICIENT_EVIDENCE` |
| Bilinen adaylar var, hiçbiri floor'u geçmiyor | `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT` |
| Guardrail'ı geçen assignment var | `SELECTED` |

Bilinen adaylar eşiği geçmiyor ancak unknown adaylar da varsa, bu ayrıca evidence coverage ile belirtilmeli. “Hiçbir olası worker yeterli değil” sonucunu çıkarmamalıyız.

Önemli mimari ayrım:

**Bunları legacy `FEASIBLE / DEGRADED / INFEASIBLE / INVALID` enum'una eklemeyin.**

İki ayrı eksen istiyorum:

- `selection_status`: Lab deneyinin seçim yapabilme durumu.
- `legacy_outcome_status`: Seçilen crew'un değiştirilmemiş legacy değerlendirmesi.

Örneğin:

| Selection | Legacy outcome |
|---|---|
| `SELECTED` | `FEASIBLE` |
| `SELECTED` | `DEGRADED` |
| `INSUFFICIENT_EVIDENCE` | `null` |
| `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT` | `null` |
| `BASE_INFEASIBLE` | `INFEASIBLE` |

Böylece yeni guardrail nedeniyle seçim yapılamamasını legacy policy'nin INFEASIBLE olmasıyla karıştırmayız.

---

# 4. Objective profilleri

Burada taslağınıza kısmen karşı çıkıyorum.

Beş-altı objective adı oluşturmak yerine, iki net objective ile birkaç ayrı constraint deneyinin daha açıklayıcı olacağını düşünüyorum.

**Guardrail bir objective değildir.**

Bu ayrım API, test ve raporda korunmalı.

## 4.1. Kontrol — `legacy-lab-objective-v1`

Hiçbir davranış değişikliği yok.

PR-1'deki objective tuple, comparison semantics, tie-break ve candidate ordering aynen korunmalı.

Yeni worker floor yok. Yeni evidence requirement yok.

Bu, frozen kontrol grubudur.

## 4.2. Yeni objective — `worker-fit-first-lab-v1`

Önerdiğim sıralama:

1. Worker-fit maksimum.
2. Eşit worker-fit durumunda mevcut legacy objective'ın tamamı.
3. Legacy deterministic tie-break.

Formel olarak \(L(c)\) mevcut legacy objective sıralamasını ifade ediyorsa:

\[
\operatorname{lexmax}(w(c), L(c))
\]

Burada \(L(c)\) gösterimi yalnızca mevcut sıralamayı temsil ediyor; PR-1'in mevcut minimize/maximize yönleri değiştirilmemeli.

Bu deney bilinen worker-fit destek kümesinde çalışmalı.

### Neden `quality-first` değil?

Çünkü “quality” fazla iddialı ve belirsiz.

Quality şunlardan hangisi?

- Worker-fit?
- Main-fit?
- Toplam role-fit?
- En zayıf role-fit?
- Gerçek görev başarısı?
- Maliyet başına görev başarısı?

PR-2'nin araştırdığı soruyu adıyla ifade edelim:

`worker-fit-first-lab-v1`

Bu objective için amaç:

> Worker-fit kaybını öncelikli olarak engellersek assurance/outcome açısından ne kaybederiz?

---

## 4.3. Ayrı `assurance-first` objective gerekli mi?

**Şimdilik hayır.**

PR-1 objective zaten FEASIBLE-first davranış gösteriyor.

Yeni bir assurance-first objective ancak mevcut legacy objective'dan farklı ve açıkça tanımlanmış bir sıralama getiriyorsa anlamlı olur.

Örneğin yalnızca:

- outcome,
- assurance gaps,
- role-fit,
- cost

yerlerinin yeniden yazılması, gerçekten farklı bir tercih ilişkisi üretmiyorsa mükerrer deney olur.

Ayrıca assurance gaps'in birbirine göre önceliği tanımlı değilse, gap sayısını minimize etmek de yeni ve doğrulanmamış bir ürün tercihi getirebilir.

Bu nedenle PR-2'de:

- Legacy FEASIBLE-first kontrolü yeterli.
- Mevcut assurance gaps ayrıntılı raporlansın.
- Yeni assurance utility türetilmesin.

---

## 4.4. Balanced / weighted objective

**Reddediyorum.**

Örneğin:

\[
0.45 \times worker\_fit +
0.30 \times assurance +
0.15 \times main\_fit -
0.10 \times cost
\]

Bu aşamada böyle bir skor analitik açıklığı azaltır.

Çünkü hemen şu sorular çıkar:

- Neden 0.45?
- Assurance nasıl normalize edildi?
- Bir assurance gap kaç role-fit puanı?
- Maliyet birimi ile role-fit birimi nasıl karşılaştırıldı?
- Ağırlıklar mevcut 17 senaryodan mı türetildi?

Bu soruların hiçbirine kalibre edilmiş ürün cevabımız yok.

PR-2'nin hedefi tam da bu değiş tokuşları gizlemek değil, görünür yapmak.

---

# 5. Önerdiğim deney matrisi

## 5.1. Profiller

| ID | Worker evidence | Guardrail | Objective |
|---|---|---|---|
| `L` | Legacy davranış | Yok | Legacy |
| `K` | Known required | Yok | Legacy |
| `W` | Known required | Yok | Worker-fit-first |
| `A(F)` | Known required | Absolute floor | Legacy |
| `R(T)` | Known required | Relative tolerance | Legacy |

Burada **`K` kontrolünü özellikle ekliyorum.**

Taslağınızda eksik gördüğüm en önemli deney kontrolü bu.

Çünkü:

- `L → K`: Unknown exclusion etkisi.
- `K → W`: Objective değişiminin etkisi.
- `K → A(F)`: Absolute guardrail etkisi.
- `K → R(T)`: Relative guardrail etkisi.

`K` kontrolü olmadan worker-fit-first sonucundaki farkın objective'dan mı, unknown adayların dışlanmasından mı kaynaklandığını ayıramayabilirsiniz.

## 5.2. Parametre sweep

İlk önerim, skor ölçeğinin gerçekten 0–100 olduğu doğrulandıktan sonra şu önceden belirlenmiş grid:

| Parametre | Değerler (fit puanı) |
|---|---|
| Absolute floor | 0, 20, 40, 60, 80, 100 |
| Relative tolerance | 0, 20, 40, 60, 80, 100 |

Bunlar ürün eşikleri değil, eşit aralıklı deney noktalarıdır.

İçeride centi integer kullanılmalı:

`0, 2000, 4000, 6000, 8000, 10000`

Float karşılaştırması veya tekrar yuvarlama istemiyorum.

### Mükerrer profilleri fark edin

Tanımlar yukarıdaki gibiyse:

- `A(0)` ≡ `K`
- `R(100)` ≡ `K`
- `R(0)` ≡ `W`

Son eşdeğerlik özellikle önemli:

En yüksek worker-fit değerini zorunlu tutup kalanlar arasında legacy objective ile seçim yapmak, worker-fit-first objective ile seçim yapmakla aynı sonucu üretmelidir.

Bu yalnızca hesaplama optimizasyonu değil, çok güçlü bir metamorphic testtir.

Dolayısıyla 12 benzersiz deney semantiği yeterlidir:

| Grup | Sayı |
|---|---:|
| Legacy control | 1 |
| Known-only control | 1 |
| Worker-fit-first | 1 |
| Ek absolute floor profilleri | 5 |
| Ek relative tolerance profilleri | 4 |
| **Toplam** | **12** |

17 senaryoda **204 benzersiz scenario/profile kombinasyonu** eder.

Alias profilleri raporda görünür tutabilirsiniz; eşdeğerlikleri ayrıca test edin.

Grid değerlerini sonuçları gördükten sonra değiştirmeyin.

---

# 6. PR-2'nin en önemli çıktısı: Exact trade-off boundary

Burada taslağınızı geliştirmek istiyorum.

Sadece 20 puan aralıklı sensitivity sweep yeterli değil. Çünkü cold örneğinde anlamlı geçiş 40 ile 60 arasındaki herhangi bir yerde olabilir.

Exact optimizer elinizdeyse, kaba grid'in yanında gerçek kırılma noktalarını hesaplamak mümkün olmalı.

Her senaryoda bilinen worker-fit kanıtına sahip assignment'lar için:

\[
B_s = \max_{c \in C_s^K} w(c)
\]

\[
F_s^* =
\max_{\substack{c \in C_s^K\\outcome(c)=FEASIBLE}} w(c)
\]

Burada \(F_s^*\), FEASIBLE kalabilen en yüksek worker-fit değeridir.

Bundan şu kritik metriği türetin:

\[
R_s^* = B_s - F_s^*
\]

Önerdiğim alan adı:

`minimum_worker_regret_for_feasible_centi`

Bu bize şunu söyler:

> Bu senaryoda bilinen worker-fit alternatifleri arasında FEASIBLE olmak için kaç puanlık minimum worker-fit fedakârlığı kaçınılmaz?

Bu değerin anlamı:

| Değer | Yorum |
|---|---|
| 0 | En iyi worker-fit korunarak FEASIBLE olunabiliyor |
| Pozitif | FEASIBLE olmak belirli bir worker-fit fedakârlığı gerektiriyor |
| `null` — known FEASIBLE yok | Fedakârlık hesaplanamıyor |
| `null` — evidence yok | Karşılaştırma kanıtı yetersiz |

Ayrıca:

- `max_absolute_floor_preserving_feasible_centi = F_s^*`
- `minimum_relative_tolerance_for_feasible_centi = R_s^*`

Bu, PR-2'deki en değerli analitik teslimatlardan biri olmalı.

### Neden bu kadar önemli?

PR-1'de gördüğünüz beş regresyonun tamamı için şu an henüz iki olasılığı birbirinden ayırmış değilsiniz:

1. FEASIBLE olabilmek için worker-fit kaybı matematiksel olarak kaçınılmazdı.
2. FEASIBLE kalıp daha yüksek worker-fit sağlayan başka bir assignment vardı; mevcut objective onu tercih etmedi.

Bu ikisi tamamen farklı politika sorunlarıdır.

Birincisi **constraint trade-off**.

İkincisi **objective selection trade-off**.

Bunları ayırmadan PR-3'te objective değiştirmek erken olur.

### Cold örneği

Paylaştığınız mevcut bulgu:

- Legacy worker-fit: 62.13
- Optimizer worker-fit: 20.72
- Worker-fit delta: −41.41

PR-2 henüz şu sonucu varsaymamalı:

> FEASIBLE olmak için 41.41 puan kaybetmek gerekiyordu.

Bunun yerine şunu araştırmalı:

> FEASIBLE kalırken ulaşılabilen en yüksek worker-fit gerçekten 20.72 miydi?

Eğer örneğin başka bir FEASIBLE assignment 45.00 sağlayabiliyorsa, gözlenen regresyonun bir bölümü feasibility'nin değil objective seçiminin sonucudur.

Bu örnek varsayımsaldır; gerçek değer PR-2 tarafından bulunmalı.

**PR-2 tasarımının merkezine bu ayrımı yerleştirin.**

---

# 7. API ve modül mimarisi

Önerdiğim yaklaşım: **Frozen legacy public API + ayrı lab trade-off modülü + paylaşılan exact search mekanizması.**

Ne bütün analizi `scenario/evaluate.py` içine gömün ne de PR-1 `optimize()` API'sini gereğinden fazla genelleştirin.

## 7.1. `core/crew_optimizer.py`

Mevcut public davranış korunmalı.

- `OptimizationRequest` mevcut sürüm doğrulamasını korur.
- `optimize()` default davranışı değişmez.
- Legacy sonuç şeması değişmez.
- Legacy objective sıralaması değişmez.
- Legacy digest değişmez.
- Legacy tie-break değişmez.

Gerekirse private/internal search mekanizması kontrollü şekilde ayrıştırılabilir.

Ancak yeni deneylerin çalışması için legacy request doğrulamasını gevşetmeyin.

Özellikle şu tür bir davranışı istemiyorum:

> Bilinmeyen objective version geldiyse legacy'ye fallback et.

Bilinmeyen sürüm her zaman açıkça reddedilmeli.

## 7.2. `core/crew_tradeoff.py`

Yeni lab-only deney mantığı burada yaşasın.

Önerilen kavramsal bileşenler:

| Bileşen | Sorumluluk |
|---|---|
| `TradeoffProfile` | Immutable deney tanımı |
| `WorkerGuardrailConfig` | Guardrail türü ve centi parametresi |
| `TradeoffRequest` | Frozen legacy input + deney profili |
| `TradeoffResult` | Seçim sonucu ve deney kanıtları |
| `TradeoffAnalysis` | Senaryo düzeyi karşılaştırma |
| `analyze_tradeoffs()` | Deneylerin koordinasyonu |

Bunlar birebir zorunlu sınıf isimleri değil; sorumluluk ayrımı önerisidir.

Örnek sürüm ayrımı:

- `base_policy_version = legacy-v1`
- `objective_version = legacy-lab-objective-v1`
- `guardrail_version = worker-fit-guardrail-lab-v1`
- `analysis_version = crew-tradeoff-lab-v1`

Worker-first deneyinde:

- `objective_version = worker-fit-first-lab-v1`

Config içinde:

- Guardrail türü.
- Centi parametre değeri.
- Evidence mode.
- Reference population definition/version.
- Objective version.
- Deterministic profile identity/digest.

Tek bir deney kapsamında birden çok anlamı olan `quality_mode=True` tarzı boolean istemiyorum.

## 7.3. `scenario/evaluate.py`

Buradaki iş:

- Frozen senaryoları yüklemek.
- Lab analizini açıkça çağırmak.
- Karşılaştırma sonuçlarını serialize etmek.
- Aggregate ve rapor üretmek.

Burada:

- Yeni optimizer mantığı olmamalı.
- Worker eligibility algoritması kopyalanmamalı.
- Objective tuple yeniden tanımlanmamalı.
- Production davranışına koşullu bir dal eklenmemeli.

Mümkünse mevcut evaluation çıktısı default olarak aynı kalsın; trade-off analizi explicit opt-in veya ayrı rapor artifact'i olsun.

---

## 7.4. Exact search konusunda kritik uyarı

PR-1'in complete ve optimality garantisini yeni profillere otomatik olarak taşımayın.

Özellikle mevcut search şu tür optimizasyonlar yapıyorsa:

- Legacy objective'a özel pruning.
- FEASIBLE bulunduğunda erken eleme.
- Legacy objective upper bound.
- Candidate dominance filtering.
- Sadece mevcut en iyi sonucun tutulması.

Bunların worker-first, floor veya Pareto analizi için doğru kalacağı ayrıca kanıtlanmalı.

**Legacy objective için güvenli olan pruning, alternatif objective için güvenli olmak zorunda değildir.**

PR-2 için iki kabul edilebilir yol var:

1. Küçük lab evreninde complete assignment enumeration ve ortak değerlendirme.
2. Her deney semantiği için doğrulanmış exact search/pruning.

İlk yol yeterince performanslıysa onu tercih ederim. İkinci yola optimizasyon ihtiyacı ortaya çıkmadan geçmeyin.

Ayrıca exact trade-off boundary ve Pareto hesapları yalnızca tek bir optimumdan türetilemez. İlgili assignment evreni veya buna eşdeğer exact kanıt gerekir.

---

# 8. Rapor ve metrik yapısı

Beş ana tablo istiyorum.

## Tablo A — Profile matrix

Her profil için 17 senaryonun tamamı üzerinden:

| Profile | Selected F | Selected D | Base I | Evidence blocked | Guardrail blocked | Worker regressions | Complete |
|---|---:|---:|---:|---:|---:|---:|---:|
| Legacy reference | 6 | 10 | 1 | — | — | — | — |
| Legacy optimizer | 11 | 5 | 1 | — | — | — | 17/17 |
| Known-only | ? | ? | ? | ? | ? | ? | ? |
| Worker-first | ? | ? | ? | ? | ? | ? | ? |
| Absolute floor 40 | ? | ? | ? | ? | ? | ? | ? |
| Relative tolerance 20 | ? | ? | ? | ? | ? | ? | ? |

Buradaki `?` değerleri PR-2 tarafından ölçülecek.

Her satırın durum muhasebesi 17 senaryoyu açıklamalı. INVALID oluşursa ayrıca görünmeli.

**Seçilemeyen senaryoları denominator'dan sessizce çıkarmayın.**

Örneğin:

- Legacy: 11/17 FEASIBLE
- Guardrail: 9/12 selected FEASIBLE

şeklinde bir sunum yanıltıcıdır.

Hem toplam evrene hem selected alt kümesine göre oran sunulabilir, fakat birincisi mutlaka korunmalı.

---

## Tablo B — Beş DEGRADED → FEASIBLE geçişi

Her senaryo için:

| Alan | Amaç |
|---|---|
| Legacy worker-fit | Tarihsel referans |
| PR-1 optimizer worker-fit | Gözlenen seçim |
| Best known admissible worker-fit | Erişilebilir üst sınır |
| Best known FEASIBLE worker-fit | FEASIBLE altında üst sınır |
| Observed worker delta | Gerçekleşen regresyon |
| Minimum regret for FEASIBLE | Kaçınılmaz trade-off |
| Worker-first outcome | Worker önceliğinin bedeli |
| Maximum floor preserving FEASIBLE | Absolute sensitivity |
| Minimum tolerance preserving FEASIBLE | Relative sensitivity |
| Assurance gaps removed | Tam olarak ne kazanıldı? |
| Main-fit delta | Diğer rol etkisi |
| Total role-fit delta | Toplam etki |
| Cost delta | Maliyet etkisi |

Özellikle şu ayrımı koruyun:

- Worker-fit delta.
- Total role-fit delta.

Örneğin `claude-api-opencode-go` için paylaştığınız 50.79 → 25.79 worker değişimi **−25.00 puandır**. Paylaştığınız −1883 centi toplam role-fit değişimiyle aynı metrik değildir.

Worker regresyonu, main veya başka bir roldeki artışla aggregate içinde gizlenmemeli.

---

## Tablo C — Sensitivity curves

Absolute floor ve relative tolerance ayrı grafik/tablo olarak:

- X: Eşik veya tolerans.
- Y1: FEASIBLE senaryo sayısı / 17.
- Y2: Worker regresyonu görülen karşılaştırılabilir senaryo sayısı.
- Y3: Worst worker regression.
- Y4: Median worker delta.
- Y5: Evidence/guardrail nedeniyle seçim yapılamayan senaryo sayısı.

Her aggregate için karşılaştırılabilir örnek sayısı da raporlansın.

Tolerans gevşedikçe FEASIBLE çözüm bulunabilirliği azalmamalıdır. Absolute floor yükseldikçe admissible assignment kümesi genişlememelidir.

Bunlar yalnızca grafik değil, doğrulanabilir invariant'lardır.

---

## Tablo D — Pareto frontier

Pareto analizini onaylıyorum fakat kapsam ayrımı şart.

### Birincil frontier

İlk analiz iki boyutlu olsun:

- Legacy outcome: FEASIBLE, DEGRADED.
- Worker-fit: maximize.

Bu frontier, araştırma sorusuyla doğrudan ilişkili.

### İkincil frontier

Karşılaştırılabilir maliyet kanıtı varsa:

- Outcome.
- Worker-fit.
- Cost: minimize.

Assurance gap'ler için tek bir keyfi sayısal utility oluşturmayın. Mevcut semantiğin desteklediği durumlarda gap kümesi inclusion/dominance ilişkisi ayrıca raporlanabilir.

Unknown worker-fit veya karşılaştırılamayan cost değerleri:

- Sıfıra çevrilmemeli.
- Dominance hesabında sessizce kullanılmamalı.
- Coverage olarak belirtilmeli.

### Önemli etiket farkı

Tüm geçerli assignment'lar analiz edildiyse:

`exact_assignment_pareto_frontier`

Yalnızca profile winner'ları karşılaştırıldıysa:

`observed_profile_pareto_frontier`

İkincisine exact frontier demek yanlış olur.

---

## Tablo E — Evidence coverage ve provenance

Senaryo bazında:

- Base admissible assignment count.
- Known worker-fit assignment count.
- Unknown worker-fit assignment count.
- Known FEASIBLE assignment count.
- Unknown FEASIBLE assignment count.
- Guardrail pass/fail/unknown sayıları.
- Profile version ve parameters.
- Input digest.
- Search completeness.
- Optimality status.
- Comparator/reference provenance.

Kanıt kapsamını hem assignment hem senaryo düzeyinde görünür kılın. Assignment sayısını bağımsız model sayısı gibi yorumlamayın.

---

## Rapor dili

Kullanılmasını istediğim ifadeler:

- `worker role-fit improvement`
- `worker role-fit regression`
- `assurance gap reduction`
- `legacy outcome improvement`
- `minimum observed/required worker-fit sacrifice`
- `unknown evidence`
- `policy-induced selection change`

Kullanılmasını istemediğim ifadeler:

- `better model`
- `higher task quality`
- `safer crew`
- `more capable worker`
- `production-ready policy`
- `optimal product objective`

Bunlar skorun kanıtladığından daha güçlü iddialar.

Raporda açık bir limitations notu olsun:

> Role-fit, mevcut değerlendirme sisteminin ürettiği bir seçim sinyalidir. Daha yüksek role-fit, gerçek görev başarısında ölçülmüş bir iyileşme anlamına gelmez. Bu çalışma politika tercihlerinin etkisini karakterize eder; görev performansı doğrulaması veya production policy önerisi değildir.

---

# 9. `legacy_degradation_avoidable` semantiği

PR-1'in bu alanını yeniden yorumlamayın.

PR-1'de:

`legacy_degradation_avoidable = true`

şu anlama geliyorsa:

> Legacy policy altında en az bir FEASIBLE assignment bulundu.

PR-2'de yine aynı anlamı korumalı.

Buna ayrı alanlar ekleyin:

- `feasible_under_guardrail`
- `feasible_with_no_known_worker_regret`
- `minimum_worker_regret_for_feasible_centi`
- `feasible_without_worker_regression_vs_legacy`
- `worker_regression_avoidable_at_same_outcome`

Son alan özellikle değerli.

Örneğin:

| Alan | Değer |
|---|---|
| `legacy_degradation_avoidable` | `true` |
| `feasible_without_worker_regression_vs_legacy` | `false` |
| `worker_regression_avoidable_at_same_outcome` | `true` |

Bu kombinasyon mümkün olabilir:

- Legacy degradation önlenebiliyor.
- Tarihsel worker-fit tamamen korunamıyor.
- Ancak PR-1 optimizer'ın yaptığı kaybın bir kısmı önlenebiliyor.

Bu ayrım tam olarak PR-2'nin üretmesi gereken yeni bilgidir.

Bilinmeyen veya incomplete search durumunda bu tür varlık/yokluk iddialarında yeterli kanıt yoksa `null` kullanılmalı; özellikle bulunamayan çözüm otomatik olarak “yok” kabul edilmemeli.

---

# 10. Acceptance kriterleri

## A. Frozen baseline — bloklayıcı

- [ ] PR-1 `legacy-v1` policy değişmedi.
- [ ] `legacy-lab-objective-v1` değişmedi.
- [ ] Legacy reference: **6/10/1/0**.
- [ ] Legacy optimizer: **11/5/1/0**.
- [ ] Legacy optimizer 17/17 complete + optimality.
- [ ] Beş mevcut DEGRADED → FEASIBLE geçişi birebir korundu.
- [ ] Legacy seçimler, objective değerleri, tie-break sonuçları ve mevcut digest'ler korundu.
- [ ] Mevcut 3208 testte regresyon yok.
- [ ] Production davranışında değişiklik yok.

Legacy sonuçlarından herhangi biri değişirse PR-2'nin yeni objective'larıyla gerekçelendirilemez. Önce baseline drift çözülmeli.

## B. Deney kapsamı — bloklayıcı

- [ ] 12 benzersiz profil semantiği.
- [ ] 17 frozen senaryo.
- [ ] 204 benzersiz scenario/profile değerlendirmesi.
- [ ] Alias eşdeğerlikleri doğrulanmış.
- [ ] Tüm parametreler explicit ve versioned.
- [ ] Her deney sonucunda selection status ve legacy outcome ayrı.
- [ ] Her deneyde search completeness; seçim varsa optimality, seçim yoksa uygun yokluk kanıtı.
- [ ] Eksik search sonuçları kesin trade-off iddiası üretmiyor.

## C. Analitik teslimat — bloklayıcı

- [ ] Beş geçişin ayrı analizi.
- [ ] Tüm 17 senaryonun aggregate'e dahil edilmesi.
- [ ] Best known admissible worker-fit.
- [ ] Best known FEASIBLE worker-fit.
- [ ] Exact minimum worker regret for FEASIBLE.
- [ ] Absolute ve relative sensitivity.
- [ ] Worker, main ve total fit ayrı raporlanmış.
- [ ] Assurance gap değişimleri görünür.
- [ ] Cost ve missing cost semantics açık.
- [ ] Pareto kapsamı doğru etiketlenmiş.
- [ ] Unknown evidence coverage görünür.
- [ ] Role-fit limitations notu mevcut.

---

# 11. Minimal test listesi

Test adlarını örnek olarak veriyorum; mevcut proje konvansiyonuna uyarlayabilirsiniz.

## 11.1. Golden / compatibility

- `test_legacy_optimizer_golden_unchanged`
- `test_legacy_request_version_validation_unchanged`
- `test_legacy_digest_unchanged`
- `test_tradeoff_analysis_is_explicit_opt_in`
- `test_production_paths_do_not_select_lab_profiles`

## 11.2. Guardrail sınırları

- `test_absolute_floor_accepts_exact_boundary`
- `test_absolute_floor_rejects_one_centi_below`
- `test_relative_tolerance_accepts_exact_boundary`
- `test_relative_tolerance_rejects_one_centi_excess`
- `test_guardrail_rejects_out_of_range_parameters`
- `test_guardrail_rejects_ambiguous_configuration`
- `test_best_worker_reference_excludes_structurally_impossible_assignments`
- `test_best_worker_reference_includes_degraded_assignments`

Özellikle centi seviyesinde bir alt ve tam eşik testleri olsun.

## 11.3. Unknown evidence

- `test_unknown_worker_fit_is_not_zero`
- `test_unknown_worker_fit_does_not_pass_guardrail`
- `test_unknown_distinguished_from_known_below_floor`
- `test_all_unknown_returns_insufficient_evidence`
- `test_known_only_control_isolates_evidence_effect`
- `test_no_admissible_assignment_is_not_legacy_invalid`
- `test_incomplete_search_does_not_claim_nonexistence`

## 11.4. Metamorphic tests

Bunlar PR-2'nin en önemli testleri.

| Invariant | Beklenti |
|---|---|
| Absolute floor 0 | Known-only control ile eşdeğer |
| Relative tolerance 100 | Known-only control ile eşdeğer |
| Relative tolerance 0 | Worker-fit-first ile eşdeğer |
| Absolute floor artışı | Admissible küme genişleyemez |
| Relative tolerance artışı | Admissible küme daralamaz |
| Guardrail mevcut optimumu dışlamıyorsa | Aynı legacy optimum korunur |
| Candidate input permutation | Deterministic seçim değişmez |
| Aynı input ve config | Aynı result/digest |
| Worker-first seçimi | En yüksek bilinen admissible worker-fit |
| Strict worker guardrail | Unknown fit seçilemez |

İki önemli FEASIBLE monotonicity testi de ekleyin:

- Absolute floor sıkılaştıkça FEASIBLE assignment varlığı artamaz.
- Relative tolerance gevşedikçe FEASIBLE assignment varlığı azalmaz.

Bunlar aynı frozen reference universe için geçerlidir.

## 11.5. Exactness ve frontier

- Küçük sentetik assignment evreninde bağımsız brute-force oracle.
- Her yeni objective için oracle winner karşılaştırması.
- Minimum regret değerinin oracle ile doğrulanması.
- Dominated assignment'ın frontier dışında kalması.
- Eşit ölçütlü assignment'ların deterministic temsil edilmesi.
- Unknown cost'un bedava kabul edilmemesi.
- Pareto kapsamının doğruluğu.
- Geçerli FEASIBLE assignment olmamasının `null` üretilmesi.

En az bir sentetik senaryoda şu durumu özellikle kurun:

1. En yüksek worker-fit assignment DEGRADED.
2. Birden fazla FEASIBLE assignment var.
3. Legacy objective daha düşük worker-fit'li FEASIBLE assignment'ı seçiyor.
4. Diğer FEASIBLE assignment daha yüksek worker-fit sağlıyor.

Bu test, kaçınılmaz worker kaybıyla objective kaynaklı ek worker kaybının ayrılabildiğini kanıtlar.

---

# 12. Sonuçlara göre tuning riskini nasıl engelleriz?

Burada kesin bir süreç koşulu koyuyorum.

## Deney protokolünü sonuçlardan önce dondurun

Uygulamaya başlamadan önce veya en geç ilk trade-off raporu üretilmeden önce versioned deney spesifikasyonunu yazın.

İçermesi gerekenler:

- Araştırma soruları.
- Frozen baseline commit: `ebeaf6c`.
- Senaryo listesi ve input provenance.
- Profil tanımları.
- Sweep değerleri.
- Unknown evidence semantiği.
- Comparison population.
- Pareto dominance tanımı.
- Primary ve secondary metrikler.
- Acceptance invariants.
- Non-goals.

Sonuçları gördükten sonra:

- Eşik grid'ini değiştirmeyin.
- Başarısız profili kaldırmayın.
- Beş örneğe göre yeni özel kural eklemeyin.
- FEASIBLE sayısı en yüksek profili “kazanan” ilan etmeyin.
- Mean fit ile worst regression'ı örtmeyin.
- Main-fit kazanımını worker kaybının telafisi olarak varsaymayın.
- Unknown senaryoları aggregate'den sessizce çıkarmayın.
- Model veya sağlayıcı adına özel düzeltme eklemeyin.

Yeni bir hipotez ortaya çıkarsa ayrı bir exploratory analysis olarak etiketleyin. Önceden belirlenmiş deney matrisinin yerine geçmesin.

Ayrıca 17 senaryonun PR-1 bulgularını zaten bildiğimizi unutmayın. Bunlar yeni objective için bağımsız holdout değildir.

Bu nedenle PR-2 sonuçları **exploratory characterization** olarak değerlendirilmeli; genellenebilir ürün performansının doğrulaması olarak değil.

---

# 13. PR-2'nin başarı tanımı

PR-2 aşağıdaki sonuçların herhangi birini üretse de başarılı olabilir:

- Worker guardrail ile 11 FEASIBLE korunuyor.
- Worker guardrail FEASIBLE sayısını 8'e düşürüyor.
- Sıkı guardrail bazı senaryolarda seçim yapılmasını engelliyor.
- Worker-first objective ciddi assurance kaybı üretiyor.
- Bazı FEASIBLE geçişleri worker kaybı olmadan da mümkün.
- Beş geçişin tamamında belirli miktarda worker kaybı kaçınılmaz.
- Unknown evidence bütün alternatiflerin yorumunu sınırlıyor.

Bunların hiçbiri tek başına PR başarısızlığı değildir.

**Başarısızlık şudur: Bu sonuçlardan hangisinin neden gerçekleştiğini güvenilir biçimde açıklayamamak.**

PR-2'nin başarı ölçütü:

> Frozen legacy baseline'ı koruyarak, worker-fit, assurance, feasibility ve cost arasındaki trade-off'ları tekrar üretilebilir, ölçülebilir ve kanıt kapsamı açık biçimde ortaya koymak.

FEASIBLE sayısında artış acceptance kriteri olmamalı.

---

# 14. PR-3'e bırakılacak karar girdileri

PR-2 kapanırken bir `Decision inputs for policy-v2` bölümü istiyorum.

Şu sorulara sayısal ve senaryo bazlı cevap vermeli:

1. Mevcut beş FEASIBLE kazanımının kaçında worker-fit kaybı gerçekten kaçınılmaz?
2. Kaçında mevcut objective gereğinden fazla worker-fit kaybediyor?
3. Worker-fit'i tamamen korursak kaç FEASIBLE sonucu kaybediyoruz?
4. Absolute floor hangi senaryolarda aday havuzu yetersizliğini gösteriyor?
5. Relative tolerance hangi senaryolarda güçlü bir worker alternatifinin terk edilmesini önlüyor?
6. Assurance kazanımları tam olarak hangi gap'lerin giderilmesinden oluşuyor?
7. Maliyet ile worker-fit çatışması hangi senaryolarda ortaya çıkıyor?
8. Unknown evidence hangi policy kararlarını güvenilmez hâle getiriyor?
9. Hangi politika seçenekleri mevcut ölçütlere göre dominated?
10. Production eşik seçimi için hangi ek kanıtlar gerekiyor?

Bunların ardından PR-3'te ayrıca değerlendirilmesi gerekenler:

- Yeni ve mümkünse bağımsız senaryolar.
- Görev türüne göre worker gereksinimleri.
- Gerçek görev başarısı verisiyle role-fit kalibrasyonu.
- Assurance gap severity tanımı.
- Kabul edilebilir worker regresyonunun ürün gerekçesi.
- Production fallback ve backward compatibility.

PR-2'nin sonunda “önerilen production floor = 40” gibi bir karar istemiyorum.

Bunun yerine şöyle bir sonuç istiyorum:

> Belirli bir eşik aralığında şu kadar FEASIBLE assignment korunuyor, şu kadar worker regresyonu önleniyor, şu kadar senaryoda seçim engelleniyor ve şu assurance kayıpları ortaya çıkıyor. Eşiğin ürün açısından kabul edilebilirliği henüz kararlaştırılmadı.

---

# 15. Nihai tasarım kapısı kararı

## `CONDITIONAL GO`

Aşağıdaki değişikliklerle PR-2 tasarımını onaylıyorum:

1. **Worker-quality yerine worker-fit terminolojisi kullanın.** Task quality iddiasında bulunmayın.
2. **Absolute ve relative guardrail'ı ayrı deneyler olarak uygulayın.** Main-relative guardrail eklemeyin.
3. **`best_known_admissible_worker_fit` referans evrenini objective ve yeni guardrail'lardan bağımsız tanımlayın.**
4. **Known-only control ekleyin.** Evidence exclusion etkisini objective etkisinden ayırın.
5. **İki objective yeterli:** Frozen legacy ve worker-fit-first. Yeni weighted/balanced objective eklemeyin.
6. **12 benzersiz profil, 17 senaryo, 204 değerlendirme** üzerinden önceden tanımlanmış sensitivity matrisi kullanın.
7. **Exact minimum worker regret for FEASIBLE metriğini zorunlu teslimat yapın.** Kaçınılmaz regresyonu objective kaynaklı regresyondan ayırın.
8. **Unknown evidence için üç değerli guardrail semantiği kullanın.** Selection status ile legacy outcome'u ayırın.
9. **Legacy public API, sonuçlar, digest ve üretim davranışı frozen kalsın.** Yeni analiz ayrı lab modülünde yaşasın.
10. **Deney protokolünü ilk sonuçlardan önce dondurun.** Production objective veya eşik seçmeyin.

Bu koşullar tasarım spesifikasyonuna işlendiğinde PR-2 implementasyonuna geçilmesini onaylıyorum. Uygulama ve kapanış kapısında ayrıca exactness, baseline parity ve raporun iddiaları kontrol edilmeli.

**PR-1'in bulgusu, FEASIBLE olmanın bazı durumlarda worker-fit kaybıyla birlikte gerçekleştiğiydi. PR-2'nin görevi, bu kaybın ne kadarının zorunlu, ne kadarının tercih edilmiş olduğunu ortaya çıkarmaktır.**

Bence PR-2'yi değerli kılacak asıl ayrım budur.
