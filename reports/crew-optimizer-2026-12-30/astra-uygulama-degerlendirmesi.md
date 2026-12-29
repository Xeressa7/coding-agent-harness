## (a) Kısa hüküm — PR-1 uygulama kapısı

**Kararım: CONDITIONAL NO-GO. PR-1 doğru yönde, fakat mevcut haliyle commit etmeni onaylamıyorum.** PR-1 içinde sınırlı düzeltmeler yapıp ardından commit et. PR-2 veya PR-3'e henüz geçme.

Anlattığın uygulama, tasarım kapısındaki temel ayrımı koruyor: **legacy politikanın ne yapması gerektiğini değiştirmeden, mevcut politika altında neyin mümkün olduğunu araştırıyor.** Bu önemli bir başarı.

Ancak iki iddianın henüz yeterince savunulabilir olduğunu düşünmüyorum:

1. **Optimum bulunduğu iddiası** — özellikle fallback completion ve kısmi eleme bakımından.
2. **İyileşme bulunduğu izlenimi** — özellikle weak-worker artefaktı bakımından.

Bunlar aynı problem değil. Bir optimizer matematiksel olarak doğru çalışıp operasyonel olarak daha kötü kadroyu seçebilir.

| Bulgu | Seviye | Commit öncesi karar |
|---|---|---|
| Fallback optimumunun korunmasının gerekçelendirilmesi | **P0** | Kanıt, bağımsız oracle ve doğru kapsam beyanı |
| `optimality_proven` ile gerçek arama kapsamının uyumu | **P0** | Domain ve pruning doğruluğunu güvenceye al |
| FEASIBLE artışının kalite iyileşmesi gibi yorumlanabilmesi | **P0 — raporlama** | Terminoloji ve sonuç metnini düzelt |
| Weak-worker seçiminin kendisi | P0 değil | Legacy artefaktı olarak koru ve belgele |
| `legacy_llm` baseline provenance | P1; yanlış karşılaştırma varsa P0 | Kaynağı ve karşılaştırılabilirliği açıkla |
| Tam suite + format check | Gate koşulu | Yeşil olmadan commit etme |

**Objective'i PR-1'de değiştirmeyi önermiyorum.** Tersine, şimdi değiştirmenin deneyin değerini azaltacağını düşünüyorum.

Bu değerlendirme verdiğin uygulama özeti ve sonuçlar üzerinden. Kaynak kodu, testlerin içeriğini ve önceki tasarım kapısının tam metnini doğrudan inceleyemediğim için aşağıdaki doğruluk maddelerini doğrulanmış kod bulguları değil, commit öncesi ispat yükümlülükleri olarak koyuyorum.

---

## (b) Weak-worker artefaktı — optimizer doğru, sonuç tartışmalı

### Önce teşhisi doğru koyalım

`plus-opencode-go-cold` sonucu bana göre PR-1'in en değerli bulgularından biri.

| Özellik | Legacy reference | Optimizer reference |
|---|---|---|
| Outcome | DEGRADED | FEASIBLE |
| Worker | GPT-6.3-Astra | GPT-6-Luna |
| Worker yetkinliği | Daha yüksek | Daha düşük |
| Ana rollerin model çeşitliliği | Düşük | Daha yüksek |
| Legacy validator kabulü | Evet | Evet |

Burada optimizer'ın hatalı davrandığına dair bir kanıt yok. Tam tersine, tarif ettiğin objective'i doğru uyguluyor olabilir.

Fakat bu sonucu **yalnızca legacy policy boşluğuna** bağlamana da karşı çıkıyorum. Üç bileşenin etkileşimi söz konusu:

1. **Legacy policy:** Worker için mutlak yetkinlik tabanı tanımlamıyor.
2. **Legacy validator:** Belirli model yoğunlaşmalarını degradation olarak değerlendiriyor.
3. **Lab objective:** FEASIBLE olmayı, role-fit kaybının büyüklüğünden bağımsız olarak DEGRADED olmaya tercih ediyor.

