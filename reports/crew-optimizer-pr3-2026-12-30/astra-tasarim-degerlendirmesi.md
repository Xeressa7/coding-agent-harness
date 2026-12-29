# Astra — CrewOptimizer PR-3 tasarım kapısı

## Hüküm: **GO — kapsamı daraltılmış ve protokolü önceden dondurulmuş bir PR-3 için.**

PR-2 kapanışını, aktardığın suite ve review sonuçlarına dayanarak kabul ediyorum. `ebeaf6c` ve `69ac163` bundan sonraki çalışmalar için frozen reference olarak kalmalı.

PR-3 konusunda temel yönünüz doğru. Ancak dört parçanın tamamını önerdiğiniz genişlikte tek PR'a almanızı onaylamıyorum. Bu, ölçüm altyapısı geliştirmekle ürün politikası oluşturmayı birbirine karıştırma riski taşıyor.

Benim onayladığım PR-3:

> **CrewOptimizer PR-3 — Independent Synthetic Evaluation & Policy Evidence Framework v1**
>
> Mevcut politika profillerinin farklı yapısal koşullardaki davranışlarını ölçen, assurance–worker-fit değiş tokuşunu daha ayrıntılı açıklayan, politika tercihi yapmayan, tamamen lab-only bir değerlendirme çalışması.

PR-3'ün temel sorusu şu olmalı:

**Bir assurance iyileştirmesi hangi koşullarda worker-fit kaybı gerektiriyor, hangi koşullarda gerektirmiyor ve hangi koşullarda mevcut kanıtlarla bunu belirleyemiyoruz?**

Bu soru mevcut verilerle test edilebilir.

**Bu kayıp assurance iyileştirmesine değer mi?** sorusu ise henüz test edilebilir bir ürün kararı değil.

Bu ayrım PR-3'ün bütün tasarımını belirlemeli.

---

## 1. PR-3 kapsamı: Neyi alıyorum, neyi erteliyorum?

| Bileşen | PR-3 kararı | Sınır |
|---|---|---|
| Bağımsız sentetik senaryo seti | **GO** | Önceden dondurulmuş parametrik değerlendirme |
| Frozen policy profillerinin yeniden değerlendirilmesi | **GO** | Mevcut 12 benzersiz profil, değişiklik yok |
| Assurance gap envanteri | **GO** | Koddan doğrulanmış semantik ve provenance |
| Assurance gap sınıflandırması | **GO, sınırlı** | Betimleyici taxonomy; normatif severity değil |
| Assurance–worker-fit karşılaştırması | **GO** | Assignment-level, kontrollü karşılaştırma |
| Worker-fit duyarlılık analizi | **GO** | Mevcut girdilerin değişimi üzerinden |
| Task-type bazlı worker gereksinimleri | **DEFER** | Gerçek görev gereksinimi kanıtı beklenmeli |
| Role-fit kalibrasyonu | **DEFER** | Gerçek task-success verisi gerekli |
| Policy evidence framework | **GO** | Kanıt haritası; tavsiye veya karar motoru değil |
| Ürün severity sıralaması | **DEFER** | Ürün gerekçesi ve risk modeli gerekli |
| Threshold seçimi veya yeni threshold grid'i | **NO-GO** | PR-3 kapsamı dışında |
| Production fallback / compatibility | **GO, dokümantasyon** | Karar girdisi ve risk envanteri |
| Production davranış değişikliği | **NO-GO** | Kesinlikle yok |

Dolayısıyla taslağınızdaki:

- **(1)** Tam olarak alınmalı.
- **(2)** Semantik ve evidence taxonomy seviyesinde alınmalı.
- **(3)** Worker-fit sensitivity seviyesine daraltılmalı; task-type politikası çıkarılmalı.
- **(4)** Karar girdisi üreten bir yapı olarak alınmalı.

Bunların daraltılmış hali tek PR'da birbirini tamamlıyor.

Yalnızca sentetik senaryo seti oluşturmak yeterli değil; çünkü aynı soruyu daha fazla örnek üzerinde yeniden sormuş olursunuz. Yalnızca decision framework yazmak da yeterli değil; çünkü PR-2'nin sınırlı kanıtına daha ayrıntılı bir yorum katmanı eklemiş olursunuz.

**Yeni değerlendirme seti ile yeni açıklama kapasitesi birlikte gelmeli.**

---

## 2. PR-2'nin gerçekten kapattığı ve kapatmadığı sorular

Burada özellikle dikkatli olmanızı istiyorum.

PR-2'nin en güçlü sonucu, L profilinin 11 FEASIBLE seçiminde de `F_s*` değerine ulaşmasıdır.

Bu şu hipotezi zayıflatıyor:

> Optimizer, FEASIBLE assignment'lar arasında gereksiz yere daha kötü worker seçiyor.

Mevcut declared domain ve frozen objective çerçevesinde bunun için gözlenen kanıt yok.

Ancak aşağıdaki hipotezler hâlâ açık:

1. FEASIBLE outcome'a öncelik vermek bazı durumlarda yanlış politika olabilir.
2. Farklı assurance gap'leri aynı DEGRADED kategorisine indirgemek fazla kaba olabilir.
3. `same_model_critical_roles` riskini gidermek için ödenen worker-fit bedeli ürün açısından aşırı olabilir.
4. Worker-fit skorunun kendisi gerçek görev başarısını yeterince temsil etmiyor olabilir.
5. Unknown evidence durumlarının politika davranışına etkisi mevcut senaryo setinde eksik temsil ediliyor olabilir.

Bunlar aynı problem değil.

Özellikle:

> **Exact minimum worker-fit regret, ürün açısından minimum zarar anlamına gelmez.**

