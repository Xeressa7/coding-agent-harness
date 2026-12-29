# Astra — CrewOptimizer tasarım kapısı değerlendirmesi

**Kararım: Deterministik optimizasyon motorunun geliştirilmesini onaylıyorum. Üretimde kadro seçme yetkisinin bu motora devredilmesini ise henüz onaylamıyorum.** Bunlar iki ayrı karar ve iki ayrı teslimat olmalı.

P0 için **Seçenek C'nin shadow-mode (gölge değerlendirme) biçimini**, hedef mimari olarak ise **Seçenek A'yı** öneriyorum. Aradaki geçiş, ürün sahibinin açık kararıyla yapılmalı.

Ayrıca mevcut tasarımda üç önemli problemi görüyorum:

1. Mevcut `check()` içerisindeki bazı sezgisel kalite kuralları, yanlışlıkla evrensel geçerlilik koşulu haline getirilmiş.
2. `DEGRADED`, birbirinden oldukça farklı durumların toplandığı bir kategori olmuş. Bu haliyle optimizasyon hedefi olarak kullanılması güvenilir değil.
3. Deterministik seçim, daha kaliteli seçim anlamına gelmiyor. Elimizdeki veriler şu anda yalnızca daha tutarlı, denetlenebilir ve belirli bir politikaya göre karşılaştırılabilir seçim yapabileceğimizi gösteriyor.

Aşağıdaki tasarım, verdiğiniz kod ve veri özeti üzerinden yaptığım mimari değerlendirmedir; çalıştırılmış bir repo incelemesi veya deney sonucu değildir.

---

# (a) Mimari karar ve 27 Aralık ürün kararı

## A.1. Seçeneklerin değerlendirilmesi

| Ölçüt | A — Deterministik | B — LLM, ilk N arasından seçer | C — Gölge geçiş |
|---|---|---|---|
| Tekrarlanabilirlik | Çok yüksek | Orta | Her iki yol ayrı ölçülebilir |
| Karar açıklanabilirliği | Yüksek | Kısmi | Yüksek |
| Model yanlılığı | Seçim katmanında kaldırılır | Devam eder | Ölçülebilir |
| Harness katkısını izole etme | Güçlü | Zayıf | Güçlü deney zemini |
| Mevcut ürün kararıyla uyum | Karar değişikliği gerekir | Kısmi | Tam |
| Geri dönüş maliyeti | Orta | Orta | Düşük |
| P0 önerim | Hedef mimari | Hayır | **Evet** |

### Neden B değil?

B ilk bakışta makul bir uzlaşma gibi görünüyor. Ancak temel sorunu çözmüyor.

Motor şu üç kadroyu üretmiş olsun:

| Kadro | Politika sonucu | Tahmini maliyet |
|---|---|---:|
| K1 | En iyi dengeli sonuç | 10 |
| K2 | Biraz daha düşük kalite göstergesi | 14 |
| K3 | Daha yüksek bağımsızlık | 12 |

LLM K2'yi seçerse şu sorular açıkta kalır:

- Hangi ölçülebilir gerekçeyle seçti?
- Aynı girdiler yarın aynı sonucu verecek mi?
- Model, kendi ailesine yakın bir adayı mı tercih etti?
- Politika motorunun bilmediği meşru bir özelliği mi değerlendirdi?
- Bu özellik neden politika girdisi değil?

LLM gerçekten yeni ve önemli bir ayrım keşfediyorsa onun doğru yeri, **görev profili veya eksik politika girdisi** olmalıdır. Son aşamada açıklanamayan bir tercih yetkisi değil.

Üstelik B, 27 Aralık kararıyla da tam uyumlu değil. Çünkü artık model bütün uygun aday listesinden kadro kurmuyor; kodun önceden kurduğu N kadrodan birini seçiyor.

B'yi ancak ayrı bir deney kolu olarak anlamlı buluyorum.

## A.2. Önerdiğim C biçimi

P0'da:

```text
                         Frozen decision input
                                  │
                   ┌──────────────┴──────────────┐
                   │                             │
             LLM proposer                 CrewOptimizer
             mevcut ürün yolu             shadow / lab
                   │                             │
                   └──────────────┬──────────────┘
                                  │
                         Independent validator
                                  │
                           Comparison report
```

- `/model advise` mevcut davranışını korur.
- Kullanıcıya sunulan öneriyi hâlâ mevcut LLM proposer oluşturur.
- Optimizer aynı dondurulmuş girdiler üzerinde bağımsız değerlendirme yapar.
- Optimizer, mevcut öneriyi değiştirmez.
- Optimizer sonucu otomatik uygulanmaz.
- Optimizer sonucu LLM prompt'una verilmez.
- Karşılaştırma raporu ayrı tutulur.

Bu son iki madde önemli. Aksi halde baseline'ı kirletirsiniz.

## A.3. Hedef mimari

Ürün sahibi onayından sonra:

```text
User intent
    │
    ▼
Task profiler ────── LLM kullanılabilir
    │
    ▼
Validated task profile
    │
    ▼
Deterministic policy + optimizer
    │
    ├── Recommended crew
    ├── Alternatives
    ├── Limitations
    └── Decision trace
             │
             ▼
       Explanation ─── LLM kullanılabilir
             │
             ▼
       User apply/dismiss
```

Burada da LLM tamamen etkisiz değildir. Görev profilini değiştirerek seçimi etkileyebilir.

Bu nedenle görev profili:

- Şemalı,
- Kullanıcıya görünür,
- Düzenlenebilir,
- Kaynağı belirtilmiş,
- Aynı girdilerle tekrar oynatılabilir

olmalıdır.

LLM'nin görev profilini çıkarırken kullanıcının maliyet sınırını kaldırmasına, güvence politikasını gevşetmesine veya zorunlu bir rolü sessizce opsiyonel yapmasına izin verilmemeli.

**Nihai karar yetkisi her durumda kullanıcıda kalmalı.** Deterministik öneri, otomatik kadro uygulaması anlamına gelmemeli.

---

# (b) Bileşen sözleşmeleri ve veri modeli

## B.1. Sorumlulukların ayrılması

Önerdiğim mantıksal modül sınırları:

| Bileşen | Sorumluluk |
|---|---|
| `core/capability.py` | Kanıtları ve rol yetkinliği göstergelerini üretir |
| `core/effort_policy.py` | Desteklenen effort seçeneklerini ve effort politikasını belirler |
| `core/crew_policy.py` | Görev ve kullanıcı tercihlerini efektif kurallara dönüştürür |
| `core/crew_optimizer.py` | Geçerli kadroları arar, sıralar, alternatif üretir |
| `core/crew_validation.py` | Bir kadroyu optimizasyondan bağımsız doğrular |
| `core/crew_evaluation.py` | Geçerli kadronun güvence, kanıt ve maliyet değerlendirmesini üretir |
| `core/crew_proposal.py` | Mevcut proposer, API adaptasyonu ve geçiş uyumluluğu |
| `scenario/evaluate.py` | Deney, replay, karşılaştırma ve raporlama |

Bunlar hedef sorumluluk sınırları. İlk PR'da yedi dosyalık bir refactor istemiyorum.

## B.2. Optimizer girdi sözleşmesi

Optimizer'ın temel sözleşmesi:

`OptimizationRequest → OptimizationResult`

Optimizer'ın kendisi mümkün olduğunca **saf fonksiyon** olmalı.

### `OptimizationRequest`

| Alan | İçerik |
|---|---|
| `listed` | Dondurulmuş aday satırları |
| `task_profile` | Görev türü, karmaşıklık, risk, gerekli roller |
| `policy_profile` | Kanıt, güvence, maliyet ve dayanıklılık tercihleri |
| `resource_facts` | Plan, kullanılabilir kota, havuz ilişkileri, fiyat ve kapasite |
| `capability_snapshot_id` | Kullanılan yetkinlik verisinin kimliği |
| `as_of` | Freshness değerlendirmesinin zamanı |
| `policy_version` | Kuralların sürümü |
| `objective_version` | Sıralama fonksiyonunun sürümü |
| `search_config` | Alternatif sayısı, arama sınırı, kullanılan arama modu |

Optimizer şunları yapmamalı:

- Provider'a canlı istek atmak.
- LLM çağırmak.
- Sistem saatini doğrudan okumak.
- Kullanıcı ayarlarını arama sırasında yeniden yüklemek.
- Global cache değişiminden etkilenmek.

Canlı bilgiler optimizer çağrısından **önce** toplanmalı ve snapshot haline getirilmelidir.

Aynı snapshot + aynı politika + aynı görev profili = aynı sonuç.

### `Listed` hakkında kritik nokta

Bugünkü `Listed` satırları başlangıç için yeterli; fakat uzun vadede tek başına yeterli değil.

Özellikle `refused(role → neden)` alanında şu ayrımı yapmak gerekecek:

| Red türü | Örnek | Yeni politika yeniden değerlendirebilir mi? |
|---|---|---|
| Gerçek erişim engeli | Model planda yok | Hayır |
| Teknik uyumsuzluk | Gerekli araç desteği yok | Hayır |
| Kullanıcı yasağı | Eğitimde kullanım kabul edilmiyor | Hayır |
| Politika tercihi | Capability kanıtı yetersiz | Evet |
| Eski sezgisel kural | Daha ucuz aday var | Evet |

Eğer eski politika adayları optimizer'a ulaşmadan eliyorsa, yeni optimizer gerçekte aday uzayını optimize etmiyor demektir.

P0'da `Listed` korunabilir; fakat red gerekçelerinin hangi katmandan geldiği kaybolmamalı.

---

## B.3. Görev profili

Görev profilinin model adlarından tamamen bağımsız olmasını istiyorum.