Üçüncü madde özellikle önemli. Bu, legacy politikanın zorunlu sonucu değil; bizim objective tercihimiz.

Lexicographic objective şu davranışı açıkça kabul ediyor:

> Geçerli bir FEASIBLE kadro, worker yetkinliğinde ne kadar kayıp yaşanırsa yaşansın, geçerli bir DEGRADED kadrodan üstündür.

Bu sıralama **policy uyumluluğu araştırması** için savunulabilir. Gerçek ekip kalitesi optimizasyonu için henüz savunulamaz.

### `avoidable_degradation` yanıltıcı mı?

**Nitelemesiz kullanıldığında evet. Teknik tanım olarak yanlış değil.**

Şu iki önerme aynı şey değil:

- Legacy kuralları altında DEGRADED olmayan bir kadro bulunabiliyordu.
- Legacy reference daha iyi bir kadro seçebilirdi.

İlkini gösterdin. İkincisini henüz göstermedin.

Hatta birinci önermenin doğru olması, ikinci önermenin yanlış olmasıyla tamamen uyumlu.

Bu nedenle yeni comparison alanının adını, henüz commit edilmemişken, tercihen şöyle değiştirirdim:

`avoidable_degradation` → **`legacy_degradation_avoidable`**

Alternatif olarak daha açıklayıcı:

`legacy_feasible_witness_found`

Ben ilkini tercih ederim; ancak semantiği kesin tanımlanmalı.

| Değer | Anlam |
|---|---|
| `true` | Geçerli legacy DEGRADED sonucuna karşı geçerli bir FEASIBLE witness bulundu. |
| `false` | Legacy DEGRADED ve tanımlanmış domain üzerinde FEASIBLE çözüm bulunmadığı eksiksiz aramayla gösterildi. |
| `null` | Legacy DEGRADED değil veya negatif sonuca ulaşmak için yeterli arama kanıtı yok. |

Önemli asimetri: **Pozitif witness için exhaustive search gerekmez; negatif iddia için gerekir.**

Yani yarıda kesilmiş bir arama FEASIBLE bulmuşsa `true` diyebilirsin. Bulamamışsa `false` diyemezsin.

### README'ye eklenmesini istediğim metin

> **Interpretation of FEASIBLE improvements**
>
> The optimizer measures compliance with the frozen legacy policy under the declared lab objective. A transition from DEGRADED to FEASIBLE does not establish an improvement in expected task quality, worker capability, reliability, or production suitability.
>
> In `plus-opencode-go-cold`, the optimizer selects GPT-6-Luna as worker to satisfy the legacy policy without degradation, despite its lower worker capability relative to the legacy reference selection. This is permitted by the absence of an absolute worker capability floor and preferred by the FEASIBLE-first objective.
>
> This is a documented policy/objective interaction, not evidence that the resulting crew is operationally superior.

Bir de sonuç özetinin dili değişmeli.

**İstemediğim:**

> Optimizer improved 5 of 10 degraded crews.

**İstediğim:**

> For 5 of 10 legacy DEGRADED scenarios, the optimizer found a validator-accepted FEASIBLE assignment within the declared search domain. This measures the avoidability of legacy degradation, not operational crew quality.

### Rapor için küçük ama önemli bir ek

`objective_delta` yalnızca ilk farklı bileşeni gösteriyorsa, bu vaka raporda sadece `outcome` olarak görünecek.

Bu matematiksel karşılaştırma için doğru; analitik değerlendirme için yetersiz.

En azından FEASIBLE'a geçen beş senaryoda şu bilgileri ayrıca göster:

- Legacy ve optimizer worker modeli.
- İki worker'ın mevcut role-fit skorları; skor yoksa `unknown`.
- Worker role-fit gerilemesi olup olmadığı.
- Mümkünse toplam role-fit farkı.
- Assurance gap değişikliği.