PR-2 bir optimizasyon sonucunun matematiksel olarak gerekli olduğunu gösterebilir. O optimizasyon hedefinin doğru ürün tercihi olduğunu gösteremez.

PR-3 bu ayrımı görünür hale getirmeli.

---

# 3. Bağımsız sentetik senaryo seti

## 3.1 Önerdiğim büyüklük: 32 senaryo

İlk sürüm için:

| Grup | Senaryo |
|---|---:|
| Yapısal factorial grid | 24 |
| Evidence ve boundary karşılaştırmaları | 8 |
| **Toplam** | **32** |

Mevcut 12 benzersiz PR-2 profiliyle:

**32 × 12 = 384 yeni scenario–profile değerlendirmesi.**

Frozen sonuçlarla birlikte:

| Suite | Senaryo | Profil | Değerlendirme |
|---|---:|---:|---:|
| Frozen PR-2 | 17 | 12 | 204 |
| Synthetic v1 | 32 | 12 | 384 |
| Toplam | 49 | — | 588 |

Ancak 588 sonucu tek bir başarı oranına dönüştürmeyeceksiniz.

İki suite ayrı raporlanmalı.

32 sayısı istatistiksel güç hesabından gelmiyor. Bu bir **yapısal coverage bütçesi**. Küçük, denetlenebilir, tekrar üretilebilir ve assignment-level açıklama üretmeye yeterli bir ilk deney tasarımı.

100–500 rastgele senaryo üretmek şu aşamada daha bilimsel bir çalışma olmaz.

## 3.2 Ana factorial grid: 24 senaryo

Önerdiğim başlangıç tasarımı:

| Eksen | Seviyeler | Adet |
|---|---|---:|
| Aday ve alternatif topolojisi | Dar / worker alternatifi / diğer kritik rol alternatifi | 3 |
| Kritik rol model ilişkisi | Shared / distinct | 2 |
| Worker-fit girdisi | Lower / higher | 2 |
| Kaynak baskısı | Loose / constrained | 2 |

Toplam:

**3 × 2 × 2 × 2 = 24**

Buradaki seviyeler optimizer çıktısı üzerinden değil, **scenario input** üzerinden tanımlanmalı.

Örneğin:

- `shared`, sonucun `same_model_critical_roles` üretmek zorunda olduğu anlamına gelmemeli; belirlenmiş adayların model kimlikleri arasındaki ilişkiyi tanımlamalı.
- `constrained`, senaryonun BLOCKED olması gerektiği anlamına gelmemeli; mevcut maliyet veya kaynak mekanizmasının daha dar bir girdiyle çalışmasını ifade etmeli.
- `higher`, worker'ın seçilmesi gerektiği anlamına gelmemeli; mevcut role-fit girdisinin önceden belirlenmiş bir seviyesini ifade etmeli.

Bu ayrım çok önemli.

**Sonuca göre fixture oluşturmayın. Giriş uzayına göre fixture oluşturun.**

Ayrıca worker-fit seviyelerini PR-2'de bulunan `2500`, `4141` veya `4000` değerlerinin etrafına yerleştirmeyin. Bu, görünüşte bağımsız olan deneyin eski bulgulara göre tasarlanmasına neden olur.

Seviyeler mevcut skor ölçeğinin belgelenmiş, geçerli girdilerinden seçilmeli.

Kritik rollerin gerçek tanımı, model kimliği karşılaştırması ve kaynak kısıtlarının tam semantiği koddan doğrulanmalı. Yukarıdaki eksenlerin mevcut domain içinde birbirinden ayrıştırılamadığı anlaşılırsa, sonuçlara bakılmadan önce protokolde düzeltilmeli.

## 3.3 Evidence ve boundary grubu: 8 senaryo

Dört matched pair öneriyorum.

| Pair | Kontrol | Müdahale |
|---|---|---|
| E1 | Cost known | Cost unknown |
| E2 | Worker scored | Worker unscored |
| E3 | Quota readable | Quota unreadable |
| E4 | Reviewer available | Reviewer unavailable |

Her çiftte mümkün olduğu ölçüde yalnızca ilgili temel girdi değişmeli.

Bunlar gerçek kodda desteklenen ve doğal yoldan üretilebilen durumlar olmalı. Örneğin bir gap'in doğrudan output nesnesine enjekte edilmesi kabul edilemez.

Eğer mevcut veri modelinde bu çiftlerden biri doğal olarak kurulamazsa, bunu açıkça belgeleyip protokol dondurulmadan önce başka bir desteklenen evidence ekseniyle değiştirin.

**Fake optimizer output, monkeypatch edilmiş solver sonucu veya elle eklenmiş gap ile senaryo üretmeyin.**

## 3.4 Parametrik mi, elle mi, seed mi?

Benim tercihim:

- Elle tasarlanmış az sayıda temel fixture.
- Bunlardan üretilen deterministic parametrik grid.
- Explicit scenario manifest.
- Random sampling yok.
- Gereksiz seed yok.

Tam factorial grid kullanıyorsanız rastgelelik zaten gereksiz.

Bir üretim adımında gerçekten randomization gerekiyorsa seed tek başına yeterli değil; generator sürümü, parametreler ve üretilmiş manifest de saklanmalı.

Her senaryoda en az şu bilgiler olmalı:

- Benzersiz lab scenario ID.
- Suite ve schema sürümü.
- Scenario family.
- Eksen değerleri.
- Kaynak template ID.
- Explicit model ve role girdileri.
- Evidence availability.
- Matched-pair ID, varsa.
- Canonical input fingerprint.
- Sentetik provenance.

## 3.5 Bağımsızlık ve leakage

Burada size bir terminoloji düzeltmesi yapıyorum.

Bu seti koşulsuz olarak **independent holdout** diye adlandırmanızı onaylamıyorum.

