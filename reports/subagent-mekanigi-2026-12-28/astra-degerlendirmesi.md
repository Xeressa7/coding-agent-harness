# Openhood Kadro — Bağımsız mimari değerlendirme

## 1. Genel hüküm ve hipotezler

**Benim teşhisim, Openhood'un öncelikle bir delegasyon kapasitesi sorunu değil, delegasyon politikası ve gözlemlenebilirlik sorunu yaşadığı.** Mevcut mekanizma, anlattığınız kadarıyla, ihtiyacınız olan iş akışlarının büyük bölümünü zaten destekliyor.

İki koşuyu karşılaştıralım:

| Metrik | A — Açık delegasyon | B — Otonom | A'nın farkı |
|---|---:|---:|---:|
| Süre | 14:48 | 6:44 | +%120 |
| Adım | 147 | 65 | +%126 |
| Toplam token | 6,07M | 2,68M | +%126 |
| Toplam maliyet | $1,23 | $1,14 | +%8 |
| Alt ajan çağrısı | 6 | 1 | — |
| Bağımsız inceleme | 2 | 1 | — |

Buradaki en ilginç sonuç **A'nın iki kat kaynak tüketmesine rağmen yalnızca %8 daha pahalı olması.** Ucuz worker modeline iş aktarımı ekonomik açıdan umut verici; fakat gecikme açısından başarısız görünüyor.

Öte yandan hangi çözümün daha doğru olduğunu bilmiyoruz. Testlerin geçmesi, eşdeğer doğruluk demek değil. Diff büyüklüğü de kalite göstergesi değil. A'daki kaza sonrası geri koyma adımı ayrıca incelenmeli: orkestrasyonun ürettiği bir hata mıydı, bağımsız bir olay mıydı?

Her koşulda tek örnek var. Aşağıdaki değerlendirmeler, sağladığınız gözlemlere ve kaynak özetlerine dayanıyor; kaynakları bağımsız doğrulamadım.

### Hipotezlerin değerlendirmesi

- **H1 — Büyük ölçüde doğru.** `then you edit` ile `Only workers change files` kapsam bakımından belirsiz. Ancak daha önemli çelişki, bağımlı adımlarda solo çalışma talimatıyla kalıcı kullanıcı kurallarının çatışması. Kalıcı kurallar gerçekten Openhood liderinin etkin bağlamındaysa B, ürün promptuna uygun sayılabilse bile kullanıcı politikasına aykırı.
- **H2 — Makul ama kanıtlanmamış.** Brief, bağlamın yeniden kurulması ve doğrulama döngüsü gerçek maliyetler. Liderin bunları değerlendirerek delegasyondan vazgeçtiğini ise bilmiyoruz.
- **H3 — En güçlü hipotez.** Fakat bağımlılık, *paralelleştirmemek* için gerekçedir; mutlaka *delege etmemek* için değil. Tek worker bütün bağımlı değişikliği üstlenebilir.
- **H4 — Kısmen doğru.** Reviewer'ın iki koşuda da değer ürettiğine dair somut kanıt var. En yüksek getirili rol olduğunu söylemek için reviewersız kontrol gerekiyor. Ayrıca %46, A'nın toplam maliyetindeki payıdır; reviewer'ın neden olduğu net ek maliyet değildir.
- **H5 — Kesinlikle doğru.** Mevcut başlık, kullanıcıya ters yönde performans algısı verebiliyor.
- **H6 — Muhtemel.** Ancak rakiplerin model bazlı promptları, modellerin doğal delegasyon eğilimini kanıtlamaz; ürün politikalarıyla model davranışı birbirine karışıyor.

Çapraz araştırmalarınız yön gösterici; sayısal sonuçlarını Openhood'a taşımayın. Özellikle araştırma ajanlarının başarısı, aynı çalışma ağacında kod düzenleyen ajanların başarısına doğrudan genellenemez.

---

## 2. Delegasyon politikası: Takdir yetkisi mi, eşik mi?

**İkisi de; fakat farklı katmanlarda.**

Üç katman öneriyorum:

1. **Zorunlu politika:** Kullanıcının açık kuralları, risk sınıfı, izinler.
2. **Varsayılan yönlendirme:** Görev büyüklüğü, araştırma ihtiyacı, bağımlılıklar.
3. **Lider takdiri:** Zorunlu kuralları ihlal etmeden topoloji ve çalışma sırası seçimi.

| Görev | Önerilen davranış |
|---|---|
| Soru, açıklama | Lider |
| Yeri bilinen, ≤2 dosya, yaklaşık ≤30 satır, düşük risk | Lider düzenleyebilir |
| Kapsamlı, bütüncül değişiklik | Tek worker |
| Bağımsız değişiklikler | Ayrık sahiplikli paralel worker'lar |
| Geniş, belirsiz araştırma | Researcher |
| Kayda değer tamamlanmış değişiklik | Reviewer |
| Riskli değişiklik | Güçlü worker + ayrı güçlü reviewer |