Örneğin:

| Scenario | Outcome transition | Worker change | Worker fit regression |
|---|---|---|---|
| plus-opencode-go-cold | DEGRADED → FEASIBLE | Astra → Luna | Yes, mevcut skorlar doğruluyorsa |

Burada yeni benchmark veya yeni değerlendirme mekanizması istemiyorum. Mevcut kanıtı görünür kılmanı istiyorum.

**Sadece cold senaryosunu elle açıklamakla yetinme. Diğer dört outcome geçişini de aynı açıdan kontrol et.**

### Objective şimdi değişmeli mi?

**Hayır.**

PR-1'de şunları yapma:

- Worker capability floor ekleme.
- FEASIBLE-first sıralamasını değiştirme.
- Luna'ya özel ceza ekleme.
- Role-fit'i outcome'un önüne taşıma.
- Legacy validator'a yeni degradation kuralı ekleme.
- Yeni sonuçları daha makul göstermek için objective tuning yapma.

Bunların tamamı deneyin bağımsız değişkenini değiştirir.

Bu vakayı bir **karakterizasyon testi** olarak sabitle. Testin mesajı “Luna iyi worker'dır” değil, “legacy-v1 + legacy-lab-objective-v1 bu trade-off'a izin verir” olmalı.

PR-3 / policy v2 tartışmasında ise bu vaka doğrudan tasarım girdisi olsun.

---

## (c) Fallback exhaustive beyanı — en önemli teknik P0

Burada iki şeyi ayırıyorum:

- **Exhaustive enumeration:** Bütün kombinasyonları fiilen dolaşmak.
- **Exact optimization:** Daha iyi olabilecek hiçbir kombinasyonu haksız yere elemeden optimumu bulmak.

PR-1 için ikincisi gerekli. Birincisi zorunlu değil.

Dolayısıyla Cartesian product'ı dolaşmıyor olman kendi başına bir hata değil. Hatta gereksiz kombinasyonları dolaşmaman tercih edilir.

Ancak:

> Fallback yalnızca tie-break'i değiştiriyor ve roller bağımsız.

ifadesini henüz doğruluk kanıtı olarak kabul etmiyorum. Bu, kanıtlanması gereken öncül.

### Optimumu korumak için gereken koşullar

Sabit bir primary assignment'a `P`, fallback completion'a `F` diyelim.

Objective şu biçime indirgenebiliyorsa:

\[
O(P,F) = (A(P), T(P,F))
\]

Burada:

- \(A(P)\): outcome, assurance gaps, scoring coverage, role-fit ve cost bileşenlerinin tamamı.
- \(T(P,F)\): kanonik tie-break.

O zaman sabit bir `P` için yalnızca en küçük geçerli tie-break'e sahip fallback completion'ı tutmak yeterlidir.

\[
F^*(P)=\arg\min_{F \in Valid(P)} T(P,F)
\]

Dolayısıyla global optimum:

\[
\min_P O(P,F^*(P))
\]

üzerinden bulunabilir.

**Ama bu indirgeme için aşağıdaki koşullar gerçek kodda sağlanmalı.**

| Koşul | Gereklilik |
|---|---|
| Fallback objective invariance | Geçerli fallback'ler outcome ve assurance dahil non-tie-break bileşenleri değiştirmiyor. |
| Candidate completeness | Zorunlu fallback rollerinin tüm domain-içi adayları değerlendirilebilir. |
| Canonical ordering | Aramanın traversal sırası, gerçek objective tie-break sırasıyla uyumlu. |
| Safe pruning | Elenen hiçbir dal daha iyi geçerli completion içeremiyor. |
| Full validation | Döndürülen completion tam `check()` tarafından kabul ediliyor. |
| Empty completion handling | Hiç geçerli completion yoksa primary yanlışlıkla geçerli sayılmıyor. |