Tasarımcılar PR-2 sonuçlarını biliyor. Özellikle araştırılacak problem de PR-2 sonuçlarından geliyor. Dolayısıyla deney tasarımı epistemik olarak PR-2'den tamamen bağımsız değil.

Kabul ettiğim tanım:

> **Independently constructed, protocol-frozen synthetic evaluation suite.**

Bu set şu kanıtları sağlayabilir:

- PR-2 gözlemlerinin farklı yapısal koşullarda tekrar ortaya çıkıp çıkmadığı.
- Bazı sonuçların belirli aday topolojilerine bağlı olup olmadığı.
- Unknown evidence davranışının tutarlılığı.
- Politika profillerinin boundary koşullarındaki davranışı.
- Assurance–worker-fit değiş tokuşunun hangi mekanizmalardan kaynaklandığı.

Şunları sağlayamaz:

- Gerçek kullanıcı görevlerindeki başarı olasılığı.
- Popülasyon genelinde geçerlilik.
- Gerçek model kalitesi.
- Kullanıcı tercihleri.
- Production threshold doğrulaması.
- Assurance kazanımının gerçek dünyadaki parasal veya kalite eşdeğeri.

### Leakage önlemleri

Zorunlu tutuyorum:

1. Frozen 17 senaryo kopyalanıp model isimleri değiştirilerek yeni senaryo üretilemez.
2. Production provider veya model kayıtları yeni fixture'larda kullanılamaz.
3. Canonical structural fingerprint karşılaştırması yapılmalı.
4. ID, açıklama ve kozmetik model isimleri çıkarıldıktan sonra yapısal eşdeğerlik kontrol edilmeli.
5. Yeni suite içindeki bilinçli matched pair ilişkileri manifestte açıklanmalı.
6. Frozen suite ile yapısal benzerlikler raporlanmalı.
7. PR-2'nin ölçülen regret değerleri generator girdisi olmamalı.

Ortak bir mekanizmayı test etmek doğal olarak yapısal benzerlik yaratabilir. Ama yeniden adlandırılmış eski fixture bağımsız kanıt değildir.

**Zero exact duplicate** zorunlu; **zero structural similarity** gerçekçi veya gerekli değil.

---

# 4. Protokol sonuçlardan önce nasıl dondurulmalı?

Bu PR'ın en önemli metodolojik kapılarından biri bu.

Aynı PR içinde iki aşamalı çalışma istiyorum.

## Aşama A — Protocol freeze

Aşağıdakiler birlikte hazırlanıp ayrı bir commit ile dondurulmalı:

- Araştırma soruları.
- Scenario generation kuralları.
- Manifest ve parametrik seviyeler.
- Profil listesi ve fingerprint'leri.
- Karşılaştırma kuralları.
- Metrik tanımları.
- Denominator kuralları.
- Exclusion kuralları.
- Unknown/null semantiği.
- Acceptance kriterleri.
- Rapor şeması.
- Suite sürümü.

Bu aşamada schema, domain validity, fixture isolation ve yapısal coverage testleri çalıştırılabilir.

Ancak yeni suite'in policy sonuçlarına göre deney ayarı yapılmamalı.

## Aşama B — Evaluation

Protocol-freeze commit'i referans alınarak değerlendirme yapılmalı.

Rapor şunları taşımalı:

- Protocol commit.
- Scenario manifest hash.
- Profile definitions hash.
- Evaluation code revision.
- Schema version.
- Deterministic result fingerprint.

Sonuçlar görüldükten sonra bir tasarım hatası bulunursa:

- `v1` sessizce değiştirilmez.
- Hata ve etkisi belgelenir.
- Gerekirse `v1.1` veya yeni bir protokol sürümü oluşturulur.
- Önceki sonuçların neden superseded olduğu açıklanır.

Git geçmişi ve hash kontrolleri sonucu gördükten sonra kimsenin karar değiştirmediğini matematiksel olarak kanıtlamaz. Ancak değişiklikleri görünür ve denetlenebilir kılar.

Bu aşamalar için yeniden kullanıcı onayı istemeniz gerekmiyor. Bu bir mühendislik ve araştırma disiplini kapısı.

---

# 5. Assurance gap severity

## Burada taslağınıza karşı çıkıyorum

PR-3'te bir assurance severity sistemi kurmak için henüz yeterli ürün kanıtı yok.

Sayısal ağırlıklardan kaçınmanız doğru. Fakat **sayısal olmayan bir severity sıralaması da politika kararıdır.**

Örneğin:

- `missing_reviewer > same_model_critical_roles`
- `same_model_critical_roles > unknown_cost`

gibi bir sıralama, sayısal ağırlık içermese bile normatif bir tercihtir.

Bu sıralamayı destekleyen ürün risk modeli yoksa optimizer ekibi bunu kendi başına icat etmemeli.

## 5.1 PR-3'te istediğim: Gap semantics registry

Gerçek gap listesinin koddan çıkarılması zorunlu.

Bu değerlendirmede repository'yi doğrudan inceleyemediğim için verdiğiniz gap isimlerini doğrulanmış ve eksiksiz bir envanter olarak kabul etmiyorum. Özellikle `unknown_cost` ile `cost_unknown` gibi isimlerin aynı semantiğe sahip olduğunu varsaymayın.

Başlangıç için betimleyici sınıflandırma şöyle olabilir:

| Örnek gap | Betimleyici kategori | Severity |
|---|---|---|
| `same_model_critical_roles` | Model independence / correlation | Undetermined |
| `missing_reviewer` | Role coverage | Undetermined |
| `quota_unreadable` | Resource evidence availability | Undetermined |
| `leader_fallback_unused` | Fallback / execution semantics — doğrulanmalı | Undetermined |
| `unknown_cost` | Cost evidence availability — doğrulanmalı | Undetermined |
| `cost_unknown` | Cost evidence availability — doğrulanmalı | Undetermined |
| `unscored_role` | Role-fit evidence availability | Undetermined |
| `orphan_designer` | Role structure / dependency — doğrulanmalı | Undetermined |