| Parametre | Örnek değerler |
|---|---|
| `task_kind` | documentation, bugfix, frontend, migration, general |
| `complexity` | low, medium, high |
| `risk` | low, normal, high, critical |
| `required_roles` | leader, worker, designer |
| `review_requirement` | disabled, preferred, required |
| `required_capabilities` | terminal, tools, visual_design, structured_output |
| `role_priorities` | Rol bazında sıralama ağırlıkları |
| `reasoning_demand` | Rol bazında normal, elevated |
| `failure_tolerance` | best_effort, resilient, strict |
| `budget` | Yok, tercih edilen sınır, zorunlu üst sınır |
| `provenance` | user, inferred, default |

Burada `review_requirement` gibi alanların efektif değeri doğrudan LLM'nin beyanına bırakılmamalı.

Örneğin kritik risk olduğu doğrulanmışsa, politika minimum güvence seviyesini yukarı çekebilir.

---

## B.4. Politika profili

Tek bir `Balanced` enum'u içine bütün dünyayı sıkıştırmayın.

Dört bağımsız boyut öneriyorum:

| Boyut | Örnek |
|---|---|
| Evidence policy | Conservative / Balanced / Exploratory |
| Assurance policy | BestEffort / Standard / Strict |
| Resource policy | Economy / Balanced / CapacityFirst |
| Ranking objective | Balanced / Economy / Assurance |

Böylece şu talep ifade edilebilir:

> Kanıt konusunda muhafazakâr ol, ancak gerekli güvenceyi sağladıktan sonra en ekonomik kadroyu seç.

Bu iki farklı tercihtir.

İleride desktop tarafında hazır preset'ler sunabilirsiniz. Ancak iç veri modeli bağımsız boyutları korumalı.

---

## B.5. Seçim birimi

Optimizer'ın değerlendirdiği atomik seçenek:

**`AssignmentOption = (role, deployment, model_revision, effort)`**

Burada özellikle `deployment` diyorum, yalnızca `provider + model` değil.

Aynı model:

- Farklı hesaplardan,
- Farklı aboneliklerden,
- Farklı API erişimlerinden,
- Farklı kota havuzlarından

çalıştırılabilir.

Bu seçenekler yetkinlik bakımından benzer, operasyonel bakımdan farklı olabilir.

Her seçenek en azından şu ilişkileri taşımalı:

- Canonical model kimliği
- Model ailesi
- Provider
- Hesap/plan kimliği
- Kota havuzu kimliği
- Desteklenen effort
- Role score ve kanıt özeti
- Maliyet bilgisi
- Kullanılabilirlik bilgisi

Bilinmeyen kimlikler `unknown` olmalı. Özellikle bilinmeyen kota havuzlarını birbirinden bağımsız kabul etmeyin.

---

## B.6. Optimizer çıktı sözleşmesi

### `OptimizationResult`

| Alan | Anlamı |
|---|---|
| `best` | En iyi geçerli kadro; yoksa null |
| `alternatives` | Farklı tercih sonuçları |
| `status` | Dış API durumu |
| `assessment` | İç durum eksenleri |
| `limitations` | Yapılandırılmış sınırlamalar |
| `decision_trace` | Seçim ve eleme gerekçeleri |
| `objective` | Sıralama bileşenleri |
| `optimality` | Aramanın tamamlanma ve optimum bilgisi |
| `search_stats` | İncelenen, elenen ve doğrulanan aday sayıları |
| `input_digest` | Tekrar oynatma kimliği |
| `policy_version` | Kullanılan politika |
| `objective_version` | Kullanılan sıralama |
| `data_provenance` | Gerçek, sentetik veya karma kaynak |

`best` yalnızca geçerli bir kadro olmalı.

Geçerli kadro yoksa, kullanıcıya yardımcı olmak için ayrıca `blocked_candidate` veya `minimal_relaxations` döndürülebilir. Ancak bu kadro hiçbir şekilde uygulanabilir öneri olarak görünmemeli.

İlk PR için minimum politika gevşetmesi hesaplayan ayrı bir solver yazmaya gerek yok.

---

# (c) Politika kuralları

## C.1. Dört ayrı kavram

Bence bu tasarımın en kritik kısmı burası.

| Kategori | Soru | Örnek | Sonuç |
|---|---|---|---|
| Hard constraint | Bu kadroya izin var mı? | Model planda yok | Aday geçersiz |
| Soft preference | Geçerli adaylardan hangisi daha iyi? | Daha ucuz işçi | Sıralamayı etkiler |
| Evidence uncertainty | Bu değerlendirmeye ne kadar güveniyoruz? | Eksik benchmark | Kanıt eksenini etkiler |
| Operational limitation | Kadro hangi koşullarda sorun yaşayabilir? | Okunamayan kota | Çalışabilirlik/güvenceyi etkiler |

Bir gözlemin kategorisi ile politika etkisi ayrı tutulmalı.

Örneğin okunamayan kota bir operasyonel belirsizliktir. Strict politikada engel olabilir; başka bir politikada yalnızca uyarı olabilir.

Veri aynı kalır, politika sonucu değişir.

---

## C.2. Mevcut kuralların yeniden sınıflandırılması

| Kural | Önerdiğim sınıf | P0 değerlendirmesi |
|---|---|---|
| Model erişilebilir planda olmalı | Hard | Koru |
| Rol için açık teknik uyumluluk | Hard | Koru |
| Kullanıcı gizlilik/eğitim yasağı | Hard | Koru |
| Açıkça yasaklanmış provider/model | Hard | Koru |
| Gerekli roller atanmış olmalı | Hard | Koru |
| Effort model tarafından desteklenmeli | Hard | Koru |
| Bilinen tükenmiş kota | Hard | Koru |
| Kullanıcının zorunlu bütçe üst sınırı | Hard | Doğrulanabiliyorsa uygula |
| Lider core ≥ işçi | Soft/diagnostic | Evrensel hard olmaktan çıkar |
| En iyi adayın %75'i | Diagnostic | Evrensel hard olmaktan çıkar |
| Denetçi en fazla 12 puan zayıf | Diagnostic | Evrensel hard olmaktan çıkar |
| Skorsuz denetçi yasağı | Evidence policy | Profile bağlı |
| Aynı provider'da daha ucuz işçi | Soft/dominance | Koşullu uygula |
| Denetçi farklı aile | Assurance policy | Profile bağlı |
| Denetçi bulunamazsa atlanabilir | Assurance policy | Görev riskine bağlı |
| Main için karşı provider fallback | Resilience policy | Evrensel teknik hard değil |
| Kota okunamıyorsa fallback | Resource policy | Profile bağlı |
| Fallback kendi başına role uygun olmalı | Hard | Koru |
| Fallback bağımsız arıza alanında olmalı | Resilience policy | Talep edilen güvenceye bağlı |

Bu tablo **hedef politika v2** içindir. P0'daki legacy karşılaştırmada mevcut `check()` davranışı sessizce değiştirilmemeli.

---

## C.3. Lider core ≥ işçi kuralı

Bu kuralı evrensel hard constraint olarak savunmuyorum.

Örnek:

| Aday | Core | Lider fit | İşçi fit |
|---|---:|---:|---:|
| A | 84 | 94 | 78 |
| B | 87 | 76 | 96 |

A lider, B işçi olarak doğal bir kadrodur.

Mevcut kural A'nın core puanı daha düşük olduğu için bunu reddedebilir. Böylece rol uzmanlaşmasını cezalandırmış olursunuz.

### Yeni kural

1. Lider, liderlik rolü için gerekli yetkinlikleri karşılamalı.
2. İşçi, uygulama rolü için gerekli yetkinlikleri karşılamalı.
3. Riskli işlerde lider için bağımsız minimum yeterlilik politikası tanımlanabilmeli.
4. Liderin koordinasyon ve doğrulama kapasitesi kendi rol göstergesi üzerinden değerlendirilmeli.
5. Core farkı karar izinde gösterilebilir; fakat tek başına eleme sebebi olmamalı.

`leader_core_deficit` adında açıklayıcı bir diagnostic tutulabilir.

Ancak bu skoru ayrıca cezalandırarak eski hard kuralı gizli biçimde geri getirmeyin.

---

## C.4. %75 taban kuralı

Göreli tabanların ciddi bir kararlılık problemi var.

Bugün en iyi adayın puanı 80 olsun. %75 taban 60'tır.

Yarın 96 puanlı bir aday katalogda görünsün. Taban 72'ye çıkar.

Daha önce geçerli sayılan 68 puanlı bir aday, kendi özellikleri hiç değişmeden geçersiz hale gelir.

Üstelik yeni aday:

- Çok pahalı olabilir.
- Kullanıcının istemediği bir provider'da olabilir.
- Diğer rollerin uygun biçimde doldurulmasını engelleyebilir.

Buna rağmen bütün adayların geçerliliğini etkileyebilir.

### Yeni kural

- Evrensel %75 hard taban kaldırılmalı.
- Kalibre edilmiş minimum yeterlilik varsa rol ve görev riskine göre kullanılmalı.
- En iyi karşılaştırılabilir adayla fark, açıklama ve karşılaştırma metriği olarak saklanmalı.
- Bu fark, tek başına `DEGRADED` üretmemeli.

Önerdiğim tanı alanı:

`role_opportunity_gap = best_comparable_role_score - selected_role_score`

Burada `comparable`, aynı rol için erişilebilir ve ilgili hard koşulları sağlayan aday anlamına gelir.

Ayrıca bu bir **yerel rol metriğidir**. Daha iyi tekil adayın bütün kadro içinde kullanılabilir olduğu anlamına gelmez.

---

## C.5. Denetçi 12 puan farkı

Bu kuralın temel problemi, neyin neye karşılaştırıldığının net olmaması.

Bir işçi çok güçlü kod üretebilir, fakat kendi çözümündeki hataları keşfetmekte zayıf olabilir. Denetçinin de üretim yetkinliğinde aynı seviyede olması gerekmeyebilir.