Özellikle **assurance gaps** maddesini gözden kaçırma. Fallback cost'u değiştirmiyor olması tek başına yeterli değil. Herhangi bir fallback seçimi degradation reason üretiyor veya kaldırıyorsa indirgeme bozulabilir.

### Bağımsızlık gerçekten gerekli mi?

İlginç biçimde, tarif ettiğin algoritma için her zaman gerekli değil.

İki farklı uygulama olabilir:

**A. Rol bazlı greedy:**

- Main için ilk geçerli fallback'i seç.
- Worker için ilk geçerli fallback'i seç.
- Önceki kararlara geri dönme.

Bu durumda rol bazlı bağımsızlık veya eşdeğer bir güvenli seçim kanıtı gerekir.

**B. Lexicographic backtracking:**

- Karar değişkenlerini objective tie-break sırasına göre dolaş.
- Adayları kanonik sırada dene.
- Gerekirse önceki fallback kararlarına geri dön.
- İlk tam geçerli completion'da dur.

Bu durumda fallback'ler arasında bağımlılık olsa bile, traversal gerçekten lexicographic ise ve pruning güvenliyse ilk tam geçerli completion optimum olabilir.

Yani sana önceki uyarımı şu şekilde netleştiriyorum:

**İlk geçerli fallback'i bulmak yeterli değildir. Objective sırasındaki ilk geçerli completion'ı bulduğunu göstermek yeterlidir.**

Bu iki ifade arasında önemli fark var.

### Mevcut test bunu kanıtlıyor mu?

Testlerin adından bunu söyleyemem.

Özellikle küçük brute-force oracle'ın optimizer'ın kendi fallback completion helper'ını çağırması durumunda test, bu konuda bağımsız bir oracle değildir.

Commit öncesi aşağıdaki kapsamı istiyorum:

| Test vakası | Beklenen doğrulama |
|---|---|
| Tek zorunlu fallback, çok aday | En küçük geçerli tie-break seçiliyor. |
| Birden fazla zorunlu fallback | Cartesian oracle ile birebir optimum eşitliği. |
| İlk kanonik aday geçersiz | Sonraki geçerli aday bulunuyor. |
| Hiç geçerli completion yok | Sahte çözüm üretilmiyor. |
| Aday sırası permütasyonu | Aynı optimum ve aynı digest elde ediliyor. |
| Farklı provider/model kombinasyonları | Cross-provider domain eksiksiz uygulanıyor. |
| Birden fazla geçerli completion | Non-tie-break objective bileşenleri gerçekten aynı kalıyor. |
| Okunabilir ve okunamayan quota karışımı | Zorunlu/opsiyonel fallback domain ayrımı korunuyor. |

Bağımsız oracle'ın çalışma şekli şu olmalı:

1. Küçük fixture üzerinde bütün primary assignment'ları üret.
2. Her primary için zorunlu fallback'lerin gerçek Cartesian product'ını üret.
3. Her tam kadroyu doğrudan `check()` ile değerlendir.
4. Geçerli kadroların objective'lerini hesapla.
5. Global minimumu seç.
6. Optimizer sonucu ile **tam objective tuple ve seçilen kadro** düzeyinde karşılaştır.

Oracle, optimizer'ın pruning veya completion kodunu kullanmamalı.

Bu test matematiksel ispatın yerine geçmez; ancak yazılı doğruluk gerekçesini uygulama düzeyinde son derece iyi destekler.

### README beyanını değiştir

Mevcut:

> Exhaustive fallback search over all cross-provider candidates.

Bu ifade, okuyucunun bütün fallback kombinasyonlarının değerlendirildiğini düşünmesine neden olabilir. Değiştir.

Önerim:

> **Search strategy**
>
> The optimizer performs exhaustive primary-assignment search within the declared legacy domain, subject to sound pruning and the configured search budget.
>
> Mandatory fallback assignments are resolved through canonical constraint-directed backtracking. The optimizer does not enumerate every fallback Cartesian product. For a fixed primary assignment, valid fallback choices are required to preserve all non-tie-break objective components. The first valid completion in objective tie-break order is therefore sufficient to retain the optimal completion for that primary assignment.
>
> Optional fallbacks for readable quotas are outside the declared search domain.