**30 satır/2 dosya eşiğini evrensel ürün kuralı yapmazdım.** Bu, mevcut kullanıcının açık tercihidir. Üstelik satır sayısı çoğu zaman uygulamadan önce bilinmez. Tahmini kapsamla başlanmalı, kapsam büyüyünce karar yeniden değerlendirilmelidir.

### Önerilen `subagents.md` metni

Mevcut promptun yerine, kullanıcı politikalarının ayrıca etkin bağlama aktarıldığını varsayarak:

```text
You lead a crew. Optimize for correctness, completion time
and total cost, not the number of agents used.

Follow explicit user delegation rules before these defaults.

Choose ownership before editing:
- Handle questions and small, localized, low-risk changes
  yourself unless user policy requires delegation.
- Give one worker ownership of a substantial, cohesive change,
  including its implementation and tests.
- Use parallel workers only for independent changes with
  disjoint file ownership.
- Keep dependent changes with one owner. Dependencies are
  not a reason to avoid delegation.
- Use a researcher when broad investigation would materially
  reduce uncertainty. Do not duplicate the worker's investigation.
- Use a designer when interface design decisions are needed.
- Request independent review of non-trivial completed changes.
  Re-review material fixes or unresolved high-risk findings.

Among sub-agents, only workers may edit files.
You may edit directly only when the active policy permits it.
Do not edit files concurrently with their assigned worker.

Give each agent a self-contained brief: goal, relevant context,
constraints, ownership, acceptance criteria and expected report.
Reuse its session for corrections when appropriate.

Sub-agents cannot run commands. You own integration,
verification and the final result. Inspect changes, run checks,
resolve findings and collect all required results before reporting.

Use background execution only for genuinely overlapping work.
Never silently bypass a required delegation or review.
```

Korunması gereken ürüne özgü araç/model kurallarını ayrıca ekleyin.

En kritik değişiklik: **Dosya başına worker değil, tutarlı değişiklik birimi başına worker.**

Ayrıca zorunlu politikaları yalnızca prompta emanet etmeyin. Örneğin zorunlu delegasyon modunda liderin yazma araçlarını harness seviyesinde kısıtlayın. Gerekli güçlü model kullanılamıyorsa sessizce daha zayıf modele düşmeyin.

---

## 3. Bu görev için doğru topoloji

Bu görevi veri izolasyonu ve kalıcı yazma davranışı nedeniyle riskli sınıflandırırım.

Önerim:

```text
Lider: kapsam + kabul kriterleri
               ↓
Güçlü worker: araştırma + uygulama + test yazımı
               ↓
Lider: diff inceleme + testler
               ↓
Bağımsız güçlü reviewer
               ↓
Bulgu varsa aynı worker oturumunda düzeltme
               ↓
Lider: tekrar doğrulama
               ↓
Gerekiyorsa hedefli ikinci inceleme
```

- **Researcher zorunlu değil.** Worker zaten aynı kodu okuyacaksa ayrı araştırma mükerrer maliyettir.
- **Paralel worker kullanmazdım.** Kilit kapsamı, oturum izolasyonu ve atomik dosya yazımı ortak doğruluk koşullarına bağlı.
- **İkinci review otomatik olmamalı.** İlk inceleme kritik bulgu ürettiyse veya düzeltme eşzamanlılık, platform davranışı ya da veri bütünlüğü mantığını değiştirdiyse yapılmalı. Bu örnekte ikinci turu savunurum.
- Reviewer'a yalnızca diff değil, başlangıçtaki kullanıcı gereksinimleri ve kabul kriterleri de verilmeli.

### Reviewer pahalı veya farklı model mi olmalı?

Bağımsız bağlam önemli. Farklı modelin ek değeri ise ölçülmeli. Pahalı model, otomatik olarak daha iyi reviewer değildir.

Mevcut kullanıcının risk politikası farklı güçlü model gerektirdiğinden burada uygulanmalı. Genel ürün varsayılanında ise rol bazlı benchmark sonucuna göre seçim yapardım.

### Worker komut çalıştırabilmeli mi?

**Uzun vadede evet; genel shell yetkisiyle değil.**

- İzole çalışma ortamı ve kontrollü test çalıştırıcısı.
- Süre, çıktı, kaynak ve ağ sınırları.
- Hassas kimlik bilgilerine erişim olmaması.
- Nihai entegrasyon doğrulamasının liderde kalması.

Test çalıştırmanın da proje kodu çalıştırmak olduğunu unutmayın. Sadece komut adı allowlist'i yeterli güvenlik sınırı değildir.

---

## 4. Muhasebe ve UI

**Oturum başlığı daima toplam işi göstermeli.** Lider tüketimi detay olmalı.

Örnek:

```text
14:48 · $1,23 toplam · 6,07M token · 147 adım
├─ Lider          $0,59
└─ Kadro          $0,64 · 6 çağrı
   ├─ Araştırma
   ├─ Uygulama
   └─ İnceleme    $0,57
```

Ölçülecek metrikler:

| Boyut | Metrikler |
|---|---|
| Ekonomi | Toplam maliyet, rol/model maliyeti, cache okuma/yazma, retry |
| Gecikme | Duvar saati, kritik yol, bekleme süresi, gerçek paralellik |
| Delegasyon | Çağrı sayısı, resume oranı, devredilen iş, politika uyumu |
| Kalite | Gizli test başarısı, regresyon, doğrulanmış reviewer bulguları |
| İsraf | Mükerrer okuma, yeniden çalışma, geri alınan değişiklikler |
| Güvenilirlik | Başarısızlık, timeout, fallback, yarım kalan işler |

Token toplamlarını cache kullanımından ayrıştırın. 3,14M token'ın $0,04 olması, ham token sayısının tek başına ekonomik tüketimi açıklamadığını gösteriyor.

Paralel ajanların sürelerini toplayıp kullanıcıya geçen süre diye göstermeyin.

---

## 5. Önceliklendirme

### P0 — Şimdi

- Lider promptundaki sahiplik ve delegasyon çelişkilerini giderin.
- Kalıcı kullanıcı kurallarının gerçekten etkin bağlama girdiğini doğrulayın.
- Zorunlu risk politikalarını harness seviyesinde uygulayın.
- Oturum toplam muhasebesini düzeltin.
- Delegasyon kararlarını kısa, yapılandırılmış neden kodlarıyla kaydedin: `small_local`, `policy_required`, `cohesive_change`, `independent_work`, `risk_review`.

### P1 — Ölçerek geliştirin

- Koşullu ikinci review.
- Aynı worker oturumuna bulgu geri gönderme.
- Rol/model performans matrisi.
- Dosya sahipliği ve eşzamanlı yazma çakışması koruması.
- İzole test çalıştırıcı prototipi.

### P2 — Kanıt çıkarsa

- Fork edilmiş ebeveyn bağlamı.
- Worktree izolasyonlu geniş paralellik.
- Dinamik model/maliyet optimizasyonu.
- Daha derin ajan hiyerarşileri.

Derinlik 1'i bugün eksiklik olarak görmüyorum.

### Evals ile kilitlenecek davranışlar

Aynı başlangıç commit'i, model, bütçe ve görev tanımıyla dört stratejiyi karşılaştırın:

1. Solo lider.
2. Lider + reviewer.
3. Worker + reviewer.
4. Researcher + worker + reviewer.

Her birini farklı görev sınıflarında tekrarlayın. Başlangıç için sınıf başına 10–20 görev, konfigürasyon başına en az üç tekrar makul bir pilot olur; kesin istatistiksel yeterlilik garantisi değildir.

Özellikle şunları test edin:

- Küçük işte gereksiz delegasyon yapılmaması.
- Riskli işte zorunlu delegasyonun atlanmaması.
- Bağımlı işin gereksiz parçalanmaması.
- Paralel yazma çakışmasının önlenmesi.
- Önceden hazırlanmış gerçek kusurların reviewer tarafından yakalanması.
- Eşzamanlı kapanış, kayıt izolasyonu, kesintili yazma ve platform uyumluluğunun gizli testlerle doğrulanması.

Birincil başarı metriğiniz **doğrulanmış başarılı görev başına toplam maliyet ve süre** olmalı.

---

## 6. Kadro'nun ürün vaadi hakkında dürüst görüşüm

En çok katılmadığım varsayım, **atanmış modellerin kullanılmasının başlı başına başarı olduğu** düşüncesi.

Beş rolün beşinin de çalışması kullanıcı değeri değildir. Bir modelin kullanılmaması da otomatik olarak ürün kusuru değildir. Ancak kullanıcı açıkça iş bölümü istiyorsa bunun uygulanmaması gerçekten ürün kusurudur.

İki görünür çalışma modu öneririm:

- **Auto:** Lider gerektiğinde Kadro'yu kullanır.
- **Orchestrated:** Lider yönetir, uygulamayı worker'a verir, bağımsız doğrulamayı sağlar. Küçük iş istisnası yapılandırılabilir.

Model-per-role yaklaşımınız değerli bir **optimizasyon altyapısı**; henüz kanıtlanmış kalite avantajı değil. Model atamalarını rol bazlı gerçek başarı verileriyle desteklerseniz farklılaştırıcı olabilir.

**Kadro'nun vaadi “daha fazla ajan çalıştırmak” değil, “doğru işi doğru modele, doğru maliyet ve bağımsız doğrulamayla yaptırmak” olmalı.** Bu vaadi ölçülebilir hale getirmek, yeni ajan mekanikleri eklemekten daha öncelikli.