Ayrıca farklı rol skorlarının aynı ölçeğe sahip olması, doğrudan karşılaştırılabilir oldukları anlamına gelmez.

### Yeni kural

Denetçi şu üç koşulla değerlendirilmeli:

1. **Competence:** İlgili denetim görevini yapabilecek yeterlilik.
2. **Evidence:** Bu yeterliliği destekleyen yeterli kanıt.
3. **Independence:** İncelenen çözümden yeterince bağımsız değerlendirme kapasitesi.

12 puan farkı istenirse geçiş döneminde diagnostic olarak tutulabilir. Ancak hedef politikada hard eleme olmamalı.

Denetçi yeterlilik eşiği, işçinin üretim puanından değil, denetim görevinden gelmeli.

Burada dürüst olmak gerekir: Mevcut benchmark seti doğrudan bir code-review başarı ölçümü sunmuyorsa, denetçi skoru bir **proxy**'dir. Bunu doğrulanmış denetim becerisi gibi sunamayız.

---

## C.6. Kanıt politikası

### Eksik kanıtı tek boyutta modellemeyin

Şu alanları ayrı tutun:

| Alan | Değerler |
|---|---|
| `coverage` | none / partial / full |
| `freshness` | fresh / stale / undated |
| `identity_match` | exact / compatible / uncertain / mismatch |
| `source_kind` | observed / benchmark / inferred / synthetic |
| `role_relevance` | relevant / weak / irrelevant |

Örneğin tam fakat eski bir benchmark ile yeni fakat tek boyutlu bir benchmark farklı sorunlara sahiptir.

Model revision uyuşmazlığı da yalnızca freshness problemi değildir.

### Kanıt profilleri

| Kanıt durumu | Conservative | Balanced | Exploratory |
|---|---|---|---|
| Güncel, rol için yeterli kanıt | Normal | Normal | Normal |
| Kısmi, güncel ve ilgili kanıt | Rolün zorunlu sinyalleri varsa kabul | Kabul, belirsizlik göster | Kabul |
| Yalnızca eski kanıt | Otomatik seçim dışı | Kritik olmayan görevde politika izin verirse sınırlı | Deneysel |
| Tarihi bilinmeyen kanıt | Sınırlı/red | Belirsizlik olarak değerlendir | Deneysel |
| Kanıtsız model | Seçim dışı | Otomatik seçim dışı | Ayrı deney adayı |
| Model kimliği uyuşmayan kanıt | Geçersiz kanıt | Geçersiz kanıt | Geçersiz kanıt |

Önemli ayrım:

**`Exploratory`, kanıtsız modele yüksek puan uydurma yetkisi değildir.**

Kanıtsız model, deneysel havuza alınabilir veya kullanıcının açık tercihiyle denenebilir. Mevcut benchmark sıralamasında bilinmeyen bir kalite değerini bilinen skorlarla keyfî olarak karşılaştırmamalısınız.

### Coverage discount

Mevcut `capability.py` içindeki eksik sinyali sıfırlamama yaklaşımını doğru buluyorum.

Şu prensip korunmalı:

- Eksik sinyal sıfır değildir.
- Skorsuz adayın skoru `0` değil, `unknown` olmalıdır.
- Eksik kapsam, mevcut desteklenen skor üzerinde kontrollü indirim oluşturabilir.
- Aynı coverage eksikliği optimizer'da ikinci kez skoru düşürmemeli.

Özellikle şu hatayı yapmayın:

```text
core_score coverage discount
    ×
role_score coverage discount
    ×
optimizer confidence discount
    ×
freshness discount
```

Bu durumda orijinal score'un ne ifade ettiği anlaşılamaz hale gelir.

Benim önerim:

- Sayısal scoring ve coverage işlemleri `capability.py` içinde tek yerde yapılsın.
- Optimizer evidence policy üzerinden eligibility ve güvence değerlendirsin.
- Freshness ilk aşamada açık bir sınıflandırma olsun; veriye dayanmayan sürekli bir zaman çürüme katsayısı eklenmesin.
- Freshness sınırı benchmark kaynağına göre sürümlenmiş politika parametresi olsun.

Gerçek veri olmadan `180 gün sonra %23 düşür` gibi kurallar bilimsel görünür ama bilimsel değildir.

### Google Ultra gibi pahalı ama kanıtsız planlar

Burada kullanıcı deneyimi açısından özellikle ısrarcıyım.

Kullanıcı pahalı bir aboneliğe sahipken o abonelikteki adayların sessizce kaybolması kabul edilemez.

UI şöyle bir açıklama üretebilmeli:

> **Google Ultra — mevcut abonelik**
>
> 2 erişilebilir aday tespit edildi.  
> 1 aday için ilgili benchmark kanıtı bulunamadı.  
> 1 adayın model sürümü snapshot ile eşleştirilemedi.  
> Balanced politikada otomatik öneriye alınmadılar.  
> Exploratory değerlendirmede denenebilirler.

Aboneliğin pahalı olması, modelin kaliteli olduğuna kanıt değildir. Aynı şekilde, benchmark eksikliği de modelin kötü olduğuna kanıt değildir.

Ayrıca abonelik bedeli ile bir görevin marjinal maliyeti ayrı gösterilmelidir. Kullanıcının zaten ödediği aylık ücret, tek bir görevin tahmini kullanım maliyeti değildir.

---

## C.7. Denetçi politikası

Denetçi kararını aşağıdaki üç eksene ayırıyorum.

### Competence

- Rol için ilgili sinyaller var mı?
- Görev alanını değerlendirebiliyor mu?
- Gerekli minimum yeterlilik sağlanmış mı?

### Evidence

- Bu yetkinlik ölçülmüş mü?
- Kanıt yeterince güncel mi?
- Doğru model sürümüne mi ait?

### Independence

- Aynı model mi?
- Aynı model ailesi mi?
- Ortak temel model veya türetilmiş model ilişkisi biliniyor mu?
- Aile ilişkisi bilinmiyor mu?

Bunlara ek olarak **operasyonel bağımsızlık** ayrı bir boyuttur:

- Aynı provider?
- Aynı hesap?
- Aynı kota havuzu?
- Aynı servis arıza alanı?

Farklı model ailesi aynı kota havuzunda olabilir. Bu, epistemik çeşitlilik sağlayabilir ama operasyonel dayanıklılık sağlamaz.

Tersi de mümkündür: Aynı model ailesi iki farklı provider'da çalışabilir.

### Denetçi karar matrisi

| Durum | Standard assurance | Strict assurance |
|---|---|---|
| Yeterli, kanıtlı, bağımsız | Tercih edilir | Kabul |
| Biraz daha zayıf fakat yeterli, kanıtlı, bağımsız | Güçlü tercih | Kabul |
| Çok güçlü, kanıtlı, aynı aile | Bağımsız aday yoksa LIMITED | Bağımsızlık zorunluysa red |
| Güçlü, aile ilişkisi bilinmiyor | LIMITED | Kanıtlanmış bağımsızlık gerekiyorsa red |
| Kanıtsız, bağımsız | Normal denetçi yerine otomatik kullanılmaz | Red |
| Yetersiz, bağımsız | Red | Red |
| Aynı modelle ikinci geçiş | Self-review olarak ayrı etiket | Bağımsız denetçi sayılmaz |
| Denetçi yok | Görev politikasına bağlı | Zorunluysa engel |

Özellikle:

**Biraz daha zayıf ama yeterli ve bağımsız denetçiyi, güçlü fakat aynı aileden denetçiye tercih ederim.**

Ancak bunun ön koşulu gerçekten yeterli olmasıdır. Bağımsızlık, yetkinlik eksikliğini telafi etmez.

### Göreve göre denetçi politikası

| Görev | Review requirement | Independence | Denetçi yoksa |
|---|---|---|---|
| Küçük dokümantasyon | Disabled/optional | Gerekmez | Sorun değil |
| Düşük riskli küçük düzeltme | Preferred | Preferred | DEGRADED |
| Normal bug fix | Preferred | Preferred | DEGRADED |
| UI çalışması | Preferred | Preferred | DEGRADED |
| Yüksek riskli bug fix | Required | Preferred/Required | INFEASIBLE |
| Kritik veri migration | Required | Required | INFEASIBLE |

Bunlar önerdiğim başlangıç politika varsayılanlarıdır. Gerçek ürün politikası olarak ayrıca onaylanmalıdır.

Kritik migration için bir LLM denetçisinin bulunması da tek başına yeterli güvence anlamına gelmez. Test, rollback, insan onayı gibi harness koşulları bu kadro seçiminin dışındaki güvence katmanlarında ayrıca tanımlanmalı.

### Yeterlilik eşiği konusunda itirazım

Şu aşamada `reviewer_min_score = 70` gibi yeni evrensel sayılar koymanızı önermiyorum.

Parametreyi tasarlayın:

- `min_reviewer_role_score`
- `required_reviewer_evidence`
- `required_independence`
- `review_requirement`

Ancak mevcut veride kalibrasyon yoksa bu eşikler ancak **sürümlenmiş politika tercihleri** veya lab fixture'ları olabilir. Ölçülmüş hata yakalama başarısı gibi sunulmamalıdır.

---

## C.8. Effort politikası

Mevcut fiyat merkezli hint yaklaşımı başlangıç için anlaşılır, fakat hedef mimaride yetersiz.

Şu çıkarımlar geçerli değil:

- Ucuz model → high effort her zaman iyi.
- Pahalı model → base effort her zaman yeterli.
- High effort → aynı oranda daha yüksek görev başarısı.

### Effort seçenekleri seçim uzayına dahil edilmeli

Örneğin:

| Model | Rol | Effort | Destek | Bilinen getiri | Kaynak etkisi |
|---|---|---|---|---|---|
| A | Leader | Base | Evet | Referans | Normal |
| A | Leader | High | Evet | Bilinmiyor | Daha fazla olabilir |
| B | Worker | Base | Evet | Referans | Normal |