Bunu ancak yukarıdaki öncülleri gerçek kod üzerinden doğruladıktan sonra yaz.

**Kararım: Cartesian enumeration'a dönmek zorunda değilsin. Ancak exact completion iddiasını gerekçelendirmek zorundasın.**

---

## (d) Diğer P0'lar ve acceptance denetimi

### P0-1 — `optimality_proven = search_complete` koşulsuz doğru değil

Burada en fazla itiraz ettiğim nokta bu.

Bir algoritmanın kendi arama ağacını bitirmiş olması, tanımlanmış problem üzerinde optimum bulduğunu otomatik olarak göstermez.

Örneğin yanlış bir pruning kuralı da bütün kalan ağacı hızla bitirir ve `search_complete=true` üretebilir.

Şu ayrımı koru:

- `search_complete`: Tanımlanmış arama prosedürü bütçe nedeniyle kesilmedi.
- `optimality_proven`: Tanımlanmış domain üzerinde daha iyi bir geçerli çözüm bulunmadığı, exact search sözleşmesi kapsamında gösterildi.

İkisi mevcut exact solver için aynı boolean değere sahip olabilir. Bunda sorun yok.

Fakat bu eşitlik bir **algoritmik doğruluk sonucudur**, tanım gereği doğru bir eşitlik değildir.

Şu invariant'ları istiyorum:

| Durum | search_complete | optimality_proven |
|---|---:|---:|
| Exact search tamamlandı, optimum bulundu | true | true |
| Node budget nedeniyle kesildi | false | false |
| Geçerli incumbent var ama arama kesildi | false | false |
| Desteklenmeyen policy/objective | Optimum iddiası yok | false |
| Geçersiz input veya solver hatası | Optimum iddiası yok | false |

Geçerli bir legacy `INFEASIBLE` sonucu ile hiç geçerli çözüm üretilememesini de birbirine karıştırma.

`both-held` vakasındaki `INFEASIBLE`, validator tarafından kabul edilen bir legacy outcome ise optimizer bunu doğru biçimde optimal sonuç olarak döndürebilir. Bu, solver'ın hata vermesinden veya geçersiz input'tan farklıdır.

### P0-2 — Main+worker partial pruning doğruluğu

Fallback kadar önemli, hatta potansiyel olarak daha riskli bir nokta.

Şu ifade beni tek başına rahatlatmıyor:

> Main+worker için `check()` üzerinde kısmi ön eleme var.

`check()` tam kadro doğrulamak üzere tasarlandıysa eksik kadroda verdiği bir hata, tamamlanmış kadronun da geçersiz olacağını göstermeyebilir.

Pruning için gereken özellik şu:

\[
RejectPartial(p)
\Rightarrow
\forall c \in Completions(p),\; Invalid(p+c)
\]

Örneğin:

- Eksik reviewer problemi sonradan giderilebilir.
- Eksik fallback problemi sonradan giderilebilir.
- Eksik zorunlu rol problemi sonradan giderilebilir.
- Bazı cross-role koşulları ancak tam kadroda anlamlı olabilir.

Dolayısıyla **kısmi `check()` sonucundaki her problemi pruning sebebi olarak kullanamazsın.**

İstediğim:

- Pruning'e izin verilen problem türlerinin açık listesi.
- Her biri için neden completion ile düzeltilemeyeceğinin kısa gerekçesi.
- Küçük bağımsız brute-force oracle ile pruning açık/kapalı sonuç eşitliği veya eşdeğer kapsamda doğrulama.

Bu zaten uygulanmış olabilir. Uygulanmışsa yeniden yazma; gerekçesini görünür yap.