Bunlar kod incelemesi öncesi önerilen kategorilerdir, kesin sınıflandırma değildir.

Registry her gerçek gap için şunları içermeli:

- Canonical code.
- Üretildiği kaynak ve koşul.
- Assignment-level mı, scenario-level mı olduğu.
- Etkilenen roller veya kaynaklar.
- Mevcut outcome üzerindeki etkisi.
- Mevcut admissibility üzerindeki etkisi.
- Mevcut guardrail davranışı.
- Betimleyici kategori.
- Evidence state.
- Product severity: `null` / `undetermined`.
- Açık ürün sorusu.

Buradaki kritik ayrım:

**Mevcut kodun bir gap'i nasıl değerlendirdiği bir olgudur. Ürünün o gap'i nasıl değerlendirmesi gerektiği ise bir karardır.**

İkisini aynı alanda tutmayın.

## 5.2 Savunulabilir kısmi sıra var mı?

Sınırlı biçimde evet.

Aynı kapsamda, aynı evidence koşullarında, karşılaştırılabilir iki assignment için:

- A'nın gap kümesi: `{g1}`
- B'nin gap kümesi: `{g1, g2}`

ise A'nın B'ye göre bir gap'i daha az taşıdığı söylenebilir.

Bu, ölçülebilir bir **gap-set inclusion** ilişkisidir.

Ancak A'nın ürün açısından her koşulda daha iyi olduğunu söylemek için diğer değişkenlerin ve gap semantiğinin de değerlendirilmesi gerekir.

Şu karşılaştırmada ise:

- A: `{same_model_critical_roles}`
- B: `{missing_reviewer}`

kanıtsız biçimde birini diğerine üstün ilan etmeyin.

Sonuç:

**Incomparable / product preference required.**

PR-3'te ihtiyacınız olan tam sıralama değil, hangi karşılaştırmaların mevcut kanıtla yapılamadığını da gösterebilen bir temsil.

---

# 6. PR-3'e eklenmesini özellikle istediğim analiz

## Gap-specific worker-fit opportunity cost

Bence PR-3'ün PR-2'den ayrıldığı en değerli nokta bu olmalı.

PR-2 genel bir FEASIBLE outcome'a ulaşmanın worker-fit maliyetini ölçtü.

PR-3 şu soruyu daha dar şekilde sormalı:

> Belirli bir assurance gap'ini ortadan kaldırmak için, başka bir assurance özelliğini kötüleştirmeden, minimum ne kadar worker-fit kaybı gerekiyor?

Bu soru, özellikle `same_model_critical_roles` için önem taşıyor.

### 6.1 Örnek

Tamamen açıklama amaçlı bir assignment tablosu:

| Assignment | Worker-fit centi | Gap |
|---|---:|---|
| A | 9500 | `same_model_critical_roles` |
| B | 9000 | Yok |
| C | 7000 | Yok |

A referans alınırsa söz konusu gap'i kaldırmanın minimum worker-fit maliyeti 500 centi olabilir.

C'nin seçilmesi halinde gözlenen kayıp 2500 centi olsa bile, gap gideriminin zorunlu maliyeti 2500 değildir.

Başka bir senaryoda:

| Assignment | Worker-fit centi | Gap |
|---|---:|---|
| A | 9500 | `same_model_critical_roles` |
| B | 9500 | Yok |

Burada gap'in giderilebildiği gözlenen bir worker-fit kaybı olmayan alternatif vardır.

Bu örneklerden herhangi birinin yeni suite'te ortaya çıkmasını şart koşmuyorum. Analizin bu durumları ayırt edebilmesini şart koşuyorum.

## 6.2 Karşılaştırma sözleşmesi

Her senaryoda önceden belirlenmiş bir referans assignment kullanılmalı. Worker-fit karşılaştırması için frozen W seçimi doğal bir referans olabilir; bunun gerçekten maksimum worker-fit anlamına geldiği varsayılmadan, referans seçiminin semantiği belgelenmeli.

Referans assignment `a`, hedef gap `g` olsun.

Karşılaştırılabilir alternatifler:

- Aynı scenario ve declared admissible domain içinde olmalı.
- Hedef gap'i taşımamalı.
- Başka bir gap eklememeli.
- Aynı karşılaştırılabilir worker-fit evidence koşulunu sağlamalı.
- Önceden belirlenen cost karşılaştırma koşulunu sağlamalı.
- Gerekli evidence alanları bilinmiyorsa strict karşılaştırmaya kabul edilmemeli.

Bu kümedeki en yüksek worker-fit değeri bulunur.

Referans worker-fit ile bu değer arasındaki fark, imzalı bir karşılaştırma olarak raporlanır.

Sonuç sınıfları:

| Sonuç | Anlamı |
|---|---|
| `ZERO_FIT_LOSS` | Gap, worker-fit kaybı olmadan giderilebiliyor |
| `POSITIVE_FIT_LOSS` | Karşılaştırılabilir alternatifler içinde pozitif kayıp gerekiyor |
| `FIT_IMPROVEMENT_AVAILABLE` | Gap giderilirken worker-fit de iyileşebiliyor |
| `NO_COMPARABLE_ALTERNATIVE` | Tanımlanmış karşılaştırma koşullarında alternatif yok |
| `UNKNOWN_EVIDENCE` | Sonuç mevcut evidence ile belirlenemiyor |
| `NOT_APPLICABLE` | Referansta hedef gap yok |
| `INCOMPLETE_DOMAIN` | Exact sonuç iddiası için enumeration yeterli değil |