Bunlar farklı `AssignmentOption` seçenekleridir.

Ancak veri yokken `High` seçeneğine otomatik `+5 capability` vermek doğru olmaz.

### P0 sonrası başlangıç varsayılanları

| Görev | Lider | İşçi | Denetçi | Tasarımcı |
|---|---|---|---|---|
| Küçük doküman | Default | Default | — | Default |
| Normal bug fix | Default | Default | Default | — |
| Karmaşık hata analizi | Elevated tercih | Default | Elevated tercih | — |
| UI üretimi | Default | Default | Default | Default |
| Kritik migration | Elevated tercih | Göreve bağlı | Elevated tercih | — |

`Elevated tercih` şu anlama gelir:

1. Modelin desteklediği yükseltilmiş effort seviyesi.
2. Zorunlu bütçe ve kota sınırları içinde kalmalı.
3. Görevin muhakeme talebi bunu gerektirmeli.
4. Getirisi bilinmiyorsa bu bir politika tercihi olarak etiketlenmeli.

Desteklenen effort listesinde `base` diye bir seviye yoksa isim uydurmayın. Provider'ın belgelenmiş varsayılan effort'u kullanılmalı.

### Veri modeli

Effort etkisi ayrı tutulmalı:

- `supported`
- `reasoning_demand_match`
- `observed_quality_delta`
- `observed_cost_delta`
- `observed_latency_delta`
- `evidence_level`

Bilinen getiri yoksa `observed_quality_delta = unknown`.

İlk PR'da effort aramasını genişletmek yerine mevcut hint'leri sabitlemek daha doğru. Aksi halde aynı anda hem seçiciyi hem effort politikasını değiştirip karşılaştırmanın anlamını kaybedersiniz.

---

# (d) Arama algoritması ve deterministik sıralama

## D.1. Exhaustive referans motoru doğru başlangıç

17 model ve dört zorunlu rol için:

\[
17^4 = 83.521
\]

Bu ölçekte doğrudan exhaustive referans araması mantıklı.

Ancak gerçek arama uzayının bundan büyük olduğunu unutmayın:

- Denetçi opsiyonel olabilir.
- Her modelin birden fazla effort seviyesi olabilir.
- Her rolün fallback'i olabilir.
- Aynı model birden fazla deployment üzerinden sunulabilir.

Örneğin her rol için ortalama iki effort seçeneği olsaydı, yalnızca primary assignment uzayı:

\[
34^4 = 1.336.336
\]

olurdu.

Dolayısıyla 83.521 rakamını tam solver maliyeti diye kabul etmemeliyiz.

## D.2. Önerdiğim aşamalar

### Aşama 1 — Domain oluştur

Her gerekli rol için uygun `(deployment, model, effort)` seçeneklerini çıkart.

- Teknik hard constraint'leri uygula.
- Red nedenlerini kaydet.
- Kanıt politikasını uygula.
- Alternatif effort'ları üret.
- Gerekirse opsiyonel roller için `NONE` ekle.

### Aşama 2 — Güvenli dominance pruning

Bir seçenek, ancak diğer seçeneğin bütün ilgili boyutlarında en az onun kadar iyi olduğu kanıtlanabiliyorsa elenmeli.

### Aşama 3 — Primary assignment araması

Dar domain'li rollerden başla.

Her kısmi atamada:

- Zorunlu rol uyumluluğu,
- Bilinen kaynak/kota çelişkileri,
- Bağımsızlık zorunlulukları,
- Kanıtlanabilir bütçe ihlalleri

kontrol edilebilir.

### Aşama 4 — Fallback completion

Her uygun primary assignment için gerekli fallback yapılandırmalarını araştır.

### Aşama 5 — Bağımsız doğrulama

Tam kadro oluşturulduğunda validator ile doğrula.

### Aşama 6 — Değerlendirme ve sıralama

Geçerli kadroların:

- Durum eksenlerini,
- Sınırlamalarını,
- Rol uygunluğunu,
- Kaynak risklerini,
- Maliyet göstergelerini

hesapla.

### Aşama 7 — Alternatifleri üret

Aynı geçerli arama uzayını farklı tercih sıralamaları ile değerlendir.

---

## D.3. Dominance pruning hakkında önemli uyarı

Mevcut:

> Aynı sağlayıcıda daha yüksek fit ve daha ucuz aday varsa pahalı işçi reddedilir.

kuralı genel anlamda güvenli dominance değildir.

Örneğin daha ucuz aday:

- Denetçiyle aynı ailede olabilir.
- Liderle aynı kota havuzunu tüketebilir.
- Gerekli fallback'in tek uygun modeli olabilir.
- Farklı effort desteğine sahip olabilir.
- Farklı bağlam penceresine sahip olabilir.

Bu durumda pahalı aday bütün kadro açısından üstün olabilir.

Güvenli candidate-level dominance için en azından şu koşullar gerekli:

- Aynı rol.
- Aynı veya daha iyi teknik uyumluluk.
- Aynı veya daha iyi rol skoru ve kanıt.
- Aynı veya daha düşük karşılaştırılabilir maliyet.
- Aynı veya daha iyi kaynak tüketimi.
- Bağımsızlık ve fallback ilişkilerinde kayıp olmaması.
- Diğer rollerin olası tamamlanmalarını daraltmaması.

Son koşulu ispatlamak zorsa prune etmeyin.

**P0'da correctness için gereksiz 20 bin kombinasyonu değerlendirmeyi, hatalı pruning nedeniyle optimumu kaybetmeye tercih ederim.**

---

## D.4. Fallback: bağımsız seçim mi, ana seçimin özelliği mi?

Cevabım:

**Semantik olarak ana atamaya bağlı bir ilişki; optimizasyon açısından ise ortak kadro kararının parçasıdır.**

Yani fallback:

- Tamamen bağımsız beşinci bir rol değildir.
- Primary seçildikten sonra rastgele eklenen bir aksesuar da değildir.

Önerdiğim kavram:

`CrewPlan = PrimaryAssignments + RecoveryPlan`

Her fallback bağlantısı şu bilgileri taşımalı:

| Alan | Anlamı |
|---|---|
| `protected_role` | Hangi rol korunuyor |
| `primary_assignment` | Ana atama |
| `fallback_assignment` | Yedek atama |
| `failure_scope` | Model, provider, hesap, kota havuzu |
| `independence_evidence` | Bağımsızlığın ne kadar bilindiği |
| `coverage_status` | Covered / Partial / Uncovered |

### Neden greedy fallback tehlikeli?

Diyelim ki:

- Kadro A'nın primary skorları daha yüksek.
- Kadro A için güvenilir fallback yok.
- Kadro B'nin primary skorları biraz daha düşük.
- Kadro B'nin tam bağımsız fallback'i var.

Önce en iyi primary kadroyu seçip ardından fallback ararsanız, daha iyi toplam çözümü kaçırırsınız.

Bu nedenle primary seçim ile fallback completion birlikte değerlendirilmelidir.

Ancak her primary için bütün fallback kombinasyonlarını körlemesine üretmek şart değil. Yeterli olduğu ispatlanabiliyorsa en iyi geçerli completion alt problemi ayrı çözülebilir.

---

## D.5. Denetçi ve fallback aynı kota havuzundaysa

Operasyonel dayanıklılık için `failure_domain` modelini ekleyin.

| İlişki | Örnek risk |
|---|---|
| Aynı model | Model düzeyinde ortak hata |
| Aynı aile | İlişkili muhakeme hataları |
| Aynı provider | Servis kesintisi |
| Aynı hesap | Hesap erişimi veya plan sorunu |
| Aynı kota havuzu | Ortak kapasite tükenmesi |
| Bilinmeyen havuz | Bağımsızlık doğrulanamıyor |

Bir provider iki farklı model için aynı abonelik kotasını kullanıyor olabilir.

Bu durumda:

> Ana işçi Model A, fallback Model B.

yapılandırması model arızasına karşı koruyabilir fakat kota tükenmesine karşı korumaz.

Dolayısıyla basit bir `has_fallback = true` yeterli değil.

### Başlangıç için değerlendireceğim failure senaryoları

- Normal çalışma.
- Bir primary deployment kullanılamıyor.
- Bir provider kullanılamıyor.
- Bilinen bir kota havuzu tükeniyor.

Her senaryoda:

1. Hangi atamalar etkileniyor?
2. Gerekli roller yeniden doldurulabiliyor mu?
3. Fallback devreye girince denetçi bağımsızlığı bozuluyor mu?
4. Aynı anda gerekli roller aynı kapasiteyi iki kez mi kullanıyor?
5. Zorunlu kaynak ve bütçe koşulları hâlâ sağlanıyor mu?

Özellikle provider arızasında aynı provider'daki birden fazla rol birlikte kaybedilebilir.

Tek tek rol fallback'lerinin varlığı, bütün kadronun toparlanabileceğini kanıtlamaz.

Gerçek kapasite okumaları yokken bu ayrımı `verified` diye raporlayamayız. Sentetik planda doğrulanmış olan yalnızca **senaryonun varsayımları altındaki dayanıklılıktır**.

---

## D.6. Objective tasarımı: tek sihirli puan istemiyorum

Şu tür bir formülü ilk günden koymayın:

```text
0.50 × quality
+ 0.25 × independence
+ 0.15 × cost
+ 0.10 × evidence
```

Bu katsayılar veriye dayanmıyorsa optimizasyon matematiksel olarak kesin, ürün açısından ise keyfî olur.

P0 için **lexicographic ranking**, yani öncelik sıralı karşılaştırma öneriyorum.

### Öncelik bileşenleri