### P0-3 — `declared_domain` optimum iddiasını gerçekten sınırlamalı

PR-1, bütün olası legacy kadroları optimize etmiyor.

Verdiğin tanıma göre:

| Karar değişkeni | Arama kapsamı |
|---|---|
| Primary model seçimi | Rol-uygun satırlar |
| Effort | Legacy `effort_hints` ile sabit |
| Unsupported effort | `None` |
| Reviewer omission | Tanımlanmış legacy domain kapsamında |
| Mandatory fallback | Cross-provider adaylar |
| Optional fallback | Hariç |
| Policy | `legacy-v1` |
| Objective | `legacy-lab-objective-v1` |

Bu kapsam makul.

Ancak README ve JSON raporunun okuyucuya şu sonucu vermemesi gerekir:

> Optimizer found the best possible crew supported by the providers.

Doğru ifade:

> Optimizer found the optimal validator-accepted assignment within the declared legacy lab search domain.

Ayrıca legacy reference kadrosunun aynı domain içinde bulunup bulunmadığını kontrol et.

Bu özellikle şu iddia için önemli:

> Optimizer cannot be worse than legacy reference.

Legacy reference bazı domain dışı effort veya optional fallback seçimleri yapıyorsa, bu genel matematiksel garanti değildir. 17 senaryoda gözlemlenmiş bir sonuç olarak kalır.

### P0-4 — Alternatives sözleşmesini netleştir

Bu, tanımına bağlı olarak P0 olabilir.

Her primary için yalnızca en iyi fallback completion tutuluyorsa `alternatives` şu iki anlamdan hangisini taşıyor?

1. Global objective sırasındaki sonraki en iyi tam kadrolar.
2. Farklı primary assignment'lara sahip en iyi alternatifler.

Bunlar eşdeğer değil.

Örneğin aynı primary'nin üç farklı geçerli fallback completion'ı global sıralamada ilk üçü oluşturabilir. Sen yalnızca birini tutuyorsan global top-3 üretmiyorsun.

Benim tercihim ikinci sözleşme:

> Alternatives are ranked distinct primary assignments, each represented by its canonical optimal mandatory-fallback completion.

Bu hem daha yararlı hem de mevcut algoritmanla uyumlu olabilir.

`optimality_proven` bayrağının best solution'ı mı, alternatif sırasını da mı kapsadığını ayrıca belirt.

Eğer şu anda “global next-best complete crews” sözü veriyorsan düzeltmen P0. Sadece farklı primary kadrolar vaat ediyorsan dokümantasyon ve test yeterli.

---

## Rapor ve metriklerin değerlendirilmesi

### 17 senaryo sonucu güçlü, ama henüz üretim başarısı değil

| Metrik | Legacy | Optimizer | Yorum |
|---|---:|---:|---|
| FEASIBLE | 6 | 11 | Legacy policy kapsamında +5 |
| DEGRADED | 10 | 5 | Legacy policy kapsamında −5 |
| INFEASIBLE | 1 | 1 | Değişmedi |
| INVALID | 0 | 0 | Olumlu |
| Completed search | — | 17/17 | Arama kapsamı doğrulanmalı |
| Proven optimal | — | 17/17 | Exactness öncüllerine bağlı |

Buradaki en önemli bulgun bence `11 FEASIBLE` değil.

**Legacy reference'ın ürettiği 10 DEGRADED sonucun 5'inde, mevcut kurallar değiştirilmeden FEASIBLE witness bulunabilmesi.**

Bu, selection logic ile policy constraints arasındaki farkı ölçüyor.

Kalan beş vaka için ise ancak exactness doğrulamasından sonra şunu söyleyebilirsin:

> No FEASIBLE assignment exists within the declared legacy search domain.

“Bu beş durumda degradation kaçınılmazdır” şeklindeki sınırsız ifade fazla güçlü.

### Objective delta dağılımı