Her exact sonuç için witness assignment ve karşılaştırma kapsamı saklanmalı.

Özellikle:

- Alternatif yoksa regret sonsuz kabul edilmez.
- Unknown evidence sıfır kayıp sayılmaz.
- Eksik enumeration exact sonuç diye sunulmaz.
- Başka bir gap'in eklenmesi ücretsiz assurance iyileştirmesi sayılmaz.
- Cost artışına izin veren ve vermeyen karşılaştırmalar birbirine karıştırılmaz.

Bu gerçek dünyadaki assurance faydasının ölçüsü değildir. Frozen domain içindeki bir **opportunity-cost ölçümüdür**.

PR-3'ün en önemli yeni analitik çıktısı bu olsun.

---

# 7. Task-type ve worker gereksinimleri

## PR-3'te task-type eksenini zorunlu tutmayın

`bugfix`, `refactor`, `docs`, `research` gibi etiketleri mevcut senaryolara eklemenin tek başına bilimsel değeri yok.

Örneğin:

- Bugfix için minimum worker-fit 8500.
- Docs için minimum worker-fit 6000.
- Research için minimum worker-fit 9000.

Bu kuralların kaynağı ne olacak?

Gerçek görev sonuçları yoksa bunlar yalnızca tasarımcının sezgisi.

Ardından sentetik olarak oluşturduğunuz gereksinimlere göre policy değerlendirirseniz, kendi varsayımınızı kendi deneyinizle doğrulama tehlikesi oluşur.

Bunu onaylamıyorum.

## PR-3'te yapılabilecek anlamlı çalışma

Mevcut worker-fit girdilerinin duyarlılık analizi:

- Worker alternatiflerinin varlığı.
- Alternatiflerin role-fit farkları.
- Yüksek fit adayının assurance yapısıyla ilişkisi.
- Worker skorunun bilinip bilinmemesi.
- Worker-fit kaybının belirli aday topolojilerinde yoğunlaşıp yoğunlaşmadığı.
- Frozen profillerin aynı input değişimine farklı tepkileri.

Bunların tamamı task-quality iddiası olmadan değerlendirilebilir.

## Future evidence aşaması

Gerçek task-type politikası için daha sonra şu veriler gerekli:

- Görev sınıfı ve karmaşıklığı.
- Seçilen worker ve role-fit.
- Gerçek görev başarı ölçütü.
- Test veya bağımsız doğrulama sonucu.
- Review bulguları.
- Retry ve düzeltme ihtiyacı.
- Maliyet ve süre.
- Assurance configuration.
- Mümkünse karşılaştırılabilir alternatif assignment sonuçları.

Ancak o zaman role-fit skoruyla gerçek başarı arasında bir kalibrasyon çalışması yapılabilir.

Ve evet, aşağıdaki not PR-3 raporunda zorunlu olmalı:

> **Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of task success or output quality.**

Worker-fit korunması, worker kalitesinin korunduğu anlamına gelmez.

---

# 8. Policy-v2 decision framework

## Karar motoru değil, evidence map

Bu konuda netim.

PR-3 şunları üretmemeli:

- Weighted policy score.
- Composite utility.
- Policy ranking.
- Recommended threshold.
- Default policy candidate.
- Otomatik production GO/NO-GO.
- Kanıtsız Pareto winner ilanı.
- Sayısal olmayan ama fiilen ağırlıklı lexicographic ranking.

Bunun yerine üç katmanlı bir evidence framework üretmeli.

## 8.1 Katman A — Gözlenen sonuçlar

Her profil için ayrı ayrı:

| Metrik | Gereksinim |
|---|---|
| Outcome counts | Mevcut tüm outcome kategorileri |
| Selection blocked | Mutlak sayı ve neden |
| FEASIBLE transitions | Açık referans profiline göre |
| DEGRADED transitions | Açık referans profiline göre |
| Worker-fit regret | Exact ve best-known ayrımı |
| Positive regret count | Geçerli denominator ile |
| Zero-regret count | Geçerli denominator ile |
| Worker-fit unknown | Ayrı sayı |
| Gap removed | Gap kodu bazında |
| Gap introduced | Gap kodu bazında |
| Gap substitution | Önceki ve sonraki gap kümeleri |
| Cost delta | Yalnız karşılaştırılabilir evidence |
| Cost unknown | Ayrı sayı |
| Guardrail decisions | PASS / FAIL / UNKNOWN semantiğine göre |
| Enumeration completeness | Scenario bazında |
| Optimality | Mevcut tanıma göre |
| Selected assignment difference | Açık baseline ile |

Worker-fit dağılımında mümkünse:

- Ham değerler.
- Minimum.
- Median.
- Maximum.
- Pozitif kayıp sayısı.
- Unknown sayısı.

Küçük sentetik gruplarda istatistiksel anlamlılık veya popülasyon tahmini yapmayın.

### Baseline disiplinine özellikle dikkat

PR-2 review blocker'ının bu PR'da tekrar oluşmasını istemiyorum.

Her delta şunları açıkça belirtmeli:

- Target profile.
- Reference profile.
- Suite.
- Scenario set.
- Eligible denominator.
- Exclusion reasons.
- Metric direction.
- Unit.

Örneğin `−6 FEASIBLE` tek başına kabul edilebilir bir rapor satırı değil.

Aynı şekilde `K`, `L` ve legacy reference birbirlerinin yerine kullanılmamalı.

Frozen PR-2'de bazı profil sonuçlarının 16 senaryoya karşılık gelmesi gibi durumlarda kalan senaryonun neden denominator dışında olduğunun mevcut semantiğe göre açıklanması gerekir.

## 8.2 Katman B — Trade-off certificates

Özellikle tartışmalı senaryolar için assignment-level açıklama:

- Hangi alternatif seçildi?
- Hangi alternatif reddedildi?
- Worker-fit farkı neydi?
- Hangi gap kaldırıldı?
- Hangi gap eklendi?
- Cost farkı biliniyor mu?
- Daha düşük kayıplı karşılaştırılabilir alternatif var mıydı?
- Minimum kayıp exact olarak kanıtlanabiliyor mu?
- Guardrail hangi nedenle engelledi?
- Bu karşılaştırmanın açık kalan ürün tercihi nedir?

Bu katman sonuçların yorumlanabilirliğini ciddi biçimde artırır.

PR-2'nin `5/5 positive exact minimum regret` bulgusunu ürün ekibinin değerlendirebileceği somut karar örneklerine dönüştürmek için gereken şey bu.

## 8.3 Katman C — Açık ürün kararları

Versioned evidence map şu yapıda olabilir:

| Ürün sorusu | Mevcut kanıt | Eksik kanıt | Karar durumu |
|---|---|---|---|
| Model independence hangi worker kaybına değer? | Synthetic opportunity cost | Gerçek assurance faydası | Undecided |
| Missing reviewer hard requirement mı? | Mevcut outcome semantiği | Ürün risk politikası | Undecided |
| Unknown evidence nasıl ele alınmalı? | Frozen guardrail davranışı | Ürün risk toleransı | Undecided |
| Task-type farklı eşik gerektiriyor mu? | Worker-fit sensitivity | Task-success kalibrasyonu | Undecided |
| Blocking tercih edilebilir mi? | Profile blocking counts | Kullanıcı ve operasyon maliyeti | Undecided |
| Cost artışı kabul edilebilir mi? | Known cost deltas | Ürün maliyet bütçesi | Undecided |

Burada karar durumunun `Undecided` kalması başarısızlık değildir.

**Kanıt ile tercih arasındaki sınırı korumak framework'ün işlevlerinden biridir.**

---

# 9. Production fallback ve backward compatibility

PR-3'te yalnızca bir README paragrafı yeterli değil. Ancak implementation da istemiyorum.

Bir **production decision checklist** oluşturun.

En az şu konuları kapsamalı:

| Konu | PR-3 teslimatı |
|---|---|
| Default behavior | Mevcut davranışın referans tanımı |
| Policy opt-in | Gelecekteki olası aktivasyon sınırı |
| Configuration absence | Eski config davranışının korunması gereksinimi |
| Unknown evidence | Açık politika sorusu |
| Guardrail blocking | Olası fallback davranışları ve riskleri |
| No admissible assignment | Mevcut davranış ve future decision |
| Cost unknown | Olası risk ve compatibility etkisi |
| Existing API/schema | Değişiklik yapılmaması |
| Rollback | Gelecekteki geri dönüş gereksinimleri |
| Observability | Production öncesi ihtiyaç duyulan telemetry |

PR-3'te:

- Yeni config key yok.
- Yeni production feature flag yok.
- Yeni default yok.
- Yeni fallback yok.
- Production import zincirine lab modülü eklemek yok.
- Production schema değişikliği yok.

Gelecekte muhtemelen gerekecek diye bugün kullanılmayan production abstraction eklemeyin.

---

# 10. Acceptance ve test kapısı

## 10.1 Frozen baseline — hard blocker

Aşağıdakiler korunmalı:

| Invariant | Beklenen |
|---|---:|
| Legacy reference | 6/10/1/0 |
| PR-1 optimizer L | 11/5/1/0 |
| Frozen scenarios | 17 |
| Complete enumeration | 17/17 |
| Optimality | 17/17 |
| Unique profiles | 12 |
| Frozen evaluations | 204 |
| Admissible assignments | 2056 |
| DEGRADED→FEASIBLE transitions | 5 |
| Positive exact minimum regret | 5/5 |
| 2500 centi cases | 2 |
| 4141 centi cases | 3 |
| L reaches `F_s*` | 11/11 |
| Declared objective-selection gap | 0/11 |
| Unknown assignments | 288 |
| Unknown scenarios | 4 |
| L vs K selection difference | 1 scenario |

Bunlara ek olarak frozen PR-2'nin tüm profil sonuçları, guardrail kararları ve assignment seçimleri mevcut canonical golden çıktılarıyla karşılaştırılmalı.

Yalnız aggregate count eşitliği yeterli değil. İki farklı senaryoda oluşan ters yöndeki regresyonlar aggregate'te birbirini gizleyebilir.

Frozen artifacts yeniden üretilerek yeni golden kabul edilmemeli.

Yalnızca timestamp gibi anlamsız metadata farklılıkları canonicalization ile dışarıda bırakılabilir.

## 10.2 Synthetic suite invariants

| Test | Beklenen |
|---|---|
| Manifest size | 32 |
| Main factorial cells | 24/24 |
| Evidence pairs | 4 pair / 8 scenario |
| Unique scenario IDs | 32/32 |
| Frozen structural exact duplicates | 0 |
| Profile count | 12 |
| New evaluations | 384 |
| Profile definition drift | 0 |
| Unexpected evaluation errors | 0 |
| Missing evaluation records | 0 |
| Unexplained exclusions | 0 |
| Strict UNKNOWN→PASS violations | 0 |
| Unregistered emitted gap codes | 0 |
| Production writes | 0 |
| Network access | 0 |
| User configuration writes | 0 |

Yeni suite küçük tutulduğu için primary evaluation'da tam enumeration ve mevcut optimality doğrulamasını hedef değil, acceptance gereksinimi olarak koyuyorum.

Admissible assignment bulunmayan bir senaryoda complete enumeration mümkündür. Ancak optimality için `NOT_APPLICABLE` gibi doğru bir durum kullanılmalı; sahte bir optimality PASS üretilmemeli.