| Sembol | Anlamı |
|---|---|
| `S` | Dış durum sınıfı ve politika açısından kabul edilen sınırlamalar |
| `A` | Tercih edilen güvence koşullarındaki eksikler |
| `Q` | Gerekli primary rollerin rol uygunluğu |
| `V` | Denetçi yeterliliği |
| `R` | Dayanıklılık ve operasyonel risk |
| `C` | Karşılaştırılabilir maliyet |
| `F` | Fallback kalitesi |
| `T` | Canonical tie-break |

Örneğin `A` yalnızca bir sayı olmak zorunda değil:

- Tercih edilen denetçi eksik mi?
- İstenen bağımsızlık sağlanmıyor mu?
- İstenen operasyonel koruma eksik mi?

Bu sıralı bir vektör olabilir.

`Q` da bütün rollerin ham skorlarını düşünmeden toplamak anlamına gelmemeli. Görev profilindeki gerekli roller ve öncelikler üzerinden, açıkça sürümlenmiş bir rol-fit göstergesi olmalı.

Varsayılan olarak aynı görevdeki sabit primary rol setini eşit ağırlıkla karşılaştırmak kabul edilebilir. Opsiyonel rol ekleyerek toplam puanı yükseltme açığı olmamalı.

### Önerilen alternatifler

| Profil | Öncelik sırası |
|---|---|
| Balanced | S → A → Q → V → R → C → F → T |
| Economy | S → A → C → Q → V → R → F → T |
| Assurance | S → A → R → V → F → Q → C → T |

Daha detaylı vektörler ileride değişebilir; önemli olan sıralama kurallarının sürümlenmiş ve görünür olmasıdır.

Üç alternatif de **aynı hard constraint ve minimum güvence zeminini** korumalı.

Economy, kullanıcıya daha ucuz bir seçenek göstermek için zorunlu denetçiyi kaldıramaz.

Assurance, kanıt politikasını sessizce değiştiremez.

### Maliyet bilinmiyorsa

- Gerçek parasal maliyetler yalnızca karşılaştırılabilir kullanım varsayımlarında karşılaştırılmalı.
- Maliyet bandı varsa bunun kategorik bir proxy olduğu belirtilmeli.
- `unknown`, ücretsiz veya kesinlikle pahalı kabul edilmemeli.
- Bütçenin doğrulanması zorunluysa bilinmeyen maliyet politika engeli olabilir.

Cost band karşılaştırmasından dolar cinsinden bir regret üretemezsiniz.

## D.7. Deterministik tie-break

Son eşitlik bozucu sırası:

1. Canonical deployment ID.
2. Canonical model revision ID.
3. Tanımlı effort sırası.
4. Sabit rol sırasına göre assignment tuple.
5. Canonical fallback tuple.

Ek olarak:

- Dictionary iteration order'a güvenmeyin.
- Provider'ın listeleme sırasına güvenmeyin.
- Hash randomization'a güvenmeyin.
- Float toleransı ile tutarsız karşılaştırmalar yapmayın.
- Sıralama skorlarını mümkünse sabit hassasiyetli tam sayı olarak normalize edin.

Alphabetical tie-break bir kalite tercihi değildir; yalnızca tamamen eşit sonuçları tekrar üretilebilir hale getirir.

### Alternatif sayısı

Her durumda üç alternatif üretmek zorunda değilsiniz.

Balanced, Economy ve Assurance aynı kadroyu seçiyorsa:

> Üç politika önceliği de aynı kadroyu seçti.

demek, aynı kadroyu üç farklı kartta göstermeye tercih edilir.

---

# (e) Durum semantiği, entegrasyon ve migration

## E.1. Dışarıda mevcut üçlü durum korunsun

- `FEASIBLE`
- `DEGRADED`
- `INFEASIBLE`

Ancak içeride tek bir `status` alanına güvenmeyelim.

### Execution

| Değer | Anlamı |
|---|---|
| `READY` | Bilinen zorunlu çalıştırma koşulları sağlanmış |
| `BLOCKED` | Zorunlu erişim, teknik, rol veya kaynak koşulu sağlanmıyor |

`READY`, provider'ın gerçekten çalışacağının garantisi değildir. Mevcut snapshot'a göre bilinen bir engel bulunmadığını ifade eder.

### Assurance

| Değer | Anlamı |
|---|---|
| `SATISFIED` | Görevin güvence politikası karşılanmış |
| `LIMITED` | Zorunlu olmayan fakat istenen güvence eksik |
| `NOT_SATISFIED` | Zorunlu güvence koşulu karşılanmamış |

### Evidence

| Değer | Anlamı |
|---|---|
| `VERIFIED` | Politikanın gerekli gördüğü kanıtlar doğrulanmış |
| `PARTIAL` | Kabul edilebilir fakat eksik kanıt |
| `UNKNOWN` | Gerekli değerlendirme için yeterli kanıt yok |

`VERIFIED` burada görevin başarıyla tamamlanacağının doğrulandığı anlamına gelmez. Yalnızca kullanılan kanıtın politika gerekliliklerine uygun olduğunu ifade eder.

UI'da bunu özellikle **“Kanıt durumu”** başlığıyla gösterin.

### Dış durum mapping'i

| Execution | Assurance | Diğer durum | Dış durum |
|---|---|---|---|
| BLOCKED | Herhangi | — | INFEASIBLE |
| READY | NOT_SATISFIED | Zorunlu güvence eksik | INFEASIBLE |
| READY | LIMITED | — | DEGRADED |
| READY | SATISFIED | Politika açısından azaltıcı limitation var | DEGRADED |
| READY | SATISFIED | Yalnızca bilgilendirici limitation var | FEASIBLE |
| READY | SATISFIED | Limitation yok | FEASIBLE |

Burada kritik bir kararım var:

**Her `PARTIAL` evidence otomatik olarak `DEGRADED` üretmemeli.**

Bir görev için ilgili üç sinyal yeterliyse ve dördüncü ilgisiz benchmark eksikse kullanıcıya bilgi verilebilir, fakat kadro her zaman düşük statüye düşürülmemelidir.

Aksi halde gerçek dünyada sürekli `DEGRADED` üretirsiniz.

---

## E.2. `limitations` veri modeli

Her limitation yapılandırılmış olmalı.

| Alan | Örnek |
|---|---|
| `code` | `REVIEWER_SAME_FAMILY` |
| `category` | assurance |
| `scope` | reviewer |
| `severity` | info / reducing / blocking |
| `source` | policy / observed_fact / missing_fact |
| `affected_assignments` | İlgili rol ve aday kimlikleri |
| `policy_rule` | `independence.preferred` |
| `evidence_ref` | İlgili fact kimliği |
| `remediation` | Bağımsız denetçi adayı eklenmesi |
| `avoidable` | true / false / unknown |

İlk limitation kodları:

- `MISSING_PREFERRED_REVIEWER`
- `REQUIRED_REVIEWER_UNAVAILABLE`
- `REVIEWER_SAME_FAMILY`
- `REVIEWER_INDEPENDENCE_UNKNOWN`
- `PARTIAL_CAPABILITY_EVIDENCE`
- `STALE_CAPABILITY_EVIDENCE`
- `UNKNOWN_CAPABILITY_EVIDENCE`
- `QUOTA_UNREADABLE`
- `SHARED_QUOTA_POOL`
- `FAILOVER_UNCOVERED`
- `FAILOVER_INDEPENDENCE_UNKNOWN`
- `COST_ESTIMATE_UNAVAILABLE`
- `EFFORT_BENEFIT_UNVERIFIED`

`degraded_reasons` alanı geçiş döneminde bu yapıdan türetilmeli.

- Kullanıcıya gösterilen azaltıcı nedenler eski alanla uyumlu hale getirilir.
- Bilgilendirici limitation'lar `degraded_reasons` içine doldurulmaz.
- Engelleyici nedenler mevcut API'nin infeasibility hata alanlarına uygun biçimde aktarılır.

Yeni iç veri modeli eski string listesine bağımlı olmamalı.

---

## E.3. Öneri geçerliliği ile problem çözülebilirliğini ayırın

Ayrı bir eksen daha gerekiyor:

### Validation

- `VALID`
- `INVALID`

### Search completion

- `COMPLETE`
- `BOUNDED`
- `ERROR`

LLM geçersiz bir kadro önerdiğinde bu, problemin `INFEASIBLE` olduğu anlamına gelmez.

Optimizer arama sınırına ulaştığında henüz çözüm bulamamışsa bu da `INFEASIBLE` anlamına gelmez.

`INFEASIBLE` diyebilmek için ilgili arama uzayında geçerli çözüm bulunmadığı ispatlanmış olmalı veya kesin bir engel bulunmalı.

Bunun dışındaki durumlar mevcut API'ye hata/tamamlanmamış değerlendirme olarak adapte edilmeli; eski üçlü statüye zorla sıkıştırılmamalıdır.

Bu ayrım lab sonuçlarının güvenilirliği için zorunlu.

---

## E.4. Avoidable degradation ve optimality metrikleri

Mevcut 12 DEGRADED sonucunun tamamının LLM hatası olduğunu bilmiyoruz.

Belki 10 tanesinde mevcut adaylarla zaten tam güvence sağlanamıyordur.

Ölçmemiz gereken ayrım tam olarak bu.

### Minimal karşılaştırma veri modeli

| Metrik | Tip | Tanım |
|---|---|---|
| `avoidable_degradation` | bool/null | Aynı koşullarda FEASIBLE alternatif bulunuyor mu? |
| `dominated_proposal` | bool/null | Her ilgili ölçütte en az eşit, bir ölçütte daha iyi geçerli alternatif var mı? |
| `optimality_gap` | structured/null | Politika optimumundan ilk anlamlı sıralama farkı |
| `cost_regret` | amount/null | Eşdeğer veya daha iyi güvence/kalitede kaçınılabilir maliyet |
| `best_known_status` | status | Bulunan en iyi geçerli durum |
| `optimality_proven` | bool | İlgili arama uzayı tam çözüldü mü? |
| `comparison_scope` | ID | Aynı policy, snapshot ve seçenek uzayı kimliği |