| İlk farklı bileşen | Senaryo |
|---|---:|
| Outcome | 5 |
| Assurance gaps | 3 |
| Role-fit | 1 |
| Tie-break | 6 |
| Equal | 2 |
| Toplam | 17 |

Bu tablo kendi içinde tutarlı.

Ancak raporda şunları ayır:

- **5 outcome farkı**
- **4 outcome dışı, tie-break öncesi objective farkı**
- **6 yalnızca kanonik sıralama farkı**
- **2 eşitlik**

Altı tie-break farkını kesinlikle “iyileşme” sayma.

Ayrıca assurance gap veya role-fit farkı için yönü göster. `first_difference` tek başına hangi tarafın tercih edildiğini anlatmıyor.

### `legacy_llm` baseline

Canlı probe koşmaman doğru. PR-1'e yeniden LLM maliyeti ve nondeterminism eklememelisin.

Ama dokümanlı probe sonucunun provenance'ı açık olmalı:

- Tarih veya artifact referansı.
- Gerçek probe mu, elle aktarılmış sonuç mu?
- Aynı senaryo girdisine mi ait?
- Aynı legacy validator/policy sürümüne mi ait?
- Picks yeniden doğrulandı mı?
- Objective sonradan hesaplandı mı?
- Eksik alanlar gerçekten `null` mı?

Özellikle mevcut optimizer `input_digest` değerini geçmiş LLM probe'unun da doğrulanmış input kimliğiymiş gibi sunma.

Eğer geçmiş artifact yalnızca outcome içeriyorsa, picks veya objective uydurma; eksik bırak.

Tercih edeceğim etiket:

> Historical documented LLM probe; not rerun for PR-1.

Bu şartlarda `legacy_llm` karşılaştırma tablosunda bulunabilir.

### Search stats ve performans

38.763 primary node, 17.964 validator çağrısı ve yaklaşık 9,8 saniye lab-only referans için makul görünüyor.

Ancak `max_nodes` yalnızca primary node sayıyorsa, bunun bütün solver maliyetini sınırladığını iddia etme. Fallback backtracking kendi içinde önemli miktarda iş yapabilir.

Rapor için en azından şu ayrımı koru:

- Primary nodes visited.
- Full validator calls.
- Fallback completion attempts.
- Pruned primary branches.
- Budget exhaustion reason.

Elapsed time fingerprint veya deterministik optimizer sonucunun parçası olmamalı; scenario evaluation katmanında ölçülmesi doğru.

Bu performans başlığını mevcut bilgilerle P0 saymıyorum.

---

## Acceptance checklist

Verdiğin bilgiye göre kapının mevcut durumu:

| Acceptance kriteri | Durum |
|---|---|
| Lab-only izolasyon | ✅ Beyana göre |
| `/model advise` değişmedi | ✅ Beyana göre |
| `check()` değişmedi | ✅ Beyana göre |
| `reference_answer()` değişmedi | ✅ Beyana göre |
| Snapshot / LLM probe değişmedi | ✅ Beyana göre |
| 27 Aralık kararı korunuyor | ✅ Beyana göre |
| Deterministik canonical input ve digest | ✅ Test bildirildi |
| Versioned policy/objective | ✅ |
| Legacy baseline korunuyor | ✅ |
| 17 senaryoda INVALID yok | ✅ |
| Incomplete search dürüst raporlanıyor | ✅ Temel davranış |
| Exhaustive primary search | 🟡 Pruning doğruluğu doğrulanmalı |
| Exact fallback completion | 🟡 Kanıt ve bağımsız oracle gerekli |
| Optimality claim | 🟡 Yukarıdakilere bağlı |
| Alternatives semantics | 🟡 Açık sözleşme gerekli |
| Weak-worker artefaktının görünürlüğü | 🔴 Düzeltilmeli |
| Avoidable degradation terminolojisi | 🔴 Düzeltilmeli |
| Historical LLM provenance | 🟡 Kontrol edilmeli |
| Tam suite + format | ⏳ Bekleniyor |