Toplam yeni admissible assignment sayısını önceden dayatmıyorum. Bu bir deney çıktısıdır.

## 10.3 Metamorphic testler

### M1 — Determinism

Aynı manifest ve aynı frozen profillerle iki çalışma:

- Aynı canonical evaluation.
- Aynı selected assignments.
- Aynı evidence classification.
- Aynı result fingerprint.

### M2 — Input order permutation

Mevcut tie-break sözleşmesinin sıralamadan bağımsız olduğu alanlarda:

- Candidate listesi sırası değişince objective ve sonuçlar değişmemeli.
- Assignment enumeration sırası değişince exact minimum değişmemeli.

Eşitliklerde input order mevcut sözleşmenin bilinçli bir parçasıysa test bunu hesaba katmalı.

### M3 — Identity-preserving relabel

Kozmetik lab isimlerinin değiştirilmesi, model eşitlik ilişkileri ve tie-break semantiği korunduğunda sonuç semantiğini değiştirmemeli.

Model identity ile display label birbirine karıştırılmamalı.

### M4 — Domain expansion

Aynı objective ve mevcut assignment'lar korunarak domain genişletildiğinde, maksimum bilinen worker-fit optimum'u düşmemeli.

Ancak seçilen assignment'ın outcome'unun her profilde otomatik olarak iyileşmesini beklemeyin.

Bu ikisi farklı invariant'lardır.

### M5 — Evidence removal

Bir guardrail'in zorunlu tuttuğu evidence bilinmez hale getirildiğinde, strict guardrail bu eksikliği PASS olarak yorumlamamalı.

Bu, bütün outcome'ların monoton şekilde kötüleşmesi gerektiği anlamına gelmez.

### M6 — Gap opportunity-cost correctness

Ayrı küçük oracle fixture'larıyla şu sınıflar doğrulanmalı:

- Zero fit loss.
- Positive fit loss.
- Improvement available.
- No comparable alternative.
- Unknown evidence.
- Not applicable.
- Incomplete domain.

Bu fixture'lar analizin doğruluğunu test eder; 32 senaryoluk evaluation suite'e sonuç garantilemek amacıyla eklenmez.

### M7 — Exact result witness

Her exact opportunity-cost kaydı için:

- Witness assignment gerçekten admissible olmalı.
- Hedef gap koşulunu sağlamalı.
- Comparison constraints sağlanmalı.
- Daha iyi karşılaştırılabilir assignment bulunmadığı bağımsız test mantığıyla doğrulanmalı.

### M8 — Isolation

Lab suite çalıştırılması:

- Production provider registry'yi değiştirmemeli.
- UI listelerine sentetik model eklememeli.
- `~/.openhood` altında dosya oluşturmamalı.
- Ağ erişimi gerektirmemeli.
- Production seçimlerini değiştirmemeli.

## 10.4 Full suite

Mevcut referansınız `3241 passed / 24 skipped`.

PR-3 yeni testler ekleyeceği için final passed sayısının tam olarak 3241 olmasını beklemiyorum.

Beklentim:

- Full suite yeşil.
- Frozen test regresyonu yok.
- Açıklanmayan yeni skip yok.
- Yeni testlerle birlikte kapsam artmış.
- Önceden çalışan testlerin kaldırılması veya zayıflatılması yok.

---

# 11. Rapor yapısı

Tek bir uzun README yerine, repository'nin mevcut lab düzenine uyarlanmış şu mantıksal teslimatları öneriyorum:

| Artifact | İçerik |
|---|---|
| `PROTOCOL` | Önceden dondurulmuş araştırma sözleşmesi |
| `SCENARIO_MANIFEST` | 32 senaryo ve provenance |
| `GAP_REGISTRY` | Gerçek gap semantiği |
| `EVALUATIONS` | 384 machine-readable değerlendirme |
| `TRADEOFF_CERTIFICATES` | Assignment-level karşılaştırmalar |
| `EVIDENCE_MAP` | Politika soruları ve kanıt boşlukları |
| `REPORT` | İnsan tarafından okunabilir sonuçlar |
| `PRODUCTION_DECISIONS` | Fallback ve compatibility checklist |

Bunlar sekiz ayrı modül veya sekiz ayrı dosya olmak zorunda değil. Mevcut proje yapısına göre birleştirilebilirler.

İnsan tarafından okunabilir raporun bölüm sırası:

1. Scope and non-goals.
2. Frozen baseline verification.
3. Synthetic protocol and provenance.
4. Structural coverage.
5. Profile-by-profile results.
6. Gap-specific opportunity costs.
7. Unknown evidence and blocking.
8. Matched-pair analysis.
9. Comparison with frozen observations.
10. Evidence limitations.
11. Open product decisions.
12. Production compatibility considerations.
13. Reproduction instructions.

Raporun conclusion bölümü önceden belirlenmiş bir adayı haklı çıkarmaya çalışmamalı.

Özellikle `A(4000)` için ayrı bir promotional conclusion istemiyorum.

---

# 12. PR-3'te başarı nedir?

En önemli acceptance maddelerinden biri bu.

PR-3'ü aşağıdaki sonuçlara bağlamayın:

| Gözlenen sonuç | PR-3 başarısız mı? |
|---|---|
| Synthetic suite'te L yine en fazla FEASIBLE üretiyor | Hayır |
| W beklenenden daha fazla FEASIBLE üretiyor | Hayır |
| A(4000) beklenenden kötü sonuç veriyor | Hayır |
| A(4000) beklenenden iyi sonuç veriyor | Hayır |
| Hiçbir profil açıkça üstün değil | Hayır |
| Positive regret çok az görülüyor | Hayır |
| Positive regret hiç görülmüyor | Hayır |
| Bazı gap türleri synthetic suite'te ortaya çıkmıyor | Tek başına hayır; coverage limitation |
| Çok sayıda karşılaştırma `UNKNOWN` kalıyor | Tek başına hayır; evidence limitation |
| PR-2 gözlemleri synthetic suite'te tekrarlanmıyor | Hayır; önemli bir bulgu |
| Yeni threshold önerilemiyor | Hayır; beklenen durum |
| Ürün kararı hâlâ açık kalıyor | Hayır |