### Avoidable degradation

Bir öneri `DEGRADED` ise:

- Aynı koşullarda `FEASIBLE` kadro bulunabiliyorsa `true`.
- Tam arama sonucunda hiçbir `FEASIBLE` kadro bulunamıyorsa `false`.
- Yeterli arama yapılmadıysa `null`.

Daha ayrıntılı limitation düzeyinde:

> Bu eksiklik, eşit veya daha iyi güvence ve diğer zorunlu koşullar korunarak giderilebilir miydi?

sorusu ayrıca incelenebilir.

Bir limitation'ın giderilmesi başka bir limitation oluşturuyorsa bunu doğrudan kaçınılabilir diye etiketlemeyin.

### Dominated proposal

Örnek:

| | LLM önerisi | Alternatif |
|---|---:|---:|
| Lider fit | 84 | 86 |
| İşçi fit | 88 | 88 |
| Denetçi yeterliliği | 81 | 81 |
| Bağımsızlık | Aynı | Aynı |
| Kaynak riski | Aynı | Aynı |
| Maliyet | 12 | 10 |

Alternatif bütün ilgili boyutlarda en az eşit ve bazı boyutlarda daha iyiyse ilk öneri dominated'dır.

Bu, yalnızca sıralama tercihine göre geride kalmaktan daha güçlü bir iddiadır.

Bilinmeyen maliyetleri karşılaştırarak dominance ispatlamayın.

### Optimality gap

Lexicographic objective kullanacağımız için ilk aşamada şu tür bir rapor tercih ederim:

| Alan | Örnek |
|---|---|
| First differing dimension | `reviewer_independence` |
| Selected | `same_family` |
| Optimum | `independent` |
| Numeric delta | null |
| Optimality proven | true |

Veya:

| Alan | Örnek |
|---|---|
| First differing dimension | `primary_role_fit` |
| Selected | 84.30 |
| Optimum | 86.10 |
| Numeric delta | 1.80 |

Tek bir `%7,4 daha kötü` metriği üretmek için henüz yeterli bilimsel zemin yok.

### Cost regret

Yalnızca şu koşullarda hesaplanmalı:

- Maliyetler aynı para biriminde veya karşılaştırılabilir kullanım biriminde.
- Görev varsayımları aynı.
- Alternatifin gerekli kalite ve güvence özellikleri en az eşit.
- Maliyet verisi gerçekten mevcut.

Şu anda gerçek tarifeler ve provider kullanımı yoksa:

**`cost_regret = null` doğru sonuçtur.**

İsterseniz ayrıca `cost_band_regret` tutabilirsiniz; ancak bunu parasal tasarruf diye sunmayın.

---

## E.5. `crew_proposal.check()` kalmalı mı?

**Evet, kesinlikle kalmalı.**

Optimizer kendi sonucunu doğrulayan tek otorite olmamalı.

Ancak iki farklı sürüm dönemi olacak.

### Geçiş döneminde

- Mevcut `check()` legacy kurallarını korur.
- LLM ile optimizer aynı legacy kuralları altında karşılaştırılır.
- Mevcut scenario davranışları regression testleriyle sabitlenir.

### Hedef dönemde

`check()` dış uyumluluk wrapper'ı olabilir.

Altında profil farkındalığı olan bağımsız bir validator çalışır.

Optimizer ile validator:

- Aynı sürümlenmiş politika tanımlarını kullanabilir.
- Aynı temel fact okuma yardımcılarını paylaşabilir.

Fakat validator:

- Optimizer'ın pruning kararına güvenmemeli.
- Bir adayın geçerli olduğunu optimizer'ın önceden söylediği için kabul etmemeli.
- Tam kadro üzerinden zorunlu kuralları yeniden hesaplamalı.

Aksi halde solver'daki bir hata validator tarafından da meşrulaştırılır.

---

## E.6. Mevcut API'nin korunması

| Mevcut yapı | Kararım |
|---|---|
| `Listed` | Koru, gerekli alanları geriye uyumlu genişlet |
| `Pick` | Koru, gerekirse deployment/effort metadata ekle |
| `Proposal` | Koru, assessment ve decision metadata opsiyonel ekle |
| `CrewSetup` | Koru |
| `crew_proposal.ask()` | Legacy proposer olarak koru |
| `crew_proposal.check()` | Bağımsız doğrulama giriş noktası olarak koru |
| `reference_answer()` | Geçici baseline olarak dondur |
| `/model advise` | P0'da değiştirme |
| Apply/dismiss | Aynen koru |

Eski API'yi optimizer'ın iç veri modeli haline getirmeyin.

İçeride daha zengin bir `CrewPlan` olabilir. Çıkışta mevcut `Proposal`'a adaptasyon yapılır.

Bu ilişkinin yönü önemli:

```text
CrewPlan → Proposal adapter → CLI/Desktop
```

Tersi değil.

---

## E.7. CLI ve Desktop'ta hedef görünüm

Örnek:

> **Önerilen kadro — Balanced**
>
> Durum: FEASIBLE  
> Çalıştırma: Hazır  
> Güvence: Karşılandı  
> Kanıt: Kısmi  
> Dayanıklılık: 3/3 gerekli rol için fallback
>
> **Neden bu kadro?**
>
> - Lider, uygun adaylar arasında en yüksek liderlik fit göstergesine sahip.
> - İşçi, aynı yeterlilik düzeyindeki daha pahalı alternatife tercih edildi.
> - Denetçi farklı bir model ailesinden seçildi.
>
> **Bilmeniz gerekenler**
>
> - Tasarım sinyali eksik; mevcut görevde zorunlu değil.
> - Kota bilgisi sentetik plan görünümünden geliyor.
> - Effort getiri farkı ölçülmüş değil.
>
> **Alternatifler**
>
> - Economy
> - Assurance
> - Dışlanan 4 aday ve nedenleri
>
> `[Ayrıntılar] [Uygula] [Vazgeç]`

Burada açıklamanın temel maddeleri deterministik karar izinden gelmeli.

LLM bunu doğal dile çevirebilir. Yeni gerekçe uydurmamalı.

---

## E.8. 27 Aralık kararının migration'ı

`.memory/decisions/model-secimi-danisman.md` içeriğini sessizce tersine çevirmeyin.

P0 için yeni bir karar notu açılmasını öneriyorum:

**Başlık:** Deterministik kadro optimizasyonunun karşılaştırmalı değerlendirilmesi

Önerilen karar metni:

> Mevcut “Kadroyu model kurar, listeyi kod hazırlar” ürün kararı yürürlüktedir. Deterministik CrewOptimizer, bu kararın uygulanabilir bir alternatifini ölçmek amacıyla lab ve gölge değerlendirme katmanında geliştirilecektir. Bu çalışma üretimde öneri yetkisini değiştirmez. Üretim varsayılanının değiştirilmesi ayrı bir ürün sahibi kararı gerektirir.

Deney sonrasında A kabul edilirse yeni karar metni şöyle olabilir:

> Kod, kullanıcının görünür görev ve kaynak politikalarına göre kadroyu deterministik olarak önerir. Model, görev profilinin çıkarılmasına ve yapılandırılmış karar gerekçelerinin açıklanmasına yardımcı olabilir. Kullanıcı öneriyi inceleyebilir, değiştirebilir ve açıkça uygulayabilir.

Eski karar silinmemeli. Yeni karar eski kararı açıkça `supersedes` ilişkisiyle geçersiz kılmalı.

Bu bir refactor değil, **ürün davranışı değişikliğidir**.

---

# (f) Testler ve kabul kriterleri

## F.1. Minimum unit testleri

### Geçerlilik

- Erişim dışı model seçilemez.
- Desteklenmeyen effort seçilemez.
- Kullanıcı yasağı bulunan aday seçilemez.
- Zorunlu rol boş bırakılamaz.
- Opsiyonel rolün eksikliği doğru değerlendirilir.
- Açıkça tükenmiş kota kullanılmaz.
- Geçersiz fallback kabul edilmez.

### Kanıt

- Unknown capability sıfır skor olarak kullanılmaz.
- Kısmi kanıt iki kere discount edilmez.
- Freshness belirtilen `as_of` üzerinden hesaplanır.
- Revision mismatch başka sürümün kanıtını devralmaz.
- Conservative ve Exploratory politikalarının farkı doğrulanır.
- Kanıtsız aday exclusion ledger'da görünür.

### Denetçi

- Yeterli bağımsız aday tercih edilir.
- Bağımsız fakat yetersiz aday kabul edilmez.
- Aynı aile Standard politikada LIMITED olabilir.
- Gerekli denetçi yoksa INFEASIBLE.
- Optional denetçi yoksa gereksiz DEGRADED üretilmez.

### Fallback

- Başka provider fakat aynı kota havuzu tam koruma sayılmaz.
- Aynı provider'daki iki rolün birlikte kaybı değerlendirilir.
- Fallback devreye girdiğinde reviewer bağımsızlığı yeniden doğrulanır.
- Bilinmeyen failure domain, kanıtlanmış bağımsızlık sayılmaz.

### Durum

- Execution READY + Assurance NOT_SATISFIED doğru map edilir.
- Bilgilendirici limitation gereksiz DEGRADED üretmez.
- INVALID öneri INFEASIBLE problem olarak yorumlanmaz.
- Eksik arama sonucu optimum ispatlanmış sayılmaz.

---

## F.2. Metamorphic testler

Bunları golden testlerden bile önemli görüyorum.