179 hedefli testin geçmesi iyi bir sinyal. Fakat exact optimizer için asıl kritik test sayısı değil, bağımsız oracle'ın kapsamı.

---

## (e) Sonraki adım — sıralamayı koru

**PR-1'de kal. Küçük bir PR-1 hardening pass yap. Sonra commit et.**

Önerdiğim commit öncesi sıra:

### 1. Exactness hardening

- [ ] Fallback non-tie-break invariance doğrula.
- [ ] Canonical backtracking sırasının objective ile aynı olduğunu doğrula.
- [ ] Bağımsız Cartesian fallback oracle kapsamını doğrula veya genişlet.
- [ ] Main+worker pruning kurallarını gerekçelendir.
- [ ] `optimality_proven` sözleşmesini declared domain ile sınırla.
- [ ] Alternatives kapsamını netleştir.

### 2. Reporting hardening

- [ ] `avoidable_degradation` alanını legacy policy kapsamında açıkça nitele.
- [ ] Incomplete negative sonuçlarda `null` davranışını test et.
- [ ] Weak-worker artefaktını README'ye ekle.
- [ ] Beş FEASIBLE geçişinde worker fit regression kontrolü yap.
- [ ] Tie-break farklarını iyileşme olarak sunma.
- [ ] Historical LLM provenance'ı açıkla.
- [ ] Exhaustive fallback ifadesini exact canonical completion olarak düzelt.

### 3. Gate verification

- [ ] 17 senaryoyu yeniden üret.
- [ ] Legacy baseline: `6 / 10 / 1 / 0`.
- [ ] Optimizer sonuçlarının yeniden üretilebilirliğini doğrula.
- [ ] Tam suite yeşil.
- [ ] Ruff, pyright, format yeşil.
- [ ] Production routing ve frozen policy dosyalarında istenmeyen değişiklik olmadığını son diff üzerinden doğrula.

Bu düzeltmeler domain veya doğruluk hatası ortaya çıkarmıyorsa optimizer'ın `11 / 5 / 1 / 0` sonucunun değişmesini beklemem. Ancak bir doğruluk hatası ortaya çıkarsa eski sayıları korumaya çalışma; raporu yeni kanıta göre güncelle.

### 4. Commit ve devam

Bunlar tamamlandıktan sonra PR-1 commit edilebilir.

Önerdiğim commit mesajı:

`feat(lab): add exact legacy crew optimizer and scenario comparison`

Ardından tasarım kapısındaki PR-2 sırasına devam et. Worker capability floor ve FEASIBLE-first objective tartışmasını PR-3/policy v2 kapsamında ele al.

---

## Astra'nın nihai kapı kararı

| Karar | Hüküm |
|---|---|
| Yaklaşım | **APPROVED** |
| Legacy objective v1 | **KEEP** |
| Weak-worker sonucu | **KEEP AND CHARACTERIZE** |
| Cartesian fallback enumeration zorunluluğu | **NO** |
| Fallback exactness kanıtı | **REQUIRED** |
| Raporun mevcut yorumlama dili | **REVISE** |
| Şimdi commit | **NO-GO** |
| Sınırlı P0 düzeltmelerinden sonra commit | **GO — doğrulama koşuluyla** |
| Doğrudan PR-2/PR-3 | **NO** |

Son olarak özellikle şunu vurguluyorum:

**PR-1'in başarısı 11 FEASIBLE üretmesi değil, legacy politikanın kendi kuralları altında hangi sonuçları teşvik ettiğini dürüstçe gösterebilmesidir.**

Luna vakasını ortadan kaldırmak için optimizer'ı şimdi değiştirirsen, politika tasarımında bulduğun en önemli karşı örneklerden birini görünmez hale getirirsin. Onu koru. Fakat optimum iddiasını da algoritmanın gerçekten ispatlayabildiğinden bir adım ileri taşıma.