Buna karşılık şu durumlar başarısızlıktır:

- Frozen baseline drift.
- Sonuçlara bakılarak protokolün sessiz değiştirilmesi.
- Geçersiz veya anlamsız sentetik girdiler.
- Manifestte vaat edilen yapısal eksenlerin gerçekte girdilere yansımaması.
- Explicit baseline olmadan delta raporlanması.
- Unknown evidence'ın biliniyor gibi değerlendirilmesi.
- Incomplete domain üzerinden exact claim.
- Gap ağırlıklarının mühendislik kararıyla icat edilmesi.
- Synthetic role-fit'in gerçek görev başarısı gibi sunulması.
- Production davranışına herhangi bir müdahale.
- Yeniden üretilemeyen sonuçlar.

**PR-3'ün başarı ölçütü istenen sonucu bulmak değil, elde edilen sonucun neyi kanıtladığını ve neyi kanıtlamadığını güvenilir biçimde göstermek.**

---

# 13. PR-4 ve sonrası

Şimdiden PR-4'ü production threshold implementation olarak planlamayın.

PR-3 sonuçlarına bağlı olarak üç farklı rota olabilir:

### Rota A — Evidence acquisition

Eğer worker-fit ile task-success ilişkisi en büyük belirsizlik olarak kalırsa:

- Gerçek veya bağımsız doğrulanabilir görevler.
- Task outcome measurement.
- Worker-fit calibration.
- Assurance configuration karşılaştırmaları.

### Rota B — Product policy specification

Eğer trade-off yapısı yeterince açıklanmış ama tercih belirsizse:

- Kabul edilebilir worker regresyonu.
- Assurance risk toleransı.
- Task-type gereksinimleri.
- Blocking ve fallback tercihleri.
- Unknown evidence politikası.

Bu kararlar açıkça normatif olarak belgelenmeli.

### Rota C — Optimizer correction

Eğer yeni suite gerçekten:

- Objective-selection gap.
- Optimality hatası.
- Unnecessary worker-fit loss.
- Guardrail inconsistency.
- Unknown evidence handling bug.

ortaya çıkarırsa, ayrı ve dar bir correctness PR'ı açılabilir.

Bu üç rota birbirinden farklıdır. PR-3 sonuçlarını görmeden hangisine gidileceği belirlenmemeli.

Gerçek task-success verisi olmadan hiçbir ürün politikası oluşturulamaz demiyorum. Bir ürün sahibi açık bir risk tercihi yapabilir.

Ancak böyle bir tercihi empirical optimization sonucu gibi sunamazsınız.

---

# 14. Nihai Astra kapısı

## PR-3 DESIGN GATE: **GO WITH MANDATORY SCOPE CONSTRAINTS**

### Zorunlu değişiklikler

1. **32 senaryoluk deterministic synthetic suite:** 24 factorial + 8 matched evidence senaryosu.
2. **12 frozen profil:** Yeni objective, threshold veya policy grid yok.
3. **Protocol-first:** Sonuçlar üretilmeden önce ayrı freeze commit'i.
4. **Gap semantics registry:** Koddan çıkarılmış envanter; kanıtsız severity sıralaması yok.
5. **Gap-specific opportunity-cost analysis:** PR-3'ün temel yeni analitik teslimatı.
6. **Task-type politikası ertelenecek:** Yalnızca worker-fit sensitivity değerlendirilecek.
7. **Evidence map:** Ranking, recommendation veya decision engine olmayacak.
8. **Frozen 204 evaluation korunacak:** Yeni 384 evaluation ayrı suite olarak raporlanacak.
9. **Production isolation:** Hiçbir production davranışı, config veya fallback değişmeyecek.
10. **Full suite, golden ve metamorphic testler:** Commit kapısının zorunlu parçaları.

### Kesin NO-GO

- `A(4000)` merkezli policy tasarımı.
- Yeni threshold araması.
- Assurance gap'lerine keyfi ağırlık verilmesi.
- Task-type için sezgisel minimum worker skorları.
- Synthetic sonuçlardan gerçek task-quality çıkarımı.
- Sentetik grid'i gerçek holdout olarak sunmak.
- Frozen PR-2 sonuçlarını yeniden tanımlamak.
- Production policy-v2 implementasyonu.

### Uygulama sırası

**Protocol freeze → synthetic fixtures → gap registry → frozen evaluator reuse → opportunity-cost analysis → evidence report → golden/metamorphic tests → full suite → final review.**

Kullanıcıya yeniden soru sormadan bu sırayla ilerleyebilirsiniz.

---

**Son sözüm:** PR-1 optimizer'ın ne seçtiğini, PR-2 bu seçimin worker-fit açısından neye mal olduğunu gösterdi. PR-3 ise bu maliyetin hangi assurance özelliğinden ve hangi yapısal koşullardan kaynaklandığını açıklamalı.

PR-3 sonunda hâlâ production threshold öneremiyorsak, fakat örneğin `same_model_critical_roles` gideriminin hangi koşullarda ücretsiz, hangi koşullarda zorunlu worker-fit kaybı gerektiren, hangi koşullarda ise kanıt yetersizliği nedeniyle değerlendirilemeyen bir tercih olduğunu gösterebiliyorsak, **PR-3 amacına ulaşmış demektir.**

**Tasarım GO. Production policy hâlâ NO-GO.**