| Test | Beklenen invariant |
|---|---|
| Aday sırasını karıştır | Aynı sonuç |
| Provider listeleme sırasını değiştir | Aynı sonuç |
| Aynı snapshot'ı tekrar çalıştır | Aynı semantik çıktı |
| Erişilemeyen aday ekle | Mevcut optimum değişmez |
| Güvenle dominated aday ekle | Optimum kötüleşmez |
| Uygun aday ekle | Aynı objective altında optimum kötüleşmez |
| Uygun aday çıkar | Optimum iyileşmez |
| Bütçeyi gevşet | Geçerli çözüm uzayı küçülmez |
| Hard politikayı sıkılaştır | Geçerli çözüm uzayı büyümez |
| Pruning'i kapat | Aynı optimum |
| Model display name değiştir | Kimlik aynıysa karar aynı |
| LLM açıklamasını değiştir | Kadro değişmez |

Özellikle **aday eklenince eski geçerli kadroların geçersiz hale gelmemesi** testi, %75 gibi göreli hard kuralların neden problemli olduğunu ortaya çıkaracaktır.

Bu invariant, politika v2 için geçerlidir. Legacy v1'in mevcut göreli kuralları bunu bozuyorsa test o davranışı belgelemeli; v1'i gizlice değiştirmemeli.

---

## F.3. Exhaustive oracle testleri

Küçük sentetik kataloglar üretin:

- 2–5 model.
- 2–4 rol.
- Birkaç farklı aile ve kota havuzu.
- Bazı unknown capability durumları.
- Opsiyonel denetçi.
- Basit fallback seçenekleri.

İki motoru karşılaştırın:

1. Hiç pruning yapmayan brute-force oracle.
2. Optimize edilmiş arama.

Beklenti:

- Aynı geçerlilik sonucu.
- Aynı optimum objective.
- Aynı canonical winner.
- Aynı best-known status.

Bir pruning değişikliği bu eşitliği bozarsa performans kazanımı ne olursa olsun merge edilmemeli.

---

## F.4. Golden testler: mevcut 17 senaryo

Mevcut sayıları baseline olarak saklayın:

| Seçici | FEASIBLE | DEGRADED | INFEASIBLE | INVALID |
|---|---:|---:|---:|---:|
| DeepSeek Flash high probe | 4 | 12 | 1 | 0 |
| Mevcut deterministik reference | 6 | 10 | 1 | 0 |
| Yeni optimizer | Ölçülecek | Ölçülecek | Ölçülecek | Ölçülecek |

Bu sonuçlardan yeni optimizer için doğrudan `8 FEASIBLE bekliyorum` gibi bir hedef çıkarmıyorum.

Ancak aynı legacy kurallarında, aynı görev girdilerinde, aynı effort/fallback seçenek uzayında ve durum sınıfını önceleyen tam bir aramada şu matematiksel beklentiler var:

- Yeni optimizer'ın `FEASIBLE` sayısı mevcut geçerli reference kadrolarının kapsandığı ölçüde **en az 6** olmalı.
- Mevcut geçerli reference çözümünün olduğu bir senaryoda optimizer `INFEASIBLE` diyemez.
- Her iki baseline'ın geçerli önerilerinin birleşimindeki en iyi durumdan daha kötü sonuç üretemez.
- Optimizer'ın ürettiği kadrolarda `INVALID = 0` olmalı.

İki baseline'ın FEASIBLE olduğu senaryolar aynı değilse alt sınır 6'dan daha yüksek de olabilir.

Ayrıca mevcut iki seçicinin de `INFEASIBLE` dediği senaryo, exhaustive aramayla gerçekten çözümsüz olduğu kanıtlanana kadar kesin oracle sayılmamalı.

---

## F.5. Lab raporunda görmek istediğim metrikler

| Metrik | LLM | Legacy reference | Optimizer |
|---|---|---|---|
| Valid proposal rate | Ölç | Ölç | %100 hedef |
| FEASIBLE rate | Ölç | Ölç | Ölç |
| DEGRADED rate | Ölç | Ölç | Ölç |
| Avoidable degradation | Ölç | Ölç | Tam optimumda 0 |
| Dominated proposal | Ölç | Ölç | Uyumlu objective altında 0 |
| Missing reviewer | Ölç | Ölç | Ölç |
| Unverified independence | Ölç | Ölç | Ölç |
| Shared quota exposure | Ölç | Ölç | Ölç |
| Evidence coverage | Ölç | Ölç | Ölç |
| Cost regret | Veri varsa | Veri varsa | Veri varsa |
| Selection latency | Ölç | Ölç | Ölç |
| LLM selection calls | 1–3 | 0 | 0 |
| Retry count | Ölç | 0 | 0 |
| Repeatability | Ölç | Ölç | %100 hedef |
| Task outcome quality | not_assessed | not_assessed | not_assessed |

`Avoidable degradation = 0` hedefi, durumun objective'de en önce değerlendirildiği ve aramanın tam olduğu kapsam için geçerlidir.

`Dominated proposal = 0` ise dominance karşılaştırmasının objective ile uyumlu ve bütün ilgili verilerin karşılaştırılabilir olduğu kapsam için geçerlidir.

---

## F.6. LLM baseline ile adil karşılaştırma

Burada iki ayrı deney yapılmalı.

### Deney 1 — Selector karşılaştırması

Sabit tutulacaklar:

- Aynı `Listed`.
- Aynı capability snapshot.
- Aynı task profile.
- Aynı legacy validator.
- Aynı effort seçenekleri.
- Aynı fallback semantiği.

Değişen:

- LLM proposer.
- Legacy reference.
- Yeni optimizer.

Bu deney şu soruyu cevaplar:

> Aynı politika ve aynı adaylarla hangi seçici daha iyi karar veriyor?

### Deney 2 — Policy karşılaştırması

Sabit tutulacak:

- Aynı adaylar ve kaynak gerçekleri.
- Aynı optimizer.

Değişen:

- Legacy policy v1.
- Yeni policy v2.

Bu deney ise:

> Mevcut kurallar ile önerilen yeni kurallar neyi değiştiriyor?

sorusunu cevaplar.

Bu iki deneyi karıştırmayın.

Örneğin eski LLM selector + eski hard kuralları, yeni optimizer + gevşetilmiş kurallarla karşılaştırırsanız artan FEASIBLE sayısının kaynağını anlayamazsınız.

LLM için ilk olarak mevcut probe çıktılarının replay edilmesi yeterli. Daha sonra aynı koşullarda tekrarlı canlı probe yapılabilir; prompt sürümü, model revision, effort, retry sayısı ve maliyet kaydedilmeli.

---

# (g) İlk PR: dar kapsam ve sıralı adımlar

## PR-1 önerim

**Başlık: `Lab-only exhaustive CrewOptimizer reference under legacy policy`**

İlk PR'ın amacı ürün davranışını değiştirmek veya mükemmel bir politika tasarlamak değil.

Amaç:

> Mevcut kurallara göre, küçük ve denetlenebilir bir aday uzayında gerçekten daha iyi bir geçerli kadro bulunup bulunmadığını ölçmek.

## PR-1'e dahil

### 1. Legacy davranışı dondur

- Mevcut 17 senaryo.
- Mevcut reference sonuçları.
- Mevcut LLM probe sonuçları.
- Capability snapshot kimliği.
- Mevcut `check()` davranışı.

Golden baseline oluşturun.

### 2. Minimum optimizer sözleşmesini ekle

Yalnızca gereken alanlar:

- Listed snapshot.
- Mevcut rol gereksinimleri.
- Sabit effort hint'leri.
- Legacy policy version.
- Objective version.
- Best candidate.
- Search stats.
- Completion flag.
- Input digest.

Henüz kapsamlı policy DSL yazmayın.

### 3. Primary exhaustive enumeration uygula

- Mevcut rol alanları.
- Mevcut adaylar.
- Desteklenen mevcut effort hint'leri.
- Legacy semantiğe uygun reviewer seçenekleri.

İlk aşamada agresif dominance pruning yok.

### 4. Legacy fallback completion ekle

- Mevcut fallback gereksinimlerine göre tam kadro oluştur.
- Uygun completion'ları değerlendir.
- Greedy olarak bulunan ilk geçerli fallback'in optimumu koruduğunu varsayma.
- Gerekiyorsa deterministic node limit kullan; tamamlanmayan aramayı açıkça işaretle.

İlk PR'ın exhaustive iddiası tam olarak hangi seçenek uzayını kapsıyorsa raporda onu belirtin.

Örneğin:

> Primary assignments exhaustive; effort fixed by legacy hints; fallback completion exhaustive within declared legacy domains.

Bu, bütün gelecekteki effort ve kaynak politikalarının global optimumu değildir.

### 5. Bağımsız `check()` doğrulaması yap

Yeni optimizer'ın döndürdüğü bütün kadrolar mevcut `crew_proposal.check()` tarafından kabul edilmeli.

Mevcut validator'daki performans sorunlarını gözlemleyin; ölçmeden yeniden yazmayın.

### 6. Basit ve sürümlenmiş lab objective kullan

Legacy v1 için:

1. FEASIBLE, DEGRADED'dan önce.
2. Mevcut anlamlı güvence eksiklerinde daha iyi sonuç.
3. Görevdeki gerekli rollerin role-fit göstergesi.
4. Karşılaştırılabilir maliyet tercihi.
5. Canonical tie-break.

Degraded nedenlerinin sınıflandırılması henüz güvenilir değilse sadece adetleri üzerinden optimizasyon yapmayın.

`len(degraded_reasons)` kötü bir objective'dir.

### 7. `scenario/evaluate.py` karşılaştırmasını genişlet

Üç seçici:

- `legacy_llm`
- `legacy_reference`
- `optimizer_reference`

İlk raporda:

- Durum.
- Validator sonucu.
- Best-known status.
- Avoidable degradation.
- İlk anlamlı objective farkı.
- Search completion.
- Arama süresi ve node sayısı.

yeterli.

### 8. Unit + metamorphic + oracle testlerini ekle

İlk PR için özellikle:

- Input order independence.
- Deterministic tie-break.
- Legacy checker acceptance.
- Exhaustive küçük oracle eşitliği.
- Geçerli baseline'ın altında kalmama.
- Eksik aramanın doğru raporlanması.

## PR-1'e kesinlikle dahil etmeyeceklerim

- `/model advise` varsayılanını değiştirmek.
- Desktop UI refactor.
- Yeni provider adapter'ları.
- Canlı kota okumaları.
- Yeni benchmark entegrasyonları.
- Model-effort getirisi tahmini.
- Policy v2'nin bütün kuralları.
- Gelişmiş constraint solver bağımlılığı.
- Pareto frontier UI.
- LLM profil çıkarma sistemi.
- Otomatik apply.
- 27 Aralık kararını geçersiz kılmak.

## PR-1 kabul kriterleri

| Kriter | Beklenti |
|---|---|
| Mevcut ürün akışı | Değişmemiş |
| Mevcut validator davranışı | Değişmemiş |
| Mevcut lab fixture'ları | Korunmuş |
| 17 senaryo | Tamamı raporlanmış |
| Optimizer INVALID | 0 |
| Determinizm | Aynı semantik sonuç |
| Tam çözülen karşılaştırılabilir senaryolar | Geçerli baseline'dan düşük durum yok |
| Arama tamamlanma bilgisi | Her senaryoda açık |
| Küçük exhaustive oracle | Birebir eşleşme |
| Gerçek görev başarısı iddiası | Yok |
| LLM çağrısı | Optimizer yolunda yok |

17 senaryonun tamamının belirlenen dar arama uzayında bitmesini hedeflerim. Eğer bu sağlanmıyorsa raporlanmalı, performans sorunu ölçülmeli ve hiçbir eksik arama optimum diye sunulmamalı.

## Sonraki PR sırası

| PR | Kapsam |
|---|---|
| PR-1 | Legacy policy altında exhaustive lab referansı |
| PR-2 | Yapılandırılmış assessment, limitations ve bağımsız validation |
| PR-3 | Policy v2: rol yeterliliği, denetçi ve evidence semantiği |
| PR-4 | Effort seçenekleri ve kaynak/failure-domain modeli |
| PR-5 | Alternatifler ve açıklanabilir karar izleri |
| Ürün karar kapısı | Üretimde öneri yetkisinin değiştirilmesi |
| PR-6 | Onaylanan ürün davranışının CLI/Desktop entegrasyonu |

Bu sıralama sayesinde her aşamada neyin neyi değiştirdiğini ölçebilirsiniz.

---

# (h) Riskler ve yapma listesi

## H.1. En büyük risk: deterministik yanlılığı nesnellik sanmak

LLM'nin yanlılığını kaldırmak, bütün yanlılıkları kaldırmaz.

Optimizer şunların yanlılığını taşıyacaktır:

- Benchmark seçimi.
- Coverage indirimi.
- Rol ağırlıkları.
- Model ailesi sınıflandırması.
- Fiyat tahminleri.
- Profil varsayılanları.
- Objective öncelikleri.

Fark şu: Bunlar artık gözlemlenebilir ve değiştirilebilir olacaktır.

Openhood'un avantajı burada.

> Bizim seçicimiz tarafsızdır.

demeyin.

> Bizim seçicimizin hangi politikayla, hangi kanıt üzerinden, hangi sonucu ürettiği görülebilir.

deyin.

---

## H.2. Yapma listesi

| Yapma | Neden |
|---|---|
| LLM'yi hemen üretimden kaldırma | Açık ürün kararı var |
| Eski `check()` kurallarını sonsuza kadar evrensel hard kabul etme | Sezgiler optimumu yapay daraltıyor |
| Optimizer ile policy değişikliğini aynı deneyde yapma | Sonucun kaynağı ayrıştırılamaz |
| Eksik benchmark'ı sıfır skor yapma | Kanıtsızlığı yetersizlikle karıştırır |
| Kanıtsız modele tahmini pozitif kalite puanı uydurma | Kanıt politikası anlamsızlaşır |
| High effort'a otomatik kalite bonusu ekleme | Getiri ölçülmemiş |
| Abonelik bedelini kullanım maliyeti sayma | Yanlış ekonomik seçim |
| Farklı provider'ı bağımsız kota garantisi sayma | Dayanıklılık yanlış raporlanır |
| Fallback'i primary seçiminden sonra düşün | Global optimum kaçabilir |
| Her limitation'ı DEGRADED sayma | Status bilgi değerini kaybeder |
| Eksik aramayı INFEASIBLE sayma | Yanlış olumsuz sonuç |
| Her durumda üç alternatif üretme | Sahte çeşitlilik |
| LLM açıklamasını kararın veri kaynağı yapma | Açıklama halüsinasyonu |
| Sentetik kota verisini gerçek adapter doğrulaması sayma | Operasyonel güven yanılsaması |
| Benchmark optimumunu görev başarısı sayma | Ölçülmeyen kaliteyi iddia eder |

---

## H.3. “Modeli seçme, harness payını ölç” ilkesinin korunması

Bence projenin en önemli ürün ilkesi bu ve CrewOptimizer'ın bu ilkeyi zedeleme riski var.

Eğer Openhood her deneyde kendi seçtiği en güçlü modelleri kullanırsa, elde edilen başarıyı otomatik olarak harness başarısı diye raporlayamaz.

Çünkü sonuç en az şu değişkenlerin bileşimidir:

- Model ve model revision.
- Effort.
- Araç erişimi.
- Görev bağlamı.
- Prompt.
- Harness.
- Kadro koordinasyonu.
- Denetim politikası.
- Kaynak bütçesi.

Bu nedenle kullanıcıya üç ayrı deney biçimi sunulabilmeli.

### 1. Fixed crew — Harness ölçümü

Aynı model ve effort koşullarında:

| Deney kolu | Model | Harness |
|---|---|---|
| A | Sabit | Baseline |
| B | Sabit | Openhood |

Diğer koşullar da eşitlendiğinde harness katkısını değerlendirmeye en uygun deney budur.

### 2. Fixed harness — Selector ölçümü

| Deney kolu | Harness | Kadro seçimi |
|---|---|---|
| A | Openhood | LLM proposer |
| B | Openhood | Deterministik optimizer |

Bu, seçicinin katkısını ölçer. Doğrudan harness'in toplam katkısını değil.

### 3. End-to-end — Ürün deneyimi

Optimizer, profil çıkarma, koordinasyon, denetçi ve fallback birlikte çalışır.

Bu da değerli bir ölçümdür; fakat doğru etiketi:

**End-to-end system performance**

olmalıdır.

Bu deneylerin sonuçları birbirinin yerine geçirilmemeli.

### Her deneyde görünür olmasını istediğim bilgiler

- Seçilen modeller ve tam revision kimlikleri.
- Effort seviyeleri.
- Seçim modu: manual / legacy_llm / optimizer.
- Task profile ve kaynağı.
- Policy ve objective sürümleri.
- Capability snapshot.
- Kullanılan araçlar ve izinler.
- Tahmini ve gerçekleşen maliyet ayrımı.
- Kullanılan kota ve kaynak verisinin gerçek/sentetik durumu.
- Denetçi ve fallback ilişkileri.
- Kullanıcı override'ları.
- Harness sürümü.
- Görev sonucu ve ölçüm yöntemi.

Kullanıcı optimizer önerisini reddedip tamamen kendi kadrosunu seçebilmeli. Ayrıca belirli rolleri kilitleyip kalan roller için optimizasyon isteyebilmeli.

Openhood'un uzun vadede değerli özelliği hangi modelin daha iyi olduğunu ilan etmek değil, **belirli koşullar altında neden belirli bir kadronun önerildiğini ve bu seçimin gerçek görev sonucuna ne katkı yaptığını göstermek** olmalı.

---

# Son kararım

| Tasarım konusu | Kararım |
|---|---|
| Deterministik CrewOptimizer geliştirilmesi | **ONAY** |
| Exhaustive lab reference | **ONAY** |
| Mevcut API'nin korunması | **ONAY** |
| Bağımsız validator | **ONAY** |
| Çok eksenli durum modeli | **ONAY** |
| Effort'un seçim birimine dahil edilmesi | **ONAY — sonraki aşama** |
| Fallback'in ortak optimizasyonu | **ONAY** |
| Mevcut %75, 12 puan ve lider-core kurallarının evrensel hard kalması | **RED** |
| Üretimde LLM karar yetkisinin hemen kaldırılması | **RED — ürün sahibi onayı gerekli** |
| P0'da shadow-mode geçiş | **ONAY** |
| Hedef mimari A | **ÖNERİYORUM** |

## Şimdi durmamız gereken tasarım kapısı

Kullanıcının “sora sora daha doğru bir tempoda ilerler misin?” talebini ciddiye alırsak, şu anda bütün bu politika ayrıntılarını tek seferde ürün sahibine onaylatmaya da çalışmamalıyız.

İlk kapıda yalnızca şu soruyu sormalıyız:

> **Mevcut “kadroyu model kurar, listeyi kod hazırlar” kararınızı ve `/model advise` davranışını değiştirmeden, aynı aday listesi üzerinde deterministik olarak daha iyi bir kadro bulunup bulunamayacağını ölçen bağımsız bir lab optimizasyon motoru geliştirelim mi? Sonuçları mevcut model önerileriyle karşılaştırdıktan sonra, üretimde öneriyi kimin yapacağına ayrıca karar verelim.**

Benim P0 tavsiyem bu soruya **evet**.

Bu kapı geçilirse yalnızca PR-1'e başlanmalı. Yeni politika eşikleri, üretim varsayılanı ve LLM'nin nihai rolü henüz karara bağlanmış sayılmamalı.
